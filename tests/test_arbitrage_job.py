"""arbitrage_job: separa las órdenes de la estación del hub, calcula candidatos y guarda solo lo útil."""
import sqlite3
from datetime import datetime, timezone

from finance.arbitrage_fees import fees_from_skills, lowest_fees
from finance.hubs import HUB_BY_MARKET
from scheduler.arbitrage_job import run_arbitrage, station_orders
from storage.db import init_db

JITA = HUB_BY_MARKET["jita"].station_id
AMARR = HUB_BY_MARKET["amarr"].station_id


def _order(type_id, station, is_buy, price, volume, min_volume=1):
    return {"type_id": type_id, "location_id": station, "is_buy_order": is_buy, "price": price,
            "volume_remain": volume, "min_volume": min_volume, "issued": "2026-12-10T00:00:00Z"}


def _db(tmp_path):
    path = str(tmp_path / "arb.db")
    init_db(path)
    conn = sqlite3.connect(path)
    for type_id, name in ((34, "Tritanium"), (35, "Pyerite")):
        conn.execute("INSERT INTO item_type (type_id, name) VALUES (?, ?)", (type_id, name))
    conn.execute("INSERT INTO item_volume (type_id, packaged_volume, fetched_at) VALUES (34, 0.01, 'x')")
    for market in ("jita", "amarr"):
        for type_id in (34, 35):
            conn.execute("INSERT INTO item_status (market_id, type_id, status, reason, spread_bruto, evaluacion_spread, "
                         "liquidez, roi, volumen_diario_real, last_evaluated_at) "
                         "VALUES (?, ?, 'DESCARTADO', 'x', 0, 'x', 'x', 0, 1000, 'x')", (market, type_id))
    conn.commit()
    conn.close()
    return path


def test_only_orders_in_the_hub_station_are_kept():
    orders = [_order(34, JITA, False, 5, 10), _order(34, 60000004, False, 1, 10)]   # la segunda: otra estación
    station, picked = station_orders(orders, "jita")
    assert station == JITA
    assert [o.price for o in picked] == [5]
    assert station_orders(orders, "unknown") is None


def test_job_finds_both_modes_and_stores_only_useful_orders(tmp_path):
    path = _db(tmp_path)
    jita = [_order(34, JITA, False, 5.0, 1000), _order(34, JITA, False, 50.0, 1000),   # la de 50 no sirve
            _order(35, JITA, False, 100.0, 10)]
    amarr = [_order(34, AMARR, True, 8.0, 500), _order(34, AMARR, True, 1.0, 500),     # la de 1 no sirve
             _order(34, AMARR, False, 9.0, 100),
             _order(35, AMARR, True, 90.0, 10)]                                          # sin margen
    collected = {JITA: station_orders(jita, "jita")[1], AMARR: station_orders(amarr, "amarr")[1]}

    summary = run_arbitrage(path, collected, now=datetime(2026, 12, 10, tzinfo=timezone.utc))

    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    rows = {(r["mode"], r["origin_station_id"], r["dest_station_id"], r["type_id"]): r
            for r in conn.execute("SELECT * FROM arbitrage_opportunities")}
    assert set(rows) == {("instant_instant", JITA, AMARR, 34), ("instant_order", JITA, AMARR, 34)}
    instant = rows[("instant_instant", JITA, AMARR, 34)]
    assert instant["units"] == 500 and instant["avg_buy"] == 5.0 and instant["avg_sell_or_target"] == 8.0
    assert instant["volume_m3"] == 5.0 and instant["shipping_cost"] is None
    order = rows[("instant_order", JITA, AMARR, 34)]
    assert order["avg_sell_or_target"] == 8.99            # 9 menos un tick
    assert order["units"] == 250                          # 25 % de 1000 unidades/día
    assert order["est_days_to_sell"] == 0.25
    prices = sorted((r["station_id"], r["is_buy_order"], r["price"]) for r in conn.execute("SELECT * FROM hub_order"))
    assert prices == [(JITA, 0, 5.0), (AMARR, 1, 8.0)]
    assert summary["candidates"] == 2


def test_a_market_missing_this_cycle_keeps_its_previous_pairs(tmp_path):
    path = _db(tmp_path)
    jita = [_order(34, JITA, False, 5.0, 10)]
    amarr = [_order(34, AMARR, True, 8.0, 10)]
    run_arbitrage(path, {JITA: station_orders(jita, "jita")[1], AMARR: station_orders(amarr, "amarr")[1]})
    run_arbitrage(path, {JITA: station_orders(jita, "jita")[1]})          # Amarr falló: no hay pares que recalcular
    conn = sqlite3.connect(path)
    assert conn.execute("SELECT COUNT(*) FROM arbitrage_opportunities").fetchone()[0] == 1


def test_lowest_fees_are_never_above_any_player_fees():
    low = lowest_fees()
    for accounting in range(6):
        for broker_relations in range(6):
            fees = fees_from_skills(accounting, broker_relations)
            assert low.sales_tax <= fees.sales_tax
            assert all(low.broker_fee[s] <= b for s, b in fees.broker_fee.items())
