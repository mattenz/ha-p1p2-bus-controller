"""What the unit and its main controller are doing, decoded from the raw bus packets (<prefix>/R/...).

Works whoever is main (the bridge or a wall controller), so the climate entity reads its state the same way in
both roles. Daikin F-series packets used (payload byte numbers, after the 3-byte header):
  000010  main -> unit   b0 power, b1 mode, b3 setpoint of the current mode, b5 fan
  400010  unit -> main   b14 unit status (bits below)
  000011  main -> unit   b5.b6 temperature the unit regulates on (integer . 1/256)
  00F038  main -> aux    b0 power, b2 mode, b4 cool setpoint, b6 cool fan, b8 heat setpoint, b10 heat fan
  40F038  aux  -> main   only sent while the bridge's auxiliary function is on (needed for aux-role writes)

Unit status bits (400010 b14), checked against the compressor speed over all recordings (Nov 2026):
  0x01 on, 0x02 compressor running or ramping, 0x08 higher capacity stage, 0x20 thermo-on (the unit is asked to
  heat/cool), 0x80 indoor fan stopped. Defrost has not been seen yet (no winter recording)."""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from .learner.core import parse_payload

ST_ON = 0x01
ST_COMPRESSOR = 0x02
ST_THERMO_ON = 0x20
ST_FAN_STOPPED = 0x80

FRESH_S = 60          # a packet older than this no longer counts
AUX_FRESH_S = 30      # 40F038 seen this recently = the bridge's auxiliary function is on


def _code(b: int) -> str:
    return f"{b:02X}"


@dataclass
class BusState:
    power: int | None = None
    mode: str | None = None           # "61" etc (000010 b1)
    setpoint: int | None = None       # setpoint of the current mode (000010 b3)
    fan: str | None = None            # current fan code, change marker 0x80 removed
    cool_sp: int | None = None        # from 00F038 (only while an aux controller answers)
    heat_sp: int | None = None
    cool_fan: str | None = None
    heat_fan: str | None = None
    control_temp: float | None = None  # 000011
    unit_status: int | None = None     # 400010 b14
    t: dict[str, float] = field(default_factory=dict)   # last time each packet was seen (monotonic)

    def fresh(self, key: str, age: float = FRESH_S) -> bool:
        return time.monotonic() - self.t.get(key, -1e9) < age

    @property
    def aux_active(self) -> bool:
        return self.fresh("40F038", AUX_FRESH_S)

    def feed(self, payload: str) -> bool:
        """one raw MQTT payload; returns True if anything the entities show changed"""
        r = parse_payload(payload)
        if not r:
            return False
        b = r[1]                      # CRC already checked and removed
        h, p = b[:3].hex().upper(), b[3:]
        before = self._snapshot()
        if h == "000010" and len(p) >= 6:
            self.power, self.mode, self.setpoint, self.fan = p[0] & 1, _code(p[1]), p[3], _code(p[5] & 0x7F)
        elif h == "400010" and len(p) >= 15:
            self.unit_status = p[14]
        elif h == "000011" and len(p) >= 7:
            self.control_temp = round(p[5] + p[6] / 256, 2)
        elif h == "00F038" and len(p) >= 11:
            self.cool_sp, self.cool_fan, self.heat_sp, self.heat_fan = p[4], _code(p[6] & 0x7F), p[8], _code(p[10] & 0x7F)
        elif h != "40F038":
            return False
        self.t[h] = time.monotonic()
        return self._snapshot() != before

    def _snapshot(self):
        return (self.power, self.mode, self.setpoint, self.fan, self.cool_sp, self.heat_sp, self.cool_fan,
                self.heat_fan, self.control_temp, self.unit_status, self.aux_active)

    # ---- unit status ---------------------------------------------------------------------------
    @property
    def thermo_on(self) -> bool | None:
        if self.unit_status is None or not self.fresh("400010"):
            return None
        return bool(self.unit_status & ST_THERMO_ON)

    @property
    def compressor(self) -> bool | None:
        if self.unit_status is None or not self.fresh("400010"):
            return None
        return bool(self.unit_status & ST_COMPRESSOR)
