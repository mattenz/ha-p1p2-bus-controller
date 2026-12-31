"""MQTT link to one P1P2MQTT bridge.

Passive by design: status comes only from what the bridge already publishes on <prefix>/S/... and the raw bus
packets on <prefix>/R/... (decoded into BusState for the climate entity). The ATmega prints
its main-mode status line after every 'B' command, so the existing room-temperature (BT) and settings (BS)
traffic keeps it current. This module sends to the bridge only when the user changes something (a setting, the
filter reset, a profile upload, a role switch) or presses "Refresh status"."""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import timedelta
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from homeassistant.components import mqtt
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval

from .busstate import BusState
from .const import CMD_TIMEOUT_S, MAIN_STATES, SIGNAL_STATUS, UPLOAD_CHUNK, UPLOAD_PAUSE_S

_LOGGER = logging.getLogger(__name__)

STATUS_RE = re.compile(r"Main: role=(\w+) (.*)$")
KV_RE = re.compile(r"(\w+)=(\S+)")


def parse_status(line: str) -> dict[str, Any] | None:
    """'* [MON] ... Main: role=main cfg=main state=5 src=HA T_cC=2262 ... set=1/62/21/23/11' -> dict"""
    m = STATUS_RE.search(line)
    if not m:
        return None
    st: dict[str, Any] = {"role": m.group(1)}
    for k, v in KV_RE.findall(m.group(2)):
        if k == "set":
            p = v.split("/")
            if len(p) == 5:
                st["set"] = dict(power=int(p[0]), mode=p[1].upper().zfill(2), heat_sp=int(p[2]),
                                 cool_sp=int(p[3]), fan=p[4].upper().zfill(2))
            continue
        try:
            st[k] = int(v)
        except ValueError:
            st[k] = v
    st["state_name"] = MAIN_STATES.get(st.get("state", -1), "unknown")
    return st


@dataclass
class BridgeTopics:
    prefix: str
    device: str
    bridge: str

    @property
    def status(self) -> str:
        return f"{self.prefix}/S/{self.device}/{self.bridge}"

    @property
    def raw(self) -> str:
        return f"{self.prefix}/R/{self.device}/{self.bridge}"

    @property
    def command(self) -> str:
        return f"{self.prefix}/W/{self.device}/{self.bridge}"


@dataclass
class _Waiter:
    pattern: re.Pattern
    future: asyncio.Future


