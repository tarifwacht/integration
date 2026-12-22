"""Suggested values for the setup forms, from what is set up already.

Copies: einspeisewacht/custom_components/einspeisewacht/suggest.py (derived).

Nothing new to fill in: the meter comes from the grid import of the energy
dashboard, the fixed price from the price set there for this meter, the price
sensor from another tariff of the same kind in the entry, the Einspeisewacht
(exchange price), the EPEX Spot integration or, for a total price, again from
the energy dashboard. A suggestion
is only a preset: the field still takes any sensor, and the usual checks run
when the form is sent.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Iterable, Mapping
from typing import Any

from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er

from .const import CONF_KIND, CONF_PRICE_ENTITY, KIND_DYNAMIC_MARKET, KIND_DYNAMIC_TOTAL
from .meter import UNIT_FACTORS

_LOGGER = logging.getLogger(__name__)

EINSPEISEWACHT = "einspeisewacht"
# Key of the Einspeisewacht's exchange price sensor in its entry data.
EINSPEISEWACHT_PRICE = "price_entity"
EPEX_SPOT = "epex_spot"
# EPEX Spot's unique ids are f"{source} {key}" (mampfes/ha_epex_spot 4.1.0,
# commit 2aad1eb: __init__.py L275; keys in sensor.py L54 and L89).
EPEX_KEYS = {KIND_DYNAMIC_MARKET: "MarketPrice", KIND_DYNAMIC_TOTAL: "Total Price"}
# Helpers that hold a price set by hand; a sensor may change any time and is
# suggested for a total-price tariff instead.
PRICE_HELPERS = ("input_number", "number")
# Highest price the form takes (ct/kWh). Above it the dashboard's price was
# probably entered in cents.
MAX_PRICE_CT = 200


def _grid_imports(prefs: Mapping[str, Any] | None) -> list[Mapping[str, Any]]:
    """The grid imports in the energy dashboard's preferences.

    One grid source per connection with `stat_energy_from`; the older format
    with a `flow_from` list is migrated by Home Assistant when it loads the
    preferences (2026.3 and later) and only read to be safe. Both name the
    price of the import alike.
    """
    found: list[Mapping[str, Any]] = []
    for source in (prefs or {}).get("energy_sources") or []:
        if source.get("type") != "grid":
            continue
        found.extend((source["flow_from"] or []) if "flow_from" in source else [source])
    return found


def grid_import_stats(prefs: Mapping[str, Any] | None) -> list[str]:
    """Statistic ids of the grid import in the energy dashboard's preferences."""
    stats = (source.get("stat_energy_from") for source in _grid_imports(prefs))
    return list(dict.fromkeys(stat for stat in stats if stat))


def grid_import_price(
    prefs: Mapping[str, Any] | None, meter: str
) -> tuple[float | None, str | None]:
    """The price the energy dashboard uses for this meter: (number, entity),
    at most one of them set.

    Only for the very meter: another one may be a separate connection with its
    own contract (heat pump). With a cost statistic of its own the dashboard
    ignores the price fields (energy/sensor.py), so they may be outdated.
    """
    for source in _grid_imports(prefs):
        if source.get("stat_energy_from") != meter:
            continue
        if source.get("stat_cost") is not None:
            return None, None
        if entity := source.get("entity_energy_price"):
            return None, entity
        return source.get("number_energy_price"), None
    return None, None


def price_ct(value: Any, unit: str | None = None) -> float | None:
    """A price of the energy dashboard in ct/kWh, None if it cannot be one.

    Read as the dashboard does (energy/sensor.py): in the currency of Home
    Assistant (the caller checks that it is the euro), per the energy unit
    after the slash, per kWh without one.
    """
    try:
        price = float(value)
    except TypeError, ValueError:
        return None
    per = (unit or "").partition("/")[2]
    price = round(price / UNIT_FACTORS.get(per, 1.0) * 100, 3)
    return price if math.isfinite(price) and 0 < price <= MAX_PRICE_CT else None


def epex_price_sensor(entries: Iterable[er.RegistryEntry], kind: str) -> str | None:
    """The EPEX Spot sensor for a dynamic tariff of this kind: the market price
    for "exchange price plus surcharges", the total price for a total-price
    sensor. With several EPEX Spot entries the first by entity id."""
    key = EPEX_KEYS.get(kind)
    if key is None:
        return None
    matches = sorted(
        entry.entity_id
        for entry in entries
        if entry.platform == EPEX_SPOT
        and entry.domain == "sensor"
        and entry.disabled_by is None
        and entry.unique_id.endswith(f" {key}")
    )
    return matches[0] if matches else None


def suggested_price(
    hass: HomeAssistant, kind: str, tariffs: Iterable[Mapping[str, Any]] = ()
) -> str | None:
    """Price sensor to suggest for a new dynamic tariff of this kind.

    First the sensor of another tariff of the same kind in the entry (a second
    exchange tariff mostly differs only in its surcharges), then for the
    exchange price the Einspeisewacht's, then EPEX Spot's.
    """
    for data in tariffs:
        if data.get(CONF_KIND) == kind and (entity := data.get(CONF_PRICE_ENTITY)):
            return entity
    if kind == KIND_DYNAMIC_MARKET:
        for entry in hass.config_entries.async_entries(
            EINSPEISEWACHT, include_ignore=False
        ):
            if entity := entry.data.get(EINSPEISEWACHT_PRICE):
                return entity
    return epex_price_sensor(er.async_get(hass).entities.values(), kind)


async def _async_dashboard_prefs(hass: HomeAssistant) -> Mapping[str, Any] | None:
    """The preferences of the energy dashboard, None without one."""
    if "energy" not in hass.config.components:
        return None
    try:
        # Imported here: without the energy dashboard nothing is suggested,
        # and a change to its internals only loses the suggestion.
        from homeassistant.components.energy.data import async_get_manager

        return (await async_get_manager(hass)).data
    except Exception as err:  # a suggestion must never block the setup
        _LOGGER.debug("No suggestion from the energy dashboard: %s", err)
        return None


async def async_suggested_fixed_price(hass: HomeAssistant, meter: str) -> float | None:
    """The fixed price (ct/kWh) set in the energy dashboard for this meter: a
    number, or a helper holding one, taken over once with its current value."""
    if hass.config.currency != "EUR":
        return None
    number, entity = grid_import_price(await _async_dashboard_prefs(hass), meter)
    if entity is None:
        return price_ct(number)
    state: State | None = hass.states.get(entity)
    if state is None or state.domain not in PRICE_HELPERS:
        return None
    return price_ct(state.state, state.attributes.get(ATTR_UNIT_OF_MEASUREMENT))


async def async_dashboard_price_sensor(hass: HomeAssistant, meter: str) -> str | None:
    """The price sensor set in the energy dashboard for this meter."""
    _, entity = grid_import_price(await _async_dashboard_prefs(hass), meter)
    return entity if entity and entity.startswith("sensor.") else None


async def async_suggested_meter(hass: HomeAssistant, in_use: set[str]) -> str | None:
    """The grid import meter of the energy dashboard, if it is a sensor that no
    Tarifwacht entry reads yet."""
    for stat in grid_import_stats(await _async_dashboard_prefs(hass)):
        if (
            stat.startswith("sensor.")
            and stat not in in_use
            and hass.states.get(stat) is not None
        ):
            return stat
    return None
