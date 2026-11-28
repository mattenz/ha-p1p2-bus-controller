"""Switches for the sub-controller sync features (BG bits, read back as g= in the status)."""
from __future__ import annotations

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory

from .entity import P1P2Entity

BITS = (("sync_packets", 1), ("model_names_at_discovery", 2), ("change_flags", 4))


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    async_add_entities([SyncSwitch(entry, k, b) for k, b in BITS])


class SyncSwitch(P1P2Entity, SwitchEntity):
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, entry, key: str, bit: int) -> None:
        super().__init__(entry, key)
        self.bit = bit

    @property
    def is_on(self):
        g = self.st.get("g")
        return None if g is None else bool(g & self.bit)

    async def _set(self, on: bool) -> None:
        g = self.st.get("g", 7)
        g = (g | self.bit) if on else (g & ~self.bit)
        await self.bridge.async_command(f"BG{g}", r"Main: role=")

    async def async_turn_on(self, **kwargs) -> None:
        await self._set(True)

    async def async_turn_off(self, **kwargs) -> None:
        await self._set(False)
