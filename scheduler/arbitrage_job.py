"""arbitrage_job: candidatos de arbitraje entre las estaciones de los hubs, justo después del refresco de mercado.

Entrada: las órdenes de cada estación de hub que ``ingest_orders`` separó de la descarga de la región (sin llamadas
nuevas a la ESI). Para los 20 pares (origen ≠ destino) y los dos modos calcula los candidatos con las comisiones más
bajas posibles (``lowest_fees``) y el capital de referencia, y guarda:

- ``arbitrage_opportunities``: un candidato por (modo, origen, destino, ítem). La API los recalcula con las comisiones
  y el capital de cada jugador; con comisiones más altas o menos capital una oportunidad solo puede empeorar, así que
  nada que exista para algún jugador falta aquí.
- ``hub_order``: las órdenes que esos cálculos pueden llegar a usar (por ítem, estación y lado, dentro del rango de
  precio útil), para el desglose nivel por nivel y el recálculo en la API.

Solo se reemplazan los pares cuyas dos estaciones se descargaron en este ciclo: si un mercado falló, sus pares
conservan el cálculo anterior (con su computed_at).
"""
from __future__ import annotations

import logging
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone

from analytics.arbitrage import (
    MODE_INSTANT, MODE_ORDER, Order, match_instant, match_order, max_order_units, undercut_price,
)
from finance.arbitrage_fees import ArbitrageFees, lowest_fees
from finance.hubs import HUB_BY_MARKET, HUBS
from storage.db import get_app_settings_dict, get_connection

logger = logging.getLogger(__name__)

STATION_BY_MARKET = {hub.market_id: hub.station_id for hub in HUBS}
MARKET_BY_STATION = {hub.station_id: hub.market_id for hub in HUBS}
SLOW_JOB_SECONDS = 60.0


@dataclass(frozen=True, slots=True)       # ~550.000 en memoria por ciclo: slots las deja en una fracción
class HubOrder:
    type_id: int
    is_buy: bool
    price: float
    volume: int
    min_volume: int
    issued: str | None

    def as_order(self) -> Order:
        return Order(self.price, self.volume, self.min_volume)


def station_orders(orders: list[dict], market_id: str) -> tuple[int, list[HubOrder]] | None:
    """Las órdenes de la región que están en la estación del hub de ese mercado (None si el mercado no es un hub)."""
    hub = HUB_BY_MARKET.get(market_id)
    if hub is None:
        return None
    picked = [
        HubOrder(int(o["type_id"]), bool(o["is_buy_order"]), float(o["price"]), int(o["volume_remain"]),
                 max(1, int(o.get("min_volume") or 1)), o.get("issued"))
        for o in orders
        if o.get("location_id") == hub.station_id and o.get("volume_remain", 0) > 0 and o.get("price", 0) > 0
    ]
    return hub.station_id, picked


Books = dict[int, dict[tuple[int, bool], list[HubOrder]]]     # station → (type_id, is_buy) → órdenes


def build_books(collected: dict[int, list[HubOrder]]) -> Books:
    books: Books = {}
    for station, orders in collected.items():
        by_key: dict[tuple[int, bool], list[HubOrder]] = defaultdict(list)
        for order in orders:
            by_key[(order.type_id, order.is_buy)].append(order)
        books[station] = dict(by_key)
    return books


@dataclass
class Candidate:
    mode: str
    origin: int
    dest: int
    type_id: int
    result: object
    target: float | None
    dest_daily_volume: float | None


def _best(orders: list[HubOrder], is_buy: bool) -> float:
    return max(o.price for o in orders) if is_buy else min(o.price for o in orders)


def find_candidates(books: Books, fees: ArbitrageFees, capital: float, daily_volume: dict[tuple[int, int], float],
                    share: float) -> tuple[list[Candidate], dict[tuple[int, int, bool], float]]:
    """Candidatos de los dos modos para todos los pares de estaciones presentes en ``books``, y el umbral de precio
    útil de cada lado del libro: (station, type_id, is_buy) → precio máximo de venta útil / precio mínimo de compra."""
    candidates: list[Candidate] = []
    useful: dict[tuple[int, int, bool], float] = {}

    def keep(station: int, type_id: int, is_buy: bool, bound: float) -> None:
        key = (station, type_id, is_buy)
        if is_buy:
            useful[key] = min(useful.get(key, bound), bound)
        else:
            useful[key] = max(useful.get(key, bound), bound)

    stations = list(books)
    best = {station: {key: _best(orders, key[1]) for key, orders in book.items()} for station, book in books.items()}
    for origin in stations:
        asks_by_type = {t: orders for (t, is_buy), orders in books[origin].items() if not is_buy}
        for dest in stations:
            if dest == origin:
                continue
            dest_book, dest_best = books[dest], best[dest]
            tax, broker = fees.sales_tax, fees.broker_for(dest)
            for type_id, asks in asks_by_type.items():
                best_ask = best[origin][(type_id, False)]
                best_bid = dest_best.get((type_id, True))
                if best_bid is not None:
                    bids = dest_book[(type_id, True)]
                    if best_bid * (1 - tax) > best_ask:
                        result = match_instant([o.as_order() for o in asks], [o.as_order() for o in bids], capital, tax)
                        if result.net_profit > 0:
                            candidates.append(Candidate(MODE_INSTANT, origin, dest, type_id, result, None, None))
                            keep(origin, type_id, False, best_bid * (1 - tax))
                            keep(dest, type_id, True, best_ask / (1 - tax))
                dest_best_ask = dest_best.get((type_id, False))
                volume = daily_volume.get((dest, type_id))
                if dest_best_ask is not None and volume and volume > 0:
                    target = undercut_price(dest_best_ask)
                    if target is None or target * (1 - tax - broker) <= best_ask:
                        continue
                    units_cap = max_order_units(volume, share)
                    result = match_order([o.as_order() for o in asks], target, capital, tax, broker, units_cap)
                    if result.net_profit > 0:
                        candidates.append(Candidate(MODE_ORDER, origin, dest, type_id, result, target, volume))
                        keep(origin, type_id, False, target * (1 - tax - broker))
    return candidates, useful


