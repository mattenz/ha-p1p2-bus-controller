"""Optional "learn to be main" session: passive learning from raw bus packets, analysis, profile upload.

Learning is OFF unless the user starts it from the integration's options. While it runs, nothing is sent to the
bus by this code: it only reads the P1P2/R topic. The learner state is pickled to the config directory so a
restart of Home Assistant does not lose what was learned (it is our own data, never loaded from elsewhere).
"""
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
from .const import LEARN_GUIDANCE, LEARN_SAVE_S, SIGNAL_LEARN
from .learner.core import Learner
from .learner.encoder import encode

_LOGGER = logging.getLogger(__name__)

STATE_IDLE, STATE_LEARNING, STATE_ANALYSING, STATE_READY, STATE_UPLOADING, STATE_UPLOADED, STATE_ERROR = (
    "idle", "learning", "analysing", "ready", "uploading", "uploaded", "error")


class LearningSession:
    def __init__(self, hass: HomeAssistant, bridge: Bridge, entry_id: str) -> None:
        self.hass = hass
        self.bridge = bridge
        self.entry_id = entry_id
        self.path = hass.config.path(".storage", f"p1p2_bus_controller.learn.{entry_id}.pickle")
        self.learner: Learner | None = None
        self.state = STATE_IDLE
        self.started: str | None = None
        self.report: dict[str, Any] | None = None
        self.profile_blob: bytes | None = None
        self.profile_text: str | None = None
        self.upload_progress: tuple[str, float] | None = None
        self.error: str | None = None
        self._unsub_raw = None
        self._unsub_save = None
        self._last_signal = 0.0
        self._busy = False            # learner handed to an executor job: packets are skipped meanwhile

    # ------------------------------------------------------------------------------------------
    async def async_load(self) -> None:
        """resume a session that was running when Home Assistant stopped"""
        data = await self.hass.async_add_executor_job(self._read)
        if not data:
            return
        self.learner = data["learner"]
        self.started = data.get("started")
        if data.get("running"):
            await self.async_start(resume=True)

    def _read(self):
        if not os.path.exists(self.path):
            return None
        try:
            with open(self.path, "rb") as f:
                return pickle.load(f)
        except Exception as e:                  # corrupt or from an incompatible version: start over
            _LOGGER.warning("learning state not loaded (%s); starting over", e)
            return None

    def _write(self, running: bool) -> None:
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "wb") as f:
            pickle.dump({"learner": self.learner, "started": self.started, "running": running}, f)
        os.replace(tmp, self.path)

    async def _job(self, fn, *args):
        """run fn in the executor with packet feeding paused (the learner is not thread-safe)"""
        self._busy = True
        try:
            return await self.hass.async_add_executor_job(fn, *args)
        finally:
            self._busy = False

    async def async_save(self, _now=None) -> None:
        if self.learner is not None and not self._busy:
            await self._job(self._write, self.state == STATE_LEARNING)

    # ------------------------------------------------------------------------------------------
    async def async_start(self, resume: bool = False) -> None:
        if self.state == STATE_LEARNING:
            return
        if self.learner is None or not resume:
            self.learner = Learner()
            self.started = dt_util.now().isoformat(timespec="seconds")
        self.report = None
        self.profile_blob = None
        self.state = STATE_LEARNING
        self._unsub_raw = await self.bridge.async_add_raw_listener(self._on_raw)
        self._unsub_save = async_track_time_interval(self.hass, self.async_save, timedelta(seconds=LEARN_SAVE_S))
        await self.async_save()
        self._signal(force=True)

    async def async_stop(self, keep: bool = True) -> None:
        if self._unsub_raw:
            self._unsub_raw()
            self._unsub_raw = None
        if self._unsub_save:
            self._unsub_save()
            self._unsub_save = None
        if self.state == STATE_LEARNING:
            self.state = STATE_IDLE
        if keep:
            await self.async_save()
        else:
            self.learner = None
            self.report = None
            self.profile_blob = None
            self.state = STATE_IDLE
            await self.hass.async_add_executor_job(lambda: os.path.exists(self.path) and os.remove(self.path))
        self._signal(force=True)

    async def async_unload(self) -> None:
        running = self.state == STATE_LEARNING
        if self._unsub_raw:
            self._unsub_raw()
            self._unsub_raw = None
        if self._unsub_save:
            self._unsub_save()
            self._unsub_save = None
        if self.learner is not None and not self._busy:
            await self._job(self._write, running)

    @callback
    def _on_raw(self, payload: str) -> None:
        if self.learner is None or self._busy:
            return
        self.learner.feed_payload(time.time(), payload)
        self._signal()

    @callback
    def _signal(self, force: bool = False) -> None:
        now = time.monotonic()
        if force or now - self._last_signal > 10:
            self._last_signal = now
            async_dispatcher_send(self.hass, SIGNAL_LEARN.format(self.entry_id))

    # ------------------------------------------------------------------------------------------
    def readiness(self) -> dict[str, Any]:
        if self.learner is None:
            return {"ready": False, "checks": {}, "todo": []}
        r = self.learner.readiness()
        r["todo"] = [LEARN_GUIDANCE.get(k, k) for k, ok in r["checks"].items() if not ok]
        r["requests"] = self.learner.requests
        return r

    async def async_analyse(self) -> dict[str, Any]:
        """full analysis + encoding (executor). Sets report / profile_blob."""
        if self.learner is None:
            raise RuntimeError("nothing learned yet")
        prev = self.state
        self.state = STATE_ANALYSING
        self._signal(force=True)
        try:
            result = await self._job(self.learner.result)
            prof, rep = await self.hass.async_add_executor_job(encode, result)
        except Exception as e:
            self.state, self.error = STATE_ERROR, f"analysis failed: {e}"
            self._signal(force=True)
            raise
        self.report = rep.as_dict()
        self.report["identity"] = {k: result["identity"].get(k) for k in ("outdoor_model", "indoor_model")}
        if prof is not None:
            self.profile_blob = prof.pack()
            self.profile_text = prof.describe()
            self.report["size"] = len(self.profile_blob)
        else:
            self.profile_blob = None
            self.profile_text = None
        self.state = STATE_READY if prof is not None else (STATE_LEARNING if prev == STATE_LEARNING else STATE_IDLE)
        self._signal(force=True)
        return self.report

    async def async_upload(self) -> str:
        if not self.profile_blob:
            raise RuntimeError("no complete profile yet: analyse first")
        self.state = STATE_UPLOADING
        self.error = None

        def progress(stage: str, frac: float) -> None:
            self.upload_progress = (stage, frac)
            self._signal(force=True)
        try:
            line = await self.bridge.async_upload_profile(self.profile_blob, progress)
        except Exception as e:
            self.state, self.error = STATE_ERROR, str(e)
            self._signal(force=True)
            raise
        self.state = STATE_UPLOADED
        self._signal(force=True)
        return line
