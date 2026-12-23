"""Setup, booking through real state changes, restart, tariffs and removal."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any
from unittest.mock import patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.tarifwacht.const import DOMAIN
from custom_components.tarifwacht.diagnostics import (
    async_get_config_entry_diagnostics,
)

from .conftest import (
    DYNAMIC_SUBENTRY,
    FIXED_SUBENTRY,
    METER,
    METER_ATTRIBUTES,
    PRICE,
    dynamic_tariff,
    entry_data,
    mock_entry,
    nest_sections,
    price_attributes,
    subentries_data,
)

# 25.10.2026 17:00:30 CET. Fixture prices: 0.04577 €/kWh (17:00-17:15),
# 0.06856 €/kWh (17:15-17:30).
START = datetime(2026, 10, 25, 16, 0, 30, tzinfo=UTC)
P1, P2 = 0.04577, 0.06856
DYNAMIC = P1 + P1 / 30 + P2 * 29 / 30


def state(hass: HomeAssistant, entry: MockConfigEntry, key: str) -> str:
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}_{key}"
    )
    assert entity_id, key
    current = hass.states.get(entity_id)
    assert current is not None, key
    return current.state


def value(hass: HomeAssistant, entry: MockConfigEntry, key: str) -> float:
    return float(state(hass, entry, key))


async def setup(hass: HomeAssistant) -> MockConfigEntry:
    hass.states.async_set(PRICE, "0.04577", price_attributes())
    hass.states.async_set(METER, "1000000", METER_ATTRIBUTES)
    entry = mock_entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def two_kwh(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """17:00:30-17:14:30 1 kWh; 17:14:30-17:29:30 1 kWh (30 s in 17:00)."""
    freezer.move_to(datetime(2026, 10, 25, 16, 14, 30, tzinfo=UTC))
    hass.states.async_set(METER, "1001000", METER_ATTRIBUTES)
    await hass.async_block_till_done()
    freezer.move_to(datetime(2026, 10, 25, 16, 29, 30, tzinfo=UTC))
    hass.states.async_set(METER, "1002000", METER_ATTRIBUTES)
    await hass.async_block_till_done()


@pytest.mark.freeze_time(START)
async def test_booking_and_restart(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    entry = await setup(hass)
    assert entry.state is ConfigEntryState.LOADED
    assert value(hass, entry, "energy") == 0

    freezer.move_to(datetime(2026, 10, 25, 16, 14, 30, tzinfo=UTC))
    hass.states.async_set(METER, "1001000", METER_ATTRIBUTES)
    await hass.async_block_till_done()
    assert value(hass, entry, "energy") == pytest.approx(1.0)
    assert value(hass, entry, "fixed_consumption_cost") == pytest.approx(0.30)
    assert value(hass, entry, "dynamic_consumption_cost") == pytest.approx(P1)

    freezer.move_to(datetime(2026, 10, 25, 16, 29, 30, tzinfo=UTC))
    hass.states.async_set(METER, "1002000", METER_ATTRIBUTES)
    await hass.async_block_till_done()
    assert value(hass, entry, "dynamic_consumption_cost") == pytest.approx(DYNAMIC)
    assert value(hass, entry, "fixed_consumption_cost") == pytest.approx(0.60)

    # Restart: everything is recomputed from the stored quarter hours; the
    # ended quarter hour 17:00 gets its base price (31 €/month, 100 quarter
    # hours on 25.10.: 0.01 €).
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert value(hass, entry, "dynamic_consumption_cost") == pytest.approx(DYNAMIC)
    assert value(hass, entry, "fixed_cost") == pytest.approx(0.61)
    assert value(hass, entry, "dynamic_cost") == pytest.approx(DYNAMIC)
    # The fixed tariff is the current one: only the dynamic one has a difference.
    assert value(hass, entry, "dynamic_difference") == pytest.approx(DYNAMIC - 0.61)
    registry = er.async_get(hass)
    assert (
        registry.async_get_entity_id(
            "sensor", DOMAIN, f"{entry.entry_id}_fixed_difference"
        )
        is None
    )
    assert value(hass, entry, "fixed_average_price") == pytest.approx(61 / 2)
    assert state(hass, entry, "cheapest") == "Dynamic"

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert "name" not in diagnostics["config"]
    assert diagnostics["prices"][PRICE]["resolution_minutes"] == 15
    assert diagnostics["prices"][PRICE]["wrong_unit"] is None
    assert diagnostics["consumption"]["quarter_hours"] == 2
    assert set(diagnostics["tariffs"]) == {"fixed", "dynamic"}

    # The report for a bug report: roles, kinds and prices; no entity ids,
    # names or meter reading.
    message = await issue_report(hass, entry)
    assert "tariffs: 2 (dynamic_total 1, fixed 1), current: tariff 1" in message
    assert "quarter hours booked: 2, 2026-10-25 16:00 UTC" in message
    assert (
        "meter: no registry entry, Wh, energy, total_increasing, numeric state"
        in message
    )
    assert "tariff 2 price: no registry entry, €/kWh" in message
    assert "format epex_spot, 15 min" in message
    assert (
        "tariff 1: fixed, current, price 30, base_price 31, base_period month"
        in message
    )
    assert "tariff 2: dynamic_total, base_price 0, base_period month" in message
    assert "comparison leaves energy out: no" in message
    assert "card: no frontend" in message
    assert "open: none" in message
    for private in (METER, PRICE, "Haus", "Fixed price", "Dynamic", "1002000"):
        assert private not in message, private


async def issue_report(hass: HomeAssistant, entry: MockConfigEntry) -> str:
    """Press "Report for a bug report"; the text of its notification."""
    button = er.async_get(hass).async_get_entity_id(
        "button", DOMAIN, f"{entry.entry_id}_issue_report"
    )
    assert button
    with patch(
        "custom_components.tarifwacht.issue_report.persistent_notification.async_create"
    ) as create:
        await hass.services.async_call(
            "button", "press", {"entity_id": button}, blocking=True
        )
    assert create.call_args.kwargs["notification_id"] == (
        f"tarifwacht_issue_report_{entry.entry_id}"
    )
    return create.call_args.args[1]


@pytest.mark.freeze_time(START)
async def test_entities_belong_to_their_tariff(hass: HomeAssistant) -> None:
    entry = await setup(hass)
    registry = er.async_get(hass)
    for key, subentry in (
        ("fixed_cost", FIXED_SUBENTRY),
        ("dynamic_difference", DYNAMIC_SUBENTRY),
        ("energy", None),
    ):
        entity_id = registry.async_get_entity_id(
            "sensor", DOMAIN, f"{entry.entry_id}_{key}"
        )
        assert entity_id
        assert registry.async_get(entity_id).config_subentry_id == subentry, key


@pytest.mark.freeze_time(START)
async def test_added_tariff_covers_whole_period(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """A tariff added later is computed from the start, not from now."""
    entry = await setup(hass)
    await two_kwh(hass, freezer)
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "tariff"), context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "fixed"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        nest_sections(
            result,
            {
                "name": "Günstig",
                "price": 25.0,
                "base_period": "month",
                "current": False,
            },
        ),
    )
    await hass.async_block_till_done()
    added = next(s for s in entry.subentries.values() if s.title == "Günstig")
    key = added.subentry_id
    assert value(hass, entry, f"{key}_consumption_cost") == pytest.approx(0.50)
    # The reload at 17:29:30 books the base price of the ended 17:00 quarter.
    assert value(hass, entry, f"{key}_difference") == pytest.approx(0.50 - 0.61)
    assert value(hass, entry, "energy") == pytest.approx(2.0)


@pytest.mark.freeze_time(START)
async def test_meter_reset_is_not_booked(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    entry = await setup(hass)
    freezer.move_to(datetime(2026, 10, 25, 16, 5, tzinfo=UTC))
    hass.states.async_set(METER, "0", METER_ATTRIBUTES)
    await hass.async_block_till_done()
    freezer.move_to(datetime(2026, 10, 25, 16, 6, tzinfo=UTC))
    hass.states.async_set(METER, "1000010", METER_ATTRIBUTES)
    await hass.async_block_till_done()
    assert value(hass, entry, "energy") == 0


@pytest.mark.freeze_time(START)
async def test_unavailable_meter_gap_is_booked_later(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Unlike a template sensor, a gap is not lost but spread over its time."""
    entry = await setup(hass)
    freezer.move_to(datetime(2026, 10, 25, 16, 10, tzinfo=UTC))
    hass.states.async_set(METER, "unavailable", METER_ATTRIBUTES)
    await hass.async_block_till_done()
    freezer.move_to(datetime(2026, 10, 25, 16, 29, 30, tzinfo=UTC))
    hass.states.async_set(METER, "1001740", METER_ATTRIBUTES)
    await hass.async_block_till_done()
    # 1.74 kWh over 29 minutes: 14.5 min in the first, 14.5 in the second.
    assert value(hass, entry, "energy") == pytest.approx(1.74)
    assert value(hass, entry, "dynamic_consumption_cost") == pytest.approx(
        0.87 * P1 + 0.87 * P2
    )


