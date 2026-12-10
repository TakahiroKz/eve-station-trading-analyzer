# ruff: noqa: F811
"""API de arbitraje (/api/arbitrage): comisiones del jugador, filtros, orden, paginación y desglose por nivel."""
import sqlite3
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from backend.api import arbitrage
from backend.api.main import app
from finance.hubs import HUB_BY_MARKET
from scheduler.arbitrage_job import run_arbitrage, station_orders
from tests.test_profile import api  # noqa: F401  (fixture: sesión con Accounting IV, Broker Relations V)

JITA = HUB_BY_MARKET["jita"].station_id
AMARR = HUB_BY_MARKET["amarr"].station_id
DODIXIE = HUB_BY_MARKET["dodixie"].station_id
SKILLS = "accounting=0&broker_relations=0"          # sales tax 7,5 %, broker 3 %


def _order(type_id, station, is_buy, price, volume):
    return {"type_id": type_id, "location_id": station, "is_buy_order": is_buy, "price": price,
            "volume_remain": volume, "min_volume": 1, "issued": "2026-12-10T00:00:00Z"}


@pytest.fixture(autouse=True)
def _fresh_cache():
    arbitrage._generation = None
    arbitrage._results.clear()


@pytest.fixture
def market(client):
    http, db_path = client
    conn = sqlite3.connect(db_path)
    for type_id, name, category in ((34, "Tritanium", 4), (35, "Pyerite", 4), (36, "Thin margin", 7)):
        conn.execute("INSERT INTO item_type (type_id, name) VALUES (?, ?)", (type_id, name))
        conn.execute("INSERT INTO item_category (type_id, group_id, group_name, category_id, category_name) "
                     "VALUES (?, 1, 'g', ?, 'cat')", (type_id, category))
        for market_id in ("jita", "amarr", "dodixie"):
            conn.execute("INSERT INTO item_status (market_id, type_id, status, reason, spread_bruto, evaluacion_spread, "
                         "liquidez, roi, volumen_diario_real, last_evaluated_at) "
                         "VALUES (?, ?, 'DESCARTADO', 'x', 0, 'x', 'x', 0, 400, 'x')", (market_id, type_id))
    conn.execute("INSERT INTO item_volume (type_id, packaged_volume, fetched_at) VALUES (34, 0.01, 'x')")
    # Historial de Amarr: Tritanium a ~120 (ponderado), Pyerite a 900. Dodixie sin historial. El día viejo no cuenta.
    for type_id, date, price, volume in ((34, "2026-12-09", 110.0, 100), (34, "2026-12-08", 125.0, 200),
                                         (34, "2026-11-01", 1.0, 10_000), (35, "2026-12-09", 900.0, 50)):
        conn.execute("INSERT INTO market_history (market_id, type_id, date, avg_price, highest, lowest, volume, "
                     "order_count) VALUES ('amarr', ?, ?, ?, ?, ?, ?, 1)", (type_id, date, price, price, price, volume))
    conn.commit()
    conn.close()
    jita = [_order(34, JITA, False, 100.0, 1000), _order(35, JITA, False, 1000.0, 10),
            _order(36, JITA, False, 100.0, 50)]
    amarr = [_order(34, AMARR, True, 130.0, 300), _order(34, AMARR, True, 120.0, 300),
             _order(35, AMARR, True, 1500.0, 10), _order(34, AMARR, False, 150.0, 5),
             _order(36, AMARR, True, 106.0, 50)]          # 106 deja ganancia solo con sales tax < 5,66 %
    dodixie = [_order(34, DODIXIE, True, 125.0, 100)]
    run_arbitrage(db_path, {s: station_orders(o, [s])[s] for s, o, m in
                            ((JITA, jita, "jita"), (AMARR, amarr, "amarr"), (DODIXIE, dodixie, "dodixie"))},
                  now=datetime(2026, 12, 10, tzinfo=timezone.utc))
    return http


def names(response):
    return [i["name"] for i in response.json()["items"]]


def test_anonymous_players_must_send_their_skills(market):
    r = market.get("/api/arbitrage")
    assert r.status_code == 422 and r.json()["detail"] == "skills_required"
    assert market.get("/api/arbitrage?accounting=6&broker_relations=0").status_code == 422


