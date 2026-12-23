"""Recalculating the statistics with quarter hours that have no price, against
a real (in-memory) recorder: an outage of the price sensor is left out as in
the sensors, prices filled in by the press count once."""

from __future__ import annotations

from typing import Any

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.recorder import Recorder
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.tarifwacht.const import (
    CONF_PRICE_ENTITY,
    CONF_SMARD_FILL,
    DOMAIN,
)
from custom_components.tarifwacht.outdated import issue_id
from custom_components.tarifwacht.smard import INDEX_URL, parse_week, week_url
from tests.conftest import load_fixture

from .conftest import (
    FIXED_SUBENTRY,
    METER,
    METER_ATTRIBUTES,
    PRICE,
    entry_data,
    fixed_tariff,
    price_attributes,
    subentries_data,
)
from .test_lookback import NEW_MARKET, PRICE_UNIT, WEEK_MS, market_subentry
from .test_statistics_recalculate import (
    BASE,
    START,
    at,
    compile_period,
    entity_id,
    press,
    rows,
    tick,
    utc,
    value,
)

GAP = utc(2026, 10, 25, 16, 15)
# kWh in the quarter hours 16:00, 16:15 (the outage) and 16:30 UTC.
BEFORE, MISSED, AFTER = 1 + 1 / 30, 1.0, 29 / 30
MARKET_PRICE = (0.05 + 0.10) * 1.19


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(
    recorder_mock: Recorder, enable_custom_integrations: None
) -> None:
    """The recorder must be set up before `hass` (listed first)."""


async def with_outage(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    *,
    first_price: bool = True,
    smard_fill: bool = False,
) -> MockConfigEntry:
    """3 kWh from 16:00 to 16:45 UTC; the market price sensor (no forecast)
    fails in the quarter hour 16:15, without `first_price` from the start.
    Compiled: the hour 16:00 and the five minutes from 17:35."""
    await hass.config.async_set_time_zone("Europe/Berlin")
    hass.states.async_set(PRICE, "0.04577", price_attributes())
    hass.states.async_set(METER, "1000000", METER_ATTRIBUTES)
    price = "0.05" if first_price else "unavailable"
    hass.states.async_set(NEW_MARKET, price, PRICE_UNIT)
    market: dict[str, Any] = market_subentry()
    market["data"] |= {CONF_PRICE_ENTITY: NEW_MARKET, CONF_SMARD_FILL: smard_fill}
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=METER,
        title="Haus",
        data=entry_data(),
        version=2,
        subentries_data=[*subentries_data(), market],
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    await at(hass, freezer, 16, 14, 30)
    hass.states.async_set(METER, "1001000", METER_ATTRIBUTES)
    hass.states.async_set(NEW_MARKET, "unavailable", PRICE_UNIT)
    await at(hass, freezer, 16, 29, 30)
    hass.states.async_set(METER, "1002000", METER_ATTRIBUTES)
    await at(hass, freezer, 16, 30, 1)
    hass.states.async_set(NEW_MARKET, "0.05", PRICE_UNIT)
    await hass.async_block_till_done()
    tick(hass, entry)
    await at(hass, freezer, 16, 44, 30)
    hass.states.async_set(METER, "1003000", METER_ATTRIBUTES)
    await hass.async_block_till_done()
    for minute in ((16, 45, 1), (17, 0, 1)):
        await at(hass, freezer, *minute)
        tick(hass, entry)
    await at(hass, freezer, 17, 0, 10)
    await compile_period(hass, utc(2026, 10, 25, 16, 55))
    for minute in ((17, 15, 1), (17, 30, 1)):
        await at(hass, freezer, *minute)
        tick(hass, entry)
    await at(hass, freezer, 17, 40, 10)
    await compile_period(hass, utc(2026, 10, 25, 17, 35))
    return entry


async def next_compile(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, entry: MockConfigEntry
) -> None:
    await at(hass, freezer, 17, 45, 1)
    tick(hass, entry)
    await at(hass, freezer, 17, 50, 10)
    await compile_period(hass, utc(2026, 10, 25, 17, 45))


