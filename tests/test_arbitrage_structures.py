"""Fase 2 del arbitraje: estructuras de jugadores leídas con el token del personaje de servicio."""
import importlib.util
import logging
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from ingestion import service_character
from ingestion.service_character import ServiceCharacterError, access_token
from ingestion.structure_markets import (
    ErrorBudget,
    ServiceTokenRejected,
    StructureNotFound,
    StructureUnavailable,
    fetch_structure_orders,
)
from scheduler.arbitrage_job import StationSink, collect_structures, run_arbitrage, station_orders
from storage import token_crypto
from storage.arbitrage_stations import load_stations, plan_stations
from storage.db import init_db

_SPEC = importlib.util.spec_from_file_location(
    "service_character_cli", Path(__file__).resolve().parent.parent / "scripts" / "service_character.py")
cli = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(cli)

JITA, AMARR = 60003760, 60008494
KEEPSTAR = 1035466617946                 # estructura de prueba en The Forge
FORGE, DOMAIN = 10000002, 10000043
MARKETS = [("jita", FORGE), ("amarr", DOMAIN)]
SCOPES = [service_character.SCOPE]


@pytest.fixture(autouse=True)
def _keys(monkeypatch):
    monkeypatch.setenv("USERS_ENC_KEYS", token_crypto.generate_key())
    monkeypatch.setenv("ESI_SSO_CLIENT_ID", "client")
    monkeypatch.setenv("ESI_SSO_CLIENT_SECRET", "secret")
    service_character.TOKEN_CACHE.clear()
    yield
    service_character.TOKEN_CACHE.clear()


def _db(tmp_path):
    path = str(tmp_path / "arb.db")
    init_db(path)
    conn = sqlite3.connect(path)
    conn.execute("INSERT INTO item_type (type_id, name) VALUES (34, 'Tritanium')")
    for market in ("jita", "amarr"):
        conn.execute("INSERT INTO item_status (market_id, type_id, status, reason, spread_bruto, evaluacion_spread, "
                     "liquidez, roi, volumen_diario_real, last_evaluated_at) "
                     "VALUES (?, 34, 'DESCARTADO', 'x', 0, 'x', 'x', 0, 1000, 'x')", (market,))
    conn.commit()
    conn.close()
    return path


def _structure(path, structure_id=KEEPSTAR, region=FORGE, override=0.01, since=None, reason=None, role="both"):
    conn = sqlite3.connect(path)
    conn.execute("INSERT INTO arbitrage_stations (station_id, slug, label, name, system_id, region_id, security, kind, "
                 "is_hub, role, broker_fee_override, requires_auth, enabled, unavailable_since, unavailable_reason) "
                 "VALUES (?, ?, 'Keepstar', 'Some Keepstar', 30000142, ?, 0.9, 'structure', 0, ?, ?, 1, 1, ?, ?)",
                 (structure_id, f"k{structure_id}", region, role, override, since, reason))
    conn.commit()
    conn.close()


def _stations(path):
    conn = sqlite3.connect(path)
    try:
        return load_stations(conn)
    finally:
        conn.close()


def _order(station, is_buy, price, volume=10):
    return {"type_id": 34, "location_id": station, "is_buy_order": is_buy, "price": price, "volume_remain": volume,
            "min_volume": 1, "issued": "2026-12-10T00:00:00Z"}


# --- Plan ---------------------------------------------------------------------------------------------------------

def test_plan_puts_structures_apart_and_requires_a_broker_fee(tmp_path, caplog):
    path = _db(tmp_path)
    _structure(path)
    _structure(path, structure_id=KEEPSTAR + 1, override=None)
    caplog.set_level(logging.INFO)
    plan = plan_stations(_stations(path), MARKETS)
    assert plan.structures == (KEEPSTAR,)
    assert plan.market_of[KEEPSTAR] == "jita"
    assert KEEPSTAR not in plan.by_market["jita"]               # su mercado no sale de la región
    assert "broker_fee_override" in plan.skipped[KEEPSTAR + 1] and str(KEEPSTAR + 1) in caplog.text


def test_unavailable_structure_waits_an_hour_before_retrying(tmp_path):
    path = _db(tmp_path)
    now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    _structure(path, since=(now - timedelta(minutes=30)).isoformat(), reason="403")
    _structure(path, structure_id=KEEPSTAR + 1, since=(now - timedelta(minutes=61)).isoformat(), reason="403")
    plan = plan_stations(_stations(path), MARKETS, now=now)
    assert plan.structures == (KEEPSTAR + 1,)
    assert KEEPSTAR in plan.skipped and KEEPSTAR not in plan.market_of


