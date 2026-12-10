"""arbitrage_job: separa las órdenes de cada estación, calcula candidatos por rol y guarda solo lo útil."""
import logging
import sqlite3
from datetime import datetime, timezone

from finance.arbitrage_fees import fees_from_skills, lowest_fees
from finance.hubs import HUB_BY_MARKET
from ingestion.markets import Market
from scheduler.arbitrage_job import StationSink, build_station_sink, run_arbitrage, station_orders
from storage.arbitrage_stations import HUB_SEED, load_stations, pairs, plan_stations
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


PERIMETER = 60003754          # Perimeter II - Moon 1 - Caldari Navy Assembly Plant (The Forge, no es el hub)


def _add_station(path, station_id, slug, region_id, kind="npc_station", role="both", override=None, enabled=1):
    conn = sqlite3.connect(path)
    conn.execute("INSERT INTO arbitrage_stations (station_id, slug, label, name, system_id, region_id, security, kind, "
                 "is_hub, role, broker_fee_override, requires_auth, enabled) VALUES (?, ?, ?, ?, NULL, ?, 0.9, ?, 0, ?, "
                 "?, ?, ?)", (station_id, slug, slug.title(), slug, region_id, kind, role, override,
                               int(kind == "structure"), enabled))
    conn.commit()
    conn.close()


def _set(path, sql, *args):
    conn = sqlite3.connect(path)
    conn.execute(sql, args)
    conn.commit()
    conn.close()


def test_only_orders_in_the_requested_stations_are_kept():
    orders = [_order(34, JITA, False, 5, 10), _order(34, 60000004, False, 1, 10)]   # la segunda: otra estación
    picked = station_orders(orders, [JITA, PERIMETER])
    assert [o.price for o in picked[JITA]] == [5]
    assert picked[PERIMETER] == []                         # sin órdenes, pero cuenta como descargada


def test_the_five_hubs_are_seeded_and_admin_changes_survive_a_restart(tmp_path):
    path = _db(tmp_path)
    conn = sqlite3.connect(path)
    rows = conn.execute("SELECT station_id, kind, is_hub, role, requires_auth, enabled, broker_fee_override "
                        "FROM arbitrage_stations ORDER BY station_id").fetchall()
    conn.close()
    assert sorted(r[0] for r in rows) == sorted(seed[0] for seed in HUB_SEED)
    assert {r[1:] for r in rows} == {("npc_station", 1, "both", 0, 1, None)}
    _set(path, "UPDATE arbitrage_stations SET role = 'source', broker_fee_override = 0.02 WHERE station_id = ?", JITA)
    init_db(path)                                          # cada arranque vuelve a sembrar: no pisa lo editado
    conn = sqlite3.connect(path)
    assert conn.execute("SELECT role, broker_fee_override FROM arbitrage_stations WHERE station_id = ?",
                        (JITA,)).fetchone() == ("source", 0.02)
    conn.close()


def test_plan_skips_structures_and_stations_in_regions_not_downloaded(tmp_path, caplog):
    path = _db(tmp_path)
    _add_station(path, PERIMETER, "perimeter", 10000002)
    _add_station(path, 1035466617946, "keepstar", 10000002, kind="structure")
    _add_station(path, 60000001, "far-away", 10000001)                       # región que no se descarga
    _add_station(path, 60000002, "off", 10000002, enabled=0)
    caplog.set_level(logging.INFO)
    sink = build_station_sink(path, [Market("jita", "Jita", 10000002), Market("amarr", "Amarr", 10000043)])
    assert sink.by_market == {"jita": [JITA, PERIMETER], "amarr": [AMARR]}
    assert "1035466617946" in caplog.text and "estructura" in caplog.text
    assert "60000001" in caplog.text and "no se descarga" in caplog.text
    assert "60000002" not in caplog.text                                     # deshabilitada: ni se menciona


def test_pairs_follow_each_station_role(tmp_path):
    path = _db(tmp_path)
    _set(path, "UPDATE arbitrage_stations SET role = 'source' WHERE station_id = ?", JITA)
    _set(path, "UPDATE arbitrage_stations SET role = 'destination' WHERE station_id = ?", AMARR)
    conn = sqlite3.connect(path)
    stations = load_stations(conn)
    conn.close()
    assert sorted(pairs(stations, [JITA, AMARR])) == [(JITA, AMARR)]       # nunca Amarr → Jita
    plan = plan_stations(stations, [("jita", 10000002), ("amarr", 10000043)])
    assert plan.market_of == {JITA: "jita", AMARR: "amarr"}


