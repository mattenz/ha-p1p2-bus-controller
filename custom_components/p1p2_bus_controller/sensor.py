"""Sensors: main-controller status from the bridge's status line, and learning progress."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (SensorDeviceClass, SensorEntity, SensorEntityDescription,
                                             SensorStateClass)
from homeassistant.const import EntityCategory, UnitOfTemperature, UnitOfTime

from .const import MAIN_STATES, SIGNAL_LEARN
from .entity import P1P2Entity


@dataclass(frozen=True, kw_only=True)
class P1P2SensorDescription(SensorEntityDescription):
    value: Callable[[dict], Any]


def _cc(k):
    return lambda s: None if s.get(k, -1) == -1 else round(s[k] / 100, 2)


SENSORS: tuple[P1P2SensorDescription, ...] = (
    P1P2SensorDescription(key="main_state", device_class=SensorDeviceClass.ENUM,
                          options=list(MAIN_STATES.values()) + ["unknown"], value=lambda s: s.get("state_name")),
    P1P2SensorDescription(key="role", device_class=SensorDeviceClass.ENUM, options=["main", "aux"],
                          value=lambda s: s.get("role")),
    P1P2SensorDescription(key="role_configured", device_class=SensorDeviceClass.ENUM, options=["main", "aux"],
                          value=lambda s: s.get("cfg")),
    P1P2SensorDescription(key="temperature_source", device_class=SensorDeviceClass.ENUM, options=["ha", "intake"],
                          value=lambda s: s.get("src", "").lower() or None),
    P1P2SensorDescription(key="temperature_sent", device_class=SensorDeviceClass.TEMPERATURE,
                          native_unit_of_measurement=UnitOfTemperature.CELSIUS,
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
                          state_class=SensorStateClass.TOTAL_INCREASING, value=lambda s: s.get("subch")),
    P1P2SensorDescription(key="settings", value=lambda s: (
        None if "set" not in s else
        f"{'on' if s['set']['power'] else 'off'} mode {s['set']['mode']} heat {s['set']['heat_sp']} "
        f"cool {s['set']['cool_sp']} fan {s['set']['fan']}")),
) + tuple(
    P1P2SensorDescription(key=k.lower(), entity_category=EntityCategory.DIAGNOSTIC,
                          state_class=SensorStateClass.TOTAL_INCREASING, entity_registry_enabled_default=False,
                          value=(lambda kk: lambda s: s.get(kk))(k))
    for k in ("noReply", "noEcho", "foreign", "lost", "werr", "anom")
)


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    ents: list[SensorEntity] = [P1P2Sensor(entry, d) for d in SENSORS]
    ents.append(LearningSensor(entry))
    async_add_entities(ents)


class P1P2Sensor(P1P2Entity, SensorEntity):
    entity_description: P1P2SensorDescription

    def __init__(self, entry, description: P1P2SensorDescription) -> None:
        super().__init__(entry, description.key)
        self.entity_description = description

    @property
    def native_value(self):
        return self.entity_description.value(self.st)

    @property
    def extra_state_attributes(self):
        if self.entity_description.key == "settings" and "set" in self.st:
            return self.st["set"]
        return None


class LearningSensor(P1P2Entity, SensorEntity):
    """state: idle / learning / analysing / ready / uploading / uploaded / error; checklist in attributes"""
    _signal = SIGNAL_LEARN
    _needs_main_fw = False
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["idle", "learning", "analysing", "ready", "uploading", "uploaded", "error"]

    def __init__(self, entry) -> None:
        super().__init__(entry, "learning")

    @property
    def native_value(self):
        return self.learning.state

    @property
    def extra_state_attributes(self):
        lr = self.learning
        r = lr.readiness()
        attrs = {
            "started": lr.started,
            "requests_seen": r.get("requests", 0),
            "checklist": {k: bool(v) for k, v in r.get("checks", {}).items()},
            "still_to_do": r.get("todo", []),
            "all_items_seen": r.get("ready", False),
            "modes_seen": r.get("modes"),
            "fans_seen": r.get("fans"),
        }
        if lr.report:
            attrs["analysis"] = {k: lr.report[k] for k in ("ok", "missing", "warnings", "defaults", "identity", "size")
                                 if k in lr.report}
        if lr.upload_progress:
            attrs["upload"] = {"stage": lr.upload_progress[0], "percent": round(100 * lr.upload_progress[1])}
        if lr.error:
            attrs["error"] = lr.error
        return attrs
