"""Rutas del arbitraje: saltos y sistemas fuera de highsec entre los sistemas de cada par de estaciones.

Usa la ruta segura de la ESI (``GET /route/{origen}/{destino}/?flag=secure``, la que da el autopiloto con «más
segura») y la seguridad de cada sistema (``/universe/systems/{id}/``). Las rutas apenas cambian, así que se guardan en
``arbitrage_route`` y se renuevan cada ``ROUTE_MAX_AGE``; la seguridad de los sistemas se guarda en ``solar_system`` y
no se vuelve a pedir. En un ciclo normal no hay ninguna llamada: solo cuando aparece un par nuevo o una ruta caduca.

Las llamadas a la red se hacen sin la base abierta; la escritura va al final, en una transacción corta.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone

import httpx

from storage.arbitrage_stations import load_stations, pairs
from storage.db import get_connection

logger = logging.getLogger(__name__)

ROUTE_MAX_AGE = timedelta(days=7)
# EVE muestra la seguridad redondeada a un decimal: 0.45 se ve como 0.5 y ya es highsec.
HIGHSEC_MIN = 0.45


def is_highsec(security: float) -> bool:
    return security >= HIGHSEC_MIN


def fetch_route(client, origin_system: int, dest_system: int) -> list[int]:
    """Sistemas de la ruta segura, origen y destino incluidos."""
    return client._get(f"/route/{origin_system}/{dest_system}/", params={"flag": "secure"}).json()


def fetch_system(client, system_id: int) -> tuple[str, float]:
    data = client._get(f"/universe/systems/{system_id}/").json()
    return data["name"], float(data["security_status"])


def _wanted_pairs(db_path: str) -> set[tuple[int, int]]:
    """Pares de sistemas (origen, destino) de las estaciones disponibles, según su rol."""
    conn = get_connection(db_path)
    try:
        stations = [s for s in load_stations(conn) if s.available]
    finally:
        conn.close()
    system_of = {s.station_id: s.system_id for s in stations}
    return {
        (system_of[o], system_of[d])
        for o, d in pairs(stations, system_of)
        if system_of[o] is not None and system_of[d] is not None
    }


def refresh_routes(client, db_path: str, *, now: datetime | None = None, route_fn=fetch_route,
                   system_fn=fetch_system) -> dict:
    """Pide las rutas que faltan o caducaron. Una ruta que falla conserva la anterior (si la hay) y se reintenta en el
    próximo ciclo. Devuelve un resumen para el log y los tests."""
    now = now or datetime.now(timezone.utc)
    wanted = _wanted_pairs(db_path)
    conn = get_connection(db_path)
    try:
        fresh_after = (now - ROUTE_MAX_AGE).isoformat()
        fresh = {(r[0], r[1]) for r in conn.execute(
            "SELECT origin_system_id, dest_system_id FROM arbitrage_route WHERE computed_at >= ?", (fresh_after,))}
        known = {r[0]: r[1] for r in conn.execute("SELECT system_id, security FROM solar_system")}
    finally:
        conn.close()

    due = sorted(wanted - fresh)
    routes: dict[tuple[int, int], list[int]] = {}
    systems: dict[int, tuple[str, float]] = {}
    failed = 0
    for origin, dest in due:
        try:
            route = [origin] if origin == dest else [int(s) for s in route_fn(client, origin, dest)]
            for system_id in route:
                if system_id not in known and system_id not in systems:
                    systems[system_id] = system_fn(client, system_id)
        except (httpx.HTTPError, KeyError, ValueError, TypeError) as exc:
            failed += 1
            logger.warning("Arbitraje: no se pudo calcular la ruta %s → %s (%s); se reintenta el próximo ciclo",
                           origin, dest, exc)
            continue
        if not route or route[0] != origin or route[-1] != dest:
            failed += 1
            logger.warning("Arbitraje: la ESI devolvió una ruta %s → %s inválida; se ignora", origin, dest)
            continue
        routes[(origin, dest)] = route

    if routes or systems:
        stamp = now.isoformat()
        security = {**known, **{s: sec for s, (_, sec) in systems.items()}}
        conn = get_connection(db_path)
        try:
            conn.executemany(
                "INSERT INTO solar_system (system_id, name, security, fetched_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(system_id) DO UPDATE SET name = excluded.name, security = excluded.security, "
                "fetched_at = excluded.fetched_at",
                [(s, name, sec, stamp) for s, (name, sec) in systems.items()])
            conn.executemany(
                "INSERT INTO arbitrage_route (origin_system_id, dest_system_id, systems, jumps, lowsec_systems, "
                "computed_at) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(origin_system_id, dest_system_id) DO UPDATE SET "
                "systems = excluded.systems, jumps = excluded.jumps, lowsec_systems = excluded.lowsec_systems, "
                "computed_at = excluded.computed_at",
                [(o, d, json.dumps(route), len(route) - 1, sum(not is_highsec(security[s]) for s in route), stamp)
                 for (o, d), route in routes.items()])
            conn.commit()
        finally:
            conn.close()
    if due:
        logger.info("Arbitraje: %d rutas calculadas, %d fallidas, %d sistemas nuevos", len(routes), failed,
                    len(systems))
    return {"due": len(due), "fetched": len(routes), "failed": failed, "systems": len(systems)}


def load_routes(conn) -> dict[tuple[int, int], tuple[int, int]]:
    """(sistema origen, sistema destino) → (saltos, sistemas fuera de highsec)."""
    return {(r[0], r[1]): (r[2], r[3]) for r in conn.execute(
        "SELECT origin_system_id, dest_system_id, jumps, lowsec_systems FROM arbitrage_route")}