def test_list_uses_the_players_fees(market):
    r = market.get(f"/api/arbitrage?{SKILLS}")
    assert r.status_code == 200
    body = r.json()
    assert body["fees"]["sales_tax"] == 0.075 and body["fees"]["broker_fee"]["amarr"] == 0.03
    rows = {(i["name"], i["to"]): i for i in body["items"]}
    assert set(rows) == {("Tritanium", "amarr"), ("Tritanium", "dodixie"), ("Pyerite", "amarr")}   # Thin margin no
    tri = rows[("Tritanium", "amarr")]
    # 300 a 130 y 300 a 120 (con 7,5 %: 120·0,925 = 111 > 100)
    assert tri["units"] == 600 and tri["investment"] == 60_000
    assert tri["taxes"] == pytest.approx((300 * 130 + 300 * 120) * 0.075)
    assert tri["volume_m3"] == 6.0 and tri["isk_per_m3"] == pytest.approx(tri["net_profit"] / 6)
    assert tri["est_days_to_sell"] is None and tri["shipping_cost"] is None
    assert r.headers["cache-control"] == "public, max-age=60"


def test_lower_fees_reveal_thinner_opportunities(market):
    assert "Thin margin" not in names(market.get(f"/api/arbitrage?{SKILLS}"))
    assert "Thin margin" in names(market.get("/api/arbitrage?accounting=5&broker_relations=5"))   # tax 3,375 %


def test_capital_limits_the_units(market):
    r = market.get(f"/api/arbitrage?{SKILLS}&capital=1000000&from=jita&to=amarr&q=pyer")
    assert names(r) == ["Pyerite"] and r.json()["items"][0]["units"] == 10
    small = market.get(f"/api/arbitrage?{SKILLS}&capital=1000000&from=jita&to=amarr&q=trit").json()["items"][0]
    assert small["units"] == 600                       # 60.000 ISK caben en 1 M
    # Con 25.000 ISK solo alcanzan 250 unidades (pero el mínimo de la API es 1 M): se prueba en el motor


def test_filters_sort_and_pagination(market):
    base = f"/api/arbitrage?{SKILLS}"
    assert {i["to"] for i in market.get(f"{base}&to=dodixie").json()["items"]} == {"dodixie"}
    assert market.get(f"{base}&from=amarr").json()["total"] == 0
    assert names(market.get(f"{base}&q=PYER")) == ["Pyerite"]
    assert market.get(f"{base}&category=7").json()["total"] == 0
    profits = [i["net_profit"] for i in market.get(f"{base}&sort=net_profit&order=asc").json()["items"]]
    assert profits == sorted(profits)
    page = market.get(f"{base}&limit=1&offset=1").json()
    assert page["total"] == 3 and len(page["items"]) == 1
    high = market.get(f"{base}&min_profit=10000").json()["items"]
    assert all(i["net_profit"] >= 10000 for i in high)
    assert all(i["roi"] >= 0.3 for i in market.get(f"{base}&min_roi=0.3").json()["items"])


def test_rejects_bad_parameters(market):
    base = f"/api/arbitrage?{SKILLS}"
    assert market.get(f"{base}&from=jita&to=jita").status_code == 400
    assert market.get(f"{base}&from=gotham").status_code == 400
    assert market.get(f"{base}&mode=teleport").status_code == 400
    assert market.get(f"{base}&sort=password").status_code == 400
    assert market.get(f"{base}&capital=5").status_code == 422


def test_order_mode_targets_one_tick_under_the_destination_and_caps_units(market):
    r = market.get(f"/api/arbitrage?{SKILLS}&mode=instant_order")
    rows = {(i["name"], i["to"]): i for i in r.json()["items"]}
    tri = rows[("Tritanium", "amarr")]
    assert tri["avg_sell"] == 149.9                    # 150 menos un tick
    assert tri["units"] == 100                         # 25 % de 400 unidades/día
    assert tri["est_days_to_sell"] == 0.25
    assert tri["taxes"] == pytest.approx(100 * 149.9 * (0.075 + 0.03))
    assert ("Tritanium", "dodixie") not in rows        # Dodixie no tiene órdenes de venta de Tritanium


