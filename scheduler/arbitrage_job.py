"""arbitrage_job: candidatos de arbitraje entre estaciones, justo después del refresco de mercado.

Las estaciones salen de la tabla ``arbitrage_stations`` (storage/arbitrage_stations.py): solo las habilitadas, con
pares según su rol (origen 'source'/'both', destino 'destination'/'both'). Entrada: las órdenes de cada estación que
``ingest_orders`` separó de la descarga de su región (sin llamadas nuevas a la ESI). Para cada par y los dos modos
calcula los candidatos con las comisiones más bajas posibles (``lowest_fees``, o el broker fee fijo de la estación)
y el capital de referencia, y guarda:

- ``arbitrage_opportunities``: un candidato por (modo, origen, destino, ítem). La API los recalcula con las comisiones
  y el capital de cada jugador; con comisiones más altas o menos capital una oportunidad solo puede empeorar, así que
  nada que exista para algún jugador falta aquí.
- ``hub_order``: las órdenes que esos cálculos pueden llegar a usar (por ítem, estación y lado, dentro del rango de
  precio útil), para el desglose nivel por nivel y el recálculo en la API.

Solo se reemplazan los pares cuyas dos estaciones se descargaron en este ciclo: si un mercado falló, sus pares
conservan el cálculo anterior (con su computed_at). Lo de estaciones que dejaron de estar habilitadas se borra.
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
from ingestion.arbitrage_routes import load_routes
from ingestion.service_character import ServiceCharacterError, access_token
from ingestion.structure_markets import (
    ErrorBudget,
    ServiceTokenRejected,
    StructureNotFound,
    StructureUnavailable,
    fetch_structure_orders,
)
from storage.arbitrage_stations import broker_overrides, load_stations, pairs, plan_stations
from storage.db import get_app_settings_dict, get_connection

logger = logging.getLogger(__name__)

SLOW_JOB_SECONDS = 60.0
# Por debajo de este X-Esi-Error-Limit-Remain se dejan las estructuras que falten para el próximo ciclo.
ERROR_LIMIT_FLOOR = 20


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


def station_orders(orders: list[dict], station_ids) -> dict[int, list[HubOrder]]:
    """Las órdenes de la región que están en cada una de esas estaciones (una lista, quizá vacía, por estación)."""
    picked: dict[int, list[HubOrder]] = {station: [] for station in station_ids}
    for o in orders:
        bucket = picked.get(o.get("location_id"))
        if bucket is not None and o.get("volume_remain", 0) > 0 and o.get("price", 0) > 0:
            bucket.append(HubOrder(int(o["type_id"]), bool(o["is_buy_order"]), float(o["price"]),
                                   int(o["volume_remain"]), max(1, int(o.get("min_volume") or 1)), o.get("issued")))
    return picked


class StationSink:
    """Recoge, mercado por mercado, las órdenes de las estaciones de arbitraje de esa región (``plan.by_market``)."""

    def __init__(self, by_market: dict[str, list[int]], structures: tuple[int, ...] = ()):
        self.by_market = by_market
        self.structures = structures             # su mercado se pide aparte (collect_structures)
        self.orders: dict[int, list[HubOrder]] = {}

    def collect(self, market_id: str, orders: list[dict]) -> None:
        stations = self.by_market.get(market_id)
        if stations:
            self.orders.update(station_orders(orders, stations))

    def drop(self, market_id: str) -> None:
        """Un mercado que falló: sus estaciones no se recalculan este ciclo."""
        for station in self.by_market.get(market_id, []):
            self.orders.pop(station, None)


def build_station_sink(db_path: str, markets) -> StationSink:
    """Reparte las estaciones habilitadas entre los mercados que se descargan este ciclo (y registra las omitidas)."""
    conn = get_connection(db_path)
    try:
        stations = load_stations(conn)
    finally:
        conn.close()
    plan = plan_stations(stations, [(m.market_id, m.region_id) for m in markets])
    return StationSink(plan.by_market, plan.structures)


def _mark(db_path: str, station_id: int, reason: str | None) -> None:
    """reason=None: disponible otra vez. Con motivo: no disponible desde ahora (se reintenta en una hora)."""
    conn = get_connection(db_path)
    try:
        if reason is None:
            conn.execute("UPDATE arbitrage_stations SET unavailable_since = NULL, unavailable_reason = NULL "
                         "WHERE station_id = ? AND unavailable_since IS NOT NULL", (station_id,))
        else:
            conn.execute("UPDATE arbitrage_stations SET unavailable_since = ?, unavailable_reason = ? "
                         "WHERE station_id = ?", (datetime.now(timezone.utc).isoformat(timespec="seconds"), reason,
                                                  station_id))
        conn.commit()
    finally:
        conn.close()


def collect_structures(client, db_path: str, sink: StationSink, *, token_fn=access_token,
                       fetch=fetch_structure_orders) -> dict[str, int]:
    """Pide el mercado de cada estructura del plan con el token del personaje de servicio y lo deja en el sink.

    - Sin personaje de servicio (o token inválido): se omiten todas, con un solo aviso.
    - 403/404: la estructura queda no disponible (se reintenta en una hora); el resto sigue.
    - Error de red u otro HTTP: se omite este ciclo y conserva su cálculo anterior (como un mercado que falló).
    - Si el límite de errores de la ESI baja de ERROR_LIMIT_FLOOR, las que falten esperan al próximo ciclo.
    """
    summary = {"fetched": 0, "unavailable": 0, "skipped": 0}
    if not sink.structures:
        return summary
    try:
        token = token_fn(db_path)
    except ServiceCharacterError as exc:
        logger.warning("Arbitraje: se omiten %d estructuras: %s", len(sink.structures), exc)
        summary["skipped"] = len(sink.structures)
        return summary
    budget = ErrorBudget()
    for i, structure_id in enumerate(sink.structures):
        if budget.low(ERROR_LIMIT_FLOOR):
            left = len(sink.structures) - i
            logger.warning("Arbitraje: límite de errores ESI bajo (%s); %d estructuras quedan para el próximo ciclo",
                           budget.remain, left)
            summary["skipped"] += left
            break
        try:
            orders = fetch(client, structure_id, token, budget)
        except StructureUnavailable:
            _mark(db_path, structure_id, "403: sin acceso de docking o de mercado")
            logger.warning("Arbitraje: sin acceso al mercado de la estructura %s (403); reintento en 1 h", structure_id)
            summary["unavailable"] += 1
            continue
        except StructureNotFound:
            _mark(db_path, structure_id, "404: la estructura no existe")
            logger.warning("Arbitraje: la estructura %s no existe (404); reintento en 1 h", structure_id)
            summary["unavailable"] += 1
            continue
        except ServiceTokenRejected:
            logger.error("Arbitraje: la ESI rechazó el token del personaje de servicio (401); se omiten las estructuras")
            summary["skipped"] += len(sink.structures) - i
            break
        except Exception as exc:                                   # red, 5xx agotados, JSON roto...
            logger.warning("Arbitraje: fallo al leer la estructura %s (%s); conserva su cálculo anterior",
                           structure_id, type(exc).__name__)
            summary["skipped"] += 1
            continue
        sink.orders.update(station_orders(orders, [structure_id]))
        _mark(db_path, structure_id, None)
        summary["fetched"] += 1
    logger.info("Arbitraje: estructuras leídas %d, no disponibles %d, omitidas %d", summary["fetched"],
                summary["unavailable"], summary["skipped"])
    return summary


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
                    share: float, pair_list: list[tuple[int, int]] | None = None,
                    ) -> tuple[list[Candidate], dict[tuple[int, int, bool], float]]:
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

    if pair_list is None:                  # todos contra todos (tests y uso directo)
        pair_list = [(o, d) for o in books for d in books if o != d]
    best = {station: {key: _best(orders, key[1]) for key, orders in book.items()} for station, book in books.items()}
    asks_cache: dict[int, dict[int, list[HubOrder]]] = {}
    for origin, dest in pair_list:
        if origin not in books or dest not in books:
            continue
        if origin not in asks_cache:
            asks_cache[origin] = {t: orders for (t, is_buy), orders in books[origin].items() if not is_buy}
        asks_by_type = asks_cache[origin]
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


def _daily_volumes(conn, market_of: dict[int, str]) -> dict[tuple[int, int], float]:
    """volumen_diario_real (30 días, de la REGIÓN de la estación; la ESI no publica histórico por estación)."""
    out: dict[tuple[int, int], float] = {}
    for station, market in market_of.items():
        for row in conn.execute("SELECT type_id, volumen_diario_real FROM item_status WHERE market_id = ?", (market,)):
            out[(station, row["type_id"])] = row["volumen_diario_real"]
    return out


def _avg_prices_7d(conn, market_of: dict[int, str]) -> dict[tuple[int, int], float]:
    """Precio medio ponderado por volumen de los últimos 7 días con datos del mercado (región) de cada estación."""
    out: dict[tuple[int, int], float] = {}
    for station, market in market_of.items():
        for row in conn.execute(
            "SELECT type_id, SUM(avg_price * volume) / SUM(volume) AS price FROM market_history "
            "WHERE market_id = ? AND date >= date((SELECT MAX(date) FROM market_history WHERE market_id = ?), '-6 day') "
            "GROUP BY type_id HAVING SUM(volume) > 0", (market, market)):
            out[(station, row["type_id"])] = row["price"]
    return out


def run_arbitrage(db_path: str, collected: dict[int, list[HubOrder]], now: datetime | None = None) -> dict:
    """Calcula y guarda los candidatos de las estaciones de ``collected``. Devuelve un resumen (para el log y tests)."""
    start = time.monotonic()
    computed_at = (now or datetime.now(timezone.utc)).isoformat()
    conn = get_connection(db_path)
    try:
        enabled = load_stations(conn)
        markets = [(r[0], r[1]) for r in conn.execute("SELECT market_id, region_id FROM market")]
        market_of = plan_stations(enabled, markets, log=False).market_of
        stations = sorted(s for s in collected if s in market_of)        # habilitadas y en una región conocida
        # Se conservan los datos de las estaciones disponibles; los de deshabilitadas o estructuras sin acceso se borran.
        _drop_disabled(conn, [s.station_id for s in enabled if s.available])
        if len(stations) < 2:
            conn.commit()
            logger.info("Arbitraje: menos de 2 estaciones con datos este ciclo; nada que calcular")
            return {"stations": stations, "candidates": 0, "orders": 0, "seconds": 0.0}
        settings = get_app_settings_dict(conn)
        share = float(settings.get("arb_max_daily_volume_share", 0.25))
        capital = float(settings.get("arb_reference_capital", 1_000_000_000.0))
        volumes_m3 = {r["type_id"]: r["packaged_volume"]
                      for r in conn.execute("SELECT type_id, packaged_volume FROM item_volume")}
        computed = {s: market_of[s] for s in stations}
        daily = _daily_volumes(conn, computed)
        avg_prices = _avg_prices_7d(conn, computed)
        books = build_books({s: collected[s] for s in stations})
        system_of = {s.station_id: s.system_id for s in enabled}
        routes = load_routes(conn)
        fees = lowest_fees(stations, broker_overrides(enabled))
        candidates, useful = find_candidates(books, fees, capital, daily, share, pairs(enabled, stations))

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
            "est_days_to_sell, dest_daily_volume, dest_avg_price_7d, shipping_cost, jumps, route_all_highsec, lowsec_systems, "
            "profit_per_jump, computed_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?)",
            [_row(c, capital, volumes_m3.get(c.type_id), avg_prices.get((c.dest, c.type_id)), computed_at,
                  routes.get((system_of.get(c.origin), system_of.get(c.dest))))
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


def _drop_disabled(conn, enabled_ids: list[int]) -> None:
    """Borra órdenes y oportunidades de estaciones que ya no están disponibles (deshabilitadas, borradas o
    estructuras sin acceso)."""
    marks = ",".join("?" * len(enabled_ids)) or "NULL"
    conn.execute(f"DELETE FROM hub_order WHERE station_id NOT IN ({marks})", enabled_ids)
    conn.execute(f"DELETE FROM arbitrage_opportunities WHERE origin_station_id NOT IN ({marks}) "
                 f"OR dest_station_id NOT IN ({marks})", enabled_ids + enabled_ids)


def _row(c: Candidate, capital: float, packaged_volume: float | None, avg_price: float | None, computed_at: str,
         route: tuple[int, int] | None = None) -> tuple:
    r = c.result
    jumps, lowsec = route if route is not None else (None, None)
    highsec = None if lowsec is None else int(lowsec == 0)
    per_jump = r.net_profit / jumps if jumps else None      # mismo sistema (0 saltos) o sin ruta: vacío
    volume_m3 = r.units * packaged_volume if packaged_volume else None
    isk_per_m3 = r.net_profit / volume_m3 if volume_m3 else None
    days = r.units / c.dest_daily_volume if c.mode == MODE_ORDER and c.dest_daily_volume else None
    sell = c.target if c.mode == MODE_ORDER else r.avg_sell
    return (c.mode, c.origin, c.dest, c.type_id, capital, r.units, r.avg_buy, sell, r.investment, r.taxes,
            r.net_profit, round(r.roi, 6), volume_m3, isk_per_m3, days, c.dest_daily_volume, avg_price,
            jumps, highsec, lowsec, per_jump, computed_at)
