"""Tasas de comisión del módulo de arbitraje, salidas del mismo motor de comisiones (finance/fees.py) que el resto.

Sales tax: depende de Accounting. Broker fee: de Broker Relations y de los standings con el dueño de la estación de
DESTINO y su facción (por eso va por estación). Las compras instantáneas no pagan broker fee.

Broker fee por estación: si la estación tiene ``broker_fee_override`` (tabla arbitrage_stations), se usa ese valor en
lugar del calculado (estructuras de jugadores, cuyo dueño fija la comisión, o un NPC que el administrador quiera fijar).
"""
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal

from finance.fees import Profile, Venue, broker_fee_rate, sales_tax_rate
from finance.hubs import HUBS
from finance.rules import DEFAULT_RULES


@dataclass(frozen=True)
class ArbitrageFees:
    sales_tax: float
    broker_fee: dict[int, float]          # station_id de destino → broker fee

    def broker_for(self, station_id: int) -> float:
        return self.broker_fee[station_id]

    def key(self) -> tuple:
        """Clave estable para cachear resultados calculados con estas tasas."""
        return (round(self.sales_tax, 6), tuple(sorted((s, round(b, 6)) for s, b in self.broker_fee.items())))


def _rate(value: Decimal) -> float:
    return float(value.quantize(Decimal("0.000001")))


HUB_STATIONS = tuple(hub.station_id for hub in HUBS)


def fees_for(profiles: Mapping[int, Profile], overrides: Mapping[int, float] | None = None) -> ArbitrageFees:
    """Tasas con un perfil por estación de destino (los standings cambian de una estación a otra; las skills no)."""
    overrides = overrides or {}
    any_profile = next(iter(profiles.values()))
    return ArbitrageFees(
        sales_tax=_rate(sales_tax_rate(any_profile)),
        broker_fee={
            station: float(overrides[station]) if station in overrides else _rate(broker_fee_rate(p, Venue("NPC")))
            for station, p in profiles.items()
        },
    )


def fees_from_skills(accounting: int, broker_relations: int, stations: Iterable[int] = HUB_STATIONS,
                     overrides: Mapping[int, float] | None = None) -> ArbitrageFees:
    """Jugador sin sesión: las dos skills que escribe a mano, standings 0."""
    profile = Profile(broker_relations=broker_relations, accounting=accounting)
    profile.validate()
    return fees_for({station: profile for station in stations}, overrides)


def lowest_fees(stations: Iterable[int] = HUB_STATIONS, overrides: Mapping[int, float] | None = None) -> ArbitrageFees:
    """Las tasas más bajas posibles (Accounting V, Broker Relations V, standings 10): el job calcula los candidatos con
    ellas, así ninguna oportunidad que exista para algún jugador queda fuera de la tabla. Con override, ese valor."""
    top = DEFAULT_RULES.max_skill_level
    best = Profile(broker_relations=top, accounting=top, faction_standing=DEFAULT_RULES.max_standing,
                   corp_standing=DEFAULT_RULES.max_standing)
    return fees_for({station: best for station in stations}, overrides)
