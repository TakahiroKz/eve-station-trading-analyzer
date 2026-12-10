"""API del módulo de arbitraje entre estaciones (/api/arbitrage).

Las estaciones salen de la tabla ``arbitrage_stations`` (GET /api/arbitrage/stations las lista para el filtro del front).
Los candidatos los guarda arbitrage_job con las comisiones más bajas posibles; aquí se recalculan con las comisiones
del jugador y su capital, desde el libro de la estación guardado en ``hub_order``:

- Con sesión (``profile=mine``): las comisiones salen de su perfil (skills y standings de ESI, con sus correcciones).
  En estaciones que no son hubs no hay dueño conocido: cuentan solo las skills (standings 0).
- Sin sesión: hay que mandar ``accounting`` y ``broker_relations`` (0-5); sin ellas, 422 ``skills_required``.
- Una estación con ``broker_fee_override`` usa ese broker fee para todos.

Cachés de proceso, invalidadas por ciclo (``computed_at`` más reciente): el libro, los candidatos y las estaciones se
leen una vez por ciclo, y el cálculo completo de un modo se guarda por (comisiones, capital) para paginar, ordenar y
filtrar sin repetirlo.
"""
from __future__ import annotations

import dataclasses
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from decimal import Decimal

from fastapi import APIRouter, HTTPException, Query, Request, Response

from analytics.arbitrage import MODE_INSTANT, MODE_ORDER, MODES, Order, match_instant, match_order, max_order_units
from backend.api.deps import _db
from backend.api.personalize import PRIVATE
from finance.arbitrage_fees import ArbitrageFees, fees_for, fees_from_skills
from storage.arbitrage_stations import Station, broker_overrides, load_stations
from storage.db import get_app_settings_dict

router = APIRouter()

PUBLIC_CACHE = {"Cache-Control": "public, max-age=60"}
CAPITAL_MIN, CAPITAL_MAX = 1_000_000.0, 1e13
DEFAULT_CAPITAL = 1_000_000_000.0
SORTS = {"name", "units", "avg_buy", "avg_sell", "investment", "taxes", "net_profit", "roi", "volume_m3",
         "isk_per_m3", "est_days_to_sell", "price_vs_avg", "profit_per_jump", "jumps"}
# Presupuesto de la caché de resultados en filas (no en entradas): una entrada del modo B son ~19k filas (~20 MB),
# así que 100k filas ≈ 100 MB por proceso. La entrada más reciente se conserva siempre.
RESULT_CACHE_MAX_ROWS = 100_000


@dataclass(frozen=True)
class Candidate:
    mode: str
    origin: int
    dest: int
    type_id: int
    name: str
    category_id: int | None
    category_name: str | None
    packaged_volume: float | None
    target: float | None
    dest_daily_volume: float | None
    dest_avg_price_7d: float | None
    computed_at: str
    jumps: int | None = None
    route_all_highsec: bool | None = None
    lowsec_systems: int | None = None


@dataclass
class Generation:
    key: str | None
    candidates: list[Candidate]
    books: dict[tuple[int, int, bool], list[Order]]
    share: float
    max_vs_avg: float = 1.5
    stations: list[Station] = field(default_factory=list)

    def __post_init__(self):
        self.by_id = {s.station_id: s for s in self.stations}
        self.by_key = {**{s.slug.lower(): s for s in self.stations}, **{str(s.station_id): s for s in self.stations}}

    def slug(self, station_id: int) -> str:
        station = self.by_id.get(station_id)
        return station.slug if station else str(station_id)


_lock = threading.Lock()
_generation: Generation | None = None
_results: OrderedDict = OrderedDict()


