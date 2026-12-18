"""Fichas de ítem por mercado (SEO, fase 2): `/amarr/items/{id}-{slug}` y el índice `/amarr/items`.

Hasta ahora solo Jita tenía fichas (`/items/...`); Amarr, Dodixie, Rens y Hek solo aparecían en la
tabla de los 5 hubs de la ficha de Jita y en su portada. Cada mercado distinto de Jita tiene ahora
una ficha por ítem, con los datos propios de ese mercado (precios, ROI, spread, operaciones al día,
órdenes activas, tendencia) y la comparación con Jita.

Para no publicar miles de páginas casi iguales, el sitemap, el índice y los enlaces internos solo
incluyen los `MARKET_ITEMS_LIMIT` ítems más operados de cada mercado (media de operaciones al día de
7 días, que se mueve despacio). El resto de fichas existe y responde 200 con `index` (la misma regla
que el resto del sitio: nada de `noindex` que dependa de algo que cambia cada ciclo, ver `pages.py`),
pero no se enlaza. Un ítem sin fila en ese mercado redirige a su ficha de Jita, o da 404 si no existe.

`/jita/items/...` redirige a `/items/...`: Jita ya tiene sus fichas y no se duplican. Las fichas
son en inglés, como las de Jita.
"""
import os
import re
import time

from fastapi import APIRouter
from fastapi.responses import HTMLResponse, RedirectResponse

from backend.api.deps import _db
from backend.api.pages import (
    BASE_URL, _book_sentence, _e, _hubs_section, _html, _isk, _json_ld, _not_found, _page, _pct, _trim,
    is_fresh, item_facts, item_path, slugify,
)
from storage.db import DEFAULT_MARKET, MARKETS_SEED

router = APIRouter()

MARKET_ITEMS_LIMIT = 400   # fichas por mercado en el sitemap, el índice y los enlaces
RELATED_LIMIT = 8
TOP_CACHE_SECONDS = 600    # la lista se basa en medias de 7 días: 10 min de caché no cambian nada
TITLE_MAX = 60
REGION_NAMES = {
    "jita": "The Forge", "amarr": "Domain", "dodixie": "Sinq Laison", "rens": "Heimatar", "hek": "Metropolis",
}
OTHER_MARKETS = tuple(seed[0] for seed in MARKETS_SEED if seed[0] != DEFAULT_MARKET)

_top_cache: dict[tuple[str, str], tuple[float, list]] = {}


def market_item_path(market_id: str, type_id: int, name: str) -> str:
    return f"/{market_id}/items/{type_id}-{slugify(name)}"


def market_top_items(conn, market_id: str) -> list:
    """Los ítems más operados del mercado (operaciones al día, media de 7 días), con su categoría.
    En caché unos minutos: el sitemap, el índice y cada ficha de Jita la consultan."""
    key = (os.environ.get("DB_PATH", ""), market_id)
    cached = _top_cache.get(key)
    if cached and cached[0] > time.monotonic():
        return cached[1]
    rows = conn.execute(
        "SELECT s.type_id, i.name, s.roi, s.best_buy, s.best_sell, s.avg_daily_order_count_7d AS trades, "
        "s.last_evaluated_at, COALESCE(c.category_name, 'Other') AS category, c.category_id "
        "FROM item_status s JOIN item_type i ON i.type_id = s.type_id "
        "LEFT JOIN item_category c ON c.type_id = s.type_id "
        "WHERE s.market_id = ? AND s.avg_daily_order_count_7d > 0 "
        "ORDER BY s.avg_daily_order_count_7d DESC, s.type_id LIMIT ?",
        (market_id, MARKET_ITEMS_LIMIT),
    ).fetchall()
    _top_cache[key] = (time.monotonic() + TOP_CACHE_SECONDS, rows)
    return rows


def _enabled_markets(conn) -> set[str]:
    return {r[0] for r in conn.execute("SELECT market_id FROM market WHERE enabled = 1")}


def hub_item_links(conn, type_id: int, name: str) -> dict[str, str]:
    """Para la tabla de los 5 hubs de una ficha: los mercados activos en cuyo top está el ítem
    apuntan a su ficha en ese mercado."""
    enabled = _enabled_markets(conn)
    return {
        market_id: market_item_path(market_id, type_id, name)
        for market_id in OTHER_MARKETS
        if market_id in enabled and any(r["type_id"] == type_id for r in market_top_items(conn, market_id))
    }


