"""Config flow (MQTT discovery or manual) and options flow (learn to be main, upload, role switch)."""
from __future__ import annotations

import asyncio
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers.selector import (EntitySelector, EntitySelectorConfig, SelectOptionDict, SelectSelector,
                                            SelectSelectorConfig, SelectSelectorMode)
from homeassistant.helpers.service_info.mqtt import MqttServiceInfo

from .const import (CONF_BRIDGE, CONF_DEVICE, CONF_FOUND, CONF_PREFIX, DEFAULT_BRIDGE, DEFAULT_DEVICE, DEFAULT_PREFIX,
                    DESIG_WINDOW_S, DOMAIN, FAN_NAMES, LEARN_GUIDANCE, LEARN_LABELS, MODE_NAMES)


def _names(codes, table) -> str:
    """codes -> 'fan, heat, cool and dry' in table order; unknown codes shown as 'code XX'"""
    codes = list(codes or [])
    names = [table[c] for c in table if c in codes] + [f"code {c}" for c in sorted(codes) if c not in table]
    return ", ".join(names[:-1]) + " and " + names[-1] if len(names) > 1 else "".join(names)


def _plain_analysis(rep: dict, rd: dict) -> tuple[str, str]:
    """analysis report + readiness -> (verdict, details) in plain language; the technical report stays in
    diagnostics"""
    lines = []
    ident = rep.get("identity") or {}
    if ident.get("indoor_model") or ident.get("outdoor_model"):
        lines.append(f"**Your system:** indoor unit {ident.get('indoor_model') or '?'}, "
                     f"outdoor unit {ident.get('outdoor_model') or '?'}.")
    learned = []
    if rd.get("modes"):
        learned.append(f"Modes: {_names(rd['modes'], MODE_NAMES)}")
    sps = rd.get("setpoints") or []
    if len(sps) > 1:
        learned.append(f"Setpoints from {min(sps)} to {max(sps)} °C")
    if rd.get("fans"):
        learned.append(f"Fan speeds: {_names(rd['fans'], FAN_NAMES)}")
    if len(rd.get("power") or []) > 1:
        learned.append("Switching off and on")
    if rd.get("checks", {}).get("aux change flags seen (00F038)"):
        learned.append("How the wall controller reports its changes")
    if learned:
        lines.append(f"**What it learned** from {rd.get('requests', 0):,} messages:\n"
                     + "\n".join(f"- {x}" for x in learned))
    if rep.get("ok"):
        return "✅ Ready to upload", ("Home Assistant has learned everything it needs to run your system as the "
                                     "main controller.\n\n" + "\n\n".join(lines))
    todo, other = [], 0
    for m in rep.get("missing", []):
        k = m[len("checklist: "):] if m.startswith("checklist: ") else None
        if k is not None:
            todo.append(f"{LEARN_LABELS.get(k, k)}: {LEARN_GUIDANCE.get(k, '')}".rstrip(": "))
        else:
            other += 1
    if other:
        todo.append(f"{other} detail{'s' if other > 1 else ''} of how your system talks could not be worked out "
                    "yet. Keep learning for longer, then analyse again.")
    lines.append("**Still needed:**\n" + "\n".join(f"- {x}" for x in todo or ["(see Download diagnostics)"]))
    return "⚠ Not ready yet", "\n\n".join(lines)


FOUND_NAMES = {
    "compressor_frequency": "Compressor frequency", "outdoor_temperature": "Outdoor temperature",
    "outdoor_coil_temperature": "Outdoor coil temperature", "indoor_coil_temperature": "Indoor coil temperature",
    "discharge_temperature": "Discharge temperature", "energy_used": "Energy used",
    "hours_since_power_up": "Hours since power-up", "filter_sign": "Filter needs cleaning"}

SWITCH_METHODS = ["designate", "already_sub", "second_controller"]


def _select(options: list[str], key: str) -> SelectSelector:
    return SelectSelector(SelectSelectorConfig(options=options, translation_key=key, mode=SelectSelectorMode.LIST))


_LOGGER = logging.getLogger(__name__)


