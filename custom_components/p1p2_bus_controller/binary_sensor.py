"""Binary sensors: sub controller present, profile valid, main-controller firmware detected."""
from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import EntityCategory

from .entity import P1P2Entity


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    async_add_entities([SubPresent(entry), ProfileValid(entry), MainFirmware(entry)])


class SubPresent(P1P2Entity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    def __init__(self, entry) -> None:
        super().__init__(entry, "sub_present")

    @property
    def is_on(self):
        return None if "sub" not in self.st else bool(self.st["sub"])


class ProfileValid(P1P2Entity, BinarySensorEntity):
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry) -> None:
        super().__init__(entry, "profile_valid")

    @property
    def is_on(self):
        return None if "prof" not in self.st else bool(self.st["prof"])

    @property
    def extra_state_attributes(self):
        return {"last_check": self.bridge.profile_status} if self.bridge.profile_status else None


class MainFirmware(P1P2Entity, BinarySensorEntity):
    """on when the ATmega answers 'B' with a main-controller status line (stock firmware does not)"""
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _needs_main_fw = False

    def __init__(self, entry) -> None:
        super().__init__(entry, "main_firmware")

    @property
    def is_on(self):
        return self.bridge.main_firmware

    @property
    def extra_state_attributes(self):
        return {"recent_messages": self.bridge.last_messages[-10:]}
