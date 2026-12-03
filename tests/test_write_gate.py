"""When an entity writes: at once for anything new, the ranking alone at most
every quarter of an hour, nothing when nothing changed."""

from custom_components.tarifwacht.write_gate import (
    ATTRIBUTE_INTERVAL_SECONDS,
    WriteGate,
    shown,
)

STATE = (True, "Fixed price", None, None)


def cheapest(*costs: float, **more: object) -> dict:
    return {
        "current": "Fixed price",
        "ranking": [{"tariff": f"T{i}", "cost": c} for i, c in enumerate(costs)],
        **more,
    }


def test_ranking_alone_waits_a_quarter_of_an_hour() -> None:
    gate = WriteGate()
    assert gate.due(shown(STATE, cheapest(1.00, 1.20)), 0.0)
    # Every minute a cent more: written once per quarter of an hour.
    written = [
        minute
        for minute in range(1, 61)
        if gate.due(
            shown(STATE, cheapest(1.00 + minute / 100, 1.20 + minute / 100)),
            minute * 60.0,
        )
    ]
    assert written == [15, 30, 45, 60]


def test_new_cheapest_tariff_is_written_at_once() -> None:
    gate = WriteGate()
    assert gate.due(shown(STATE, cheapest(1.00, 1.20)), 0.0)
    assert gate.due(shown((True, "Dynamic", None, None), cheapest(1.21, 1.20)), 60.0)


def test_energy_left_out_that_comes_is_written_at_once() -> None:
    gate = WriteGate()
    assert gate.due(shown(STATE, cheapest(1.00)), 0.0)
    assert gate.due(shown(STATE, cheapest(1.00, energy_left_out_kwh=0.1)), 60.0)
    assert not gate.due(shown(STATE, cheapest(1.00, energy_left_out_kwh=0.2)), 120.0)


def test_other_attributes_are_written_at_once() -> None:
    gate = WriteGate()
    assert gate.due(shown(STATE, cheapest(1.00)), 0.0)
    changed = {**cheapest(1.01), "current": "Dynamic"}
    assert gate.due(shown(STATE, changed), 60.0)


def test_nothing_changed_writes_nothing() -> None:
    gate = WriteGate()
    assert gate.due(shown(STATE, cheapest(1.00)), 0.0)
    assert not gate.due(shown(STATE, cheapest(1.00)), ATTRIBUTE_INTERVAL_SECONDS * 4)


def test_waiting_ranking_is_written_after_the_interval() -> None:
    gate = WriteGate()
    assert gate.due(shown(STATE, cheapest(1.00)), 0.0)
    assert not gate.due(shown(STATE, cheapest(1.05)), 60.0)
    assert gate.due(shown(STATE, cheapest(1.05)), ATTRIBUTE_INTERVAL_SECONDS + 60.0)
