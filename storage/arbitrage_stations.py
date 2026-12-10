"""Estaciones del módulo de arbitraje (tabla ``arbitrage_stations``): cuáles se calculan y con qué rol.

Los IDs ya no están fijos en el código del job ni de la API: salen de esta tabla. Se siembran los 5 hubs NPC; el
administrador puede agregar estaciones (NPC o estructuras de jugadores), cambiar su rol, fijar un broker fee propio o
deshabilitarlas (ver README, «Arbitraje: agregar una estación»).

Reglas del job (``plan_stations`` y ``pairs``):

- Solo cuentan las estaciones con ``enabled = 1``.
- Origen: ``role`` en ('source', 'both'); destino: ``role`` en ('destination', 'both'); nunca origen = destino.
- Una estación NPC cuya región no se descarga en el ciclo se omite y se registra en el log (no se descargan regiones
  nuevas automáticamente).
- Las estructuras (``kind = 'structure'``) no salen de la descarga de la región: su mercado se pide aparte con el token
  del personaje de servicio (scheduler/structure_job.py). Se calculan solo si tienen ``broker_fee_override`` (lo fija
  su dueño y la ESI no lo publica) y su región se descarga (volumen diario e histórico salen de ahí). Una estructura
  sin acceso (403) o que ya no existe (404) queda «no disponible» y se reintenta cada hora.
"""
from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

KINDS = ("npc_station", "structure")
ROLES = ("source", "destination", "both")
SOURCE_ROLES = frozenset({"source", "both"})
DESTINATION_ROLES = frozenset({"destination", "both"})
UNAVAILABLE_RETRY = timedelta(hours=1)

# Los 5 hubs NPC, verificados contra ESI /universe/stations, /systems y /constellations el 2026-12-10.
# (station_id, slug, label, nombre completo, system_id, region_id, security)
HUB_SEED = (
    (60003760, "jita", "Jita", "Jita IV - Moon 4 - Caldari Navy Assembly Plant", 30000142, 10000002, 0.9459),
    (60008494, "amarr", "Amarr", "Amarr VIII (Oris) - Emperor Family Academy", 30002187, 10000043, 0.9490),
    (60011866, "dodixie", "Dodixie", "Dodixie IX - Moon 20 - Federation Navy Assembly Plant", 30002659, 10000032, 0.8684),
    (60004588, "rens", "Rens", "Rens VI - Moon 8 - Brutor Tribe Treasury", 30002510, 10000030, 0.8946),
    (60005686, "hek", "Hek", "Hek VIII - Moon 12 - Boundless Creation Factory", 30002053, 10000042, 0.8000),
)


@dataclass(frozen=True)
class Station:
    station_id: int
    slug: str                      # clave en la API y en las URL (`from=jita`); única
    label: str                     # nombre corto para la interfaz
    name: str                      # nombre completo de la estación (ESI)
    system_id: int | None
    region_id: int | None
    security: float | None
    kind: str
    is_hub: bool
    role: str
    broker_fee_override: float | None
    requires_auth: bool
    enabled: bool
    unavailable_since: str | None = None
    unavailable_reason: str | None = None

    @property
    def is_source(self) -> bool:
        return self.role in SOURCE_ROLES

    @property
    def is_destination(self) -> bool:
        return self.role in DESTINATION_ROLES

    @property
    def is_structure(self) -> bool:
        return self.kind == "structure"

    @property
    def available(self) -> bool:
        """Se calcula y se muestra: NPC siempre; estructura con broker fee fijo y sin un fallo de acceso vigente."""
        if not self.is_structure:
            return True
        return self.broker_fee_override is not None and self.unavailable_since is None

    def retry_due(self, now: datetime) -> bool:
        """Estructura marcada como no disponible cuyo reintento (cada hora) ya toca."""
        if self.unavailable_since is None:
            return True
        try:
            since = datetime.fromisoformat(self.unavailable_since)
        except ValueError:
            return True
        if since.tzinfo is None:
            since = since.replace(tzinfo=timezone.utc)
        return now - since >= UNAVAILABLE_RETRY


