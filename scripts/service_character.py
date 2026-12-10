"""Personaje de servicio del arbitraje: el que lee el mercado de las estructuras de jugadores.

En la VM (usa el .env del contenedor: ESI_SSO_CLIENT_ID/SECRET y USERS_ENC_KEYS):

    docker compose run --rm engine-market python scripts/service_character.py login
    docker compose run --rm engine-market python scripts/service_character.py status
    docker compose run --rm engine-market python scripts/service_character.py check <structure_id>
    docker compose run --rm engine-market python scripts/service_character.py remove

``login`` imprime la URL de autorización. Ábrela en TU navegador, inicia sesión con el personaje que tiene acceso a
las estructuras y autoriza. EVE te devuelve a la URL de callback de la app (por defecto http://localhost:8000/callback):
esa página puede no cargar, no importa. Copia la URL completa de la barra de direcciones y pégala aquí. El script
comprueba el ``state``, canjea el código, verifica el token (firma, personaje y scope) y guarda el refresh token
cifrado. Nunca imprime tokens.
"""
from __future__ import annotations

import argparse
import os
import secrets
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ingestion import esi_auth, service_character  # noqa: E402
from ingestion.eve_login import LoginError, verify_access_token  # noqa: E402
from ingestion.esi_client import EsiClient  # noqa: E402
from ingestion.structure_markets import (  # noqa: E402
    ServiceTokenRejected,
    StructureNotFound,
    StructureUnavailable,
    fetch_structure_orders,
)
from storage import token_crypto  # noqa: E402


def _db_path() -> str:
    return os.environ.get("DB_PATH", "./storage/market.db")


def parse_callback(pasted: str, expected_state: str) -> str:
    """El código de la URL de callback pegada, si el state coincide (si no, ValueError)."""
    query = parse_qs(urlparse(pasted.strip()).query)
    if "error" in query:
        raise ValueError(f"EVE devolvió un error: {query['error'][0]}")
    code, state = query.get("code", [""])[0], query.get("state", [""])[0]
    if not code:
        raise ValueError("la URL no tiene el parámetro code")
    if not secrets.compare_digest(state, expected_state):
        raise ValueError("el state no coincide: vuelve a ejecutar login y usa la URL nueva")
    return code


def login(db_path: str, read=input, out=print, exchange=esi_auth.exchange_code_for_token,
          verify=verify_access_token) -> int:
    app = service_character.sso_app()
    if app is None:
        out("Falta la app SSO: configura ESI_SSO_CLIENT_ID y ESI_SSO_CLIENT_SECRET (o SERVICE_SSO_*).")
        return 2
    if not token_crypto.keys_configured():
        out("Falta USERS_ENC_KEYS: sin clave no se puede guardar el token cifrado.")
        return 2
    state = secrets.token_urlsafe(24)
    out("\n1. Abre esta URL en tu navegador e inicia sesión con el personaje de servicio:\n")
    out(esi_auth.build_authorize_url(app.client_id, app.callback_url, service_character.SCOPE, state))
    out(f"\n2. Tras autorizar, EVE te lleva a {app.callback_url}?code=...  (la página puede no cargar).")
    try:
        pasted = read("3. Pega aquí la URL completa: ")
    except (EOFError, KeyboardInterrupt):
        out("\nCancelado: no se guardó nada.")
        return 1
    try:
        code = parse_callback(pasted, state)
        tokens = exchange(app.client_id, app.client_secret, code)
        character_id, name, scopes = verify(tokens["access_token"], app.client_id)
    except (ValueError, LoginError, KeyError) as exc:
        out(f"No se guardó nada: {exc}")
        return 1
    except Exception as exc:                                    # httpx: código caducado o ya usado
        out(f"No se guardó nada: el SSO rechazó el código ({type(exc).__name__}). Vuelve a ejecutar login.")
        return 1
    if service_character.SCOPE not in scopes:
        out(f"No se guardó nada: el token no trae {service_character.SCOPE}. Habilita ese scope en la app de "
            "developers.eveonline.com y vuelve a autorizar.")
        return 1
    service_character.save(db_path, character_id, name or f"Character {character_id}", tokens["refresh_token"], scopes)
    out(f"\nListo: personaje de servicio {name} ({character_id}) guardado con el refresh token cifrado.")
    return 0


def status(db_path: str, out=print) -> int:
    info = service_character.status(db_path)
    if info is None:
        out("No hay personaje de servicio. Ejecuta: python scripts/service_character.py login")
        return 1
    out(f"Personaje: {info['name']} ({info['character_id']})")
    out(f"Autorizado: {info['authorized_at']}   Último refresh OK: {info['last_refresh_at'] or '-'}")
    out(f"Scope de mercado de estructuras: {'sí' if info['has_scope'] else 'NO'}")
    out(f"Último error: {info['last_error'] or '-'}")
    return 0


def check(db_path: str, structure_id: int, out=print) -> int:
    """Prueba el acceso a una estructura antes de habilitarla en arbitrage_stations."""
    try:
        token = service_character.access_token(db_path)
    except service_character.ServiceCharacterError as exc:
        out(f"Sin token: {exc}")
        return 1
    with EsiClient(base_url=os.environ.get("ESI_BASE_URL", "https://esi.evetech.net/latest"),
                   user_agent=os.environ.get("ESI_USER_AGENT", "EveMarketScreener")) as client:
        try:
            orders = fetch_structure_orders(client, structure_id, token)
        except StructureUnavailable:
            out("403: el personaje no tiene acceso de docking o de mercado a esa estructura.")
            return 1
        except StructureNotFound:
            out("404: la estructura no existe (revisa el ID).")
            return 1
        except ServiceTokenRejected:
            out("401: la ESI rechazó el token; vuelve a ejecutar login.")
            return 1
    types = len({o["type_id"] for o in orders})
    out(f"OK: {len(orders)} órdenes de {types} ítems en la estructura {structure_id}.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("login")
    sub.add_parser("status")
    sub.add_parser("remove")
    check_cmd = sub.add_parser("check")
    check_cmd.add_argument("structure_id", type=int)
    args = parser.parse_args(argv)
    db_path = _db_path()
    if args.command == "login":
        return login(db_path)
    if args.command == "status":
        return status(db_path)
    if args.command == "check":
        return check(db_path, args.structure_id)
    print("Personaje de servicio borrado." if service_character.remove(db_path) else "No había personaje de servicio.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
