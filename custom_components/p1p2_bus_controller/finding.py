"""Find sensors: listens to the bus (sends nothing), suggests where the heat pump's readings are, and reads the ones
the user accepted.

Off unless the user starts it from the integration's options. The samples are pickled to the config directory so a
restart does not lose them (our own data, never loaded from elsewhere). The analysis is in learner/finder.py."""
from __future__ import annotations

import logging
import os
import pickle
import time
from datetime import timedelta
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util

from .bridge import Bridge
from .const import FIND_SAVE_S, FOUND_LIMITS, FOUND_STALE_S, SIGNAL_FOUND
from .learner.core import PAYLOAD_RE, crc
from .learner.finder import Finder, decode

_LOGGER = logging.getLogger(__name__)


def state_path(hass: HomeAssistant, entry_id: str) -> str:
    return hass.config.path(".storage", f"p1p2_bus_controller.find.{entry_id}.pickle")


class FindSession:
    def __init__(self, hass: HomeAssistant, bridge: Bridge, entry_id: str) -> None:
        self.hass = hass
        self.bridge = bridge
        self.path = state_path(hass, entry_id)
        self.finder: Finder | None = None
        self.running = False
        self.started: str | None = None
        self.outdoor: str | None = None             # entities to compare with
        self.power: str | None = None
        self.result: dict[str, Any] | None = None
        self._unsubs: list = []
        self._busy = False                          # finder handed to an executor job: packets are skipped meanwhile

    async def async_load(self) -> None:
        """resume a session that was running when Home Assistant stopped"""
        if not (data := await self.hass.async_add_executor_job(self._read)):
            return
        self.finder, self.started = data["finder"], data["started"]
        self.outdoor, self.power = data["outdoor"], data["power"]
        if data["running"]:
            await self._listen()

    def _read(self):
        if not os.path.exists(self.path):
            return None
        try:
            with open(self.path, "rb") as f:
                return pickle.load(f)
        except Exception as e:                      # corrupt or from an incompatible version: start over
            _LOGGER.warning("sensor search not loaded (%s); starting over", e)
            return None

    def _write(self, running: bool) -> None:
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "wb") as f:
            pickle.dump({"finder": self.finder, "started": self.started, "outdoor": self.outdoor,
                         "power": self.power, "running": running}, f)
        os.replace(tmp, self.path)

    async def _job(self, fn, *args):
        self._busy = True
        try:
            return await self.hass.async_add_executor_job(fn, *args)
        finally:
            self._busy = False

    async def async_save(self, _now=None) -> None:
        if self.finder is not None and not self._busy:
            await self._job(self._write, self.running)

    async def _listen(self) -> None:
        self.running = True
        self._unsubs = [await self.bridge.async_add_raw_listener(self._on_raw),
                        async_track_time_interval(self.hass, self.async_save, timedelta(seconds=FIND_SAVE_S))]

    def _unlisten(self) -> None:
        for u in self._unsubs:
            u()
        self._unsubs = []

    async def async_start(self, outdoor: str | None, power: str | None) -> None:
        if self.running:
            return
        self.finder = Finder()
        self.result = None
        self.started = dt_util.now().isoformat(timespec="seconds")
        self.outdoor, self.power = outdoor, power
        await self._listen()
        await self.async_save()

    async def async_stop(self, keep: bool = True) -> None:
        self._unlisten()
        self.running = False
        if keep:
            await self.async_save()
        else:
            self.finder = self.result = self.started = None
            await self.hass.async_add_executor_job(lambda: os.path.exists(self.path) and os.remove(self.path))

    async def async_unload(self) -> None:
        self._unlisten()
        await self.async_save()

    @callback
    def _on_raw(self, payload: str) -> None:
        if self.finder is not None and not self._busy:
            self.finder.feed_payload(time.time(), payload)

    @callback
    def filter_reset(self) -> None:
        """the filter sign was just reset (our button, or the user says so)"""
        if self.running and self.finder is not None:
            self.finder.filter_reset(time.time())

    @property
    def hours(self) -> float:
        return round(len(self.finder.rows) / 60, 1) if self.finder else 0.0

    async def _statistics(self, entity_id: str | None, unit_class: str, unit: str) -> dict[int, float]:
        """hourly means of an entity since the search started"""
        if not entity_id or not self.finder or not self.finder.minutes or "recorder" not in self.hass.config.components:
            return {}
        from homeassistant.components.recorder import get_instance
        from homeassistant.components.recorder.statistics import statistics_during_period
        start = dt_util.utc_from_timestamp(self.finder.minutes[0] // 60 * 3600)
        got = await get_instance(self.hass).async_add_executor_job(
            statistics_during_period, self.hass, start, None, {entity_id}, "hour", {unit_class: unit}, {"mean"})
        return {int(r["start"]): r["mean"] for r in got.get(entity_id, []) if r.get("mean") is not None}

    async def async_analyse(self) -> dict[str, Any]:
        if self.finder is None:
            raise RuntimeError("nothing recorded yet")
        outdoor = await self._statistics(self.outdoor, "temperature", "°C")
        power = await self._statistics(self.power, "power", "W")
        self.result = await self._job(self.finder.analyse, outdoor, power)
        return self.result


class FoundValues:
    """current values of the accepted sensors, read from the bus"""

    def __init__(self, hass: HomeAssistant, bridge: Bridge, entry_id: str, specs: list[dict[str, Any]]) -> None:
        self.hass = hass
        self.bridge = bridge
        self.signal = SIGNAL_FOUND.format(entry_id)
        self.specs = {s["key"]: s for s in specs}
        self._headers = {s["header"] for s in specs}
        self._last: dict[str, tuple[float, bytes]] = {}
        self._unsub = None

    async def async_start(self) -> None:
        if self.specs:
            self._unsub = await self.bridge.async_add_raw_listener(self._on_raw)

    def stop(self) -> None:
        if self._unsub:
            self._unsub()
            self._unsub = None

    @callback
    def _on_raw(self, line: str) -> None:
        m = PAYLOAD_RE.match(line.strip())
        if not m or (h := m[2][:6].upper()) not in self._headers or len(m[2]) % 2:
            return
        b = bytes.fromhex(m[2])
        if len(b) < 5 or crc(b[:-1]) != b[-1]:
            return
        old = self._last.get(h)
        self._last[h] = time.monotonic(), b[3:-1]
        if old is None or old[1] != b[3:-1]:
            async_dispatcher_send(self.hass, self.signal)

    def value(self, key: str) -> float | None:
        """None when the packet stopped coming or the value can't be right for this reading"""
        s = self.specs[key]
        t, p = self._last.get(s["header"], (0.0, b""))
        if not p or time.monotonic() - t > FOUND_STALE_S:
            return None
        v = decode(p, s["pos"], s["kind"])
        lo, hi = FOUND_LIMITS.get(key, (0, 65534))
        return None if v is None or not lo <= v <= hi else round(v * s.get("scale", 1), 2)
