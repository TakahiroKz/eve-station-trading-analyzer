import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor

import httpx

DEFAULT_BASE_URL = "https://esi.evetech.net/latest"
DEFAULT_ORDERS_WORKERS = 8
TRANSPORT_RETRIES = 2            # reintentos ante timeout o corte de conexión (cada uno puede costar el timeout entero)
MISSING_TAIL_SHARE = 0.01        # páginas finales que pueden faltar (404) sin dar la descarga por fallida; mínimo 1

logger = logging.getLogger(__name__)


def missing_tail_limit(total_pages: int) -> int:
    """Cuántas páginas del final pueden responder 404. El libro cambia durante la descarga: si se acorta entre la
    página 1 (que dice cuántas hay) y las últimas, estas dejan de existir. Es el final de la lista, no un fallo."""
    return max(1, int(total_pages * MISSING_TAIL_SHARE))


class EsiClient:
    """Cliente HTTP para la EVE Swagger Interface (ESI).

    Respeta el rate limit de error de la ESI (X-Esi-Error-Limit-Remain) y reintenta
    ante 5xx/timeouts con backoff exponencial. No requiere autenticación para los
    endpoints públicos de mercado usados en este proyecto.

    `orders_workers` es cuántas páginas del libro de órdenes de una región se piden a la vez
    (ESI_ORDERS_WORKERS; 1 = una tras otra). The Forge son ~416 páginas: pedidas en serie eran
    ~80 s de cada ciclo de precios.
    """

    def __init__(self, base_url: str = DEFAULT_BASE_URL, user_agent: str = "eve-market-screener",
                 max_retries: int = 5, timeout: float = 15.0, orders_workers: int | None = None):
        self.base_url = base_url.rstrip("/")
        self.max_retries = max_retries
        if orders_workers is None:
            orders_workers = int(os.environ.get("ESI_ORDERS_WORKERS", DEFAULT_ORDERS_WORKERS))
        self.orders_workers = max(1, orders_workers)
        self._client = httpx.Client(
            headers={"User-Agent": user_agent, "Accept": "application/json"},
            timeout=timeout,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _get(self, path: str, params: dict | None = None, headers: dict | None = None) -> httpx.Response:
        url = f"{self.base_url}{path}"
        attempt = 0
        while True:
            attempt += 1
            try:
                response = self._client.get(url, params=params, headers=headers)
            except httpx.TransportError:
                if attempt > min(self.max_retries, TRANSPORT_RETRIES):
                    raise
                time.sleep(2 ** attempt)
                continue

            remain = response.headers.get("X-Esi-Error-Limit-Remain")
            reset = response.headers.get("X-Esi-Error-Limit-Reset")
            if remain is not None and int(remain) <= 2 and reset is not None:
                time.sleep(int(reset))

            if response.status_code == 420:
                retry_after = int(response.headers.get("Retry-After", reset or 60))
                time.sleep(retry_after)
                if attempt <= self.max_retries:
                    continue
                response.raise_for_status()

            if response.status_code >= 500 and attempt <= self.max_retries:
                time.sleep(min(2 ** attempt, 30))
                continue

            response.raise_for_status()
            return response

    def get_active_type_ids(self, region_id: int) -> list[int]:
        """GET /markets/{region_id}/types/ — tipos con órdenes activas en la región."""
        type_ids: list[int] = []
        page = 1
        total_pages = 1
        while True:
            try:
                response = self._get(f"/markets/{region_id}/types/", params={"page": page})
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code == 404 and page > 1 and page == total_pages:
                    break                       # la lista se acortó durante la descarga
                raise
            type_ids.extend(response.json())
            total_pages = int(response.headers.get("X-Pages", 1))
            if page >= total_pages:
                break
            page += 1
        return type_ids

    def get_orders(self, region_id: int, order_type: str = "all", type_id: int | None = None) -> list[dict]:
        """GET /markets/{region_id}/orders/ — órdenes activas (paginado).

        Con `type_id`, la ESI filtra server-side a un solo ítem: se usa para traer el
        libro de órdenes real de un ítem puntual (motor de posiciones) sin descargar
        la región entera, que es lo que hace la llamada sin `type_id` (motor de mercado)."""
        base_params: dict = {"order_type": order_type}
        if type_id is not None:
            base_params["type_id"] = type_id
        path = f"/markets/{region_id}/orders/"

        first = self._get(path, params={**base_params, "page": 1})
        orders: list[dict] = list(first.json())
        total_pages = int(first.headers.get("X-Pages", 1))
        if total_pages <= 1:
            return orders

        def fetch(page: int) -> list[dict] | httpx.HTTPStatusError:
            try:
                return self._get(path, params={**base_params, "page": page}).json()
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code == 404:
                    return exc                  # se decide abajo: final de la lista o fallo
                raise

        remaining = range(2, total_pages + 1)
        workers = min(self.orders_workers, len(remaining))
        if workers <= 1:
            pages = [fetch(page) for page in remaining]
        else:
            # `map` devuelve los resultados en el orden de las páginas, aunque lleguen desordenados.
            with ThreadPoolExecutor(max_workers=workers) as pool:
                pages = list(pool.map(fetch, remaining))

        missing = 0
        while pages and isinstance(pages[-1], httpx.HTTPStatusError):
            last_error = pages.pop()
            missing += 1
        if missing > missing_tail_limit(total_pages):
            raise last_error
        for page_orders in pages:
            if isinstance(page_orders, httpx.HTTPStatusError):
                raise page_orders               # un hueco en medio no es el final de la lista
            orders.extend(page_orders)
        if missing:
            logger.info("El libro de la región %s se acortó durante la descarga: %d de %d páginas ya no existen",
                        region_id, missing, total_pages)
        return orders

    def get_history(self, region_id: int, type_id: int) -> list[dict]:
        """GET /markets/{region_id}/history/?type_id= — histórico diario (hasta ~1 año)."""
        response = self._get(f"/markets/{region_id}/history/", params={"type_id": type_id})
        return response.json()

    def get_type_name(self, type_id: int) -> str:
        """GET /universe/types/{type_id}/ — nombre legible del ítem."""
        response = self._get(f"/universe/types/{type_id}/")
        return response.json()["name"]

    def _post(self, path: str, json: dict | list | None = None, params: dict | None = None,
              headers: dict | None = None) -> httpx.Response:
        url = f"{self.base_url}{path}"
        attempt = 0
        while True:
            attempt += 1
            response = self._client.post(url, json=json, params=params, headers=headers)
            if response.status_code == 420:
                retry_after = int(response.headers.get("Retry-After", 60))
                time.sleep(retry_after)
                if attempt <= self.max_retries:
                    continue
            if response.status_code >= 500 and attempt <= self.max_retries:
                time.sleep(min(2 ** attempt, 30))
                continue
            response.raise_for_status()
            return response

    def get_type_names_bulk(self, type_ids: list[int]) -> dict[int, str]:
        """POST /universe/names/ — resuelve nombres en lotes de hasta 1000 ids."""
        names: dict[int, str] = {}
        for i in range(0, len(type_ids), 1000):
            batch = type_ids[i:i + 1000]
            response = self._post("/universe/names/", json=batch)
            for entry in response.json():
                names[entry["id"]] = entry["name"]
        return names

    def get_type_group_id(self, type_id: int) -> int:
        """GET /universe/types/{type_id}/ — group_id del ítem (no hay endpoint bulk para esto)."""
        response = self._get(f"/universe/types/{type_id}/")
        return response.json()["group_id"]

    def get_type_packaged_volume(self, type_id: int) -> float | None:
        """GET /universe/types/{type_id}/ — volumen empaquetado en m³ (None si la ESI no lo trae)."""
        value = self._get(f"/universe/types/{type_id}/").json().get("packaged_volume")
        return float(value) if value is not None else None

    def get_group(self, group_id: int) -> dict:
        """GET /universe/groups/{group_id}/ — nombre del grupo y category_id."""
        response = self._get(f"/universe/groups/{group_id}/")
        data = response.json()
        return {"name": data["name"], "category_id": data["category_id"]}

    def get_category_name(self, category_id: int) -> str:
        """GET /universe/categories/{category_id}/ — nombre de la categoría."""
        response = self._get(f"/universe/categories/{category_id}/")
        return response.json()["name"]

    @staticmethod
    def _auth_headers(access_token: str) -> dict:
        return {"Authorization": f"Bearer {access_token}"}

    def get_character_orders(self, character_id: int, access_token: str) -> list[dict]:
        """GET /characters/{character_id}/orders/ — órdenes ACTIVAS del personaje.
        Requiere scope esi-markets.read_character_orders.v1."""
        response = self._get(f"/characters/{character_id}/orders/", headers=self._auth_headers(access_token))
        return response.json()

    def get_character_order_history(self, character_id: int, access_token: str) -> list[dict]:
        """GET /characters/{character_id}/orders/history/ — órdenes cerradas (canceladas,
        expiradas o completadas) de los últimos 90 días. Mismo scope que get_character_orders."""
        orders: list[dict] = []
        page = 1
        while True:
            response = self._get(
                f"/characters/{character_id}/orders/history/",
                params={"page": page}, headers=self._auth_headers(access_token),
            )
            orders.extend(response.json())
            total_pages = int(response.headers.get("X-Pages", 1))
            if page >= total_pages:
                break
            page += 1
        return orders

    def open_market_window(self, type_id: int, access_token: str) -> None:
        """POST /ui/openwindow/marketdetails/ — abre la ventana de mercado del ítem en el
        cliente de EVE del personaje (debe estar logueado en ese momento).
        Requiere scope esi-ui.open_window.v1."""
        self._post(
            "/ui/openwindow/marketdetails/",
            params={"type_id": type_id}, headers=self._auth_headers(access_token),
        )
