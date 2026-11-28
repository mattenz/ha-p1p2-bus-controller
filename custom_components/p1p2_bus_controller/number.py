"""Numbers: HA timeout (BO), fallback offset (BF), listen-before-talk (BL). Values read back from the status."""
from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.number import NumberEntity, NumberEntityDescription, NumberMode
from homeassistant.const import EntityCategory, UnitOfTemperature, UnitOfTime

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
    async_add_entities([P1P2Number(entry, d) for d in NUMBERS])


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
