"""Base entity: one device per meter (config entry), updated by the runtime."""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.util import dt as dt_util

from .const import DOMAIN, VERSION
from .write_gate import WriteGate, shown

if TYPE_CHECKING:
    from . import TarifwachtConfigEntry
    from .runtime import MeterRuntime


class GatedWrites(Entity):
    """Writes on a runtime update only when something new is shown; the
    ranking alone at most every quarter of an hour (each write is a
    recorder row, write_gate.py)."""

    _write_gate: WriteGate | None = None

    @callback
    def _async_gated_write(self) -> None:
        if self._write_gate is None:
            self._write_gate = WriteGate()
        state = (
            self.available,
            self.state,
            getattr(self, "last_reset", None),
            self.icon,
        )
        if self._write_gate.due(
            shown(state, self.extra_state_attributes), dt_util.utcnow().timestamp()
        ):
            self.async_write_ha_state()


class MeterEntity(GatedWrites):
    """An entity of the meter device."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entry: TarifwachtConfigEntry, key: str) -> None:
        self.runtime: MeterRuntime = entry.runtime_data
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="Tarifwacht",
            sw_version=VERSION,
            entry_type=DeviceEntryType.SERVICE,
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self.runtime.add_listener(self._async_gated_write))
