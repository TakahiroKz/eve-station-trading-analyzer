"""El título de una ficha: el nombre del ítem primero, «price» y «EVE Online», sin cortar palabras."""
import pytest

from backend.api.pages import TITLE_MAX, item_title


@pytest.mark.parametrize("name, expected", [
    ("Tritanium", "Tritanium price and ROI in EVE Online | EveMarket"),
    ("Serpentis 3D Scanner Gamut", "Serpentis 3D Scanner Gamut price in EVE Online | EveMarket"),
    ("Caldari Navy Scourge Heavy Assault Missile", "Caldari Navy Scourge Heavy Assault Missile price | EveMarket"),
])
def test_the_longest_variant_that_fits(name, expected):
    assert item_title(name) == expected and len(expected) <= TITLE_MAX


def test_a_very_long_name_is_never_cut():
    name = "Large Clarity Ward Enduring Shield Booster Blueprint Copy Edition"
    assert item_title(name) == f"{name} | EveMarket"
    assert "…" not in item_title(name)
