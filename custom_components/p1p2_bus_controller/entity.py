"""Base entity: one device per bridge, updated from the bridge's status line."""
from __future__ import annotations

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity

from .const import DOMAIN, SIGNAL_LEARN, SIGNAL_STATUS


class P1P2Entity(Entity):
    _attr_has_entity_name = True
    _attr_should_poll = False
    _signal = SIGNAL_STATUS
    _needs_main_fw = True           # unavailable unless the ATmega runs the main-controller firmware

    def __init__(self, entry, key: str) -> None:
        self.entry = entry
        self.bridge = entry.runtime_data.bridge
        self.learning = entry.runtime_data.learning
        t = self.bridge.topics
        self._attr_unique_id = f"{t.device}_{t.bridge}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{t.device}/{t.bridge}")},
            name=f"{t.device} {t.bridge}",
            manufacturer="P1P2MQTT (Arnold Niessen) - main-controller firmware",
            model="P1P2MQTT bridge",
        )

    @property
    def available(self) -> bool:
        if not self._needs_main_fw:
            return True
        return bool(self.bridge.main_firmware) and bool(self.bridge.status)

    @property
    def st(self) -> dict:
        return self.bridge.status

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(
            self.hass, SIGNAL_STATUS.format(self.entry.entry_id), self._update))
        if self._signal == SIGNAL_LEARN:
            self.async_on_remove(async_dispatcher_connect(
                self.hass, SIGNAL_LEARN.format(self.entry.entry_id), self._update))

    @callback
    def _update(self) -> None:
        self.async_write_ha_state()
