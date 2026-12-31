"""Binary sensors: unit active, sub controller present, and the filter sign when found."""
from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import EntityCategory

from .entity import FoundEntity, P1P2Entity


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    async_add_entities([Active(entry), SubPresent(entry)])
    if "filter_sign" in entry.runtime_data.found.specs:
        async_add_entities([FilterSign(entry)])


class FilterSign(FoundEntity, BinarySensorEntity):
    """on while the unit asks for its filter to be cleaned"""
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, entry) -> None:
        super().__init__(entry, "filter_sign")

    @property
    def is_on(self):
        v = self.found.value(self.key)
        return None if v is None else v != 0


class Active(P1P2Entity, BinarySensorEntity):
    """on while the unit is heating, cooling or drying (thermo-on, unit status bit 0x20); off when idle or off.
    Read from the bus, so it works in both roles and with the stock firmware."""
    _attr_device_class = BinarySensorDeviceClass.RUNNING
    _needs_main_fw = False

    def __init__(self, entry) -> None:
        super().__init__(entry, "active")

    @property
    def available(self) -> bool:
        return self.bridge.bus.thermo_on is not None

    @property
    def is_on(self):
        return self.bridge.bus.thermo_on

    @property
    def extra_state_attributes(self):
        b = self.bridge.bus
        return {"compressor": b.compressor, "unit_status": None if b.unit_status is None else f"{b.unit_status:02X}"}


class SubPresent(P1P2Entity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry) -> None:
        super().__init__(entry, "sub_present")

    @property
    def is_on(self):
        return None if "sub" not in self.st else bool(self.st["sub"])