@pytest.mark.freeze_time(START)
async def test_wrong_price_unit_is_ignored(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    entry = await setup(hass)
    # The price sensor was switched to ct/kWh after setup.
    attributes = price_attributes()
    attributes["unit_of_measurement"] = "ct/kWh"
    attributes["data"] = [
        {**e, "price_per_kwh": e["price_per_kwh"] * 100} for e in attributes["data"]
    ]
    hass.states.async_set(PRICE, "4.577", attributes)
    await hass.async_block_till_done()
    freezer.move_to(datetime(2026, 10, 25, 16, 14, 30, tzinfo=UTC))
    hass.states.async_set(METER, "1001000", METER_ATTRIBUTES)
    await hass.async_block_till_done()
    # Booked with the prices known before, not with the ct values.
    assert value(hass, entry, "dynamic_consumption_cost") == pytest.approx(P1)
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["prices"][PRICE]["wrong_unit"] == "ct/kWh"


@pytest.mark.freeze_time(START)
async def test_state_only_price_holds_until_it_changes(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """A price sensor without a forecast changes, e.g., only every hour."""
    hass.states.async_set(PRICE, "0.30", {"unit_of_measurement": "€/kWh"})
    hass.states.async_set(METER, "1000000", METER_ATTRIBUTES)
    entry = mock_entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    freezer.move_to(datetime(2026, 10, 25, 16, 15, 1, tzinfo=UTC))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    # 17:00:30-17:29:30, half in each quarter hour, both at 0.30 €/kWh.
    freezer.move_to(datetime(2026, 10, 25, 16, 29, 30, tzinfo=UTC))
    hass.states.async_set(METER, "1001000", METER_ATTRIBUTES)
    await hass.async_block_till_done()
    assert value(hass, entry, "dynamic_consumption_cost") == pytest.approx(0.30)


@pytest.mark.freeze_time(START)
async def test_unparseable_forecast_falls_back_to_the_state(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """A forecast with times nobody parses must not hide the current price."""
    attributes = {
        "unit_of_measurement": "€/kWh",
        "raw_today": [{"start": "17 h", "end": "18 h", "value": 0.99}],
    }
    hass.states.async_set(PRICE, "0.30", attributes)
    hass.states.async_set(METER, "1000000", METER_ATTRIBUTES)
    entry = mock_entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    freezer.move_to(datetime(2026, 10, 25, 16, 14, 30, tzinfo=UTC))
    hass.states.async_set(METER, "1001000", METER_ATTRIBUTES)
    await hass.async_block_till_done()
    assert value(hass, entry, "dynamic_consumption_cost") == pytest.approx(0.30)
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["prices"][PRICE]["format"] == "state"


@pytest.mark.freeze_time(START)
async def test_remove_entry(hass: HomeAssistant) -> None:
    entry = await setup(hass)
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.config_entries.async_entries(DOMAIN) == []


@pytest.mark.freeze_time(START)
async def test_entities_update_at_most_every_five_minutes(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Fewer recorder writes: readings within five minutes are shown together."""
    entry = await setup(hass)
    freezer.move_to(datetime(2026, 10, 25, 16, 5, tzinfo=UTC))
    hass.states.async_set(METER, "1000100", METER_ATTRIBUTES)
    await hass.async_block_till_done()
    assert value(hass, entry, "energy") == pytest.approx(0.1)
    freezer.tick(timedelta(seconds=10))
    hass.states.async_set(METER, "1000200", METER_ATTRIBUTES)
    await hass.async_block_till_done()
    assert value(hass, entry, "energy") == pytest.approx(0.1)
    freezer.tick(timedelta(minutes=2))
    hass.states.async_set(METER, "1000300", METER_ATTRIBUTES)
    await hass.async_block_till_done()
    assert value(hass, entry, "energy") == pytest.approx(0.1)
    freezer.tick(timedelta(seconds=170))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert value(hass, entry, "energy") == pytest.approx(0.3)


@pytest.mark.freeze_time(START)
async def test_closed_days_move_to_yearly_archive(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """The live file keeps yesterday and today; older days are archived."""
    entry = await setup(hass)
    await two_kwh(hass, freezer)
    assert await hass.config_entries.async_unload(entry.entry_id)
    live = hass_storage[f"{DOMAIN}.{entry.entry_id}"]
    assert live["version"] == 3
    assert "2026-10-25" in live["data"]["consumption"]

    # Two days later: 25.10. (UTC) is closed and goes to the 2026 archive.
    freezer.move_to(datetime(2026, 10, 27, 16, 30, tzinfo=UTC))
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(entry.entry_id)
    archive = hass_storage[f"{DOMAIN}.{entry.entry_id}.2026"]["data"]
    live = hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"]
    assert "2026-10-25" in archive["consumption"]
    assert "2026-10-25" in archive["prices"][PRICE]
    assert "2026-10-25" not in live["consumption"]
    assert live["archived_until"] == "2026-10-26"

    # Live state and archive together restore the period.
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert value(hass, entry, "energy") == pytest.approx(2.0)
    assert value(hass, entry, "dynamic_consumption_cost") == pytest.approx(DYNAMIC)


@pytest.mark.freeze_time(START)
async def test_tick_archives_closed_days_while_running(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """At a UTC day change the quarter-hour tick archives without a restart."""
    entry = await setup(hass)
    await two_kwh(hass, freezer)
    runtime = entry.runtime_data
    key = f"{DOMAIN}.{entry.entry_id}.2026"
    assert runtime.engine.archived_until == date(2026, 10, 24)

    # First tick of 26.10. (UTC): 25.10. is yesterday and stays live.
    freezer.move_to(datetime(2026, 10, 26, 0, 0, 1, tzinfo=UTC))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert runtime.engine.archived_until == date(2026, 10, 25)
    archive = hass_storage.get(key, {}).get("data", {})
    assert "2026-10-25" not in archive.get("consumption", {})

    # First tick of 27.10. (UTC): 25.10. is closed and goes to the archive.
    freezer.move_to(datetime(2026, 10, 27, 0, 0, 1, tzinfo=UTC))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.LOADED
    assert runtime.engine.archived_until == date(2026, 10, 26)
    archive = hass_storage[key]["data"]
    assert "2026-10-25" in archive["consumption"]
    assert "2026-10-25" in archive["prices"][PRICE]
    assert value(hass, entry, "energy") == pytest.approx(2.0)

    # The live file no longer holds the archived day.
    assert await hass.config_entries.async_unload(entry.entry_id)
    live = hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"]
    assert "2026-10-25" not in live["consumption"]
    assert live["archived_until"] == "2026-10-26"
    assert hass_storage[key]["data"]["consumption"] == archive["consumption"]


@pytest.mark.freeze_time(START)
async def test_compare_action(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    # Times without a zone are local time of the installation.
    await hass.config.async_set_time_zone("Europe/Berlin")
    entry = await setup(hass)
    await two_kwh(hass, freezer)

    async def compare(**data: Any) -> dict[str, Any]:
        return await hass.services.async_call(
            DOMAIN,
            "compare",
            {"config_entry": entry.entry_id, **data},
            blocking=True,
            return_response=True,
        )

    # Whole period: since setup (17:00 CET) until now (17:29:30).
    whole = await compare()
    assert whole["energy_kwh"] == pytest.approx(2.0)
    assert whole["quarter_hours"] == 2
    assert whole["cheapest"] == "Dynamic"
    tariffs = {t["tariff"]: t for t in whole["tariffs"]}
    assert tariffs["Fixed price"]["consumption_cost"] == pytest.approx(0.60)
    # Base price of the ended quarter hour 17:00 (31 €/month, 100 on 25.10.).
    assert tariffs["Fixed price"]["cost"] == pytest.approx(0.61)
    assert tariffs["Fixed price"]["current"] is True
    assert tariffs["Dynamic"]["difference_to_current"] == pytest.approx(
        round(DYNAMIC, 4) - 0.61, abs=1e-4
    )

    # From 17:15 local time (no zone: Home Assistant's time zone).
    part = await compare(start="2026-10-25 17:15:00")
    assert part["start"].startswith("2026-10-25T17:15:00")
    assert part["energy_kwh"] == pytest.approx(29 / 30, abs=1e-4)
    tariffs = {t["tariff"]: t for t in part["tariffs"]}
    assert tariffs["Fixed price"]["consumption_cost"] == pytest.approx(
        0.30 * 29 / 30, abs=1e-4
    )

    with pytest.raises(ServiceValidationError):
        await compare(start="2026-10-25 17:20:00", end="2026-10-25 17:10:00")


@pytest.mark.freeze_time(START)
async def test_repair_issue_for_wrong_price_unit(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    entry = await setup(hass)
    issues = ir.async_get(hass)
    issue_id = f"{entry.entry_id}_price_unit_{PRICE}"
    attributes = {**price_attributes(), "unit_of_measurement": "ct/kWh"}
    hass.states.async_set(PRICE, "4.577", attributes)
    await hass.async_block_till_done()
    issue = issues.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.translation_key == "price_unit"
    assert issue.translation_placeholders["unit"] == "ct/kWh"
    # The report names the issue by kind: its id holds the entity id.
    message = await issue_report(hass, entry)
    assert "open: price_unit" in message
    assert "unit not supported (ct/kWh)" in message
    assert PRICE not in message
    hass.states.async_set(PRICE, "0.04577", price_attributes())
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.freeze_time(START)
async def test_repair_issue_for_late_prices(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """A price sensor without forecast: later quarter hours lack prices."""
    hass.states.async_set(PRICE, "0.31", {"unit_of_measurement": "€/kWh"})
    hass.states.async_set(METER, "1000000", METER_ATTRIBUTES)
    entry = mock_entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    freezer.move_to(datetime(2026, 10, 25, 16, 20, tzinfo=UTC))
    hass.states.async_set(METER, "1000500", METER_ATTRIBUTES)
    await hass.async_block_till_done()
    issues = ir.async_get(hass)
    issue_id = f"{entry.entry_id}_late_prices"
    assert issues.async_get_issue(DOMAIN, issue_id) is None
    # The quarter hour 16:15 UTC ended at 16:30; an hour later it is overdue.
    freezer.move_to(datetime(2026, 10, 25, 17, 45, 1, tzinfo=UTC))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    issue = issues.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.translation_placeholders["tariffs"] == "Dynamic"
    assert value(hass, entry, "fixed_consumption_cost") == pytest.approx(0.15)


@pytest.mark.freeze_time(START)
async def test_difference_leaves_out_quarter_hours_without_price(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """A price that never comes: compared without that quarter hour."""
    hass.states.async_set(PRICE, "0.31", {"unit_of_measurement": "€/kWh"})
    hass.states.async_set(METER, "1000000", METER_ATTRIBUTES)
    entry = mock_entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    # 16:00:30-16:20: 0.5 kWh, of it 5 of 19.5 minutes in 16:15 (no price).
    freezer.move_to(datetime(2026, 10, 25, 16, 20, tzinfo=UTC))
    hass.states.async_set(METER, "1000500", METER_ATTRIBUTES)
    await hass.async_block_till_done()
    # The tick also starts archiving 24.10. (UTC); let it finish.
    freezer.move_to(datetime(2026, 10, 26, 16, 30, 1, tzinfo=UTC))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    left_out = 0.5 * 5 / 19.5
    registry = er.async_get(hass)
    difference_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}_dynamic_difference"
    )
    cheapest_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}_cheapest"
    )
    assert difference_id and cheapest_id
    difference = hass.states.get(difference_id)
    cheapest = hass.states.get(cheapest_id)
    assert difference is not None and cheapest is not None
    assert difference.attributes["energy_left_out_kwh"] == pytest.approx(
        left_out, abs=1e-3
    )
    assert cheapest.attributes["energy_left_out_kwh"] == pytest.approx(
        left_out, abs=1e-3
    )
    # The fixed tariff's own cost includes the quarter hour, the comparison not.
    expected = (
        value(hass, entry, "dynamic_cost")
        - value(hass, entry, "fixed_cost")
        + 0.30 * left_out
    )
    assert float(difference.state) == pytest.approx(expected, abs=1e-4)


@pytest.mark.freeze_time(START)
async def test_swapped_meter_books_no_phantom_energy(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Meter swapped in the reconfiguration: its first reading is a new
    baseline, not a delta against the old meter's last reading."""
    entry = await setup(hass)
    await two_kwh(hass, freezer)
    other = "sensor.other_grid_import"
    # 500 Wh above the old meter's last reading: plausible, would be booked.
    freezer.move_to(datetime(2026, 10, 25, 16, 35, tzinfo=UTC))
    hass.states.async_set(other, "1002500", METER_ATTRIBUTES)
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"name": "Haus", "meter_entity": other}
    )
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert value(hass, entry, "energy") == pytest.approx(2.0)
    # From now on the new meter books.
    freezer.move_to(datetime(2026, 10, 25, 16, 40, tzinfo=UTC))
    hass.states.async_set(other, "1002600", METER_ATTRIBUTES)
    await hass.async_block_till_done()
    assert value(hass, entry, "energy") == pytest.approx(2.1)


# --- Tarifwacht's own sensors as sources ---------------------------------------------


def own_sensor(
    hass: HomeAssistant, unique_id: str, value: str, attributes: dict[str, Any]
) -> str:
    """A sensor of Tarifwacht itself (of another entry)."""
    own = er.async_get(hass).async_get_or_create(
        "sensor", DOMAIN, unique_id, suggested_object_id=unique_id
    )
    hass.states.async_set(own.entity_id, value, attributes)
    return own.entity_id


ENERGY = {
    "unit_of_measurement": "kWh",
    "state_class": "total_increasing",
    "device_class": "energy",
}


@pytest.mark.freeze_time(START)
async def test_own_meter_is_ignored_with_an_issue(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """A meter chosen before the forms refused Tarifwacht's own sensors: not
    read, a repair issue until the meter is changed."""
    own = own_sensor(hass, "wohnung_energy", "12.5", ENERGY)
    hass.states.async_set(PRICE, "0.04577", price_attributes())
    hass.states.async_set(METER, "1000000", METER_ATTRIBUTES)
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=own,
        title="Haus",
        data=entry_data(meter_entity=own),
        version=2,
        subentries_data=subentries_data(),
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    issues = ir.async_get(hass)
    issue_id = f"{entry.entry_id}_own_entity"
    issue = issues.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.translation_key == "own_entity"
    assert issue.translation_placeholders == {"name": "Haus", "entities": own}
    message = await issue_report(hass, entry)
    assert "own sensors as source: meter" in message
    assert "open: own_entity" in message
    assert "meter: tarifwacht, kWh" in message
    assert own not in message

    # Not read: its growth is not booked.
    freezer.move_to(datetime(2026, 10, 25, 16, 10, tzinfo=UTC))
    hass.states.async_set(own, "13.5", ENERGY)
    await hass.async_block_till_done()
    assert value(hass, entry, "energy") == 0

    # The real meter chosen: reloaded, the issue is gone, the meter books.
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"name": "Haus", "meter_entity": METER}
    )
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, issue_id) is None
    freezer.move_to(datetime(2026, 10, 25, 16, 20, tzinfo=UTC))
    hass.states.async_set(METER, "1000500", METER_ATTRIBUTES)
    await hass.async_block_till_done()
    assert value(hass, entry, "energy") == pytest.approx(0.5)


