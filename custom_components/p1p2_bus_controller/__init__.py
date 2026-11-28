"""P1/P2 Bus Controller: settings of a P1P2MQTT bridge running the main-controller firmware, and optional
"learn to be main" for Daikin F-series (VRV/Sky Air) systems."""
from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components import mqtt
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady

from .bridge import Bridge, BridgeTopics
from .const import CONF_BRIDGE, CONF_DEVICE, CONF_PREFIX
from .learning import LearningSession

PLATFORMS = [Platform.SENSOR, Platform.BINARY_SENSOR, Platform.NUMBER, Platform.SWITCH, Platform.BUTTON]


@dataclass
class RuntimeData:
    bridge: Bridge
    learning: LearningSession


type P1P2ConfigEntry = ConfigEntry[RuntimeData]


async def async_setup_entry(hass: HomeAssistant, entry: P1P2ConfigEntry) -> bool:
    if not await mqtt.async_wait_for_mqtt_client(hass):
        raise ConfigEntryNotReady("MQTT is not available")
    topics = BridgeTopics(entry.data[CONF_PREFIX], entry.data[CONF_DEVICE], entry.data[CONF_BRIDGE])
    bridge = Bridge(hass, entry.entry_id, topics)
    learning = LearningSession(hass, bridge, entry.entry_id)
    entry.runtime_data = RuntimeData(bridge, learning)
    await bridge.async_start()
    await learning.async_load()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: P1P2ConfigEntry) -> bool:
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if ok:
        await entry.runtime_data.learning.async_unload()
        await entry.runtime_data.bridge.async_stop()
    return ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """delete the saved learning state with the entry"""
    import os
    path = hass.config.path(".storage", f"p1p2_bus_controller.learn.{entry.entry_id}.pickle")
    await hass.async_add_executor_job(lambda: os.path.exists(path) and os.remove(path))
