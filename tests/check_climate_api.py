"""Stand-alone check of the climate entity against the installed Home Assistant release, without the pytest plugin
(pytest-homeassistant-custom-component lags behind new HA releases). Builds the entity on a stub bridge, reads its
state the way HA does, and fails on any deprecation warning HA logs for it.

    python tests/check_climate_api.py
"""
import asyncio
import logging
import os
import sys
import types

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import homeassistant.const as hac  # noqa: E402  (import HA first: it aliases httpx)
from homeassistant.components.climate import ClimateEntity  # noqa: E402,F401


class Warnings(logging.Handler):
    def __init__(self):
        super().__init__(logging.WARNING)
        self.msgs = []

    def emit(self, record):
        self.msgs.append(record.getMessage())


W = Warnings()                       # before the component is imported: HA may report at class creation
logging.getLogger().addHandler(W)

from custom_components.p1p2_bus_controller.busstate import BusState  # noqa: E402
from custom_components.p1p2_bus_controller.climate import P1P2Climate  # noqa: E402
from custom_components.p1p2_bus_controller.learner.core import crc  # noqa: E402


def pkt(hexstr):
    b = bytes.fromhex(hexstr)
    return f"R 2026-12-05 12:00:00 T  0.024: {(b + bytes([crc(b)])).hex().upper()}"


async def main():
    w = W
    bridge = types.SimpleNamespace(status={}, bus=BusState(), role="aux",
                                   topics=types.SimpleNamespace(device="P1P2MQTT", bridge="bridge0"))
    entry = types.SimpleNamespace(runtime_data=types.SimpleNamespace(bridge=bridge, learning=None), entry_id="x")
    for p in ("000010016201170011000200000000008140000000000000", "00F038010062021700110014001101002A18C03880EB04",
              "000011000000000016C800000000000000000000", "40001001006101160011203A00000000002700000000 80".replace(" ", "")):
        bridge.bus.feed(pkt(p))
    ent = P1P2Climate(entry)
    ent.hass = types.SimpleNamespace(config=types.SimpleNamespace(units=types.SimpleNamespace(
        temperature_unit=hac.UnitOfTemperature.CELSIUS)))
    attrs = {**ent.capability_attributes, **ent.state_attributes}
    print("HA", hac.__version__, "state", ent.state, {k: attrs.get(k) for k in
                                                      ("current_temperature", "temperature", "fan_mode", "hvac_action",
                                                       "min_temp", "max_temp")})
    assert ent.state == "cool" and attrs["temperature"] == 23 and attrs["current_temperature"] == 22.8
    assert attrs["hvac_action"] == "cooling" and attrs["fan_mode"] == "low"
    # bridge main, cooling stop margin 0.3: the bus shows the adjusted 22.5, the entity the real 22.7
    from custom_components.p1p2_bus_controller.roomtemp import RoomTempSender
    bridge.role, bridge.status = "main", {"role": "main", "set": dict(power=1, mode="62", heat_sp=22, cool_sp=23, fan="11")}
    sent = []

    async def send(cmd):
        sent.append(cmd)
    bridge.async_send = send
    room = RoomTempSender(types.SimpleNamespace(states={"sensor.r": types.SimpleNamespace(state="22.7")}), bridge,
                          "sensor.r", {"62": 0.3, "61": 0.5})
    entry.runtime_data.room = room
    await room._send()
    assert sent == ["BT1680"], sent
    bridge.bus.feed(pkt("000011000000000016800000000000000000000000"[:40]))
    assert ent.native_current_temperature == 22.7
    print("stop margin: sent 22.5, shown", ent.native_current_temperature)
    mine = [m for m in w.msgs if "p1p2" in m.lower() or "P1P2Climate" in m]
    assert not mine, mine
    print("no deprecation warnings")


asyncio.run(main())