def test_migration_adds_availability_columns(tmp_path):
    path = str(tmp_path / "old.db")
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE arbitrage_stations (station_id INTEGER PRIMARY KEY, slug TEXT NOT NULL UNIQUE, "
                 "label TEXT NOT NULL, name TEXT NOT NULL, system_id INTEGER, region_id INTEGER, security REAL, "
                 "kind TEXT NOT NULL, is_hub INTEGER NOT NULL DEFAULT 0, role TEXT NOT NULL DEFAULT 'both', "
                 "broker_fee_override REAL, requires_auth INTEGER NOT NULL DEFAULT 0, "
                 "enabled INTEGER NOT NULL DEFAULT 1)")
    conn.commit()
    conn.close()
    init_db(path)
    conn = sqlite3.connect(path)
    columns = {r[1] for r in conn.execute("PRAGMA table_info(arbitrage_stations)")}
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    conn.close()
    assert {"unavailable_since", "unavailable_reason"} <= columns and "service_character" in tables


# --- Fetcher ------------------------------------------------------------------------------------------------------

class FakeClient:
    """Imita EsiClient._get: respuestas por página, o un código de error."""

    def __init__(self, pages=None, status=200, remain="90"):
        self.pages, self.status, self.remain, self.calls = pages or [[]], status, remain, []

    def _get(self, path, params=None, headers=None):
        self.calls.append((path, params, headers))
        request = httpx.Request("GET", "https://esi.test" + path)
        common = {"X-Esi-Error-Limit-Remain": self.remain}
        if self.status != 200:
            response = httpx.Response(self.status, request=request, headers=common)
            raise httpx.HTTPStatusError("error", request=request, response=response)
        page = params["page"]
        return httpx.Response(200, request=request, json=self.pages[page - 1],
                              headers={**common, "X-Pages": str(len(self.pages))})


def test_fetch_reads_every_page_with_the_bearer_token():
    client = FakeClient(pages=[[_order(KEEPSTAR, False, 5)], [_order(KEEPSTAR, True, 4)]], remain="77")
    budget = ErrorBudget()
    orders = fetch_structure_orders(client, KEEPSTAR, "tok", budget)
    assert [o["price"] for o in orders] == [5, 4]
    assert [c[1]["page"] for c in client.calls] == [1, 2]
    assert client.calls[0][0] == f"/markets/structures/{KEEPSTAR}/"
    assert client.calls[0][2] == {"Authorization": "Bearer tok"}
    assert budget.remain == 77


@pytest.mark.parametrize("status, error", [(403, StructureUnavailable), (404, StructureNotFound),
                                           (401, ServiceTokenRejected)])
def test_fetch_maps_access_errors(status, error):
    budget = ErrorBudget()
    with pytest.raises(error):
        fetch_structure_orders(FakeClient(status=status, remain="55"), KEEPSTAR, "tok", budget)
    assert budget.remain == 55                                  # el error también cuenta para el límite


class _ShrinkingClient(FakeClient):
    """Dice que hay `announced` páginas, pero desde la página `gone` responde 404."""

    def __init__(self, announced, gone):
        super().__init__(pages=[[_order(KEEPSTAR, False, p)] for p in range(1, announced + 1)])
        self.gone = gone

    def _get(self, path, params=None, headers=None):
        self.status = 404 if params["page"] >= self.gone else 200
        return super()._get(path, params, headers)


def test_fetch_takes_a_missing_last_page_as_the_end_of_the_book():
    assert len(fetch_structure_orders(_ShrinkingClient(3, gone=3), KEEPSTAR, "tok")) == 2


def test_a_missing_middle_page_is_an_error_but_not_a_nonexistent_structure():
    with pytest.raises(httpx.HTTPStatusError):
        fetch_structure_orders(_ShrinkingClient(3, gone=2), KEEPSTAR, "tok")


def test_other_http_errors_propagate():
    with pytest.raises(httpx.HTTPStatusError):
        fetch_structure_orders(FakeClient(status=502), KEEPSTAR, "tok")


# --- Ciclo --------------------------------------------------------------------------------------------------------

def _unavailable(path, station_id=KEEPSTAR):
    conn = sqlite3.connect(path)
    try:
        return conn.execute("SELECT unavailable_since, unavailable_reason FROM arbitrage_stations "
                            "WHERE station_id = ?", (station_id,)).fetchone()
    finally:
        conn.close()


def test_without_service_character_structures_are_skipped(tmp_path, caplog):
    path = _db(tmp_path)
    sink = StationSink({}, (KEEPSTAR,))
    summary = collect_structures(FakeClient(), path, sink)          # no hay fila en service_character
    assert summary == {"fetched": 0, "unavailable": 0, "skipped": 1}
    assert sink.orders == {} and "personaje de servicio" in caplog.text


