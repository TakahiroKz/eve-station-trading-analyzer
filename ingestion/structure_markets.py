"""Mercado de una estructura de jugadores: GET /markets/structures/{structure_id}/ (scope
esi-markets.structure_markets.v1), paginado con X-Pages. Las órdenes tienen el mismo formato que las de la región.

Errores: 403 → StructureUnavailable (el personaje no tiene acceso de docking o de mercado), 404 → StructureNotFound,
401 → ServiceTokenRejected. Los 420 y 5xx los reintenta EsiClient._get. ``ErrorBudget`` guarda el
X-Esi-Error-Limit-Remain más bajo visto, para que el ciclo corte antes de arriesgar el bloqueo de la IP (que también
usa la descarga de regiones).
"""
from __future__ import annotations

from dataclasses import dataclass

import httpx


class StructureUnavailable(Exception):
    """403: el personaje de servicio no tiene acceso al mercado de la estructura."""


class StructureNotFound(Exception):
    """404: la estructura no existe (destruida, ID mal copiado)."""


class ServiceTokenRejected(Exception):
    """401: la ESI no acepta el token (caducado o revocado)."""


@dataclass
class ErrorBudget:
    remain: int | None = None

    def see(self, response: httpx.Response | None) -> None:
        value = response.headers.get("X-Esi-Error-Limit-Remain") if response is not None else None
        if value is not None and value.isdigit():
            self.remain = int(value) if self.remain is None else min(self.remain, int(value))

    def low(self, floor: int) -> bool:
        return self.remain is not None and self.remain < floor


def fetch_structure_orders(client, structure_id: int, token: str, budget: ErrorBudget | None = None) -> list[dict]:
    """Todas las páginas de órdenes de la estructura (``client`` es un EsiClient)."""
    budget = budget if budget is not None else ErrorBudget()
    headers = {"Authorization": f"Bearer {token}"}
    orders: list[dict] = []
    page = 1
    total_pages = 1
    while True:
        try:
            response = client._get(f"/markets/structures/{structure_id}/", params={"page": page}, headers=headers)
        except httpx.HTTPStatusError as exc:
            budget.see(exc.response)
            code = exc.response.status_code
            if code == 403:
                raise StructureUnavailable(structure_id) from exc
            if code == 404 and page > 1:
                if page == total_pages:
                    return orders              # el libro se acortó durante la descarga: la estructura sí existe
                raise
            if code == 404:
                raise StructureNotFound(structure_id) from exc
            if code == 401:
                raise ServiceTokenRejected(structure_id) from exc
            raise
        budget.see(response)
        orders.extend(response.json())
        total_pages = int(response.headers.get("X-Pages", 1))
        if page >= total_pages:
            return orders
        page += 1
