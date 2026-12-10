"""Personaje de servicio: el token con el que el ciclo de mercado lee el mercado de las estructuras de jugadores.

- Lo autoriza el administrador, una vez, con ``scripts/service_character.py login`` (nunca un visitante).
- Usa la app SSO del dueño (``ESI_SSO_CLIENT_ID``/``ESI_SSO_CLIENT_SECRET``, o ``SERVICE_SSO_*`` si se quiere una app
  aparte). Esa app debe tener habilitado el scope ``esi-markets.structure_markets.v1`` en developers.eveonline.com.
- El refresh token se guarda cifrado en la tabla ``service_character`` (AES-256-GCM con ``USERS_ENC_KEYS``, el
  character_id como dato asociado). Nunca se registra en el log ni sale por la API.
- EVE puede rotar el refresh token en cada refresh: si llega uno nuevo, se vuelve a cifrar y guardar.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone

import httpx

from ingestion import esi_auth
from ingestion.eve_login import LoginError, verify_access_token
from storage import token_crypto
from storage.db import get_connection

logger = logging.getLogger(__name__)

SCOPE = "esi-markets.structure_markets.v1"
DEFAULT_CALLBACK = "http://localhost:8000/callback"
_EXPIRY_MARGIN = 60.0


class ServiceCharacterError(Exception):
    """No hay personaje de servicio usable (sin configurar, token revocado, falta el scope...). Sin datos sensibles."""


@dataclass(frozen=True)
class SsoApp:
    client_id: str
    client_secret: str
    callback_url: str


def sso_app() -> SsoApp | None:
    """La app SSO del personaje de servicio: SERVICE_SSO_* si están, si no la del dueño (ESI_SSO_*)."""
    client_id = (os.environ.get("SERVICE_SSO_CLIENT_ID") or os.environ.get("ESI_SSO_CLIENT_ID") or "").strip()
    secret = (os.environ.get("SERVICE_SSO_CLIENT_SECRET") or os.environ.get("ESI_SSO_CLIENT_SECRET") or "").strip()
    callback = (os.environ.get("SERVICE_SSO_CALLBACK_URL") or os.environ.get("ESI_SSO_CALLBACK_URL")
                or DEFAULT_CALLBACK).strip()
    if not (client_id and secret):
        return None
    return SsoApp(client_id, secret, callback)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def save(db_path: str, character_id: int, name: str, refresh_token: str, scopes: list[str]) -> None:
    """Reemplaza el personaje de servicio (solo hay uno)."""
    blob = token_crypto.encrypt(refresh_token, character_id)
    conn = get_connection(db_path)
    try:
        conn.execute("DELETE FROM service_character")
        conn.execute("INSERT INTO service_character (character_id, name, refresh_token_enc, scopes, authorized_at) "
                     "VALUES (?, ?, ?, ?, ?)", (character_id, name, blob, " ".join(scopes), _now()))
        conn.commit()
    finally:
        conn.close()
    TOKEN_CACHE.clear()


def remove(db_path: str) -> bool:
    conn = get_connection(db_path)
    try:
        removed = conn.execute("DELETE FROM service_character").rowcount > 0
        conn.commit()
    finally:
        conn.close()
    TOKEN_CACHE.clear()
    return removed


def status(db_path: str) -> dict | None:
    """Datos para el administrador, sin el token."""
    conn = get_connection(db_path)
    try:
        row = conn.execute("SELECT character_id, name, scopes, authorized_at, last_refresh_at, last_error "
                           "FROM service_character").fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    return {"character_id": row[0], "name": row[1], "scopes": row[2].split(), "authorized_at": row[3],
            "last_refresh_at": row[4], "last_error": row[5], "has_scope": SCOPE in row[2].split()}


def _record(db_path: str, character_id: int, *, error: str | None, new_blob: bytes | None = None) -> None:
    conn = get_connection(db_path)
    try:
        if error is None:
            conn.execute("UPDATE service_character SET last_refresh_at = ?, last_error = NULL"
                         + (", refresh_token_enc = ?" if new_blob is not None else "") + " WHERE character_id = ?",
                         (_now(), new_blob, character_id) if new_blob is not None else (_now(), character_id))
        else:
            conn.execute("UPDATE service_character SET last_error = ? WHERE character_id = ?", (error, character_id))
        conn.commit()
    finally:
        conn.close()


class _TokenCache:
    """Access token en memoria hasta que vence (un proceso de ciclo dura minutos; el token, 20)."""

    def __init__(self):
        self._lock = threading.Lock()
        self.clear()

    def clear(self) -> None:
        with getattr(self, "_lock", threading.Lock()):
            self.token: str | None = None
            self.expires = 0.0

    def get(self) -> str | None:
        with self._lock:
            return self.token if self.token and time.monotonic() < self.expires else None

    def put(self, token: str, seconds: float) -> None:
        with self._lock:
            self.token, self.expires = token, time.monotonic() + max(0.0, seconds - _EXPIRY_MARGIN)


TOKEN_CACHE = _TokenCache()


def access_token(db_path: str, app: SsoApp | None = None, *, refresh=esi_auth.refresh_access_token,
                 verify=verify_access_token) -> str:
    """Un access token válido del personaje de servicio, o ServiceCharacterError (con el motivo, sin secretos)."""
    cached = TOKEN_CACHE.get()
    if cached:
        return cached
    app = app or sso_app()
    if app is None:
        raise ServiceCharacterError("falta la app SSO (ESI_SSO_CLIENT_ID/SECRET o SERVICE_SSO_*)")
    conn = get_connection(db_path)
    try:
        row = conn.execute("SELECT character_id, refresh_token_enc FROM service_character").fetchone()
    finally:
        conn.close()
    if row is None:
        raise ServiceCharacterError("no hay personaje de servicio (scripts/service_character.py login)")
    character_id, blob = int(row[0]), bytes(row[1])
    try:
        refresh_token = token_crypto.decrypt(blob, character_id)
        tokens = refresh(app.client_id, app.client_secret, refresh_token)
        character, _name, scopes = verify(tokens["access_token"], app.client_id)
        if character != character_id:
            raise ServiceCharacterError("el token es de otro personaje")
        if SCOPE not in scopes:
            raise ServiceCharacterError(f"el token no tiene el scope {SCOPE}")
    except token_crypto.CryptoError as exc:
        reason = f"no se pudo descifrar el refresh token ({exc})"
    except httpx.HTTPStatusError as exc:
        reason = f"el SSO rechazó el refresh ({exc.response.status_code}): hay que volver a autorizar"
    except (httpx.HTTPError, LoginError, KeyError) as exc:
        reason = f"fallo al refrescar el token ({type(exc).__name__})"
    except ServiceCharacterError as exc:
        reason = str(exc)
    else:
        new_refresh = tokens.get("refresh_token")
        new_blob = (token_crypto.encrypt(new_refresh, character_id)
                    if new_refresh and new_refresh != refresh_token else None)
        _record(db_path, character_id, error=None, new_blob=new_blob)
        TOKEN_CACHE.put(tokens["access_token"], float(tokens.get("expires_in", 1199)))
        return tokens["access_token"]
    _record(db_path, character_id, error=reason)
    raise ServiceCharacterError(reason)
