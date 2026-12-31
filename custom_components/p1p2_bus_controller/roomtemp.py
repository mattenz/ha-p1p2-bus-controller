"""Sends a Home Assistant temperature sensor to the bridge as the room temperature (BT<f8.8 hex>), so the unit
regulates on it while the bridge is main. Replaces the 'send room temperature to bridge' automation.

Chosen with the "Room temperature sensor" dropdown (select.py). Sent on every change and every 5 minutes
(keep-alive; the bridge falls back to the unit's intake sensor after its HA timeout), at most once every 7 s (about
the rate a wall controller sends it). Accepted range 5..35 °C; outside
it, or when the sensor is unavailable, BTX tells the bridge HA has no valid value. Nothing is sent in the aux role.

Stop margins (number.py): the unit stops cooling when the temperature it is sent is 0.5 °C below the setpoint, and
stops heating when it is 0.5 °C above, and has no setting for less. With a smaller cooling margin, a room below the
setpoint is sent as slightly colder than it is, so the unit reaches its stop point sooner; with a smaller heating
margin, a room above the setpoint is sent as slightly warmer. Only in that mode: the start points are unchanged.
"""
from __future__ import annotations

import logging
import time
from collections import deque
from datetime import timedelta

from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.event import async_call_later, async_track_state_change_event, async_track_time_interval

from .bridge import Bridge
from .const import SIGNAL_STATUS, UNIT_STOP_MARGIN

_LOGGER = logging.getLogger(__name__)

KEEPALIVE_S = 300
MIN_GAP_S = 7
T_MIN, T_MAX = 5.0, 35.0
MODE_HEAT, MODE_COOL = "61", "62"


def bt_command(value) -> str:
    try:
        t = float(value)
    except (TypeError, ValueError):
        return "BTX"
    if not T_MIN <= t <= T_MAX:
        return "BTX"
    return f"BT{round(t * 256):04X}"


def adjust(t: float, setpoint: float, margin: float, heating: bool = False) -> float:
    """the temperature to send so the unit stops 'margin' past the setpoint instead of UNIT_STOP_MARGIN"""
    way = 1 if heating else -1                 # heating goes past the setpoint upwards, cooling downwards
    gap = (t - setpoint) * way
    if gap <= 0 or not 0 < margin < UNIT_STOP_MARGIN:
        return t
    return t + way * min(gap / margin, 1.0) * (UNIT_STOP_MARGIN - margin)


class RoomTempSender:
    def __init__(self, hass: HomeAssistant, bridge: Bridge, entity_id: str, margins: dict[str, float]) -> None:
        """margins: stop margin by mode code (MODE_COOL, MODE_HEAT)"""
        self.hass, self.bridge, self.entity_id, self.margins = hass, bridge, entity_id, dict(margins)
        self._unsubs = []
        self._last = 0.0
        self._pending = None
        self._setpoint = self._active_setpoint()
        self._recent: deque[tuple[float, float]] = deque(maxlen=3)   # (sent, real), newest last

    def start(self) -> None:
        self._unsubs.append(async_track_state_change_event(self.hass, [self.entity_id], self._changed))
        self._unsubs.append(async_track_time_interval(self.hass, self._keepalive, timedelta(seconds=KEEPALIVE_S)))
        self._unsubs.append(async_dispatcher_connect(
            self.hass, SIGNAL_STATUS.format(self.bridge.entry_id), self._status))
        self._schedule(0)

    def stop(self) -> None:
        for u in self._unsubs:
            u()
        self._unsubs.clear()
        if self._pending:
            self._pending()
            self._pending = None

    def set_margin(self, mode: str, margin: float) -> None:
        self.margins[mode] = margin
        self._changed()

    def real_temp(self, seen: float) -> float:
        """the real room temperature behind a temperature seen on the bus or in the status line"""
        return next((real for sent, real in reversed(self._recent) if abs(sent - seen) < 0.015), seen)

    def _active_setpoint(self) -> tuple[str, int] | None:
        """(mode, setpoint) in cool and heat mode; None in every other mode or when off. From the bus when it has been
        seen: the status line only follows the bridge's commands, so it can miss a change made on the wall controller"""
        b = self.bridge.bus
        if b.fresh("000010"):
            power, mode, sp = b.power, b.mode, b.setpoint
        elif s := self.bridge.status.get("set"):
            power, mode, sp = s["power"], s["mode"], s["heat_sp"] if s["mode"] == MODE_HEAT else s["cool_sp"]
        else:
            return None
        return (mode, sp) if power and sp is not None and mode in (MODE_COOL, MODE_HEAT) else None

    @callback
    def _status(self) -> None:
        if (sp := self._active_setpoint()) != self._setpoint:  # mode or setpoint changed: the adjustment did too
            self._setpoint = sp
            if min(self.margins.values()) < UNIT_STOP_MARGIN:
                self._changed()

    @callback
    def _changed(self, _event: Event | None = None) -> None:
        self._schedule(max(0.0, self._last + MIN_GAP_S - time.monotonic()))

    @callback
    def _keepalive(self, _now=None) -> None:
        self._schedule(0)

    @callback
    def _schedule(self, delay: float) -> None:
        if self._pending:                      # a send is already due; it reads the latest value
            return
        self._pending = async_call_later(self.hass, delay, self._send)

    async def _send(self, _now=None) -> None:
        self._pending = None
        if not self.bridge.status:             # role not known yet (e.g. after an HA restart): ask once
            try:
                await self.bridge.async_refresh()
            except TimeoutError:
                return                         # no main-controller firmware answering
        if self.bridge.role != "main":
            return
        st = self.hass.states.get(self.entity_id)
        cmd = bt_command(st.state if st else None)
        if cmd != "BTX":
            real = float(st.state)
            sent = real
            if active := self._active_setpoint():
                mode, sp = active
                sent = adjust(real, sp, self.margins.get(mode, UNIT_STOP_MARGIN), heating=mode == MODE_HEAT)
            cmd = bt_command(sent)
            self._recent.append((round(sent, 2), round(real, 2)))
        self._last = time.monotonic()
        _LOGGER.debug("room temperature %s -> %s", self.entity_id, cmd)
        await self.bridge.async_send(cmd)