def _load_generation() -> Generation:
    """Candidatos, libro y estaciones del ciclo vigente (una lectura por ciclo y proceso)."""
    global _generation
    conn = _db()
    try:
        key = conn.execute("SELECT MAX(computed_at) FROM arbitrage_opportunities").fetchone()[0]
        with _lock:
            if _generation is not None and _generation.key == key:
                return _generation
        stations = [s for s in load_stations(conn) if s.available]   # sin estructuras sin acceso ni sin broker fee
        enabled = {s.station_id for s in stations}
        candidates = [
            Candidate(r["mode"], r["origin_station_id"], r["dest_station_id"], r["type_id"], r["name"] or f"type_{r['type_id']}",
                      r["category_id"], r["category_name"], r["packaged_volume"],
                      r["avg_sell_or_target"] if r["mode"] == MODE_ORDER else None, r["dest_daily_volume"],
                      r["dest_avg_price_7d"], r["computed_at"], r["jumps"],
                      None if r["route_all_highsec"] is None else bool(r["route_all_highsec"]), r["lowsec_systems"])
            for r in conn.execute(
                "SELECT a.mode, a.origin_station_id, a.dest_station_id, a.type_id, a.avg_sell_or_target, "
                "a.dest_daily_volume, a.dest_avg_price_7d, a.computed_at, a.jumps, a.route_all_highsec, "
                "a.lowsec_systems, i.name, c.category_id, c.category_name, v.packaged_volume "
                "FROM arbitrage_opportunities a LEFT JOIN item_type i ON i.type_id = a.type_id "
                "LEFT JOIN item_category c ON c.type_id = a.type_id LEFT JOIN item_volume v ON v.type_id = a.type_id")
            if r["origin_station_id"] in enabled and r["dest_station_id"] in enabled
        ]
        books: dict[tuple[int, int, bool], list[Order]] = {}
        for r in conn.execute("SELECT station_id, type_id, is_buy_order, price, volume_remain, min_volume FROM hub_order"):
            books.setdefault((r[0], r[1], bool(r[2])), []).append(Order(r[3], r[4], r[5]))
        settings = get_app_settings_dict(conn)
        share = float(settings.get("arb_max_daily_volume_share", 0.25))
        max_vs_avg = float(settings.get("arb_max_price_vs_avg", 1.5))
    finally:
        conn.close()
    generation = Generation(key, candidates, books, share, max_vs_avg, stations)
    with _lock:
        _generation = generation
        _results.clear()
    return generation


def _compute(gen: Generation, c: Candidate, fees: ArbitrageFees, capital: float):
    asks = gen.books.get((c.origin, c.type_id, False), [])
    if c.mode == MODE_INSTANT:
        return match_instant(asks, gen.books.get((c.dest, c.type_id, True), []), capital, fees.sales_tax)
    return match_order(asks, c.target, capital, fees.sales_tax, fees.broker_for(c.dest),
                       max_order_units(c.dest_daily_volume, gen.share))


def _row(gen: Generation, c: Candidate, result) -> dict:
    volume_m3 = result.units * c.packaged_volume if c.packaged_volume else None
    sell = c.target if c.mode == MODE_ORDER else result.avg_sell
    # Métrica informativa: cuántas veces el precio de venta (u objetivo) supera el medio de 7 días del destino.
    vs_avg = sell / c.dest_avg_price_7d if c.dest_avg_price_7d else None
    return {
        "mode": c.mode, "type_id": c.type_id, "name": c.name, "category_id": c.category_id,
        "category_name": c.category_name,
        "from": gen.slug(c.origin), "to": gen.slug(c.dest),
        "origin_station_id": c.origin, "dest_station_id": c.dest,
        "units": result.units, "avg_buy": round(result.avg_buy, 2),
        "avg_sell": round(sell, 2),
        "investment": result.investment, "taxes": result.taxes, "net_profit": result.net_profit,
        "roi": round(result.roi, 6),
        "volume_m3": round(volume_m3, 4) if volume_m3 is not None else None,
        "isk_per_m3": round(result.net_profit / volume_m3, 2) if volume_m3 else None,
        "est_days_to_sell": (round(result.units / c.dest_daily_volume, 3)
                             if c.mode == MODE_ORDER and c.dest_daily_volume else None),
        "dest_avg_price_7d": round(c.dest_avg_price_7d, 2) if c.dest_avg_price_7d else None,
        "price_vs_avg": round(vs_avg, 4) if vs_avg is not None else None,
        "above_avg_cap": vs_avg is not None and vs_avg > gen.max_vs_avg,
        # Ruta segura (ESI /route?flag=secure), vacía si el par aún no tiene ruta. La ganancia por salto usa la del jugador.
        "jumps": c.jumps, "route_all_highsec": c.route_all_highsec, "lowsec_systems": c.lowsec_systems,
        "profit_per_jump": round(result.net_profit / c.jumps, 2) if c.jumps else None,
        "shipping_cost": None, "computed_at": c.computed_at,
    }


def _mode_rows(gen: Generation, mode: str, fees: ArbitrageFees, capital: float) -> list[dict]:
    key = (gen.key, mode, fees.key(), capital)
    with _lock:
        if key in _results:
            _results.move_to_end(key)
            return _results[key]
    rows = []
    for c in gen.candidates:
        if c.mode != mode:
            continue
        result = _compute(gen, c, fees, capital)
        if result.net_profit > 0:
            rows.append(_row(gen, c, result))
    with _lock:
        _results[key] = rows
        while len(_results) > 1 and sum(len(v) for v in _results.values()) > RESULT_CACHE_MAX_ROWS:
            _results.popitem(last=False)
    return rows