class P1P2ConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._data: dict[str, str] = {}

    async def async_step_mqtt(self, discovery_info: MqttServiceInfo) -> ConfigFlowResult:
        # status topic <prefix>/S/<device>/<bridge>
        parts = discovery_info.topic.split("/")
        if len(parts) != 4 or parts[1] != "S":
            return self.async_abort(reason="not_supported")
        self._data = {CONF_PREFIX: parts[0], CONF_DEVICE: parts[2], CONF_BRIDGE: parts[3]}
        await self.async_set_unique_id(f"{parts[2]}/{parts[3]}")
        self._abort_if_unique_id_configured()
        self.context["title_placeholders"] = {"name": f"{parts[2]} {parts[3]}"}
        return await self.async_step_confirm()

    async def async_step_confirm(self, user_input=None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(title=f"{self._data[CONF_DEVICE]} {self._data[CONF_BRIDGE]}", data=self._data)
        return self.async_show_form(step_id="confirm", description_placeholders={
            "device": self._data[CONF_DEVICE], "bridge": self._data[CONF_BRIDGE]})

    async def async_step_user(self, user_input=None) -> ConfigFlowResult:
        if user_input is not None:
            await self.async_set_unique_id(f"{user_input[CONF_DEVICE]}/{user_input[CONF_BRIDGE]}")
            self._abort_if_unique_id_configured()
            return self.async_create_entry(title=f"{user_input[CONF_DEVICE]} {user_input[CONF_BRIDGE]}", data=user_input)
        return self.async_show_form(step_id="user", data_schema=vol.Schema({
            vol.Required(CONF_PREFIX, default=DEFAULT_PREFIX): str,
            vol.Required(CONF_DEVICE, default=DEFAULT_DEVICE): str,
            vol.Required(CONF_BRIDGE, default=DEFAULT_BRIDGE): str,
        }))

    @staticmethod
    @callback
    def async_get_options_flow(config_entry) -> OptionsFlow:
        return P1P2OptionsFlow()


class P1P2OptionsFlow(OptionsFlow):
    """Menu: learn to be main (optional), upload the learned profile, switch roles."""

    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._result: str | None = None
        self._recording: str | None = None
        self._fresh = False                          # the last step was a progress step

    @property
    def _rt(self):
        return self.config_entry.runtime_data

    def _answers(self, user_input):
        """input of a step that follows a progress step: when the job is done at once, Home Assistant passes on the
        answers given before it, which are not for this step"""
        if self._fresh:
            self._fresh = False
            return None
        return user_input

    def _done(self) -> ConfigFlowResult:
        return self.async_create_entry(data=dict(self.config_entry.options))

    async def async_step_init(self, user_input=None) -> ConfigFlowResult:
        lr = self._rt.learning
        opts = ["learn_status"] if lr.state in ("learning", "replaying") else ["learn_intro"]
        if lr.learner is not None and lr.state != "replaying":
            opts.append("analyse")
        if lr.profile_blob:
            opts.append("upload")
        opts += ["find_status" if self._rt.finding.finder else "find_sensors", "switch_to_main", "switch_to_aux"]
        return self.async_show_menu(step_id="init", menu_options=opts)

    # ---- find sensors --------------------------------------------------------------------------
    async def async_step_find_sensors(self, user_input=None) -> ConfigFlowResult:
        """start listening; optional entities to compare with"""
        if user_input is not None:
            await self._rt.finding.async_start(user_input.get("outdoor"), user_input.get("power"))
            return self._done()

        def sensor(device_class):
            return EntitySelector(EntitySelectorConfig(domain="sensor", device_class=device_class))
        return self.async_show_form(step_id="find_sensors", data_schema=vol.Schema({
            vol.Optional("outdoor"): sensor("temperature"), vol.Optional("power"): sensor("power")}))

    async def async_step_find_status(self, user_input=None) -> ConfigFlowResult:
        fs = self._rt.finding
        if user_input is not None:
            action = user_input["action"]
            if action == "suggest":
                return await self.async_step_find_analyse()
            if action == "filter_reset":
                fs.filter_reset()
            elif action == "stop":
                await fs.async_stop()
            elif action == "discard":
                await fs.async_stop(keep=False)
            return self._done()
        actions = ["suggest"] + (["filter_reset", "keep", "stop"] if fs.running else []) + ["discard"]
        return self.async_show_form(
            step_id="find_status",
            data_schema=vol.Schema({vol.Required("action", default="suggest"): _select(actions, "find_action")}),
            description_placeholders={"state": "Listening" if fs.running else "Stopped", "started": fs.started or "-",
                                      "hours": str(fs.hours)})

    async def async_step_find_analyse(self, user_input=None) -> ConfigFlowResult:
        if self._task is None:
            self._result = None
            self._task = self.hass.async_create_task(self._rt.finding.async_analyse())
        if not self._task.done():
            return self.async_show_progress(step_id="find_analyse", progress_action="finding", progress_task=self._task)
        try:
            self._task.result()
        except Exception as e:                       # noqa: BLE001
            _LOGGER.exception("sensor search failed")
            self._result = str(e)
        self._task = None
        self._fresh = True
        return self.async_show_progress_done(next_step_id="find_results")

    async def async_step_find_results(self, user_input=None) -> ConfigFlowResult:
        """the user ticks which suggestions become sensors; unticking one that was added removes it"""
        user_input = self._answers(user_input)
        res = (None if self._result else self._rt.finding.result) or {"found": [], "notes": {}}
        old = {s["key"]: s for s in self.config_entry.options.get(CONF_FOUND, [])}
        new = {s.key: s for s in res["found"]}
        if user_input is not None:
            keep = []
            for k in user_input.get("sensors", []):
                s = new.get(k)
                keep.append(old[k] if s is None else
                            {"key": k, "header": s.header, "pos": s.pos, "kind": s.kind, "scale": s.scale})
            options = {**self.config_entry.options, CONF_FOUND: keep}
            self.hass.config_entries.async_update_entry(self.config_entry, options=options)
            self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)
            return self.async_create_entry(data=options)
        lines = [f"- **{FOUND_NAMES[s.key]}** ({s.confidence}): {'; '.join(s.evidence)}. Found at {s.place}."
                 + (f" Also possible: {', '.join(s.alternatives)}." if s.alternatives else "") for s in new.values()]
        notes = [f"- {FOUND_NAMES[k]}: {v}" for k, v in res["notes"].items()]
        choices = [SelectOptionDict(value=k, label=FOUND_NAMES[k] + ("" if k in new else " (added earlier)"))
                   for k in FOUND_NAMES if k in new or k in old]
        ticked = [c["value"] for c in choices if c["value"] in old
                  or c["value"] in new and new[c["value"]].confidence != "possible"]
        schema = vol.Schema({vol.Optional("sensors", default=ticked): SelectSelector(SelectSelectorConfig(
            options=choices, multiple=True, mode=SelectSelectorMode.LIST))} if choices else {})
        return self.async_show_form(step_id="find_results", data_schema=schema, description_placeholders={
            "found": self._result or "\n".join(lines) or "Nothing yet.", "notes": "\n".join(notes) or "- nothing"})

    # ---- learning ------------------------------------------------------------------------------
    async def async_step_learn_intro(self, user_input=None) -> ConfigFlowResult:
        """why and what: shown before anything starts; learning only starts with the box ticked.
        Source: listen to the live bus (wall controller main), or a recording made while it was main."""
        errors = {}
        st = self._rt.bridge.status
        if user_input is not None:
            if not user_input.get("understood"):
                errors["base"] = "confirm_required"
            elif user_input.get("source") == "recording":
                return await self.async_step_learn_recording()
            elif st.get("role") == "main":
                errors["base"] = "already_main"
            else:
                await self._rt.learning.async_start()
                return self._done()
        return self.async_show_form(step_id="learn_intro", errors=errors,
                                    data_schema=vol.Schema({
                                        vol.Required("source", default="live"): _select(["live", "recording"], "learn_source"),
                                        vol.Required("understood", default=False): bool}))

    async def async_step_learn_recording(self, user_input=None) -> ConfigFlowResult:
        """pick a p1p2_logger recording from <config>/p1p2_bus_controller"""
        lr = self._rt.learning
        files = await self.hass.async_add_executor_job(lr.list_recordings)
        errors = {}
        if user_input is not None and user_input.get("recording") in files:
            self._recording = user_input["recording"]
            return await self.async_step_replay()
        if not files:
            errors["base"] = "no_recordings"
            schema = vol.Schema({})
        else:
            schema = vol.Schema({vol.Required("recording", default=files[0]): vol.In(files)})
        return self.async_show_form(step_id="learn_recording", data_schema=schema, errors=errors,
                                    description_placeholders={"folder": lr.recordings_dir})

    async def async_step_replay(self, user_input=None) -> ConfigFlowResult:
        if self._task is None:
            self._result = None
            self._task = self.hass.async_create_task(self._rt.learning.async_replay(self._recording))
        if not self._task.done():
            return self.async_show_progress(step_id="replay", progress_action="replaying", progress_task=self._task)
        try:
            self._task.result()
        except Exception as e:                       # noqa: BLE001
            self._result = str(e)
        self._task = None
        self._fresh = True
        return self.async_show_progress_done(next_step_id="learn_status")

    async def async_step_learn_status(self, user_input=None) -> ConfigFlowResult:
        user_input = self._answers(user_input)
        lr = self._rt.learning
        if user_input is not None:
            action = user_input["action"]
            if action == "stop":
                await lr.async_stop(keep=True)
            elif action == "discard":
                await lr.async_stop(keep=False)
            return self._done()
        r = lr.readiness()
        if lr.state == "replaying":
            prog = f"Reading the recording: {round(100 * (lr.replay_progress or 0))} %"
        else:
            prog = self._result or lr.error or ""
        lines = [f"{'✅' if ok else '⬜'} {LEARN_LABELS.get(k, k)}" for k, ok in r.get("checks", {}).items()]
        todo = "\n".join(f"- {t}" for t in r.get("todo", [])) or "- nothing: every item has been seen. Analyse next."
        return self.async_show_form(
            step_id="learn_status",
            data_schema=vol.Schema({vol.Required("action", default="keep"): vol.In(["keep", "stop", "discard"])}),
            description_placeholders={"checklist": "\n".join(lines), "todo": todo,
                                      "requests": f"{r.get('requests', 0):,}", "started": lr.started or "-",
                                      "source": lr.source or "-", "progress": prog})

    async def async_step_analyse(self, user_input=None) -> ConfigFlowResult:
        if self._task is None:
            self._task = self.hass.async_create_task(self._rt.learning.async_analyse())
        if not self._task.done():
            return self.async_show_progress(step_id="analyse", progress_action="analysing", progress_task=self._task)
        try:
            self._task.result()
        except Exception as e:                       # noqa: BLE001
            self._result = str(e)
        self._task = None
        self._fresh = True
        return self.async_show_progress_done(next_step_id="analyse_result")

    async def async_step_analyse_result(self, user_input=None) -> ConfigFlowResult:
        user_input = self._answers(user_input)
        if user_input is not None:
            return self._done()
        lr = self._rt.learning
        rep = lr.report or {}
        verdict, details = _plain_analysis(rep, lr.readiness())
        if self._result or lr.error:
            details = f"{self._result or lr.error}\n\n{details}"
        return self.async_show_form(step_id="analyse_result", description_placeholders={
            "verdict": verdict, "details": details, "size": str(rep.get("size", "-"))})

    # ---- upload --------------------------------------------------------------------------------
    async def async_step_upload(self, user_input=None) -> ConfigFlowResult:
        errors = {}
        lr = self._rt.learning
        if user_input is not None:
            if not user_input.get("confirm"):
                errors["base"] = "confirm_required"
            elif self._rt.bridge.status.get("role") == "main":
                errors["base"] = "already_main"
            elif not self._rt.bridge.main_firmware:
                errors["base"] = "no_main_firmware"
            else:
                return await self.async_step_upload_run()
        return self.async_show_form(step_id="upload", errors=errors,
                                    data_schema=vol.Schema({vol.Required("confirm", default=False): bool}),
                                    description_placeholders={"size": str(len(lr.profile_blob or b""))})

    async def async_step_upload_run(self, user_input=None) -> ConfigFlowResult:
        if self._task is None:
            self._result = None
            self._task = self.hass.async_create_task(self._rt.learning.async_upload())
        if not self._task.done():
            return self.async_show_progress(step_id="upload_run", progress_action="uploading", progress_task=self._task)
        try:
            self._task.result()                      # the bridge's own "profile ok ..." line stays in diagnostics
            self._result = ("✅ **The profile is on the bridge.** It was read back and the bridge checked it.\n\n"
                            "The bridge is still auxiliary. Next: *Make the bridge the main controller*.")
        except Exception as e:                       # noqa: BLE001
            self._result = (f"❌ **The upload did not work.** The bridge stays auxiliary and keeps running as before; "
                            f"you can try again.\n\nReason: {e}")
        self._task = None
        self._fresh = True
        return self.async_show_progress_done(next_step_id="upload_result")

    async def async_step_upload_result(self, user_input=None) -> ConfigFlowResult:
        user_input = self._answers(user_input)
        if user_input is not None:
            return self._done()
        return self.async_show_form(step_id="upload_result", description_placeholders={"result": self._result or ""})

    # ---- roles ---------------------------------------------------------------------------------
    async def async_step_switch_to_main(self, user_input=None) -> ConfigFlowResult:
        """BR1, then one of three ways for the wall controller to become sub:
        designate: the bridge blocks the wall controller's start-up in a designation window (BK) -> U5, set it to sub
        already_sub: the wall controller is sub already (switched before): restart the bridge's ATmega now
        second_controller: pair the wall controller with a second controller (bridge off the bus)"""
        errors = {}
        b = self._rt.bridge
        if user_input is not None:
            method = user_input.get("method")
            if not user_input.get("confirm"):
                errors["base"] = "confirm_required"
            elif not b.status.get("prof"):
                errors["base"] = "no_profile"
            else:
                try:
                    m = await b.async_command("BR1", r"(role main|BR1 refused)")
                    if m.group(1) != "role main":
                        errors["base"] = "no_profile"
                    elif method == "designate":
                        await b.async_command(f"BK{DESIG_WINDOW_S}", r"designation armed")
                    elif method == "already_sub":
                        await b.async_send("A")         # the ESP restarts the ATmega: it starts as main now
                except TimeoutError:
                    errors["base"] = "no_answer"
                if not errors:
                    return self.async_show_form(step_id=f"switch_done_{method}", data_schema=vol.Schema({}),
                                                description_placeholders={"window": str(DESIG_WINDOW_S // 60)})
        return self.async_show_form(step_id="switch_to_main", errors=errors,
                                    description_placeholders={"window": str(DESIG_WINDOW_S // 60)},
                                    data_schema=vol.Schema({
                                        vol.Required("method", default="designate"): _select(SWITCH_METHODS, "switch_method"),
                                        vol.Required("confirm", default=False): bool}))

    async def async_step_switch_done_designate(self, user_input=None) -> ConfigFlowResult:
        return self._done()

    async def async_step_switch_done_already_sub(self, user_input=None) -> ConfigFlowResult:
        return self._done()

    async def async_step_switch_done_second_controller(self, user_input=None) -> ConfigFlowResult:
        return self._done()

    async def async_step_switch_to_aux(self, user_input=None) -> ConfigFlowResult:
        errors = {}
        if user_input is not None:
            if not user_input.get("confirm"):
                errors["base"] = "confirm_required"
            else:
                try:
                    await self._rt.bridge.async_command("BR0", r"role aux")
                except TimeoutError:
                    errors["base"] = "no_answer"
                else:
                    return self.async_show_form(step_id="switch_aux_done", data_schema=vol.Schema({}))
        return self.async_show_form(step_id="switch_to_aux", errors=errors,
                                    data_schema=vol.Schema({vol.Required("confirm", default=False): bool}))

    async def async_step_switch_aux_done(self, user_input=None) -> ConfigFlowResult:
        return self._done()
