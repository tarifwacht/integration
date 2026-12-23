"""Tests for tariffs taken over from another meter."""

from __future__ import annotations

from copy import deepcopy
from datetime import date
from typing import Any

from custom_components.tarifwacht.tariff_config import bonus_list, state_at
from custom_components.tarifwacht.tariff_copy import copied_tariff, free_title

# Invented values.
TARIFF: dict[str, Any] = {
    "key": "dynamic",
    "kind": "dynamic_market",
    "price_entity": "sensor.market",
    "grid_fee": 9.0,
    "levies": 5.0,
    "margin": 2.0,
    "vat": 19.0,
    "base_price": 12.0,
    "base_period": "month",
    "current": True,
    "smard_fill": True,
    "bonus": 100.0,
    "bonus_date": "2026-02-01",
    "yearly_credit": 80.0,
    "modul3": {"active": True, "nt": 3.0, "ht": 13.0, "quarters": [1, 4]},
    "changes": [
        {
            "from": "2026-06-01",
            "grid_fee": 10.0,
            "base_price": 15.0,
            "base_period": "month",
            "yearly_credit": 90.0,
            "bonus": 50.0,
            "bonus_date": "2026-07-01",
        }
    ],
}


def test_everything_but_the_key() -> None:
    copy = copied_tariff(TARIFF, contract_costs=True, current=True)
    assert copy == {k: v for k, v in TARIFF.items() if k != "key"}


def test_a_copy_is_independent() -> None:
    before = deepcopy(TARIFF)
    copy = copied_tariff(TARIFF, contract_costs=True, current=True)
    copy["changes"][0]["grid_fee"] = 1.0
    copy["modul3"]["quarters"].append(2)
    copied_tariff(TARIFF, contract_costs=False, current=True)
    assert before == TARIFF


def test_current_only_if_allowed() -> None:
    assert copied_tariff(TARIFF, contract_costs=True, current=False)["current"] is False
    other = {**TARIFF, "current": False}
    assert copied_tariff(other, contract_costs=True, current=True)["current"] is False


def test_without_the_amounts_of_the_contract() -> None:
    """No base price, bonus or credit at any time, the prices as before."""
    copy = copied_tariff(TARIFF, contract_costs=False, current=True)
    assert bonus_list(copy) == []
    for day in (date(2026, 1, 1), date(2026, 12, 1)):
        state, original = state_at(copy, day), state_at(TARIFF, day)
        assert state["base_price"] == 0.0
        assert "yearly_credit" not in state
        for key in ("grid_fee", "levies", "margin", "vat", "modul3", "smard_fill"):
            assert state[key] == original[key]


def test_price_change_of_the_base_price_only_is_dropped() -> None:
    """A total-price sensor's price change holds nothing but base price."""
    total = {
        "kind": "dynamic_total",
        "price_entity": "sensor.total",
        "base_price": 12.0,
        "base_period": "month",
        "current": False,
        "changes": [{"from": "2026-06-01", "base_price": 15.0, "base_period": "year"}],
    }
    assert "changes" not in copied_tariff(total, contract_costs=False, current=True)
    assert copied_tariff(total, contract_costs=True, current=True) == total


def test_free_title() -> None:
    assert free_title("Dynamic", "House", []) == "Dynamic"
    assert free_title("Dynamic", "House", ["dynamic"]) == "Dynamic (House)"
    taken = ["Dynamic", "Dynamic (House)"]
    assert free_title("Dynamic", "House", taken) == "Dynamic (House) 2"
    assert free_title("Dynamic", "House", [*taken, "Dynamic (House) 2"]) == (
        "Dynamic (House) 3"
    )