def market_item_title(name: str, market: str) -> str:
    for title in (f"{name} price and ROI in {market} | EveMarket",
                  f"{name} price in {market} | EveMarket",
                  f"{name} in {market} | EveMarket"):
        if len(title) <= TITLE_MAX:
            return title
    return f"{name} | {market}"


def _jita_sentence(name: str, market: str, here, jita) -> str:
    """Compara el precio de venta del mercado con el de Jita, si los dos están frescos."""
    if jita is None or jita["status"] is None or not is_fresh(jita["last_evaluated_at"]):
        return ""
    if not (here["best_sell"] and jita["best_sell"]):
        return ""
    diff = here["best_sell"] / jita["best_sell"] - 1
    if abs(diff) < 0.005:
        return f"The best sell price of {name} in {market} is about the same as in Jita ({_isk(jita['best_sell'])})."
    direction = "higher" if diff > 0 else "lower"
    return (
        f"The best sell price of {name} in {market} is {abs(diff) * 100:.1f}% {direction} than in Jita "
        f"({_isk(jita['best_sell'])})."
    )


def _render_item(market_id: str, item_ref: str):
    match = re.match(r"^(\d+)(?:-.*)?$", item_ref)
    if not match:
        return _not_found()
    type_id = int(match.group(1))

    conn = _db()
    try:
        market = conn.execute(
            "SELECT market_id, name FROM market WHERE market_id = ? AND enabled = 1", (market_id,),
        ).fetchone()
        if market is None:
            return _not_found()
        row = conn.execute(
            "SELECT s.*, i.name, c.category_id, c.category_name, c.group_name "
            "FROM item_status s JOIN item_type i ON i.type_id = s.type_id "
            "LEFT JOIN item_category c ON c.type_id = s.type_id WHERE s.market_id = ? AND s.type_id = ?",
            (market_id, type_id),
        ).fetchone()
        if row is None:
            jita = conn.execute(
                "SELECT i.name FROM item_status s JOIN item_type i ON i.type_id = s.type_id "
                "WHERE s.market_id = ? AND s.type_id = ?", (DEFAULT_MARKET, type_id),
            ).fetchone()
            if jita is None:
                return _not_found()
            return RedirectResponse(item_path(type_id, jita["name"]), status_code=301)
        snapshot = conn.execute(
            "SELECT buy_order_count, sell_order_count FROM market_snapshot WHERE market_id = ? AND type_id = ? "
            "ORDER BY captured_at DESC LIMIT 1", (market_id, type_id),
        ).fetchone()
        hubs = conn.execute(
            "SELECT m.market_id, m.name, s.status, s.roi, s.best_buy, s.best_sell, "
            "s.avg_daily_order_count_7d AS trades, s.price_trend, s.price_trend_label, s.last_evaluated_at "
            "FROM market m LEFT JOIN item_status s ON s.market_id = m.market_id AND s.type_id = ? "
            "WHERE m.enabled = 1 ORDER BY m.sort_order, m.market_id",
            (type_id,),
        ).fetchall()
        top = market_top_items(conn, market_id)
        links = hub_item_links(conn, type_id, row["name"])
    finally:
        conn.close()

    canonical_path = market_item_path(market_id, type_id, row["name"])
    if f"/{market_id}/items/{item_ref}" != canonical_path:
        return RedirectResponse(canonical_path, status_code=301)

    name = row["name"]
    market_name = market["name"]
    region = REGION_NAMES.get(market_id, market_name)
    facts = item_facts(row, snapshot)
    trades = facts["trades"]
    rank = next((i + 1 for i, r in enumerate(top) if r["type_id"] == type_id), None)
    jita_hub = next((h for h in hubs if h["market_id"] == DEFAULT_MARKET), None)
    has_jita_page = jita_hub is not None and jita_hub["status"] is not None
    if has_jita_page:
        links[DEFAULT_MARKET] = item_path(type_id, name)

    hubs_html, hubs_sentence = _hubs_section(name, hubs, links)
    rank_sentence = (
        f"It is the #{rank} most traded item in {market_name} over the last 7 days." if rank else ""
    )
    sentences = " ".join(s for s in (
        _book_sentence(row["best_buy"], row["best_sell"]), rank_sentence,
        _jita_sentence(name, market_name, row, jita_hub), hubs_sentence,
    ) if s)
    summary = (
        f"{_e(name)} is currently classified as <strong>{_e(facts['status_label'])}</strong> for station "
        f"trading in {_e(market_name)} ({_e(region)}): {_e(facts['blurb'])} {_e(sentences)}"
    )
    category_line = ""
    if row["category_name"]:
        group = f" · Group: {_e(row['group_name'])}" if row["group_name"] else ""
        category_line = f'<p class="muted">Category: {_e(row["category_name"])}{group}</p>'
    related = [
        r for r in top
        if row["category_id"] is not None and r["category_id"] == row["category_id"] and r["type_id"] != type_id
    ][:RELATED_LIMIT]
    related_html = ""
    if related:
        cards = "".join(
            f'<li><a class="card" href="{_e(market_item_path(market_id, r["type_id"], r["name"]))}">'
            f'<span>{_e(r["name"])}</span></a></li>'
            for r in related
        )
        related_html = (
            f'<div class="cat-head" style="margin-top:28px"><h2>More {_e(row["category_name"])} items '
            f'in {_e(market_name)}</h2></div><ul class="grid">{cards}</ul>'
        )
    index_path = f"/{market_id}/items"
    crumbs = (
        '<nav class="crumbs" aria-label="Breadcrumb"><a href="/">Screener</a><span>/</span>'
        f'<a href="/{_e(market_id)}/">{_e(market_name)}</a><span>/</span>'
        f'<a href="{_e(index_path)}">Items</a><span>/</span><span>{_e(name)}</span></nav>'
    )
    roi_class, roi_value = facts["roi_class"], facts["roi_value"]
    kpis = (
        '<div class="kpis">'
        f'<div class="kpi"><span>ROI</span><strong class="{roi_class}">{_e(_pct(roi_value))}</strong></div>'
        f'<div class="kpi"><span>Buy → sell</span><strong>{_e(_isk(row["best_buy"]))} → '
        f'{_e(_isk(row["best_sell"]))}</strong></div>'
        f'<div class="kpi"><span>Trades per day (7d)</span>'
        f'<strong>{_e(f"{trades:.1f}" if trades is not None else "—")}</strong></div></div>'
    )
    jita_link = (
        f' Compare with <a href="{_e(item_path(type_id, name))}">{_e(name)} in Jita</a>.' if has_jita_page else ""
    )
    body = (
        f"{crumbs}<h1>{_e(name)} in {_e(market_name)} — station trading price and ROI</h1>"
        f'<p class="lede">{summary}</p>{category_line}'
        f"<h2>In {_e(market_name)} ({_e(region)})</h2>{kpis}<table>{facts['table']}</table>"
        f"{facts['evaluated_html']}{hubs_html}"
        f'<p>See <a href="/{_e(market_id)}/">station trading in {_e(market_name)}</a> and '
        f'<a href="{_e(index_path)}">the most traded items in {_e(market_name)}</a>.{jita_link} '
        f'To filter every item live, open the <a href="/?market={_e(market_id)}">interactive Screener</a>.</p>'
        f"{related_html}"
    )
    title = market_item_title(name, market_name)
    description = _trim(
        f"{name} in {market_name} (EVE Online): {facts['status_label']}, buy {_isk(row['best_buy'])}, sell "
        f"{_isk(row['best_sell'])}, ROI {_pct(roi_value)}, "
        f"{f'{trades:.1f}' if trades is not None else '—'} trades per day. Compared with Jita and the other hubs.",
        158,
    )
    ld = _json_ld(
        f"{name} in {market_name} — station trading price and ROI", canonical_path,
        [("Screener", "/"), (market_name, f"/{market_id}/"), ("Items", index_path), (name, canonical_path)],
        name,
    )
    return _html(_page(title, description, canonical_path, body, "index, follow", ld))