def test_structure_orders_reach_the_sink_and_clear_a_previous_failure(tmp_path):
    path = _db(tmp_path)
    _structure(path, since="2026-12-10T00:00:00+00:00", reason="403")
    sink = StationSink({}, (KEEPSTAR,))
    client = FakeClient(pages=[[_order(KEEPSTAR, True, 9.0), _order(999, False, 1.0)]])
    summary = collect_structures(client, path, sink, token_fn=lambda db: "tok")
    assert summary["fetched"] == 1
    assert [o.price for o in sink.orders[KEEPSTAR]] == [9.0]          # solo las órdenes de esa estructura
    assert _unavailable(path) == (None, None)


def test_forbidden_structure_is_marked_and_the_rest_continue(tmp_path):
    path = _db(tmp_path)
    _structure(path)
    _structure(path, structure_id=KEEPSTAR + 1)

    def fetch(client, structure_id, token, budget):
        if structure_id == KEEPSTAR:
            raise StructureUnavailable(structure_id)
        return [_order(structure_id, False, 3.0)]

    sink = StationSink({}, (KEEPSTAR, KEEPSTAR + 1))
    summary = collect_structures(None, path, sink, token_fn=lambda db: "tok", fetch=fetch)
    assert summary == {"fetched": 1, "unavailable": 1, "skipped": 0}
    since, reason = _unavailable(path)
    assert since is not None and reason.startswith("403")
    assert KEEPSTAR + 1 in sink.orders and KEEPSTAR not in sink.orders


def test_low_error_limit_leaves_the_rest_for_the_next_cycle(tmp_path):
    path = _db(tmp_path)
    seen = []

    def fetch(client, structure_id, token, budget):
        seen.append(structure_id)
        budget.remain = 5
        return []

    sink = StationSink({}, (1, 2, 3))
    summary = collect_structures(None, path, sink, token_fn=lambda db: "tok", fetch=fetch)
    assert seen == [1] and summary["skipped"] == 2


def test_rejected_token_stops_and_network_errors_keep_previous_data(tmp_path):
    path = _db(tmp_path)

    def rejected(client, structure_id, token, budget):
        raise ServiceTokenRejected(structure_id)

    assert collect_structures(None, path, StationSink({}, (1, 2)), token_fn=lambda db: "tok",
                              fetch=rejected)["skipped"] == 2

    def broken(client, structure_id, token, budget):
        raise httpx.ConnectError("down")

    _structure(path)
    summary = collect_structures(None, path, StationSink({}, (KEEPSTAR,)), token_fn=lambda db: "tok", fetch=broken)
    assert summary["skipped"] == 1 and _unavailable(path) == (None, None)     # no se marca como no disponible


def test_job_computes_pairs_with_a_structure_and_drops_it_when_unavailable(tmp_path):
    path = _db(tmp_path)
    _structure(path, override=0.01)
    collected = {JITA: station_orders([_order(JITA, False, 5.0)], [JITA])[JITA],
                 AMARR: station_orders([_order(AMARR, True, 5.5)], [AMARR])[AMARR],
                 KEEPSTAR: station_orders([_order(KEEPSTAR, True, 8.0), _order(KEEPSTAR, False, 9.0)],
                                          [KEEPSTAR])[KEEPSTAR]}
    run_arbitrage(path, collected)
    conn = sqlite3.connect(path)
    found = {(r[0], r[1], r[2]) for r in conn.execute(
        "SELECT mode, origin_station_id, dest_station_id FROM arbitrage_opportunities")}
    conn.close()
    assert ("instant_instant", JITA, KEEPSTAR) in found and ("instant_order", JITA, KEEPSTAR) in found

    conn = sqlite3.connect(path)
    conn.execute("UPDATE arbitrage_stations SET unavailable_since = ?, unavailable_reason = '403' WHERE station_id = ?",
                 (datetime.now(timezone.utc).isoformat(), KEEPSTAR))
    conn.commit()
    conn.close()
    run_arbitrage(path, {JITA: collected[JITA], AMARR: collected[AMARR]})
    conn = sqlite3.connect(path)
    left = conn.execute("SELECT COUNT(*) FROM arbitrage_opportunities WHERE dest_station_id = ? "
                        "OR origin_station_id = ?", (KEEPSTAR, KEEPSTAR)).fetchone()[0]
    orders = conn.execute("SELECT COUNT(*) FROM hub_order WHERE station_id = ?", (KEEPSTAR,)).fetchone()[0]
    conn.close()
    assert left == 0 and orders == 0


# --- Personaje de servicio ----------------------------------------------------------------------------------------

def _refresh(new_refresh=None, access="access-1"):
    calls = []

    def refresh(client_id, secret, refresh_token):
        calls.append(refresh_token)
        out = {"access_token": access, "expires_in": 1199}
        if new_refresh:
            out["refresh_token"] = new_refresh
        return out
    return refresh, calls