def _station(gen: Generation, value: str | None, name: str) -> Station | None:
    if value is None or value == "" or value == "all":
        return None
    station = gen.by_key.get(value.lower())
    if station is None:
        raise HTTPException(400, f"{name} debe ser una estación habilitada ({sorted(s.slug for s in gen.stations)}) o 'all'")
    return station


def _fees(request: Request, gen: Generation, profile: str | None, accounting: int | None,
          broker_relations: int | None) -> ArbitrageFees:
    ids = [s.station_id for s in gen.stations] or [0]
    overrides = broker_overrides(gen.stations)
    if profile == "mine":
        return _player_fees(request, gen.stations, overrides)
    if accounting is None or broker_relations is None:
        raise HTTPException(422, "skills_required")
    return fees_from_skills(accounting, broker_relations, ids, overrides)


def _player_fees(request: Request, stations: list[Station], overrides: dict[int, float]) -> ArbitrageFees:
    """Comisiones del jugador con sesión: su perfil en cada estación de destino (401 sin sesión)."""
    from backend.api.auth import NO_STORE, _config, _current_user
    from backend.api.me import _loads
    from finance.hubs import HUBS
    from finance.user_profile import build_profile
    from storage import users_db

    if _config() is None:
        raise HTTPException(503, "Las cuentas no están disponibles.", headers=NO_STORE)
    conn = users_db.connect()
    try:
        user = _current_user(conn, request)
        if user is None:
            raise HTTPException(401, "No has iniciado sesión.", headers=NO_STORE)
        row = users_db.get_profile(conn, user["character_id"])
    finally:
        conn.close()
    skills = _loads(row["skills_json"]) if row else None
    standings = _loads(row["standings_json"]) if row else None
    override = (_loads(row["override_json"]) if row else None) or {}
    by_hub = {hub.station_id: build_profile(hub, skills, standings, override)[0] for hub in HUBS}
    # Fuera de los hubs no se sabe quién es el dueño: mismas skills, standings 0.
    skills_only = dataclasses.replace(next(iter(by_hub.values())), faction_standing=Decimal("0"),
                                      corp_standing=Decimal("0"))
    profiles = {s.station_id: by_hub.get(s.station_id, skills_only) for s in stations} or by_hub
    return fees_for(profiles, overrides)


def _fees_out(gen: Generation, fees: ArbitrageFees) -> dict:
    return {"sales_tax": fees.sales_tax, "broker_fee": {gen.slug(s): b for s, b in fees.broker_fee.items()}}


@router.get("/api/arbitrage/stations")
def arbitrage_stations(response: Response):
    """Estaciones habilitadas, para los filtros de origen y destino. ``available`` = se calculan ahora (una estructura
    necesita broker fee fijo y acceso del personaje de servicio); ``source``/``destination`` dicen en qué filtro
    puede aparecer cada una. Nunca expone nada del personaje de servicio."""
    response.headers.update(PUBLIC_CACHE)
    conn = _db()
    try:
        stations = load_stations(conn)
    finally:
        conn.close()
    return {"stations": [
        {"station_id": s.station_id, "slug": s.slug, "label": s.label, "name": s.name, "system_id": s.system_id,
         "region_id": s.region_id, "security": s.security, "kind": s.kind, "is_hub": s.is_hub, "role": s.role,
         "source": s.is_source, "destination": s.is_destination, "broker_fee_override": s.broker_fee_override,
         "available": s.available}
        for s in stations
    ]}