def _render_index(market_id: str) -> HTMLResponse:
    conn = _db()
    try:
        market = conn.execute(
            "SELECT market_id, name FROM market WHERE market_id = ? AND enabled = 1", (market_id,),
        ).fetchone()
        if market is None:
            return _not_found()
        top = market_top_items(conn, market_id)
    finally:
        conn.close()

    market_name = market["name"]
    region = REGION_NAMES.get(market_id, market_name)
    by_category: dict[str, list] = {}
    for row in top:
        by_category.setdefault(row["category"], []).append(row)
    sections, jump = [], []
    for category in sorted(by_category):
        anchor = f"cat-{slugify(category)}"
        cards = "".join(
            f'<li><a class="card" data-n="{_e(r["name"].lower())}" '
            f'href="{_e(market_item_path(market_id, r["type_id"], r["name"]))}"><span>{_e(r["name"])}</span>'
            f'<span class="roi">{r["trades"]:,.0f}/day</span></a></li>'
            for r in by_category[category]
        )
        count = len(by_category[category])
        jump.append(f'<li><a href="#{anchor}">{_e(category)} · {count}</a></li>')
        sections.append(
            f'<section class="cat" id="{anchor}"><div class="cat-head"><h2>{_e(category)}</h2>'
            f'<span class="count">{count}</span></div><ul class="grid">{cards}</ul></section>'
        )
    path = f"/{market_id}/items"
    body = (
        '<nav class="crumbs" aria-label="Breadcrumb"><a href="/">Screener</a><span>/</span>'
        f'<a href="/{_e(market_id)}/">{_e(market_name)}</a><span>/</span><span>Items</span></nav>'
        f"<h1>The most traded items in {_e(market_name)} (EVE Online)</h1>"
        f'<p class="lede">The {len(top):,} items with the most trades per day in {_e(market_name)} '
        f"({_e(region)}) over the last 7 days, by category. Each page shows the item's buy and sell price, "
        f"ROI after fees, spread and liquidity in {_e(market_name)}, compared with Jita and the other hubs. "
        f'Data refreshed every 5 minutes from the official ESI API. See also <a href="/{_e(market_id)}/">'
        f"station trading in {_e(market_name)}</a>.</p>"
        '<div class="tools"><input class="search" id="q" type="search" hidden '
        'placeholder="Search an item, e.g. Tritanium" aria-label="Search items" '
        f'autocomplete="off"><ul class="jump" aria-label="Categories">{"".join(jump)}</ul></div>'
        + "".join(sections)
        + '<p class="empty" id="empty" hidden>No items match your search.</p>'
    )
    title = f"Most traded items in {market_name}, EVE Online | EveMarket"
    description = (
        f"The {len(top)} most traded EVE Online items in {market_name} ({region}): price, ROI, spread and "
        "trades per day, compared with Jita, refreshed every 5 minutes."
    )
    ld = _json_ld(title, path, [("Screener", "/"), (market_name, f"/{market_id}/"), ("Items", path)], None)
    return _html(_page(title, description, path, body, "index, follow", ld,
                       '<script src="/items-filter.js" defer></script>\n'))


