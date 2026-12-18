"""SEO fase 2: fichas de ítem por mercado (/amarr/items/{id}-{slug}), su índice y el sitemap."""
import sqlite3

import pytest

from backend.api import market_item_pages
from backend.api.market_item_pages import market_item_title
from tests.conftest import seed_item


def _enable(db_path, market_id):
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE market SET enabled = 1 WHERE market_id = ?", (market_id,))
    conn.commit()
    conn.close()


def _seed(db_path, market_id, type_id, name, trades=100.0, best_sell=4.5, status="POTENCIAL",
          category=None, orders=None):
    conn = sqlite3.connect(db_path)
    conn.execute("INSERT OR IGNORE INTO item_type (type_id, name) VALUES (?, ?)", (type_id, name))
    conn.execute(
        "INSERT INTO item_status (market_id, type_id, status, reason, spread_bruto, evaluacion_spread, "
        "liquidez, roi, best_buy, best_sell, volumen_diario_real, avg_daily_order_count_7d, avg_daily_volume_7d, "
        "last_evaluated_at) VALUES (?, ?, ?, 'ok', 0.1, 'buena', 'alta', 0.2, 4.0, ?, 1000, ?, 5000, datetime('now'))",
        (market_id, type_id, status, best_sell, trades),
    )
    if category:
        conn.execute(
            "INSERT OR IGNORE INTO item_category (type_id, group_id, group_name, category_id, category_name) "
            "VALUES (?, 1, 'Grupo', ?, ?)", (type_id, category[0], category[1]),
        )
    if orders:
        conn.execute(
            "INSERT INTO market_snapshot (market_id, type_id, captured_at, best_buy, best_sell, buy_volume, "
            "sell_volume, buy_order_count, sell_order_count) VALUES (?, ?, datetime('now'), 4.0, ?, 1, 1, ?, ?)",
            (market_id, type_id, best_sell, orders[0], orders[1]),
        )
    conn.commit()
    conn.close()


@pytest.fixture
def amarr(client):
    http, db_path = client
    _enable(db_path, "amarr")
    return http, db_path


def test_market_item_page_shows_that_market_and_compares_with_jita(amarr):
    http, db_path = amarr
    seed_item(db_path, 34, "Tritanium", "POTENCIAL")                 # Jita: best sell 4.5
    _seed(db_path, "amarr", 34, "Tritanium", trades=321, best_sell=5.4, orders=(7, 9))

    response = http.get("/amarr/items/34-tritanium")

    assert response.status_code == 200
    page = response.text
    assert '<link rel="canonical" href="https://evemarket-analyzer.online/amarr/items/34-tritanium">' in page
    assert '<meta name="robots" content="index, follow">' in page
    assert "<h1>Tritanium in Amarr — station trading price and ROI</h1>" in page
    assert "trading in Amarr (Domain)" in page
    assert "#1 most traded item in Amarr" in page
    assert "20.0% higher than in Jita" in page
    assert "<tr><th>Trades per day (7 days)</th><td>321.0</td></tr>" in page
    assert "<tr><th>Active sell orders</th><td>9</td></tr>" in page   # Amarr snapshot, not Jita's
    assert 'href="/items/34-tritanium"' in page                         # Jita page
    assert 'href="/amarr/items"' in page and 'href="/amarr/"' in page
    assert 'href="/?market=amarr"' in page
    assert "<title>Tritanium price and ROI in Amarr | EveMarket</title>" in page
    assert "BreadcrumbList" in page


def test_market_item_outside_the_top_is_still_served_with_index(amarr, monkeypatch):
    # Same rule as the rest of the site: never a noindex that depends on something that moves.
    http, db_path = amarr
    monkeypatch.setattr(market_item_pages, "MARKET_ITEMS_LIMIT", 1)
    _seed(db_path, "amarr", 34, "Tritanium", trades=500)
    _seed(db_path, "amarr", 35, "Pyerite", trades=5)

    page = http.get("/amarr/items/35-pyerite").text

    assert '<meta name="robots" content="index, follow">' in page
    assert "most traded item in Amarr over" not in page   # no rank outside the top list


def test_wrong_slug_redirects_to_the_canonical_market_url(amarr):
    http, db_path = amarr
    _seed(db_path, "amarr", 34, "Tritanium")

    response = http.get("/amarr/items/34-old-name", follow_redirects=False)

    assert response.status_code == 301
    assert response.headers["location"] == "/amarr/items/34-tritanium"