def test_price_versus_the_7_day_average_is_informative_only(market):
    base = f"/api/arbitrage?{SKILLS}"
    body = market.get(base).json()
    assert body["max_price_vs_avg"] == 1.5
    rows = {(i["name"], i["to"]): i for i in body["items"]}
    tri = rows[("Tritanium", "amarr")]
    assert tri["dest_avg_price_7d"] == 120.0                       # (110·100 + 125·200) / 300; el día viejo no cuenta
    assert tri["price_vs_avg"] == pytest.approx(125 / 120, abs=1e-4) and tri["above_avg_cap"] is False
    pyer = rows[("Pyerite", "amarr")]
    assert pyer["price_vs_avg"] == pytest.approx(1500 / 900, abs=1e-4) and pyer["above_avg_cap"] is True
    assert rows[("Tritanium", "dodixie")]["price_vs_avg"] is None   # sin historial: sin métrica, pero sigue en la lista
    assert body["total"] == 3                                       # por defecto no se oculta nada
    kept = market.get(f"{base}&within_avg_cap=true").json()["items"]
    assert [(i["name"], i["to"]) for i in kept] == [("Tritanium", "amarr")]
    ordered = [i["price_vs_avg"] for i in market.get(f"{base}&sort=price_vs_avg&order=desc").json()["items"]]
    assert ordered[0] == pyer["price_vs_avg"] and ordered[-1] is None
    target = {i["to"]: i for i in market.get(f"{base}&mode=instant_order&q=trit").json()["items"]}["amarr"]
    assert target["price_vs_avg"] == pytest.approx(149.9 / 120, abs=1e-4) and target["above_avg_cap"] is False


def test_result_cache_is_bounded_by_rows(market, monkeypatch):
    monkeypatch.setattr(arbitrage, "RESULT_CACHE_MAX_ROWS", 3)
    for acc in range(6):                                   # 6 juegos de comisiones distintos, 3 filas cada uno
        assert market.get(f"/api/arbitrage?accounting={acc}&broker_relations=5").status_code == 200
    assert len(arbitrage._results) == 1                    # se conserva solo la más reciente
    monkeypatch.setattr(arbitrage, "RESULT_CACHE_MAX_ROWS", 1)
    market.get("/api/arbitrage?accounting=0&broker_relations=0")
    assert len(arbitrage._results) == 1                    # nunca queda vacía aunque exceda el presupuesto


def test_stations_endpoint_lists_enabled_stations_with_their_roles(market, client):
    _, db_path = client
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE arbitrage_stations SET enabled = 0 WHERE slug = 'hek'")
    conn.execute("UPDATE arbitrage_stations SET role = 'destination' WHERE slug = 'rens'")
    conn.execute("INSERT INTO arbitrage_stations (station_id, slug, label, name, kind, role, requires_auth) "
                 "VALUES (1035466617946, 'keepstar', 'Keepstar', 'Some Keepstar', 'structure', 'both', 1)")
    conn.execute("INSERT INTO arbitrage_stations (station_id, slug, label, name, kind, role, requires_auth, "
                 "broker_fee_override) VALUES (1035466617947, 'fortizar', 'Fortizar', 'Some Fortizar', 'structure', "
                 "'both', 1, 0.01)")
    conn.execute("INSERT INTO arbitrage_stations (station_id, slug, label, name, kind, role, requires_auth, "
                 "broker_fee_override, unavailable_since, unavailable_reason) VALUES (1035466617948, 'astra', 'Astra', "
                 "'Some Astrahus', 'structure', 'both', 1, 0.01, '2026-12-10T00:00:00+00:00', '403')")
    conn.commit()
    conn.close()
    stations = {s["slug"]: s for s in market.get("/api/arbitrage/stations").json()["stations"]}
    assert list(stations)[:4] == ["jita", "amarr", "dodixie", "rens"] and "hek" not in stations
    assert stations["jita"]["label"] == "Jita" and stations["jita"]["available"] is True
    assert stations["rens"]["source"] is False and stations["rens"]["destination"] is True
    assert stations["keepstar"]["available"] is False             # sin broker fee fijo
    assert stations["fortizar"]["available"] is True
    assert stations["astra"]["available"] is False                # sin acceso (403)
    assert all("token" not in key and "character" not in key for s in stations.values() for key in s)