def _verify(character_id=90000001, scopes=SCOPES):
    return lambda token, client_id: (character_id, "Service Guy", scopes)


def test_refresh_token_is_stored_encrypted_and_rotated(tmp_path):
    path = _db(tmp_path)
    service_character.save(path, 90000001, "Service Guy", "refresh-1", SCOPES)
    conn = sqlite3.connect(path)
    blob = conn.execute("SELECT refresh_token_enc FROM service_character").fetchone()[0]
    conn.close()
    assert b"refresh-1" not in bytes(blob)

    refresh, calls = _refresh(new_refresh="refresh-2")
    assert access_token(path, refresh=refresh, verify=_verify()) == "access-1"
    assert calls == ["refresh-1"]
    assert access_token(path, refresh=refresh, verify=_verify()) == "access-1"   # de la caché, sin otro refresh
    assert calls == ["refresh-1"]
    service_character.TOKEN_CACHE.clear()
    access_token(path, refresh=refresh, verify=_verify())
    assert calls == ["refresh-1", "refresh-2"]                                   # usó el token rotado
    info = service_character.status(path)
    assert info["last_refresh_at"] and info["last_error"] is None and info["has_scope"]
    assert "refresh-1" not in str(info) and "refresh-2" not in str(info)         # nunca expone el token


def test_missing_scope_or_other_character_is_refused_and_recorded(tmp_path):
    path = _db(tmp_path)
    service_character.save(path, 90000001, "Service Guy", "refresh-1", SCOPES)
    refresh, _ = _refresh()
    with pytest.raises(ServiceCharacterError, match="scope"):
        access_token(path, refresh=refresh, verify=_verify(scopes=["esi-wallet.read_character_wallet.v1"]))
    with pytest.raises(ServiceCharacterError, match="otro personaje"):
        access_token(path, refresh=refresh, verify=_verify(character_id=1))
    assert "otro personaje" in service_character.status(path)["last_error"]


def test_revoked_refresh_token_asks_to_authorize_again(tmp_path):
    path = _db(tmp_path)
    service_character.save(path, 90000001, "Service Guy", "refresh-1", SCOPES)

    def refresh(client_id, secret, token):
        request = httpx.Request("POST", "https://login.test/token")
        raise httpx.HTTPStatusError("bad", request=request, response=httpx.Response(400, request=request))

    with pytest.raises(ServiceCharacterError, match="volver a autorizar"):
        access_token(path, refresh=refresh, verify=_verify())


def test_no_app_or_no_character_is_a_clear_error(tmp_path, monkeypatch):
    path = _db(tmp_path)
    with pytest.raises(ServiceCharacterError, match="no hay personaje"):
        access_token(path)
    monkeypatch.delenv("ESI_SSO_CLIENT_ID")
    with pytest.raises(ServiceCharacterError, match="app SSO"):
        access_token(path)


# --- Script de administración -------------------------------------------------------------------------------------

def test_parse_callback_checks_the_state():
    assert cli.parse_callback("http://localhost:8000/callback?code=abc&state=s1", "s1") == "abc"
    with pytest.raises(ValueError, match="state"):
        cli.parse_callback("http://localhost:8000/callback?code=abc&state=other", "s1")
    with pytest.raises(ValueError, match="code"):
        cli.parse_callback("http://localhost:8000/callback?state=s1", "s1")


def test_login_saves_the_character_without_printing_tokens(tmp_path):
    path = _db(tmp_path)
    printed = []

    def read(prompt):
        url = next(line for line in printed if line.startswith("https://"))
        state = url.split("state=")[1].split("&")[0]
        return f"http://localhost:8000/callback?code=the-code&state={state}"

    def exchange(client_id, secret, code):
        assert code == "the-code"
        return {"access_token": "acc-secret", "refresh_token": "ref-secret"}

    assert cli.login(path, read=read, out=printed.append, exchange=exchange, verify=_verify()) == 0
    assert service_character.status(path)["name"] == "Service Guy"
    assert not any("secret" in line for line in printed if not line.startswith("https://"))
    assert service_character.SCOPE.replace(".", "") in printed[1].replace(".", "").replace("%2E", "")


def test_login_refuses_a_token_without_the_market_scope(tmp_path):
    path = _db(tmp_path)
    printed = []

    def read(prompt):
        state = next(line for line in printed if line.startswith("https://")).split("state=")[1].split("&")[0]
        return f"http://localhost:8000/callback?code=c&state={state}"

    code = cli.login(path, read=read, out=printed.append,
                     exchange=lambda *a: {"access_token": "a", "refresh_token": "r"},
                     verify=_verify(scopes=["publicData"]))
    assert code == 1 and service_character.status(path) is None
