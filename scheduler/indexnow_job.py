"""IndexNow diario: avisa a Bing, Yandex y los demás buscadores de las URLs nuevas del sitemap.

Corre al final del job de histórico (cada hora), pero envía como mucho una vez al día. Solo manda las
URLs del sitemap que nunca se enviaron (tabla `indexnow_url`); no reenvía las ya conocidas aunque sus
precios cambien, porque eso sería avisar de las ~17.600 fichas cada día.

La primera vez (tabla vacía) no envía nada: guarda todas las URLs actuales como línea base, porque el
envío completo ya se hizo a mano con `scripts/indexnow_submit.py` (2026-12-10).

Si el envío falla, las URLs no se marcan y se reintentan en la siguiente pasada del día siguiente.
"""
import json
import logging
import os
import re
import sqlite3
import urllib.request
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from backend.api.indexnow import INDEXNOW_KEY

logger = logging.getLogger(__name__)

HOST = os.environ.get("CANONICAL_HOST", "evemarket-analyzer.online")
ENDPOINT = "https://api.indexnow.org/indexnow"
BATCH = 10000          # límite del protocolo por petición
MIN_INTERVAL = timedelta(hours=23)
UA = "EveMarketIndexNow/1.0"  # Cloudflare rechaza el User-Agent por defecto de urllib

SCHEMA = """
CREATE TABLE IF NOT EXISTS indexnow_url (
    url          TEXT PRIMARY KEY,
    submitted_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS indexnow_run (
    id         INTEGER PRIMARY KEY CHECK (id = 1),
    last_run_at TEXT NOT NULL
);
"""


def sitemap_urls() -> list[str]:
    """Las <loc> del sitemap, generado por la misma función que sirve /sitemap.xml (misma lista exacta)."""
    from backend.api.pages import sitemap  # lazy: solo el job lo necesita
    xml = sitemap().body.decode("utf-8")
    return list(dict.fromkeys(re.findall(r"<loc>([^<]+)</loc>", xml)))


def post_batch(urls: list[str]) -> int:
    """Envía un lote a IndexNow; devuelve el código HTTP."""
    payload = {"host": HOST, "key": INDEXNOW_KEY, "keyLocation": f"https://{HOST}/{INDEXNOW_KEY}.txt",
               "urlList": urls}
    req = urllib.request.Request(
        ENDPOINT, data=json.dumps(payload).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json; charset=utf-8", "User-Agent": UA},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.status


def run_indexnow(db_path: str, *, now: datetime | None = None,
                 urls_fn: Callable[[], list[str]] = sitemap_urls,
                 post_fn: Callable[[list[str]], int] = post_batch) -> dict:
    """Envía las URLs nuevas si pasó un día desde la última pasada. Devuelve un resumen para el log."""
    now = now or datetime.now(timezone.utc)
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        conn.executescript(SCHEMA)
        row = conn.execute("SELECT last_run_at FROM indexnow_run WHERE id = 1").fetchone()
        if row and now - datetime.fromisoformat(row[0]) < MIN_INTERVAL:
            return {"skipped": True}
        known = {r[0] for r in conn.execute("SELECT url FROM indexnow_url")}
    finally:
        conn.close()

    urls = urls_fn()
    stamp = now.isoformat()
    baseline = not known
    new = [] if baseline else [u for u in urls if u not in known]
    sent: list[str] = []
    failed = 0
    for i in range(0, len(new), BATCH):
        batch = new[i:i + BATCH]
        try:
            status = post_fn(batch)
        except Exception as exc:  # red, HTTP 4xx/5xx: se reintenta otro día
            logger.warning("IndexNow: fallo al enviar %d URLs (%s); se reintenta mañana", len(batch), exc)
            failed += len(batch)
            continue
        if status in (200, 202):
            sent += batch
        else:
            logger.warning("IndexNow respondió HTTP %s para %d URLs; se reintenta mañana", status, len(batch))
            failed += len(batch)

    conn = sqlite3.connect(db_path, timeout=30)
    try:
        with conn:
            marked = urls if baseline else sent
            conn.executemany("INSERT OR IGNORE INTO indexnow_url (url, submitted_at) VALUES (?, ?)",
                             [(u, stamp) for u in marked])
            conn.execute("INSERT INTO indexnow_run (id, last_run_at) VALUES (1, ?) "
                         "ON CONFLICT(id) DO UPDATE SET last_run_at = excluded.last_run_at", (stamp,))
    finally:
        conn.close()
    result = {"skipped": False, "baseline": len(urls) if baseline else 0, "new": len(new),
              "sent": len(sent), "failed": failed}
    logger.info("IndexNow: %s", result)
    return result
