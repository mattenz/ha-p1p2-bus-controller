"""Numbers: HA timeout (BO), intake temp fallback offset (BF), startup role conflict timeout (BL: how long the bus must be
free of another main before the bridge acts as main), read back from the status; and the cooling and heating stop margins,
which are kept in HA and applied to the room temperature sent to the bridge (roomtemp.py)."""
from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.number import (NumberDeviceClass, NumberEntity, NumberEntityDescription,
                                             NumberMode)
from homeassistant.const import EntityCategory, UnitOfTemperature, UnitOfTime

from .const import CONF_HEAT_MARGIN, CONF_STOP_MARGIN, MIN_STOP_MARGIN, UNIT_STOP_MARGIN
from .entity import P1P2Entity


@dataclass(frozen=True, kw_only=True)
class P1P2NumberDescription(NumberEntityDescription):
    status_key: str
    command: str          # format with the native value converted by 'scale'
    scale: float = 1.0    # status value * scale = native value


NUMBERS = (
    P1P2NumberDescription(key="ha_timeout", status_key="tmo_min", command="BO{:d}", native_min_value=1,
                          native_max_value=255, native_step=1, native_unit_of_measurement=UnitOfTime.MINUTES,
                          entity_category=EntityCategory.CONFIG, mode=NumberMode.BOX),
    P1P2NumberDescription(key="fallback_offset", status_key="off_dC", command="BF{:d}", scale=0.1,
                          native_min_value=-10, native_max_value=10, native_step=0.1,
                          native_unit_of_measurement=UnitOfTemperature.CELSIUS,
                          entity_category=EntityCategory.CONFIG, mode=NumberMode.BOX),
    P1P2NumberDescription(key="listen_before_talk", status_key="listen_s", command="BL{:d}", native_min_value=1,
                          native_max_value=30, native_step=1, native_unit_of_measurement=UnitOfTime.SECONDS,
                          entity_category=EntityCategory.CONFIG, mode=NumberMode.BOX),
)


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    async_add_entities([*(P1P2Number(entry, d) for d in NUMBERS), StopMargin(entry, CONF_STOP_MARGIN),
                        StopMargin(entry, CONF_HEAT_MARGIN)])


class P1P2Number(P1P2Entity, NumberEntity):
    entity_description: P1P2NumberDescription

    def __init__(self, entry, description: P1P2NumberDescription) -> None:
        super().__init__(entry, description.key)
        self.entity_description = description

    @property
    def native_value(self):
        v = self.st.get(self.entity_description.status_key)
        return None if v is None else round(v * self.entity_description.scale, 1)

    async def async_set_native_value(self, value: float) -> None:
        d = self.entity_description
        raw = int(round(value / d.scale))
        await self.bridge.async_command(d.command.format(raw), r"Main: role=")


class StopMargin(P1P2Entity, NumberEntity):
    """No entity category: a control on the device page. At the maximum the unit's own stop point applies."""
    _attr_device_class = NumberDeviceClass.TEMPERATURE_DELTA
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_native_min_value = MIN_STOP_MARGIN
    _attr_native_max_value = UNIT_STOP_MARGIN
    _attr_native_step = 0.05
    _attr_mode = NumberMode.SLIDER

    def __init__(self, entry, option: str) -> None:
        super().__init__(entry, option)
        self.option = option

    @property
    def available(self) -> bool:
        """only has an effect while HA sends the room temperature to a bridge that is main"""
        return super().available and self.bridge.role == "main" and self.entry.runtime_data.room is not None

    @property
    def native_value(self) -> float:
        return self.entry.options.get(self.option, UNIT_STOP_MARGIN)

    async def async_set_native_value(self, value: float) -> None:
        from . import set_stop_margin
        set_stop_margin(self.hass, self.entry, self.option, round(value, 2))
        self.async_write_ha_state()
