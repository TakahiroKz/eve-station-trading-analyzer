"""Los enlaces del Screener a las fichas (frontend/app/src/itemLinks.ts) usan el mismo slug que el backend:
si no coincidieran, cada enlace costaría una redirección 301 al rastreador."""
import re
from pathlib import Path

from backend.api.pages import item_path, slugify

TS = (Path(__file__).resolve().parents[1] / "frontend/app/src/itemLinks.ts").read_text(encoding="utf-8")


def ts_slug(name: str) -> str:
    """Reproduce itemSlug() leyendo sus expresiones del propio archivo TypeScript."""
    body = re.search(r"export function itemSlug\(name: string\): string \{\s*return (.+?);\s*\}", TS, re.S).group(1)
    first, second = re.findall(r"\.replace\(/(.+?)/g, \"(.*?)\"\)", body)
    slug = re.sub(first[0], first[1], name.lower())
    return re.sub(second[0], second[1], slug) or "item"


def test_the_frontend_slug_matches_the_backend():
    for name in ("Tritanium", "Caldari Navy Antimatter Charge M", "Serpentis 3D Scanner Gamut",
                 "'Augmented' Hammerhead", "Capital Trimark Armor Pump I", "  --Odd__Name!!  ", "???"):
        assert ts_slug(name) == slugify(name), name


def test_the_frontend_path_matches_the_backend():
    assert "`/items/${typeId}-${itemSlug(name)}`" in TS
    assert item_path(34, "Tritanium") == "/items/34-tritanium"


def test_only_indexable_statuses_are_followed():
    from backend.api.pages import INDEXABLE_STATUSES
    statuses = set(re.search(r"const INDEXABLE = new Set\(\[(.+?)\]\)", TS).group(1).replace('"', "").split(", "))
    assert statuses == set(INDEXABLE_STATUSES)


def test_the_frontend_trade_threshold_matches_the_backend():
    from backend.api.pages import INDEXABLE_MIN_TRADES
    assert float(re.search(r"const INDEXABLE_MIN_TRADES = ([\d.]+);", TS).group(1)) == INDEXABLE_MIN_TRADES
