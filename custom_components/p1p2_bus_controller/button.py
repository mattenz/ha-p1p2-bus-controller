"""Buttons: filter-sign reset, status refresh, and ATmega / ESP restart."""
from __future__ import annotations

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity
from homeassistant.const import EntityCategory

from .entity import P1P2Entity


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    async_add_entities([
        CommandButton(entry, "filter_reset", "BX"),
        CommandButton(entry, "refresh", "B", category=EntityCategory.DIAGNOSTIC),
        CommandButton(entry, "restart_atmega", "A", ButtonDeviceClass.RESTART, EntityCategory.CONFIG, main_fw=False),
        CommandButton(entry, "restart_esp", "D0", ButtonDeviceClass.RESTART, EntityCategory.CONFIG, main_fw=False),
    ])


class CommandButton(P1P2Entity, ButtonEntity):
    def __init__(self, entry, key, command, device_class=None, category=None, main_fw=True) -> None:
        super().__init__(entry, key)
        self.command = command
        self._attr_device_class = device_class
        self._attr_entity_category = category
        self._needs_main_fw = main_fw

    async def async_press(self) -> None:
        await self.bridge.async_send(self.command)
        if self.command == "BX":
            self.entry.runtime_data.finding.filter_reset()