def test_disabled_station_is_rejected_and_override_is_used(market, client):
    _, db_path = client
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE arbitrage_stations SET broker_fee_override = 0.02 WHERE slug = 'amarr'")
    conn.execute("UPDATE arbitrage_opportunities SET computed_at = computed_at || 'x'")   # nueva generación
    conn.commit()
    conn.close()
    body = market.get(f"/api/arbitrage?{SKILLS}").json()
    assert body["fees"]["broker_fee"]["amarr"] == 0.02 and body["fees"]["broker_fee"]["jita"] == 0.03
    assert market.get(f"/api/arbitrage?{SKILLS}&from={JITA}&to=amarr").status_code == 200   # por station_id también
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE arbitrage_stations SET enabled = 0 WHERE slug = 'dodixie'")
    conn.execute("UPDATE arbitrage_opportunities SET computed_at = computed_at || 'y'")
    conn.commit()
    conn.close()
    assert market.get(f"/api/arbitrage?{SKILLS}&to=dodixie").status_code == 400
    assert all(i["to"] != "dodixie" for i in market.get(f"/api/arbitrage?{SKILLS}").json()["items"])


def test_route_fields_are_empty_while_the_pair_has_no_route(market):
    row = market.get(f"/api/arbitrage?{SKILLS}").json()["items"][0]
    assert row["jumps"] is None and row["route_all_highsec"] is None and row["lowsec_systems"] is None
    assert row["profit_per_jump"] is None


def test_routes_give_profit_per_jump_sorting_and_a_highsec_filter(market, client):
    _, db_path = client
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE arbitrage_opportunities SET jumps = 9, route_all_highsec = 1, lowsec_systems = 0 "
                 "WHERE dest_station_id = ?", (AMARR,))
    conn.execute("UPDATE arbitrage_opportunities SET jumps = 15, route_all_highsec = 0, lowsec_systems = 2 "
                 "WHERE dest_station_id = ?", (DODIXIE,))
    conn.commit()
    conn.close()
    items = market.get(f"/api/arbitrage?{SKILLS}&sort=jumps&order=desc").json()["items"]
    assert [i["to"] for i in items] == ["dodixie", "amarr", "amarr"]
    dodixie = items[0]
    assert dodixie["lowsec_systems"] == 2 and dodixie["route_all_highsec"] is False
    assert dodixie["profit_per_jump"] == round(dodixie["net_profit"] / 15, 2)
    safe = market.get(f"/api/arbitrage?{SKILLS}&highsec_only=true").json()["items"]
    assert safe and all(i["to"] == "amarr" and i["route_all_highsec"] is True for i in safe)
    by_jump = market.get(f"/api/arbitrage?{SKILLS}&sort=profit_per_jump").json()["items"]
    assert [i["profit_per_jump"] for i in by_jump] == sorted((i["profit_per_jump"] for i in by_jump), reverse=True)


def test_detail_lists_every_tranche(market):
    r = market.get(f"/api/arbitrage/34?{SKILLS}&from=jita&to=amarr")
    assert r.status_code == 200
    tranches = r.json()["tranches"]
    assert [(t["units"], t["buy_price"], t["sell_price"]) for t in tranches] == [(300, 100.0, 130.0), (300, 100.0, 120.0)]
    assert sum(t["profit"] for t in tranches) == pytest.approx(r.json()["net_profit"])
    assert market.get(f"/api/arbitrage/34?{SKILLS}&from=jita").status_code == 422          # falta to
    assert market.get(f"/api/arbitrage/34?{SKILLS}&from=amarr&to=jita").status_code == 404
    assert market.get(f"/api/arbitrage/36?{SKILLS}&from=jita&to=amarr").status_code == 404  # no deja ganancia


def test_signed_in_players_use_their_profile(market, api):
    api.get("/api/me/profile")                                    # lee el perfil de ESI (skills y standings)
    r = api.get("/api/arbitrage?profile=mine")
    assert r.status_code == 200
    assert r.json()["fees"]["sales_tax"] == 0.042                 # Accounting IV
    assert r.headers["cache-control"] == "private, no-store"
    assert "Thin margin" in names(r)                              # 106·(1 − 4,2 %) > 100
    assert TestClient(app).get("/api/arbitrage?profile=mine").status_code == 401
