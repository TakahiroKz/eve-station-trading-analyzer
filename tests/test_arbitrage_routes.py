"""Rutas del arbitraje: ruta segura por par de sistemas, caché de 7 días y columnas de cada oportunidad."""
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import httpx

from finance.hubs import HUB_BY_MARKET
from ingestion.arbitrage_routes import ROUTE_MAX_AGE, is_highsec, refresh_routes
from scheduler.arbitrage_job import run_arbitrage, station_orders
from storage.db import init_db

JITA, AMARR = HUB_BY_MARKET["jita"].station_id, HUB_BY_MARKET["amarr"].station_id
JITA_SYS, AMARR_SYS = 30000142, 30002187
NOW = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
# Ruta de prueba Jita → Amarr con un sistema de lowsec en medio y otro justo en el límite (0.45 se ve como 0.5).
SECURITY = {JITA_SYS: 0.95, 1: 0.45, 2: 0.3, 3: 0.6, AMARR_SYS: 0.95}


def _db(tmp_path, only_jita_amarr=True):
    path = str(tmp_path / "routes.db")
    init_db(path)
    if only_jita_amarr:
        conn = sqlite3.connect(path)
        conn.execute("UPDATE arbitrage_stations SET enabled = 0 WHERE station_id NOT IN (?, ?)", (JITA, AMARR))
        conn.commit()
        conn.close()
    return path


class Esi:
    """Imita las dos llamadas que usa el módulo y cuenta cuántas se hacen."""

    def __init__(self, fail=False):
        self.route_calls, self.system_calls, self.fail = [], [], fail

    def route(self, client, origin, dest):
        self.route_calls.append((origin, dest))
        if self.fail:
            raise httpx.ConnectError("sin red")
        middle = [1, 2, 3] if origin == JITA_SYS else [3, 2, 1]
        return [origin, *middle, dest]

    def system(self, client, system_id):
        self.system_calls.append(system_id)
        return f"S{system_id}", SECURITY[system_id]


def _routes(path):
    conn = sqlite3.connect(path)
    rows = {(r[0], r[1]): (json.loads(r[2]), r[3], r[4], r[5]) for r in conn.execute(
        "SELECT origin_system_id, dest_system_id, systems, jumps, lowsec_systems, computed_at FROM arbitrage_route")}
    conn.close()
    return rows


def test_highsec_follows_the_rounding_eve_shows():
    assert is_highsec(0.45) and is_highsec(1.0)
    assert not is_highsec(0.4499) and not is_highsec(0.0) and not is_highsec(-0.5)


def test_routes_are_stored_for_both_directions_with_jumps_and_lowsec_count(tmp_path):
    path, esi = _db(tmp_path), Esi()
    summary = refresh_routes(None, path, now=NOW, route_fn=esi.route, system_fn=esi.system)
    routes = _routes(path)
    assert set(routes) == {(JITA_SYS, AMARR_SYS), (AMARR_SYS, JITA_SYS)}
    systems, jumps, lowsec, _ = routes[(JITA_SYS, AMARR_SYS)]
    assert systems == [JITA_SYS, 1, 2, 3, AMARR_SYS] and jumps == 4 and lowsec == 1
    assert summary == {"due": 2, "fetched": 2, "failed": 0, "systems": 5}
    assert sorted(esi.system_calls) == sorted(SECURITY)         # cada sistema se pide una sola vez


def test_fresh_routes_are_not_requested_again_and_stale_ones_are(tmp_path):
    path, esi = _db(tmp_path), Esi()
    refresh_routes(None, path, now=NOW, route_fn=esi.route, system_fn=esi.system)
    esi.route_calls.clear()
    esi.system_calls.clear()
    refresh_routes(None, path, now=NOW + timedelta(days=6), route_fn=esi.route, system_fn=esi.system)
    assert esi.route_calls == []
    refresh_routes(None, path, now=NOW + ROUTE_MAX_AGE + timedelta(hours=1), route_fn=esi.route,
                   system_fn=esi.system)
    assert len(esi.route_calls) == 2 and esi.system_calls == []   # la seguridad ya estaba guardada


