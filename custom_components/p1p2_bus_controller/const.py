"""Constants for the P1/P2 Bus Controller integration."""
from __future__ import annotations

DOMAIN = "p1p2_bus_controller"

CONF_PREFIX = "prefix"
CONF_DEVICE = "device_name"
CONF_BRIDGE = "bridge_name"
DEFAULT_PREFIX = "P1P2"
DEFAULT_DEVICE = "P1P2MQTT"
DEFAULT_BRIDGE = "bridge0"

STATUS_POLL_S = 30            # 'B' status request interval
CMD_TIMEOUT_S = 6
UPLOAD_CHUNK = 8              # bytes per BPW (each EEPROM byte blocks the ATmega ~3.4 ms)
UPLOAD_PAUSE_S = 0.3
LEARN_SAVE_S = 600            # learning state saved to disk this often

MAIN_STATES = {0: "off", 1: "listening", 2: "probing", 3: "id_search", 4: "unit_booting", 5: "running", 6: "passive"}

SIGNAL_STATUS = f"{DOMAIN}_status_{{}}"      # .format(entry_id)
SIGNAL_LEARN = f"{DOMAIN}_learn_{{}}"

# guidance for each readiness item (shown in the learning sensor / notification)
LEARN_GUIDANCE = {
    "identity (model names)": "Wait: the main controller asks the unit for its model names every 5 minutes.",
    "cycle without aux (>=50 frames)": "Turn the bridge's auxiliary-controller function OFF (command L0) for about 5 minutes.",
    "cycle with aux at F0 (>=50 frames)": "Turn the bridge's auxiliary-controller function ON (command L1) for about 5 minutes.",
    "modes seen >= 4": "On the wall controller, select each mode in turn (fan, heat, cool, dry/auto), a minute each.",
    "setpoint changes seen": "Change the setpoint on the wall controller in heat AND in cool mode.",
    "fan changes seen": "Change the fan speed on the wall controller.",
    "power on and off seen": "Switch the unit off on the wall controller, wait a minute, switch it on again.",
    "aux change flags seen (00F038)": "With the auxiliary function ON (L1), make any change on the wall controller.",
}
