"""Constants for the P1/P2 Bus Controller integration."""
from __future__ import annotations

DOMAIN = "p1p2_bus_controller"

CONF_PREFIX = "prefix"
CONF_DEVICE = "device_name"
CONF_BRIDGE = "bridge_name"
CONF_ROOM_SENSOR = "room_sensor"      # option: HA temperature sensor sent to the bridge (BT) in the main role
CONF_STOP_MARGIN = "cooling_stop_margin"   # option: how far below the setpoint cooling stops (°C)
CONF_HEAT_MARGIN = "heating_stop_margin"   # option: how far above the setpoint heating stops (°C)
UNIT_STOP_MARGIN = 0.5        # the unit's own thermo-off point: this far below (cooling) or above (heating) the setpoint
                              # (both measured on FDYAN125AV1)
MIN_STOP_MARGIN = 0.2
DEFAULT_PREFIX = "P1P2"
DEFAULT_DEVICE = "P1P2MQTT"
DEFAULT_BRIDGE = "bridge0"

CMD_TIMEOUT_S = 6
UPLOAD_CHUNK = 8              # bytes per BPW (each EEPROM byte blocks the ATmega ~3.4 ms)
UPLOAD_PAUSE_S = 0.3
LEARN_SAVE_S = 600            # learning state saved to disk this often
RECORDINGS_DIR = "p1p2_bus_controller"   # <config>/p1p2_bus_controller/: p1p2_logger recordings to learn from
RECORDING_EXT = (".log", ".txt", ".gz")
DESIG_WINDOW_S = 600          # designation window for the "bridge designates" switch method (BK, 5..1200 s)

MAIN_STATES = {0: "off", 1: "listening", 2: "probing", 3: "id_search", 4: "unit_booting", 5: "running", 6: "passive"}

SIGNAL_STATUS = f"{DOMAIN}_status_{{}}"      # .format(entry_id)
SIGNAL_LEARN = f"{DOMAIN}_learn_{{}}"
SIGNAL_FOUND = f"{DOMAIN}_found_{{}}"

# sensors found with "Find sensors" and accepted by the user
CONF_FOUND = "found_sensors"  # option: list of {key, header, pos, kind, scale}
FIND_SAVE_S = 3600
FOUND_STALE_S = 600           # unavailable when its packet has not been seen for this long
FOUND_LIMITS = {              # values outside these can't be right: shown as unknown
    "compressor_frequency": (0, 200), "outdoor_temperature": (-40, 65), "outdoor_coil_temperature": (-50, 90),
    "indoor_coil_temperature": (-40, 90), "discharge_temperature": (-40, 150)}

# guidance for each readiness item (shown on the learning page)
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

# plain-language names for the readiness items (learning page)
LEARN_LABELS = {
    "identity (model names)": "Your unit's model names",
    "cycle without aux (>=50 frames)": "Normal running with the bridge's auxiliary function off",
    "cycle with aux at F0 (>=50 frames)": "Normal running with the bridge's auxiliary function on",
    "modes seen >= 4": "At least 4 operating modes",
    "setpoint changes seen": "Temperature setpoint changes",
    "fan changes seen": "Fan speed changes",
    "power on and off seen": "Switching off and on",
    "aux change flags seen (00F038)": "Changes made on the wall controller",
}

# 000010 b1 target mode and b5 fan codes (Daikin F); on FDYAN125AV1 auto is sent as 62 (cool)
MODE_NAMES = {"60": "fan", "61": "heat", "62": "cool", "63": "auto", "67": "dry"}
FAN_NAMES = {"01": "auto", "11": "low", "31": "medium", "51": "high"}
