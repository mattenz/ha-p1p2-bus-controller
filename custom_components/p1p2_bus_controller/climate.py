"""Climate entity for the indoor unit, working in both bridge roles.

State is read from the bus (BusState), whoever is main; in the main role the bridge's own settings (status line
'set=') take precedence, as the bridge is the one deciding them. Commands:
  main role: BS <power> <mode> <heat sp> <cool sp> <fan>   (main-controller firmware; reply = status line)
  aux role:  stock P1P2MQTT auxiliary writes, the same as the bridge's own climate entities use:
             F380001 3801<mode> (on + mode), F380000 (off), F3802<cool sp>, F3806<heat sp>,
             F3804<fan> (cool/dry/fan group), F3808<fan> (heat group). Needs the bridge's auxiliary function on (L1).
"""
from __future__ import annotations

from homeassistant.components.climate import ClimateEntity, ClimateEntityFeature, HVACAction, HVACMode
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.exceptions import HomeAssistantError

from .const import FAN_NAMES
from .entity import P1P2Entity

MODE_TO_HVAC = {"60": HVACMode.FAN_ONLY, "61": HVACMode.HEAT, "62": HVACMode.COOL, "63": HVACMode.AUTO,
                "67": HVACMode.DRY}
HVAC_TO_MODE = {v: k for k, v in MODE_TO_HVAC.items()}
FAN_CODES = {v: k for k, v in FAN_NAMES.items()}
# auto (code 63): heating or cooling cannot be told apart from the status byte, so no action is shown
ACTION = {HVACMode.HEAT: HVACAction.HEATING, HVACMode.COOL: HVACAction.COOLING, HVACMode.DRY: HVACAction.DRYING}
MIN_SP, MAX_SP = 16, 32


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    async_add_entities([P1P2Climate(entry)])


def _uses_heat_sp(mode: str | None) -> bool:
    return mode == "61"


