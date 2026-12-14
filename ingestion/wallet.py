"""Obtiene el balance de ISK del wallet del personaje usando el refresh_token guardado.

Si no hay refresh_token (el usuario no corrió scripts/authorize.py todavía), degrada
devolviendo None — el llamador decide el fallback, nunca se bloquea el pipeline por esto.

El motor de mercado usa `balance_or_last_known`: con el saldo se decide la liquidez de TODOS los ítems, así que pasar
al volumen fijo cada vez que EVE no responde reclasificaba miles de ítems y los devolvía minutos después (el 2026-12-10,
~30.000 cambios de estado falsos en 50 minutos). Con una caída corta se sigue con el último saldo leído.
"""
import logging
import os
import sqlite3
from datetime import datetime, timedelta, timezone

from ingestion.esi_auth import get_wallet_balance
from ingestion.session import get_valid_session

logger = logging.getLogger(__name__)

LAST_KNOWN_MAX_AGE = timedelta(hours=24)    # más viejo que esto, el saldo guardado ya no representa nada

_SCHEMA = """CREATE TABLE IF NOT EXISTS wallet_last_balance (
    id          INTEGER PRIMARY KEY CHECK (id = 1),
    balance     REAL NOT NULL,
    updated_at  TEXT NOT NULL
)"""


def balance_or_last_known(conn: sqlite3.Connection, balance: float | None,
                          now: datetime | None = None) -> tuple[float | None, datetime | None]:
    """(saldo, fecha): con un saldo recién leído lo guarda y lo devuelve (fecha None); sin él, el último guardado si
    tiene menos de LAST_KNOWN_MAX_AGE, con la fecha en que se leyó; si no hay, (None, None)."""
    now = now or datetime.now(timezone.utc)
    conn.execute(_SCHEMA)
    if balance is not None:
        conn.execute(
            "INSERT INTO wallet_last_balance (id, balance, updated_at) VALUES (1, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET balance = excluded.balance, updated_at = excluded.updated_at",
            (balance, now.isoformat()),
        )
        conn.commit()
        return balance, None
    row = conn.execute("SELECT balance, updated_at FROM wallet_last_balance WHERE id = 1").fetchone()
    if row is None:
        return None, None
    read_at = datetime.fromisoformat(row[1])
    return (row[0], read_at) if now - read_at <= LAST_KNOWN_MAX_AGE else (None, None)


def get_current_wallet_balance() -> float | None:
    session = get_valid_session()
    if session is None:
        return None
    access_token, character_id = session

    base_url = os.environ.get("ESI_BASE_URL", "https://esi.evetech.net/latest")
    try:
        return get_wallet_balance(base_url, access_token, character_id)
    except Exception:
        logger.exception("Fallo al obtener el balance del wallet; se usará el fallback fijo.")
        return None