def seed_stations(conn: sqlite3.Connection) -> None:
    """Siembra los 5 hubs. INSERT OR IGNORE: nunca pisa lo que el administrador haya cambiado después."""
    conn.executemany(
        "INSERT OR IGNORE INTO arbitrage_stations (station_id, slug, label, name, system_id, region_id, security, kind, "
        "is_hub, role, broker_fee_override, requires_auth, enabled) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, 'npc_station', 1, 'both', NULL, 0, 1)",
        HUB_SEED,
    )


def load_stations(conn: sqlite3.Connection, enabled_only: bool = True) -> list[Station]:
    """Estaciones de la tabla (las habilitadas, por defecto): primero los hubs, en el orden de siembra."""
    hub_order = {seed[0]: i for i, seed in enumerate(HUB_SEED)}
    rows = conn.execute(
        "SELECT station_id, slug, label, name, system_id, region_id, security, kind, is_hub, role, "
        "broker_fee_override, requires_auth, enabled, unavailable_since, unavailable_reason FROM arbitrage_stations"
        + (" WHERE enabled = 1" if enabled_only else "")
    ).fetchall()
    stations = [
        Station(r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7], bool(r[8]), r[9], r[10], bool(r[11]), bool(r[12]),
                r[13], r[14])
        for r in rows
    ]
    return sorted(stations, key=lambda s: (hub_order.get(s.station_id, len(hub_order)), s.label.lower()))


@dataclass(frozen=True)
class StationPlan:
    """Qué estaciones se calculan este ciclo y de qué mercado (región descargada) salen sus órdenes."""
    by_market: dict[str, list[int]]          # market_id → estaciones NPC de esa región
    market_of: dict[int, str]                # station_id → market_id (para volumen e histórico de su región)
    skipped: dict[int, str]                  # station_id → motivo (para el log y los tests)
    structures: tuple[int, ...] = ()         # estructuras cuyo mercado se pide este ciclo con el token de servicio


def plan_stations(stations: Iterable[Station], markets: Iterable[tuple[str, int]], now: datetime | None = None,
                  log: bool = True) -> StationPlan:
    """Reparte las estaciones habilitadas entre los mercados (regiones) que se descargan; registra las omitidas.

    Las estructuras no van en ``by_market`` (su mercado no sale de la región) sino en ``structures``; las que no
    están disponibles y no les toca reintento quedan fuera de ``market_of`` (no se calculan)."""
    now = now or datetime.now(timezone.utc)
    market_by_region = {region_id: market_id for market_id, region_id in markets}
    by_market: dict[str, list[int]] = {}
    market_of: dict[int, str] = {}
    skipped: dict[int, str] = {}
    structures: list[int] = []
    for station in stations:
        if not station.enabled:
            continue
        if station.region_id not in market_by_region:
            skipped[station.station_id] = f"su región {station.region_id} no se descarga"
            continue
        market_id = market_by_region[station.region_id]
        if station.is_structure:
            if station.broker_fee_override is None:
                skipped[station.station_id] = "estructura sin broker_fee_override (lo fija su dueño; cárgalo a mano)"
                continue
            if not station.retry_due(now):
                skipped[station.station_id] = (f"estructura no disponible desde {station.unavailable_since} "
                                               f"({station.unavailable_reason}); se reintenta cada hora")
                continue
            structures.append(station.station_id)
        else:
            by_market.setdefault(market_id, []).append(station.station_id)
        market_of[station.station_id] = market_id
    if log:
        for station_id, reason in skipped.items():
            logger.info("Arbitraje: se omite la estación %s: %s", station_id, reason)
    return StationPlan(by_market, market_of, skipped, tuple(structures))


def pairs(stations: Iterable[Station], available: Iterable[int]) -> list[tuple[int, int]]:
    """(origen, destino) entre las estaciones disponibles según su rol; nunca origen = destino."""
    usable = [s for s in stations if s.enabled and s.station_id in set(available)]
    return [
        (o.station_id, d.station_id)
        for o in usable if o.is_source
        for d in usable if d.is_destination and d.station_id != o.station_id
    ]


def broker_overrides(stations: Iterable[Station]) -> dict[int, float]:
    """Broker fee fijo por estación (estructuras, o un NPC que el administrador quiera fijar)."""
    return {s.station_id: s.broker_fee_override for s in stations if s.broker_fee_override is not None}