def test_item_without_a_row_in_the_market_goes_to_its_jita_page_or_404(amarr):
    http, db_path = amarr
    seed_item(db_path, 34, "Tritanium", "POTENCIAL")

    jita_only = http.get("/amarr/items/34-tritanium", follow_redirects=False)
    unknown = http.get("/amarr/items/999-nothing")
    garbage = http.get("/amarr/items/not-an-id")

    assert jita_only.status_code == 301 and jita_only.headers["location"] == "/items/34-tritanium"
    assert unknown.status_code == 404 and '<meta name="robots" content="noindex">' in unknown.text
    assert garbage.status_code == 404


def test_inactive_market_item_pages_are_404(client):
    http, db_path = client
    _seed(db_path, "hek", 34, "Tritanium")

    assert http.get("/hek/items/34-tritanium").status_code == 404
    assert http.get("/hek/items").status_code == 404


def test_jita_market_urls_redirect_to_the_existing_jita_pages(client):
    http, _ = client

    item = http.get("/jita/items/34-tritanium", follow_redirects=False)
    index = http.get("/jita/items", follow_redirects=False)

    assert item.status_code == 301 and item.headers["location"] == "/items/34-tritanium"
    assert index.status_code == 301 and index.headers["location"] == "/items"
    assert http.get("/jita/items/%2F%2Fevil.example").status_code == 404


def test_market_index_lists_the_most_traded_items_by_category(amarr, monkeypatch):
    http, db_path = amarr
    monkeypatch.setattr(market_item_pages, "MARKET_ITEMS_LIMIT", 2)
    _seed(db_path, "amarr", 34, "Tritanium", trades=900, category=(4, "Material"))
    _seed(db_path, "amarr", 35, "Pyerite", trades=300, category=(4, "Material"))
    _seed(db_path, "amarr", 36, "Mexallon", trades=10, category=(4, "Material"))
    _seed(db_path, "amarr", 37, "Zydrine", trades=0)

    page = http.get("/amarr/items").text

    assert "<h1>The most traded items in Amarr (EVE Online)</h1>" in page
    assert 'href="/amarr/items/34-tritanium"' in page and 'href="/amarr/items/35-pyerite"' in page
    assert "Mexallon" not in page and "Zydrine" not in page   # beyond the limit / never traded
    assert page.index("Tritanium") < page.index("Pyerite")
    assert '<link rel="canonical" href="https://evemarket-analyzer.online/amarr/items">' in page


def test_related_items_link_within_the_same_market(amarr):
    http, db_path = amarr
    _seed(db_path, "amarr", 34, "Tritanium", trades=900, category=(4, "Material"))
    _seed(db_path, "amarr", 35, "Pyerite", trades=300, category=(4, "Material"))

    page = http.get("/amarr/items/34-tritanium").text

    assert "More Material items in Amarr" in page
    assert 'href="/amarr/items/35-pyerite"' in page


def test_jita_item_page_links_hubs_to_their_market_item_pages(amarr):
    http, db_path = amarr
    seed_item(db_path, 34, "Tritanium", "POTENCIAL")
    _seed(db_path, "amarr", 34, "Tritanium")

    page = http.get("/items/34-tritanium").text

    assert '<a href="/amarr/items/34-tritanium">Amarr</a>' in page


def test_sitemap_lists_the_top_items_of_each_active_market(amarr, monkeypatch):
    http, db_path = amarr
    monkeypatch.setattr(market_item_pages, "MARKET_ITEMS_LIMIT", 1)
    seed_item(db_path, 34, "Tritanium", "POTENCIAL")
    _seed(db_path, "amarr", 34, "Tritanium", trades=900)
    _seed(db_path, "amarr", 35, "Pyerite", trades=5)
    _seed(db_path, "hek", 36, "Mexallon", trades=900)       # hek is not enabled

    xml = http.get("/sitemap.xml").text

    assert "<loc>https://evemarket-analyzer.online/amarr/items</loc>" in xml
    assert "<loc>https://evemarket-analyzer.online/amarr/items/34-tritanium</loc>" in xml
    assert "/amarr/items/35-pyerite" not in xml
    assert "/hek/items" not in xml
    assert "/jita/items" not in xml


def test_market_item_pages_escape_names(amarr):
    http, db_path = amarr
    _seed(db_path, "amarr", 77, '<script>alert(1)</script> & "Co"')

    page = http.get("/amarr/items/77-script-alert-1-script-co").text

    assert "<script>alert(1)</script>" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page


def test_market_item_title_fits_sixty_characters():
    assert market_item_title("Tritanium", "Amarr") == "Tritanium price and ROI in Amarr | EveMarket"
    long_name = "Federation Navy Large Hybrid Turret Ammo Blueprint Copy"
    assert len(market_item_title(long_name, "Dodixie")) <= 60 or market_item_title(long_name, "Dodixie") == (
        f"{long_name} | Dodixie")
