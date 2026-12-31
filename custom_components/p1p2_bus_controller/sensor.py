"""Sensors: main-controller status from the bridge's status line, and the readings found on the bus."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (SensorDeviceClass, SensorEntity, SensorEntityDescription,
                                             SensorStateClass)
from homeassistant.const import EntityCategory, UnitOfEnergy, UnitOfFrequency, UnitOfTemperature, UnitOfTime

from .const import MAIN_STATES
from .entity import FoundEntity, P1P2Entity


@dataclass(frozen=True, kw_only=True)
class P1P2SensorDescription(SensorEntityDescription):
    value: Callable[[dict], Any]


def _cc(k):
    return lambda s: None if s.get(k, -1) == -1 else round(s[k] / 100, 2)


def _role(k):
    """the bridge's role; sub = the bridge is not the main (its status line says aux)"""
    return lambda s: {"main": "main", "aux": "sub"}.get(s.get(k))


# entity category / default: only the intake temperature is a main sensor; the status sensors are diagnostic, and those
# that are rarely needed are disabled by default
DIAG = EntityCategory.DIAGNOSTIC


SENSORS: tuple[P1P2SensorDescription, ...] = (
    P1P2SensorDescription(key="main_state", device_class=SensorDeviceClass.ENUM, entity_category=DIAG,
                          entity_registry_enabled_default=False,
                          options=list(MAIN_STATES.values()) + ["unknown"], value=lambda s: s.get("state_name")),
    P1P2SensorDescription(key="role", device_class=SensorDeviceClass.ENUM, options=["main", "sub"],
                          entity_category=DIAG, value=_role("role")),
    P1P2SensorDescription(key="role_configured", device_class=SensorDeviceClass.ENUM, options=["main", "sub"],
                          entity_category=DIAG, entity_registry_enabled_default=False, value=_role("cfg")),
    P1P2SensorDescription(key="temperature_source", device_class=SensorDeviceClass.ENUM, options=["ha", "intake"],
                          entity_category=DIAG, value=lambda s: s.get("src", "").lower() or None),
    P1P2SensorDescription(key="temperature_sent", device_class=SensorDeviceClass.TEMPERATURE,
                          native_unit_of_measurement=UnitOfTemperature.CELSIUS, entity_category=DIAG,
                          entity_registry_enabled_default=False,
                          state_class=SensorStateClass.MEASUREMENT, value=_cc("T_cC")),
    P1P2SensorDescription(key="intake_temperature", device_class=SensorDeviceClass.TEMPERATURE,
                          native_unit_of_measurement=UnitOfTemperature.CELSIUS,
                          state_class=SensorStateClass.MEASUREMENT, value=_cc("intake_cC")),
    P1P2SensorDescription(key="ha_temperature_age", native_unit_of_measurement=UnitOfTime.SECONDS,
                          device_class=SensorDeviceClass.DURATION, entity_category=EntityCategory.DIAGNOSTIC,
                          value=lambda s: None if s.get("HAage_s", -1) == -1 else s["HAage_s"]),
    P1P2SensorDescription(key="write_budget", entity_category=EntityCategory.DIAGNOSTIC,
                          value=lambda s: s.get("budget")),
    P1P2SensorDescription(key="sub_changes", entity_category=EntityCategory.DIAGNOSTIC,
                          entity_registry_enabled_default=False,
                          state_class=SensorStateClass.TOTAL_INCREASING, value=lambda s: s.get("subch")),
) + tuple(
    P1P2SensorDescription(key=k.lower(), entity_category=EntityCategory.DIAGNOSTIC,
                          state_class=SensorStateClass.TOTAL_INCREASING, entity_registry_enabled_default=False,
                          value=(lambda kk: lambda s: s.get(kk))(k))
    for k in ("noReply", "noEcho", "foreign", "lost", "werr", "anom")
)


def _found(key, device_class, unit, state_class=SensorStateClass.MEASUREMENT, category=None):
    return SensorEntityDescription(key=key, device_class=device_class, native_unit_of_measurement=unit,
                                   state_class=state_class, entity_category=category, suggested_display_precision=1
                                   if device_class in (SensorDeviceClass.TEMPERATURE, SensorDeviceClass.ENERGY) else 0)


FOUND_SENSORS = (
    _found("compressor_frequency", SensorDeviceClass.FREQUENCY, UnitOfFrequency.HERTZ),
    _found("outdoor_temperature", SensorDeviceClass.TEMPERATURE, UnitOfTemperature.CELSIUS),
    _found("energy_used", SensorDeviceClass.ENERGY, UnitOfEnergy.KILO_WATT_HOUR, SensorStateClass.TOTAL_INCREASING),
    _found("outdoor_coil_temperature", SensorDeviceClass.TEMPERATURE, UnitOfTemperature.CELSIUS, category=DIAG),
    _found("indoor_coil_temperature", SensorDeviceClass.TEMPERATURE, UnitOfTemperature.CELSIUS, category=DIAG),
    _found("discharge_temperature", SensorDeviceClass.TEMPERATURE, UnitOfTemperature.CELSIUS, category=DIAG),
    _found("hours_since_power_up", SensorDeviceClass.DURATION, UnitOfTime.HOURS, category=DIAG),
)


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    ents: list[SensorEntity] = [P1P2Sensor(entry, d) for d in SENSORS]
    ents += [FoundSensor(entry, d) for d in FOUND_SENSORS if d.key in entry.runtime_data.found.specs]
    async_add_entities(ents)


class P1P2Sensor(P1P2Entity, SensorEntity):
    entity_description: P1P2SensorDescription

    def __init__(self, entry, description: P1P2SensorDescription) -> None:
        super().__init__(entry, description.key)
        self.entity_description = description

    @property
    def native_value(self):
        return self.entity_description.value(self.st)


class FoundSensor(FoundEntity, SensorEntity):
    def __init__(self, entry, description: SensorEntityDescription) -> None:
        super().__init__(entry, description.key)
        self.entity_description = description

    @property
    def native_value(self):
        return self.found.value(self.key)