def test_job_uses_roles_extra_stations_and_broker_override(tmp_path):
    path = _db(tmp_path)
    _add_station(path, PERIMETER, "perimeter", 10000002, role="destination", override=0.5)
    _set(path, "UPDATE arbitrage_stations SET role = 'source' WHERE station_id = ?", JITA)
    sink = StationSink({"jita": [JITA, PERIMETER], "amarr": [AMARR]})
    sink.collect("jita", [_order(34, JITA, False, 5.0, 10), _order(34, PERIMETER, True, 8.0, 10),
                          _order(34, PERIMETER, False, 9.0, 10)])
    sink.collect("amarr", [_order(34, AMARR, True, 8.0, 10), _order(34, AMARR, False, 9.0, 10)])
    run_arbitrage(path, sink.orders)
    conn = sqlite3.connect(path)
    found = {(r[0], r[1], r[2]) for r in conn.execute(
        "SELECT mode, origin_station_id, dest_station_id FROM arbitrage_opportunities")}
    conn.close()
    # Jita (solo origen) → Amarr y → Perimeter. Nada sale de Amarr hacia Jita (Jita no es destino).
    assert ("instant_instant", JITA, AMARR) in found and ("instant_instant", JITA, PERIMETER) in found
    assert all(origin != AMARR or dest != JITA for _, origin, dest in found)
    # Broker fee fijo del 50 % en Perimeter: vender con orden allí nunca deja ganancia.
    assert ("instant_order", JITA, PERIMETER) not in found and ("instant_order", JITA, AMARR) in found


def test_disabling_a_station_drops_its_opportunities(tmp_path):
    path = _db(tmp_path)
    jita, amarr = [_order(34, JITA, False, 5.0, 10)], [_order(34, AMARR, True, 8.0, 10)]
    run_arbitrage(path, {JITA: station_orders(jita, [JITA])[JITA], AMARR: station_orders(amarr, [AMARR])[AMARR]})
    _set(path, "UPDATE arbitrage_stations SET enabled = 0 WHERE station_id = ?", AMARR)
    run_arbitrage(path, {JITA: station_orders(jita, [JITA])[JITA]})
    conn = sqlite3.connect(path)
    assert conn.execute("SELECT COUNT(*) FROM arbitrage_opportunities").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM hub_order WHERE station_id = ?", (AMARR,)).fetchone()[0] == 0
    conn.close()


def test_route_columns_are_added_to_an_existing_table(tmp_path):
    path = str(tmp_path / "old.db")
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE arbitrage_opportunities (mode TEXT, origin_station_id INTEGER, dest_station_id INTEGER, "
                 "type_id INTEGER, capital REAL, units INTEGER, avg_buy REAL, avg_sell_or_target REAL, investment REAL, "
                 "taxes REAL, net_profit REAL, roi REAL, volume_m3 REAL, isk_per_m3 REAL, est_days_to_sell REAL, "
                 "dest_daily_volume REAL, dest_avg_price_7d REAL, shipping_cost REAL, computed_at TEXT)")
    conn.commit()
    conn.close()
    init_db(path)
    conn = sqlite3.connect(path)
    columns = {r[1] for r in conn.execute("PRAGMA table_info(arbitrage_opportunities)")}
    conn.close()
    assert {"jumps", "route_all_highsec", "lowsec_systems", "profit_per_jump"} <= columns


def test_job_finds_both_modes_and_stores_only_useful_orders(tmp_path):
    path = _db(tmp_path)
    jita = [_order(34, JITA, False, 5.0, 1000), _order(34, JITA, False, 50.0, 1000),   # la de 50 no sirve
            _order(35, JITA, False, 100.0, 10)]
    amarr = [_order(34, AMARR, True, 8.0, 500), _order(34, AMARR, True, 1.0, 500),     # la de 1 no sirve
             _order(34, AMARR, False, 9.0, 100),
             _order(35, AMARR, True, 90.0, 10)]                                          # sin margen
    collected = {JITA: station_orders(jita, [JITA])[JITA], AMARR: station_orders(amarr, [AMARR])[AMARR]}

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
    run_arbitrage(path, {JITA: station_orders(jita, [JITA])[JITA], AMARR: station_orders(amarr, [AMARR])[AMARR]})
    run_arbitrage(path, {JITA: station_orders(jita, [JITA])[JITA]})          # Amarr falló: no hay pares que recalcular
    conn = sqlite3.connect(path)
    assert conn.execute("SELECT COUNT(*) FROM arbitrage_opportunities").fetchone()[0] == 1


def test_lowest_fees_are_never_above_any_player_fees():
    low = lowest_fees()
    for accounting in range(6):
        for broker_relations in range(6):
            fees = fees_from_skills(accounting, broker_relations)
            assert low.sales_tax <= fees.sales_tax
            assert all(low.broker_fee[s] <= b for s, b in fees.broker_fee.items())