def test_a_failed_route_keeps_the_previous_one(tmp_path, caplog):
    path = _db(tmp_path)
    refresh_routes(None, path, now=NOW, route_fn=Esi().route, system_fn=Esi().system)
    before = _routes(path)
    summary = refresh_routes(None, path, now=NOW + timedelta(days=8), route_fn=Esi(fail=True).route,
                             system_fn=Esi().system)
    assert summary["failed"] == 2 and _routes(path) == before
    assert "se reintenta" in caplog.text


def test_a_route_that_does_not_match_the_pair_is_ignored(tmp_path):
    path = _db(tmp_path)
    summary = refresh_routes(None, path, now=NOW, route_fn=lambda c, o, d: [o, 3], system_fn=Esi().system)
    assert summary["failed"] == 2 and _routes(path) == {}


def test_stations_in_the_same_system_need_no_esi_call_and_have_zero_jumps(tmp_path):
    path = _db(tmp_path)
    conn = sqlite3.connect(path)
    conn.execute("INSERT INTO arbitrage_stations (station_id, slug, label, name, system_id, region_id, security, kind, "
                 "is_hub, role, enabled) VALUES (60003754, 'perimeter', 'Perimeter', 'Perimeter II', ?, 10000002, "
                 "0.95, 'npc_station', 0, 'destination', 1)", (JITA_SYS,))
    conn.commit()
    conn.close()
    esi = Esi()
    refresh_routes(None, path, now=NOW, route_fn=esi.route, system_fn=esi.system)
    assert (JITA_SYS, JITA_SYS) not in esi.route_calls
    assert _routes(path)[(JITA_SYS, JITA_SYS)][:3] == ([JITA_SYS], 0, 0)


def _order(type_id, station, is_buy, price, volume):
    return {"type_id": type_id, "location_id": station, "is_buy_order": is_buy, "price": price,
            "volume_remain": volume, "min_volume": 1, "issued": "2026-12-10T00:00:00Z"}


def _run_job(path):
    conn = sqlite3.connect(path)
    conn.execute("INSERT INTO item_type (type_id, name) VALUES (34, 'Tritanium')")
    for market in ("jita", "amarr"):
        conn.execute("INSERT INTO item_status (market_id, type_id, status, reason, spread_bruto, evaluacion_spread, "
                     "liquidez, roi, volumen_diario_real, last_evaluated_at) "
                     "VALUES (?, 34, 'DESCARTADO', 'x', 0, 'x', 'x', 0, 1000, 'x')", (market,))
    conn.commit()
    conn.close()
    jita = [_order(34, JITA, False, 5.0, 1000)]
    amarr = [_order(34, AMARR, True, 8.0, 500), _order(34, AMARR, False, 9.0, 100)]
    run_arbitrage(path, {JITA: station_orders(jita, [JITA])[JITA], AMARR: station_orders(amarr, [AMARR])[AMARR]},
                  now=NOW)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT * FROM arbitrage_opportunities").fetchall()
    conn.close()
    return rows


def test_opportunities_carry_the_route_of_their_pair(tmp_path):
    path = _db(tmp_path)
    refresh_routes(None, path, now=NOW, route_fn=Esi().route, system_fn=Esi().system)
    rows = _run_job(path)
    assert rows
    for r in rows:
        assert (r["jumps"], r["lowsec_systems"], r["route_all_highsec"]) == (4, 1, 0)
        assert r["profit_per_jump"] == r["net_profit"] / 4


def test_without_a_route_the_columns_stay_empty(tmp_path):
    rows = _run_job(_db(tmp_path))
    assert rows and all(r["jumps"] is None and r["route_all_highsec"] is None and r["profit_per_jump"] is None
                        for r in rows)
