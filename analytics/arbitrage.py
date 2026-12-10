"""Arbitraje entre hubs: comprar en la estación de origen y vender en la de destino (funciones puras, sin E/S).

Dos modos:
- ``instant_instant``: se compra a las órdenes de venta del origen y se vende a las órdenes de compra del destino.
  Cruce de libros nivel por nivel; solo paga sales tax en la venta (no hay broker fee al ejecutar órdenes existentes).
- ``instant_order``: la compra es igual; la venta es con una orden propia en el destino, un tick por debajo de la
  mejor venta de esa estación. Paga sales tax + broker fee, y las unidades se limitan a una fracción del volumen
  diario del destino (``max_daily_share``).

Los libros son SOLO de la estación del hub (location_id), nunca de la región: una orden en otro sistema no se puede
ejecutar desde el hub y daría falsas oportunidades. Limitación conocida: no se modela el alcance (range) de las
órdenes de compra de otras estaciones que sí aceptarían ventas en el hub (subestima el modo A, nunca lo infla).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from decimal import ROUND_FLOOR, Decimal
from functools import lru_cache

MODE_INSTANT = "instant_instant"
MODE_ORDER = "instant_order"
MODES = (MODE_INSTANT, MODE_ORDER)

MIN_PRICE = Decimal("0.01")


@dataclass(frozen=True, slots=True)
class Order:
    price: float
    volume: int
    min_volume: int = 1


@dataclass(frozen=True)
class Tranche:
    """Un tramo del cruce: ``units`` compradas a ``buy_price`` y vendidas a ``sell_price``."""
    units: int
    buy_price: float
    sell_price: float
    investment: float
    taxes: float
    profit: float


@dataclass
class Result:
    units: int = 0
    investment: float = 0.0
    revenue: float = 0.0          # ingreso bruto de la venta (antes de impuestos)
    taxes: float = 0.0
    net_profit: float = 0.0
    tranches: list[Tranche] = field(default_factory=list)

    @property
    def avg_buy(self) -> float:
        return self.investment / self.units if self.units else 0.0

    @property
    def avg_sell(self) -> float:
        return self.revenue / self.units if self.units else 0.0

    @property
    def roi(self) -> float:
        return self.net_profit / self.investment if self.investment else 0.0

    def add(self, units: int, buy: float, sell: float, tax_rate: float) -> None:
        investment = units * buy
        revenue = units * sell
        taxes = revenue * tax_rate
        profit = revenue - taxes - investment
        self.units += units
        self.investment += investment
        self.revenue += revenue
        self.taxes += taxes
        self.net_profit += profit
        self.tranches.append(Tranche(units, buy, sell, _money(investment), _money(taxes), _money(profit)))

    def rounded(self) -> Result:
        """Montos a centavos (los float de las multiplicaciones arrastran ruido binario)."""
        return Result(self.units, _money(self.investment), _money(self.revenue), _money(self.taxes),
                      _money(self.net_profit), self.tranches)


def _money(value: float) -> float:
    return round(value, 2)


def _tick(price: Decimal) -> Decimal:
    """Paso de precio válido en EVE: 4 cifras significativas (10^(exponente − 3)), mínimo 0,01 ISK."""
    if price <= 0:
        return MIN_PRICE
    exponent = price.adjusted()                    # posición de la primera cifra significativa
    return max(Decimal(1).scaleb(exponent - 3), MIN_PRICE)


def price_tick(price: float) -> float:
    return float(_tick(Decimal(str(price))))


@lru_cache(maxsize=65536)
def undercut_price(best_sell: float) -> float | None:
    """El precio más alto con 4 cifras significativas que queda por debajo de ``best_sell`` (la mejor venta del
    destino menos un tick). Al cruzar una potencia de 10 el tick se achica: 1.000 → 999,9. None si no hay hueco."""
    price = Decimal(str(best_sell))
    if price <= MIN_PRICE:
        return None
    candidate = price - _tick(price)
    step = _tick(candidate)
    candidate = price - step if step < _tick(price) else candidate
    candidate = (candidate / step).to_integral_value(rounding=ROUND_FLOOR) * step
    return float(candidate) if candidate >= MIN_PRICE else None


def match_instant(sells: list[Order], buys: list[Order], capital: float, sales_tax: float) -> Result:
    """Modo A. ``sells``: órdenes de venta del origen; ``buys``: órdenes de compra del destino (en cualquier orden).

    En cada paso se toma q = min(lo que queda en el nivel de venta, lo que queda en el nivel de compra, lo que alcanza
    el capital). Un nivel de compra cuyo ``min_volume`` es mayor que q no se puede usar y se salta. Se corta cuando la
    ganancia por unidad deja de ser positiva o se acaba el capital."""
    asks = sorted(sells, key=lambda o: o.price)
    bids = sorted(buys, key=lambda o: -o.price)
    result = Result()
    i = j = 0
    ask_left = asks[0].volume if asks else 0
    bid_left = bids[0].volume if bids else 0
    cash = capital
    while i < len(asks) and j < len(bids):
        ask, bid = asks[i], bids[j]
        if bid.price * (1 - sales_tax) - ask.price <= 0:
            break
        affordable = math.floor(cash / ask.price) if ask.price > 0 else 0
        if affordable <= 0:
            break
        q = min(ask_left, bid_left, affordable)
        if q < bid.min_volume:
            j += 1                                      # este nivel de compra no acepta una venta tan chica
            bid_left = bids[j].volume if j < len(bids) else 0
            continue
        result.add(q, ask.price, bid.price, sales_tax)
        cash -= q * ask.price
        ask_left -= q
        bid_left -= q
        if ask_left == 0:
            i += 1
            ask_left = asks[i].volume if i < len(asks) else 0
        if bid_left == 0:
            j += 1
            bid_left = bids[j].volume if j < len(bids) else 0
    return result.rounded()


def match_order(sells: list[Order], target_price: float, capital: float, sales_tax: float, broker_fee: float,
                max_units: int) -> Result:
    """Modo B. Compra como el modo A y vende todo a ``target_price`` con una orden propia (sales tax + broker fee).

    ``max_units`` es el tope por volumen diario del destino (lo calcula quien llama: fracción × volumen diario)."""
    fee = sales_tax + broker_fee
    net_unit = target_price * (1 - fee)
    result = Result()
    cash = capital
    left = max_units
    for ask in sorted(sells, key=lambda o: o.price):
        if left <= 0 or net_unit - ask.price <= 0:
            break
        affordable = math.floor(cash / ask.price) if ask.price > 0 else 0
        q = min(ask.volume, affordable, left)
        if q <= 0:
            break
        result.add(q, ask.price, target_price, fee)
        cash -= q * ask.price
        left -= q
    return result.rounded()


def max_order_units(daily_volume: float | None, share: float) -> int:
    """Tope de unidades del modo B: ``share`` del volumen diario real del destino (0 si no hay volumen)."""
    if not daily_volume or daily_volume <= 0 or share <= 0:
        return 0
    return math.floor(daily_volume * share)
