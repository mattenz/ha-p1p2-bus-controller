"""Dropdown on the device page: the Home Assistant temperature sensor sent to the bridge as the room temperature."""
from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import ATTR_DEVICE_CLASS, ATTR_UNIT_OF_MEASUREMENT, EntityCategory, UnitOfTemperature
from homeassistant.helpers import entity_registry as er

from .const import CONF_ROOM_SENSOR
from .entity import P1P2Entity

NONE = "None"          # not sending; the unit regulates on its own (intake) sensor


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    async_add_entities([RoomSensorSelect(entry)])


class RoomSensorSelect(P1P2Entity, SelectEntity):
    """Options: every °C temperature sensor in HA (except this integration's own), by name. The list is rebuilt on
    each state write (at least every 30 s), so new sensors appear without a restart."""
    _attr_entity_category = EntityCategory.CONFIG
    _needs_main_fw = False

    def __init__(self, entry) -> None:
        super().__init__(entry, "room_sensor")

    def _sensors(self) -> dict[str, str]:
        """label -> entity_id; labels are friendly names, made unique with the entity_id where names repeat"""
        own = {e.entity_id for e in er.async_entries_for_config_entry(er.async_get(self.hass), self.entry.entry_id)}
        found = [(s.name, s.entity_id) for s in self.hass.states.async_all("sensor")
                 if s.entity_id not in own
                 and s.attributes.get(ATTR_DEVICE_CLASS) == SensorDeviceClass.TEMPERATURE
                 and s.attributes.get(ATTR_UNIT_OF_MEASUREMENT) == UnitOfTemperature.CELSIUS]
        names = [n for n, _ in found]
        return {(n if names.count(n) == 1 else f"{n} ({eid})"): eid for n, eid in sorted(found)}

    @property
    def _selected(self) -> str | None:
        return self.entry.options.get(CONF_ROOM_SENSOR)

    def _label(self, sensors: dict[str, str]) -> str:
        sel = self._selected
        if not sel:
            return NONE
        return next((lbl for lbl, eid in sensors.items() if eid == sel), sel)   # entity_id if the sensor is gone

    @property
    def options(self) -> list[str]:
        sensors = self._sensors()
        opts = [NONE, *sensors]
        cur = self._label(sensors)
        return opts if cur in opts else [*opts, cur]

    @property
    def current_option(self) -> str:
        return self._label(self._sensors())

    @property
    def extra_state_attributes(self):
        return {"entity_id": self._selected}

    async def async_select_option(self, option: str) -> None:
        from . import async_set_room_sensor
        eid = None if option == NONE else self._sensors().get(option, option if "." in option else None)
        await async_set_room_sensor(self.hass, self.entry, eid)
        self.async_write_ha_state()