@router.get("/api/arbitrage")
def list_arbitrage(
    request: Request,
    response: Response,
    mode: str = MODE_INSTANT,
    origin: str | None = Query(default=None, alias="from"),
    to: str | None = None,
    capital: float | None = Query(default=None, ge=CAPITAL_MIN, le=CAPITAL_MAX),
    category: int | None = None,
    min_profit: float | None = None,
    min_roi: float | None = None,
    q: str | None = Query(default=None, max_length=100),
    accounting: int | None = Query(default=None, ge=0, le=5),
    broker_relations: int | None = Query(default=None, ge=0, le=5),
    profile: str | None = Query(default=None, pattern="^mine$"),
    within_avg_cap: bool = False,
    highsec_only: bool = False,
    sort: str = "net_profit",
    order: str = "desc",
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0, le=100_000),
):
    if mode not in MODES:
        raise HTTPException(400, f"mode debe ser uno de {list(MODES)}")
    if sort not in SORTS:
        raise HTTPException(400, f"sort debe ser uno de {sorted(SORTS)}")
    if order not in {"asc", "desc"}:
        raise HTTPException(400, "order debe ser 'asc' o 'desc'")
    gen = _load_generation()
    origin_st, dest_st = _station(gen, origin, "from"), _station(gen, to, "to")
    if origin_st is not None and origin_st == dest_st:
        raise HTTPException(400, "El origen y el destino no pueden ser la misma estación")
    fees = _fees(request, gen, profile, accounting, broker_relations)
    response.headers.update(PRIVATE if profile == "mine" else PUBLIC_CACHE)
    capital = capital or DEFAULT_CAPITAL

    rows = _mode_rows(gen, mode, fees, capital)
    needle = (q or "").strip().lower()
    picked = [
        r for r in rows
        if (origin_st is None or r["origin_station_id"] == origin_st.station_id)
        and (dest_st is None or r["dest_station_id"] == dest_st.station_id)
        and (category is None or r["category_id"] == category)
        and (min_profit is None or r["net_profit"] >= min_profit)
        and (min_roi is None or r["roi"] >= min_roi)
        and (not needle or needle in r["name"].lower())
        # Opcional (apagado por defecto): solo precios con promedio de 7 días y dentro del tope.
        and (not within_avg_cap or (r["price_vs_avg"] is not None and not r["above_avg_cap"]))
        # Solo rutas seguras conocidas y sin sistemas de low/null (las que aún no tienen ruta quedan fuera).
        and (not highsec_only or r["route_all_highsec"] is True)
    ]
    reverse = order == "desc"
    if sort == "name":
        picked.sort(key=lambda r: r["name"].lower(), reverse=reverse)
    else:
        # Los vacíos (m³ desconocido, días sin volumen, sin ruta) siempre al final, en cualquier sentido.
        present = [r for r in picked if r[sort] is not None]
        missing = [r for r in picked if r[sort] is None]
        present.sort(key=lambda r: (r[sort], r["net_profit"]), reverse=reverse)
        picked = present + missing
    return {
        "items": picked[offset:offset + limit], "total": len(picked), "limit": limit, "offset": offset,
        "capital": capital, "fees": _fees_out(gen, fees), "computed_at": gen.key, "max_price_vs_avg": gen.max_vs_avg,
    }


@router.get("/api/arbitrage/{type_id}")
def arbitrage_detail(
    request: Request,
    response: Response,
    type_id: int,
    mode: str = MODE_INSTANT,
    origin: str = Query(alias="from"),
    to: str = Query(),
    capital: float | None = Query(default=None, ge=CAPITAL_MIN, le=CAPITAL_MAX),
    accounting: int | None = Query(default=None, ge=0, le=5),
    broker_relations: int | None = Query(default=None, ge=0, le=5),
    profile: str | None = Query(default=None, pattern="^mine$"),
):
    """Desglose nivel por nivel de una oportunidad: cantidad, precios, inversión, impuestos y ganancia de cada tramo."""
    if mode not in MODES:
        raise HTTPException(400, f"mode debe ser uno de {list(MODES)}")
    gen = _load_generation()
    origin_st, dest_st = _station(gen, origin, "from"), _station(gen, to, "to")
    if origin_st is None or dest_st is None:
        raise HTTPException(400, "from y to deben ser estaciones concretas")
    if origin_st == dest_st:
        raise HTTPException(400, "El origen y el destino no pueden ser la misma estación")
    fees = _fees(request, gen, profile, accounting, broker_relations)
    response.headers.update(PRIVATE if profile == "mine" else PUBLIC_CACHE)
    capital = capital or DEFAULT_CAPITAL

    candidate = next((c for c in gen.candidates if c.mode == mode and c.type_id == type_id
                      and c.origin == origin_st.station_id and c.dest == dest_st.station_id), None)
    if candidate is None:
        raise HTTPException(404, "No hay oportunidad de arbitraje para ese ítem y esas estaciones")
    result = _compute(gen, candidate, fees, capital)
    if result.net_profit <= 0:
        raise HTTPException(404, "Con tus comisiones y tu capital esta oportunidad no deja ganancia")
    return {
        **_row(gen, candidate, result),
        "tranches": [
            {"units": t.units, "buy_price": t.buy_price, "sell_price": t.sell_price, "investment": t.investment,
             "taxes": t.taxes, "profit": t.profit}
            for t in result.tranches
        ],
        "capital": capital, "fees": _fees_out(gen, fees),
    }