def _daily_volumes(conn, stations: list[int]) -> dict[tuple[int, int], float]:
    """volumen_diario_real (30 días, región del hub; la ESI no publica histórico por estación) por (estación, ítem)."""
    out: dict[tuple[int, int], float] = {}
    for station in stations:
        market = MARKET_BY_STATION[station]
        for row in conn.execute("SELECT type_id, volumen_diario_real FROM item_status WHERE market_id = ?", (market,)):
            out[(station, row["type_id"])] = row["volumen_diario_real"]
    return out


def _avg_prices_7d(conn, stations: list[int]) -> dict[tuple[int, int], float]:
    """Precio medio ponderado por volumen de los últimos 7 días con datos del mercado de cada estación."""
    out: dict[tuple[int, int], float] = {}
    for station in stations:
        market = MARKET_BY_STATION[station]
        for row in conn.execute(
            "SELECT type_id, SUM(avg_price * volume) / SUM(volume) AS price FROM market_history "
            "WHERE market_id = ? AND date >= date((SELECT MAX(date) FROM market_history WHERE market_id = ?), '-6 day') "
            "GROUP BY type_id HAVING SUM(volume) > 0", (market, market)):
            out[(station, row["type_id"])] = row["price"]
    return out


def run_arbitrage(db_path: str, collected: dict[int, list[HubOrder]], now: datetime | None = None) -> dict:
    """Calcula y guarda los candidatos de las estaciones de ``collected``. Devuelve un resumen (para el log y tests)."""
    start = time.monotonic()
    stations = sorted(collected)
    if len(stations) < 2:
        logger.info("Arbitraje: menos de 2 estaciones con datos este ciclo; nada que calcular")
        return {"stations": stations, "candidates": 0, "orders": 0, "seconds": 0.0}
    computed_at = (now or datetime.now(timezone.utc)).isoformat()
    conn = get_connection(db_path)
    try:
        settings = get_app_settings_dict(conn)
        share = float(settings.get("arb_max_daily_volume_share", 0.25))
        capital = float(settings.get("arb_reference_capital", 1_000_000_000.0))
        volumes_m3 = {r["type_id"]: r["packaged_volume"]
                      for r in conn.execute("SELECT type_id, packaged_volume FROM item_volume")}
        daily = _daily_volumes(conn, stations)
        avg_prices = _avg_prices_7d(conn, stations)
        books = build_books(collected)
        candidates, useful = find_candidates(books, lowest_fees(), capital, daily, share)

        kept_orders = []
        for (station, type_id, is_buy), bound in useful.items():
            for o in books[station].get((type_id, is_buy), []):
                if (is_buy and o.price >= bound) or (not is_buy and o.price <= bound):
                    kept_orders.append((station, type_id, int(is_buy), o.price, o.volume, o.min_volume, o.issued))

        marks = ",".join("?" * len(stations))
        conn.execute(f"DELETE FROM hub_order WHERE station_id IN ({marks})", stations)
        conn.executemany(
            "INSERT INTO hub_order (station_id, type_id, is_buy_order, price, volume_remain, min_volume, issued) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)", kept_orders)
        conn.execute(f"DELETE FROM arbitrage_opportunities WHERE origin_station_id IN ({marks}) "
                     f"AND dest_station_id IN ({marks})", stations + stations)
        conn.executemany(
            "INSERT INTO arbitrage_opportunities (mode, origin_station_id, dest_station_id, type_id, capital, units, "
            "avg_buy, avg_sell_or_target, investment, taxes, net_profit, roi, volume_m3, isk_per_m3, "
            "est_days_to_sell, dest_daily_volume, dest_avg_price_7d, shipping_cost, computed_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)",
            [_row(c, capital, volumes_m3.get(c.type_id), avg_prices.get((c.dest, c.type_id)), computed_at)
             for c in candidates])
        conn.commit()
    finally:
        conn.close()

    seconds = time.monotonic() - start
    summary = {"stations": stations, "candidates": len(candidates), "orders": len(kept_orders), "seconds": seconds}
    log = logger.warning if seconds > SLOW_JOB_SECONDS else logger.info
    log("Arbitraje: %d candidatos, %d órdenes guardadas, %d estaciones en %.1fs%s", len(candidates), len(kept_orders),
        len(stations), seconds, " (MÁS DE 60 s)" if seconds > SLOW_JOB_SECONDS else "")
    return summary


def _row(c: Candidate, capital: float, packaged_volume: float | None, avg_price: float | None, computed_at: str) -> tuple:
    r = c.result
    volume_m3 = r.units * packaged_volume if packaged_volume else None
    isk_per_m3 = r.net_profit / volume_m3 if volume_m3 else None
    days = r.units / c.dest_daily_volume if c.mode == MODE_ORDER and c.dest_daily_volume else None
    sell = c.target if c.mode == MODE_ORDER else r.avg_sell
    return (c.mode, c.origin, c.dest, c.type_id, capital, r.units, r.avg_buy, sell, r.investment, r.taxes,
            r.net_profit, round(r.roi, 6), volume_m3, isk_per_m3, days, c.dest_daily_volume, avg_price, computed_at)