class Bridge:
    """One bridge. Status is pushed to entities via the dispatcher signal SIGNAL_STATUS.format(entry_id)."""

    def __init__(self, hass: HomeAssistant, entry_id: str, topics: BridgeTopics) -> None:
        self.hass = hass
        self.entry_id = entry_id
        self.topics = topics
        self.status: dict[str, Any] = {}
        self.main_firmware: bool | None = None      # True once a main-mode status line has been seen
        self.last_messages: list[str] = []
        self.profile_status: str | None = None
        self._waiters: list[_Waiter] = []
        self._unsubs: list[Callable[[], None]] = []
        self._raw_listeners: list[Callable[[str], None]] = []
        self._raw_unsub: Callable[[], None] | None = None
        self._cmd_lock = asyncio.Lock()
        self.bus = BusState()

    # ------------------------------------------------------------------------------------------
    async def async_start(self) -> None:
        self._unsubs.append(await mqtt.async_subscribe(self.hass, self.topics.status, self._on_status, qos=0))
        self._unsubs.append(await self.async_add_raw_listener(self._on_bus))
        # re-evaluate freshness (packets stopping) even when nothing arrives
        self._unsubs.append(async_track_time_interval(self.hass, self._tick, timedelta(seconds=30)))

    async def async_stop(self) -> None:
        for u in self._unsubs:
            u()
        self._unsubs.clear()
        if self._raw_unsub:
            self._raw_unsub()
            self._raw_unsub = None

    # ------------------------------------------------------------------------------------------
    @callback
    def _on_status(self, msg) -> None:
        line = msg.payload if isinstance(msg.payload, str) else msg.payload.decode(errors="replace")
        if "Main" not in line:
            return
        for w in list(self._waiters):
            m = w.pattern.search(line)
            if m and not w.future.done():
                w.future.set_result(m)
        st = parse_status(line)
        if st is not None:
            self.status = st
            self.main_firmware = True
            async_dispatcher_send(self.hass, SIGNAL_STATUS.format(self.entry_id))
            return
        text = line[line.find("Main:"):]
        self.last_messages = (self.last_messages + [text])[-20:]
        if "profile ok" in text or "profile bad" in text:
            self.profile_status = text
        async_dispatcher_send(self.hass, SIGNAL_STATUS.format(self.entry_id))

    @callback
    def _on_bus(self, line: str) -> None:
        if self.bus.feed(line):
            async_dispatcher_send(self.hass, SIGNAL_STATUS.format(self.entry_id))

    @callback
    def _tick(self, _now=None) -> None:
        async_dispatcher_send(self.hass, SIGNAL_STATUS.format(self.entry_id))

    @property
    def role(self) -> str:
        """'main' or 'aux'; a bridge without the main-controller firmware is always aux"""
        return "main" if self.status.get("role") == "main" else "aux"

    @callback
    def _on_raw(self, msg) -> None:
        line = msg.payload if isinstance(msg.payload, str) else msg.payload.decode(errors="replace")
        for cb in list(self._raw_listeners):
            cb(line)

    async def async_add_raw_listener(self, cb: Callable[[str], None]) -> Callable[[], None]:
        """Raw bus packets (P1P2/R/...). Subscribed while someone listens (the bus state always does)."""
        self._raw_listeners.append(cb)
        if self._raw_unsub is None:
            self._raw_unsub = await mqtt.async_subscribe(self.hass, self.topics.raw, self._on_raw, qos=0)

        def remove() -> None:
            if cb in self._raw_listeners:
                self._raw_listeners.remove(cb)
            if not self._raw_listeners and self._raw_unsub:
                self._raw_unsub()
                self._raw_unsub = None
        return remove

    # ------------------------------------------------------------------------------------------
    async def async_send(self, command: str) -> None:
        _LOGGER.debug("bridge %s <- %s", self.topics.bridge, command)
        await mqtt.async_publish(self.hass, self.topics.command, command, qos=0, retain=False)

    async def async_command(self, command: str, expect: str, timeout: float = CMD_TIMEOUT_S) -> re.Match:
        """send a command and wait for a status line matching the regex 'expect' (raises TimeoutError)."""
        async with self._cmd_lock:
            fut = self.hass.loop.create_future()
            w = _Waiter(re.compile(expect), fut)
            self._waiters.append(w)
            try:
                await self.async_send(command)
                async with asyncio.timeout(timeout):
                    return await fut
            finally:
                self._waiters.remove(w)

    async def async_refresh(self) -> None:
        await self.async_command("B", r"Main: role=")

    # ------------------------------------------------------------------------------------------
    async def async_upload_profile(self, blob: bytes, progress: Callable[[str, float], None]) -> str:
        """BPE, BPW in small chunks, BPR read-back, BPC. Returns the BPC line; raises on any mismatch."""
        if self.status.get("role") == "main":
            raise RuntimeError("the bridge is running as main; the profile can only be written in the aux role")
        m = await self.async_command("BPE", r"profile (erased|locked)")
        if m.group(1) == "locked":
            raise RuntimeError("the bridge refused: profile locked (running as main)")
        n = len(blob)
        for a in range(0, n, UPLOAD_CHUNK):
            chunk = blob[a:a + UPLOAD_CHUNK]
            m = await self.async_command(f"BPW{a:04X} {chunk.hex().upper()}", rf"BPW {a:X} (\d+)")
            if int(m.group(1)) != len(chunk):
                raise RuntimeError(f"write at {a:#05x}: bridge stored {m.group(1)} of {len(chunk)} bytes")
            progress("writing", (a + len(chunk)) / n)
            await asyncio.sleep(UPLOAD_PAUSE_S)
        for a in range(0, n, 32):
            k = min(32, n - a)
            m = await self.async_command(f"BPR{a:04X} {k}", rf"BPR {a:X} ([0-9A-Fa-f]+)")
            if bytes.fromhex(m.group(1)) != blob[a:a + k]:
                raise RuntimeError(f"read-back mismatch at {a:#05x}")
            progress("verifying", (a + k) / n)
        m = await self.async_command("BPC", r"(profile ok.*|profile bad.*)")
        line = m.group(1)
        self.profile_status = line
        crc = int.from_bytes(blob[6:8], "little")
        if not line.startswith("profile ok") or f"crc={crc:X}" not in line:
            raise RuntimeError(f"bridge check failed: {line}")
        progress("done", 1.0)
        await self.async_send("B")
        return line