def sitemap_market_item_urls(url, lastmod) -> list[str]:
    """Entradas del sitemap: el índice y las fichas del top de cada mercado activo distinto de Jita.
    lastmod = último cambio de estado del ítem en ese mercado (igual que las fichas de Jita)."""
    conn = _db()
    try:
        enabled = _enabled_markets(conn)
        entries = []
        for market_id in OTHER_MARKETS:
            if market_id not in enabled:
                continue
            top = market_top_items(conn, market_id)
            if not top:
                continue
            changed = dict(conn.execute(
                "SELECT type_id, MAX(changed_at) FROM item_status_history WHERE market_id = ? GROUP BY type_id",
                (market_id,),
            ).fetchall())
            latest = max((r["last_evaluated_at"] or "" for r in top), default="")
            entries.append(url(f"{BASE_URL}/{market_id}/items", lastmod(latest)))
            entries += [
                url(f"{BASE_URL}{market_item_path(market_id, r['type_id'], r['name'])}",
                    lastmod(changed.get(r["type_id"])))
                for r in top
            ]
    finally:
        conn.close()
    return entries


def _register() -> None:
    """Rutas fijas por mercado (un parámetro `/{market}/items` capturaría `/es/items`...)."""
    for market_id in OTHER_MARKETS:
        def index(market_id: str = market_id) -> HTMLResponse:
            return _render_index(market_id)

        def item(item_ref: str, market_id: str = market_id):
            return _render_item(market_id, item_ref)

        router.add_api_route(f"/{market_id}/items", index, methods=["GET"], response_class=HTMLResponse,
                             include_in_schema=False, name=f"market_items_{market_id}")
        router.add_api_route(f"/{market_id}/items/{{item_ref}}", item, methods=["GET"],
                             response_class=HTMLResponse, include_in_schema=False,
                             name=f"market_item_{market_id}")

    def jita_index() -> RedirectResponse:
        return RedirectResponse("/items", status_code=301)

    def jita_item(item_ref: str):
        match = re.match(r"^(\d+)(?:-.*)?$", item_ref)
        if not match:
            return _not_found()
        return RedirectResponse(f"/items/{item_ref}", status_code=301)

    router.add_api_route(f"/{DEFAULT_MARKET}/items", jita_index, methods=["GET"], include_in_schema=False)
    router.add_api_route(f"/{DEFAULT_MARKET}/items/{{item_ref}}", jita_item, methods=["GET"],
                         include_in_schema=False)


_register()