@pytest.mark.freeze_time(START)
async def test_an_outage_is_left_out_as_in_the_sensors(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    entry = await with_outage(hass, freezer)
    subentry = entry.subentries[FIXED_SUBENTRY]
    hass.config_entries.async_update_subentry(
        entry, subentry, data=fixed_tariff(price=40.0)
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    issues = ir.async_get(hass)
    assert issues.async_get_issue(DOMAIN, issue_id(entry.entry_id)) is not None

    # The change made the differences stale, and only those of "Market".
    title, message = await press(hass, entry)
    assert title == "Tarifwacht: statistics recalculated"
    assert "Market (1.0 kWh, from 2026-10-25 17:15)" in message
    assert "because prices are missing" not in message
    assert issues.async_get_issue(DOMAIN, issue_id(entry.entry_id)) is None
    # Nothing stale any more: every sensor from its first row.
    _, message = await press(hass, entry)
    assert "Market (1.0 kWh, from 2026-10-25 17:15)" in message

    priced = BEFORE + AFTER
    dynamic = entry.runtime_data.engine.tariffs["dynamic"].price
    in_all = BEFORE * dynamic(utc(2026, 10, 25, 16)) + AFTER * dynamic(
        utc(2026, 10, 25, 16, 30)
    )
    base = 4 * BASE
    expected = {
        "energy": BEFORE + MISSED + AFTER,
        "fixed_cost": (BEFORE + MISSED + AFTER) * 0.40 + base,
        "dynamic_cost": in_all + MISSED * dynamic(GAP),
        "market_cost": priced * MARKET_PRICE,
        "market_consumption_cost": priced * MARKET_PRICE,
        # Left out for all tariffs, never as free energy of one.
        "market_difference": priced * (MARKET_PRICE - 0.40) - base,
        "dynamic_difference": in_all - priced * 0.40 - base,
    }
    ids = {key: entity_id(hass, entry, key) for key in expected}
    for key, total in expected.items():
        hour = (await rows(hass, ids[key], "hour"))[-1]
        assert hour == (
            utc(2026, 10, 25, 16),
            pytest.approx(total),
            pytest.approx(total),
        ), key
    # The next compile continues without a jump: sum = the sensor's value.
    await next_compile(hass, freezer, entry)
    for key, statistic_id in ids.items():
        _, state, total = (await rows(hass, statistic_id, "5minute"))[-1]
        assert total == pytest.approx(state), key
        assert state == pytest.approx(value(hass, statistic_id)), key


@pytest.mark.freeze_time(START)
async def test_prices_filled_in_by_the_press_count_once(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The press itself fetches the missing price: the sensor jumps after the
    rows are rewritten, that jump must not be added on top of them."""
    aioclient_mock.get(INDEX_URL, json=load_fixture("smard_index_quarterhour.json"))
    aioclient_mock.get(
        week_url(WEEK_MS), json=load_fixture("smard_week_2026-10-19.json")
    )
    entry = await with_outage(hass, freezer, smard_fill=True)
    cost = entity_id(hass, entry, "market_consumption_cost")
    without = (BEFORE + AFTER) * MARKET_PRICE
    # The state: Home Assistant starts the sum of the first row at 0.
    assert (await rows(hass, cost, "hour"))[-1][1] == pytest.approx(without)

    title, message = await press(hass, entry)
    assert title == "Tarifwacht: statistics recalculated"
    assert "left out" not in message
    smard = parse_week(load_fixture("smard_week_2026-10-19.json"))
    filled = without + MISSED * (smard[GAP] + 0.10) * 1.19
    assert (await rows(hass, cost, "hour"))[-1][2] == pytest.approx(filled)
    await next_compile(hass, freezer, entry)
    _, state, total = (await rows(hass, cost, "5minute"))[-1]
    assert state == pytest.approx(filled)
    assert total == pytest.approx(filled)


@pytest.mark.freeze_time(START)
async def test_a_tariff_without_a_past_is_skipped(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Prices that only begin after the setup: the tariff keeps its rows, and
    the others' differences keep that time, though the sensors leave it out."""
    entry = await with_outage(hass, freezer, first_price=False)
    ids = {
        key: entity_id(hass, entry, key)
        for key in ("market_cost", "market_difference", "dynamic_difference")
    }
    before = {key: await rows(hass, ids[key], "hour") for key in ids}
    _, message = await press(hass, entry)
    assert "Left out because prices are missing: Market." in message
    for key in ("market_cost", "market_difference"):
        assert await rows(hass, ids[key], "hour") == before[key]

    price = entry.runtime_data.engine.tariffs["dynamic"].price
    kwh = {
        utc(2026, 10, 25, 16): BEFORE,
        GAP: MISSED,
        utc(2026, 10, 25, 16, 30): AFTER,
    }
    total = sum(e * (price(slot) - 0.30) for slot, e in kwh.items()) - 4 * BASE
    hour = (await rows(hass, ids["dynamic_difference"], "hour"))[-1]
    assert hour[2] == pytest.approx(total)
    # Only base price follows, no jump: 17:00 to 17:45, and the quarter hour
    # 16:45, which Home Assistant's own row of the hour did not hold yet.
    await next_compile(hass, freezer, entry)
    last = (await rows(hass, ids["dynamic_difference"], "5minute"))[-1]
    assert last[2] == pytest.approx(total - 4 * BASE)
