"""Tariffs taken over from another meter (another entry). Pure Python.

A copy, no link: afterwards both tariffs are changed on their own.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from copy import deepcopy
from typing import Any

from .const import (
    CONF_BASE_PERIOD,
    CONF_BASE_PRICE,
    CONF_BONUS,
    CONF_BONUS_DATE,
    CONF_CHANGES,
    CONF_CREDIT,
    CONF_CURRENT,
    CONF_FROM,
    CONF_KEY,
)

# Amounts of a contract, not of a kWh: with both meters on one contract they
# would count twice.
_ONCE_PER_CONTRACT = (CONF_BONUS, CONF_BONUS_DATE, CONF_CREDIT)
# What is left of a price change that only changed those amounts.
_NO_PRICE = {CONF_FROM, CONF_BASE_PRICE, CONF_BASE_PERIOD}


def copied_tariff(
    data: Mapping[str, Any], *, contract_costs: bool, current: bool
) -> dict[str, Any]:
    """The stored data of a tariff for another entry, price changes and
    Modul 3 included.

    Without `contract_costs` the base price, the bonuses and the credit per
    year stay behind, also those of the price changes. `current`: whether it
    may be the current tariff there (only one is). The key belongs to the
    entities of the original.
    """
    copy = deepcopy(dict(data))
    copy.pop(CONF_KEY, None)
    copy[CONF_CURRENT] = current and bool(copy.get(CONF_CURRENT))
    if contract_costs:
        return copy
    _strip(copy)
    copy[CONF_BASE_PRICE] = 0.0
    if changes := copy.pop(CONF_CHANGES, None):
        for change in changes:
            _strip(change)
        if changes := [c for c in changes if c.keys() - _NO_PRICE]:
            copy[CONF_CHANGES] = changes
    return copy


def _strip(state: dict[str, Any]) -> None:
    for key in _ONCE_PER_CONTRACT:
        state.pop(key, None)
    if CONF_BASE_PRICE in state:
        state[CONF_BASE_PRICE] = 0.0


def free_title(title: str, source: str, taken: Iterable[str]) -> str:
    """The name of a copied tariff: as it was, else with the name of the
    meter it comes from, else numbered."""
    used = {name.casefold() for name in taken}
    named = f"{title} ({source})"
    candidate, number = title, 1
    while candidate.casefold() in used:
        candidate = named if number == 1 else f"{named} {number}"
        number += 1
    return candidate