class P1P2Climate(P1P2Entity, ClimateEntity):
    _attr_name = None                       # the device's main entity: takes the device name
    _needs_main_fw = False
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_target_temperature_step = 1
    _attr_min_temp = MIN_SP
    _attr_max_temp = MAX_SP
    _attr_fan_modes = list(FAN_NAMES.values())
    _attr_supported_features = (ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.FAN_MODE
                                | ClimateEntityFeature.TURN_ON | ClimateEntityFeature.TURN_OFF)

    def __init__(self, entry) -> None:
        super().__init__(entry, "climate")
        self._probed = False

    # ---- state ---------------------------------------------------------------------------------
    @property
    def _main(self) -> dict | None:
        """the bridge's own settings, when it is main"""
        return self.st.get("set") if self.bridge.role == "main" else None

    @property
    def _bus(self):
        return self.bridge.bus

    def _settings(self) -> dict | None:
        """power, mode, heat_sp, cool_sp, fan (codes as 2-digit hex strings)"""
        m = self._main
        if m is not None:
            return dict(power=m["power"], mode=m["mode"], heat_sp=m["heat_sp"], cool_sp=m["cool_sp"], fan=m["fan"])
        b = self._bus
        if not b.fresh("000010"):
            return None
        heat_sp, cool_sp = b.heat_sp, b.cool_sp
        if not b.fresh("00F038"):                     # only the current mode's setpoint is known
            heat_sp = cool_sp = None
        if b.setpoint is not None:
            if _uses_heat_sp(b.mode):
                heat_sp = b.setpoint
            elif b.mode != "60":
                cool_sp = b.setpoint
        return dict(power=b.power, mode=b.mode, heat_sp=heat_sp, cool_sp=cool_sp, fan=b.fan)

    @property
    def available(self) -> bool:
        return self._settings() is not None

    @property
    def hvac_modes(self) -> list[HVACMode]:
        modes = [HVACMode.OFF, HVACMode.HEAT, HVACMode.COOL, HVACMode.DRY, HVACMode.FAN_ONLY]
        s = self._settings()
        if s and s["mode"] == "63":                    # only if the unit itself reports auto
            modes.append(HVACMode.AUTO)
        return modes

    @property
    def hvac_mode(self) -> HVACMode | None:
        s = self._settings()
        if s is None:
            return None
        if not s["power"]:
            return HVACMode.OFF
        return MODE_TO_HVAC.get(s["mode"])

    @property
    def hvac_action(self) -> HVACAction | None:
        s = self._settings()
        if s is None:
            return None
        if not s["power"]:
            return HVACAction.OFF
        mode = MODE_TO_HVAC.get(s["mode"])
        if mode == HVACMode.FAN_ONLY:
            return HVACAction.FAN
        on = self._bus.thermo_on
        if on is None:
            return None
        return ACTION.get(mode) if on else HVACAction.IDLE

    @property
    def native_target_temperature(self) -> float | None:
        s = self._settings()
        if s is None or s["mode"] == "60":
            return None
        return s["heat_sp"] if _uses_heat_sp(s["mode"]) else s["cool_sp"]

    @property
    def fan_mode(self) -> str | None:
        s = self._settings()
        return None if s is None else FAN_NAMES.get(s["fan"])

    @property
    def native_current_temperature(self) -> float | None:
        """the temperature the unit regulates on (what the main controller sends it), without the stop margins'
        adjustment: the real room temperature"""
        b = self._bus
        if b.control_temp is not None and b.fresh("000011", 120):
            return self._real(b.control_temp)
        t = self.st.get("T_cC", -1) if self.bridge.role == "main" else -1
        return None if t == -1 else self._real(round(t / 100, 2))

    def _real(self, seen: float) -> float:
        room = self.entry.runtime_data.room if self.bridge.role == "main" else None
        return room.real_temp(seen) if room else seen

    @property
    def extra_state_attributes(self):
        b = self._bus
        return {"bridge_role": self.bridge.role,
                "unit_status": None if b.unit_status is None else f"{b.unit_status:02X}",
                "compressor": b.compressor}

    # ---- commands ------------------------------------------------------------------------------
    async def _send_main(self, **chg) -> None:
        s = {**self._settings(), **chg}
        cmd = f"BS {s['power']} {s['mode']} {s['heat_sp']} {s['cool_sp']} {s['fan']}"
        try:
            await self.bridge.async_command(cmd, r"Main: role=")
        except TimeoutError as e:
            raise HomeAssistantError("The bridge did not confirm the change") from e

    async def _send_aux(self, cmd: str) -> None:
        if not self._bus.aux_active:
            raise HomeAssistantError("The bridge's auxiliary function is off (L0), so it cannot change settings. "
                                     "Turn it on with the bridge command L1.")
        await self.bridge.async_send(cmd)

    async def _require(self) -> dict:
        if not self.bridge.status and not self._probed:   # role unknown (no status line since HA started): ask once
            self._probed = True
            try:
                await self.bridge.async_refresh()
            except TimeoutError:
                pass                             # stock firmware: no status line, the bridge is aux
        s = self._settings()
        if s is None:
            raise HomeAssistantError("The unit's current settings are not known yet")
        return s

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        s = await self._require()
        if hvac_mode == HVACMode.OFF:
            if self.bridge.role == "main":
                await self._send_main(power=0)
            else:
                await self._send_aux("F380000")
            return
        code = HVAC_TO_MODE[hvac_mode]
        if self.bridge.role == "main":
            await self._send_main(power=1, mode=code)
        else:
            await self._send_aux(f"F380001 3801{code}")

    async def async_turn_on(self) -> None:
        s = await self._require()
        await self.async_set_hvac_mode(MODE_TO_HVAC.get(s["mode"], HVACMode.COOL))

    async def async_turn_off(self) -> None:
        await self.async_set_hvac_mode(HVACMode.OFF)

    async def async_set_temperature(self, **kwargs) -> None:
        s = await self._require()
        if (m := kwargs.get("hvac_mode")) is not None:
            await self.async_set_hvac_mode(m)
            if m == HVACMode.OFF:
                return
            mode = HVAC_TO_MODE[m]
        else:
            mode = s["mode"]
        if (t := kwargs.get(ATTR_TEMPERATURE)) is None:
            return
        if mode == "60":
            raise HomeAssistantError("Fan only mode has no temperature setpoint")
        t = int(round(max(MIN_SP, min(MAX_SP, float(t)))))
        heat = _uses_heat_sp(mode)
        if self.bridge.role == "main":
            await self._send_main(**({"heat_sp": t} if heat else {"cool_sp": t}))
        else:
            await self._send_aux(f"F38{'06' if heat else '02'}{t:02X}")

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        s = await self._require()
        code = FAN_CODES[fan_mode]
        if self.bridge.role == "main":
            await self._send_main(fan=code)
        else:
            await self._send_aux(f"F38{'08' if _uses_heat_sp(s['mode']) else '04'}{code}")
