"""P1/P2 Bus Controller: settings of a P1P2MQTT bridge running the main-controller firmware, and optional
"learn to be main" for Daikin F-series (VRV/Sky Air) systems."""
from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components import mqtt
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import entity_registry as er

from .bridge import Bridge, BridgeTopics
from .const import (CONF_BRIDGE, CONF_DEVICE, CONF_FOUND, CONF_HEAT_MARGIN, CONF_PREFIX, CONF_ROOM_SENSOR,
                    CONF_STOP_MARGIN, UNIT_STOP_MARGIN)
from .finding import FindSession, FoundValues, state_path
from .learning import LearningSession
from .roomtemp import MODE_COOL, MODE_HEAT, RoomTempSender

PLATFORMS = [Platform.CLIMATE, Platform.SENSOR, Platform.BINARY_SENSOR, Platform.NUMBER, Platform.SELECT, Platform.BUTTON]


MARGIN_MODES = {CONF_STOP_MARGIN: MODE_COOL, CONF_HEAT_MARGIN: MODE_HEAT}
# entities of earlier versions that no longer exist (unique id endings)
REMOVED = {("sensor", "learning"), ("sensor", "settings"), ("binary_sensor", "profile_valid"),
           ("binary_sensor", "main_firmware"), ("button", "learning_analyse")}


@dataclass
class RuntimeData:
    bridge: Bridge
    learning: LearningSession
    finding: FindSession
    found: FoundValues
    room: RoomTempSender | None = None


type P1P2ConfigEntry = ConfigEntry[RuntimeData]


async def async_setup_entry(hass: HomeAssistant, entry: P1P2ConfigEntry) -> bool:
    if not await mqtt.async_wait_for_mqtt_client(hass):
        raise ConfigEntryNotReady("MQTT is not available")
    topics = BridgeTopics(entry.data[CONF_PREFIX], entry.data[CONF_DEVICE], entry.data[CONF_BRIDGE])
    bridge = Bridge(hass, entry.entry_id, topics)
    learning = LearningSession(hass, bridge, entry.entry_id)
    finding = FindSession(hass, bridge, entry.entry_id)
    found = FoundValues(hass, bridge, entry.entry_id, entry.options.get(CONF_FOUND, []))
    entry.runtime_data = RuntimeData(bridge, learning, finding, found)
    _remove_dropped(hass, entry)
    await bridge.async_start()
    await learning.async_load()
    await finding.async_load()
    await found.async_start()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    _start_room_sender(hass, entry)
    return True


@callback
def _remove_dropped(hass: HomeAssistant, entry: P1P2ConfigEntry) -> None:
    """remove the entities of found sensors the user no longer wants, and those of earlier versions"""
    reg = er.async_get(hass)
    t = entry.runtime_data.bridge.topics
    start = f"{t.device}_{t.bridge}_found_"
    gone = {(domain, f"{t.device}_{t.bridge}_{key}") for domain, key in REMOVED}
    keep = {start + s["key"] for s in entry.options.get(CONF_FOUND, [])}
    for e in er.async_entries_for_config_entry(reg, entry.entry_id):
        if (e.domain, e.unique_id) in gone or e.unique_id.startswith(start) and e.unique_id not in keep:
            reg.async_remove(e.entity_id)


def _start_room_sender(hass: HomeAssistant, entry: P1P2ConfigEntry) -> None:
    rt = entry.runtime_data
    if rt.room:
        rt.room.stop()
        rt.room = None
    if sensor := entry.options.get(CONF_ROOM_SENSOR):
        rt.room = RoomTempSender(hass, rt.bridge, sensor, {
            mode: entry.options.get(option, UNIT_STOP_MARGIN) for option, mode in MARGIN_MODES.items()})
        rt.room.start()


async def async_set_room_sensor(hass: HomeAssistant, entry: P1P2ConfigEntry, entity_id: str | None) -> None:
    """choose (or clear) the room temperature sensor: saved in the entry's options, applied at once"""
    opts = {k: v for k, v in entry.options.items() if k != CONF_ROOM_SENSOR}
    if entity_id:
        opts[CONF_ROOM_SENSOR] = entity_id
    hass.config_entries.async_update_entry(entry, options=opts)
    _start_room_sender(hass, entry)


@callback
def set_stop_margin(hass: HomeAssistant, entry: P1P2ConfigEntry, option: str, margin: float) -> None:
    """how far past the setpoint cooling or heating stops: saved in the entry's options, applied at once"""
    hass.config_entries.async_update_entry(entry, options={**entry.options, option: margin})
    if room := entry.runtime_data.room:
        room.set_margin(MARGIN_MODES[option], margin)


async def async_unload_entry(hass: HomeAssistant, entry: P1P2ConfigEntry) -> bool:
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if ok:
        if entry.runtime_data.room:
            entry.runtime_data.room.stop()
        await entry.runtime_data.learning.async_unload()
        await entry.runtime_data.finding.async_unload()
        entry.runtime_data.found.stop()
        await entry.runtime_data.bridge.async_stop()
    return ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """delete the saved learning and sensor search state with the entry"""
    import os
    for path in (hass.config.path(".storage", f"p1p2_bus_controller.learn.{entry.entry_id}.pickle"),
                 state_path(hass, entry.entry_id)):
        await hass.async_add_executor_job(lambda p=path: os.path.exists(p) and os.remove(p))