@pytest.mark.freeze_time(START)
async def test_own_price_sensor_is_ignored_with_an_issue(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Its own average price as a price sensor (as if it reported €/kWh; it
    reports ct/kWh, which the forms never accepted)."""
    own = own_sensor(
        hass, "wohnung_dynamic_average_price", "0.31", {"unit_of_measurement": "€/kWh"}
    )
    hass.states.async_set(PRICE, "0.04577", price_attributes())
    hass.states.async_set(METER, "1000000", METER_ATTRIBUTES)
    subentries = subentries_data()
    subentries[1]["data"] = dynamic_tariff(price_entity=own)
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=METER,
        title="Haus",
        data=entry_data(),
        version=2,
        subentries_data=subentries,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    issues = ir.async_get(hass)
    issue_id = f"{entry.entry_id}_own_entity"
    issue = issues.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.translation_placeholders["entities"] == own
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["own_entities"] == [own]
    # Not read: no price from it.
    assert diagnostics["prices"].get(own, {}).get("quarter_hours", 0) == 0

    # The real price sensor chosen in the tariff: reloaded, the issue is gone.
    hass.config_entries.async_update_subentry(
        entry, entry.subentries[DYNAMIC_SUBENTRY], data=dynamic_tariff()
    )
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert issues.async_get_issue(DOMAIN, issue_id) is None
