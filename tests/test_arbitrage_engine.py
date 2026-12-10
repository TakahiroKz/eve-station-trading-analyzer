"""Motor de arbitraje (analytics/arbitrage.py): los casos de la especificación, ticks y bordes del cruce de libros."""
import pytest

from analytics.arbitrage import (
    Order, match_instant, match_order, max_order_units, price_tick, undercut_price,
)

TAX = 0.08


# --- Casos de la especificación (sales tax 8 %, sin broker en compras instantáneas) ---

def test_case_1_instant_162_units():
    result = match_instant([Order(599_000, 162)], [Order(957_300, 1000)], capital=1e12, sales_tax=TAX)
    assert result.units == 162
    assert result.taxes == 12_406_608
    assert result.net_profit == 45_637_992
    assert result.investment == 97_038_000


def test_case_2_instant_one_expensive_unit():
    result = match_instant([Order(110_000_000, 1)], [Order(141_500_000, 5)], capital=1e12, sales_tax=TAX)
    assert result.units == 1
    assert result.taxes == 11_320_000
    assert result.net_profit == 20_180_000


def test_case_3_a_buy_level_whose_min_volume_exceeds_the_quantity_is_skipped():
    sells = [Order(100, 10)]
    buys = [Order(200, 50, min_volume=20), Order(150, 50)]     # el mejor nivel pide al menos 20 y solo hay 10
    result = match_instant(sells, buys, capital=1e12, sales_tax=TAX)
    assert result.units == 10
    assert [t.sell_price for t in result.tranches] == [150]


def test_case_4_capital_short_of_the_first_level_buys_only_part():
    result = match_instant([Order(1_000, 100)], [Order(2_000, 100)], capital=25_500, sales_tax=TAX)
    assert result.units == 25
    assert result.investment == 25_000


def test_case_5_order_mode_never_exceeds_the_daily_volume_share():
    daily = 1_000
    cap = max_order_units(daily, 0.25)
    result = match_order([Order(10, 10_000)], target_price=20, capital=1e12, sales_tax=TAX, broker_fee=0.03,
                         max_units=cap)
    assert cap == 250
    assert result.units == 250 <= 0.25 * daily


# --- Cruce de libros ---

def test_walks_several_levels_and_stops_when_the_margin_runs_out():
    sells = [Order(100, 5), Order(110, 5), Order(200, 5)]
    buys = [Order(150, 3), Order(140, 20)]
    result = match_instant(sells, buys, capital=1e12, sales_tax=TAX)
    # 3 a 150, luego 2 + 5 a 140; las de 200 ya no dejan ganancia
    assert [(t.units, t.buy_price, t.sell_price) for t in result.tranches] == [(3, 100, 150), (2, 100, 140), (5, 110, 140)]
    assert result.units == 10
    assert result.net_profit == pytest.approx(sum(t.profit for t in result.tranches))


def test_no_profit_means_no_units():
    result = match_instant([Order(100, 5)], [Order(105, 5)], capital=1e12, sales_tax=TAX)   # 105·0,92 < 100
    assert result.units == 0 and result.net_profit == 0


def test_input_order_does_not_matter():
    a = match_instant([Order(110, 5), Order(100, 5)], [Order(140, 20), Order(150, 3)], 1e12, TAX)
    b = match_instant([Order(100, 5), Order(110, 5)], [Order(150, 3), Order(140, 20)], 1e12, TAX)
    assert a == b


def test_order_mode_uses_tax_plus_broker_and_stops_at_the_margin():
    sells = [Order(80, 10), Order(95, 10)]
    result = match_order(sells, target_price=100, capital=1e12, sales_tax=0.05, broker_fee=0.03, max_units=1_000)
    # neto por unidad 92: compra a 80 sí, a 95 no
    assert result.units == 10
    assert result.taxes == pytest.approx(10 * 100 * 0.08)
    assert result.net_profit == pytest.approx(10 * (92 - 80))


def test_order_mode_without_volume_has_no_units():
    assert max_order_units(0, 0.25) == 0
    assert max_order_units(None, 0.25) == 0


# --- Ticks de EVE (4 cifras significativas) ---

@pytest.mark.parametrize("price, tick", [(5.0, 0.01), (12.34, 0.01), (123.4, 0.1), (1_234, 1), (957_300, 100),
                                         (110_000_000, 100_000), (0.5, 0.01)])
def test_price_tick(price, tick):
    assert price_tick(price) == tick


@pytest.mark.parametrize("best, target", [(957_300, 957_200), (1_000, 999.9), (100, 99.99), (1_234.56, 1_233),
                                          (10_000_000, 9_999_000), (0.02, 0.01)])
def test_undercut_is_one_tick_below_with_four_significant_digits(best, target):
    assert undercut_price(best) == target


def test_no_undercut_below_the_minimum_price():
    assert undercut_price(0.01) is None
