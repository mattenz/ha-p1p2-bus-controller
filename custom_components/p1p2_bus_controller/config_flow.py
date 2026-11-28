"""Config flow (MQTT discovery or manual) and options flow (learn to be main, upload, role switch)."""
from __future__ import annotations

import asyncio
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers.service_info.mqtt import MqttServiceInfo

from .const import (CONF_BRIDGE, CONF_DEVICE, CONF_PREFIX, DEFAULT_BRIDGE, DEFAULT_DEVICE, DEFAULT_PREFIX,
                    DOMAIN)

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

    @property
    def _rt(self):
        return self.config_entry.runtime_data

    def _done(self) -> ConfigFlowResult:
        return self.async_create_entry(data=dict(self.config_entry.options))

    async def async_step_init(self, user_input=None) -> ConfigFlowResult:
        lr = self._rt.learning
        opts = ["learn_status"] if lr.state == "learning" else ["learn_intro"]
        if lr.learner is not None:
            opts.append("analyse")
        if lr.profile_blob:
            opts.append("upload")
        opts += ["switch_to_main", "switch_to_aux"]
        return self.async_show_menu(step_id="init", menu_options=opts)

    # ---- learning ------------------------------------------------------------------------------
    async def async_step_learn_intro(self, user_input=None) -> ConfigFlowResult:
        """why and what: shown before anything starts; learning only starts with the box ticked."""
        errors = {}
        st = self._rt.bridge.status
        if user_input is not None:
            if not user_input.get("understood"):
                errors["base"] = "confirm_required"
            elif st.get("role") == "main":
                errors["base"] = "already_main"
            else:
                await self._rt.learning.async_start()
                return self._done()
        return self.async_show_form(step_id="learn_intro", errors=errors,
                                    data_schema=vol.Schema({vol.Required("understood", default=False): bool}))

    async def async_step_learn_status(self, user_input=None) -> ConfigFlowResult:
        lr = self._rt.learning
        if user_input is not None:
            action = user_input["action"]
            if action == "stop":
                await lr.async_stop(keep=True)
            elif action == "discard":
                await lr.async_stop(keep=False)
            return self._done()
        r = lr.readiness()
        lines = [f"{'✅' if ok else '⬜'} {k}" for k, ok in r.get("checks", {}).items()]
        todo = "\n".join(f"- {t}" for t in r.get("todo", [])) or "- nothing: every item has been seen. Analyse next."
        return self.async_show_form(
            step_id="learn_status",
            data_schema=vol.Schema({vol.Required("action", default="keep"): vol.In(["keep", "stop", "discard"])}),
            description_placeholders={"checklist": "\n".join(lines), "todo": todo,
                                      "requests": str(r.get("requests", 0)), "started": lr.started or "-"})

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
        return self.async_show_progress_done(next_step_id="analyse_result")

    async def async_step_analyse_result(self, user_input=None) -> ConfigFlowResult:
        if user_input is not None:
            return self._done()
        rep = self._rt.learning.report or {}
        fmt = lambda xs: "\n".join(f"- {x}" for x in xs) or "- none"  # noqa: E731
        return self.async_show_form(step_id="analyse_result", description_placeholders={
            "status": "complete: the profile can be uploaded" if rep.get("ok") else "not complete yet",
            "missing": fmt(rep.get("missing", [])),
            "defaults": fmt(rep.get("defaults", [])),
            "warnings": fmt(rep.get("warnings", [])),
            "size": str(rep.get("size", "-")),
            "error": self._result or "",
        })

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
                                    description_placeholders={"size": str(len(lr.profile_blob or b"")),
                                                              "profile": (lr.profile_text or "")[:1500]})

    async def async_step_upload_run(self, user_input=None) -> ConfigFlowResult:
        if self._task is None:
            self._result = None
            self._task = self.hass.async_create_task(self._rt.learning.async_upload())
        if not self._task.done():
            return self.async_show_progress(step_id="upload_run", progress_action="uploading", progress_task=self._task)
        try:
            self._result = "✅ " + self._task.result()
        except Exception as e:                       # noqa: BLE001
            self._result = f"❌ {e}"
        self._task = None
        return self.async_show_progress_done(next_step_id="upload_result")

    async def async_step_upload_result(self, user_input=None) -> ConfigFlowResult:
        if user_input is not None:
            return self._done()
        return self.async_show_form(step_id="upload_result", description_placeholders={"result": self._result or ""})

    # ---- roles ---------------------------------------------------------------------------------
    async def async_step_switch_to_main(self, user_input=None) -> ConfigFlowResult:
        errors = {}
        b = self._rt.bridge
        if user_input is not None:
            if not user_input.get("confirm"):
                errors["base"] = "confirm_required"
            elif not b.status.get("prof"):
                errors["base"] = "no_profile"
            else:
                try:
                    m = await b.async_command("BR1", r"(role main|BR1 refused)")
                except TimeoutError:
                    errors["base"] = "no_answer"
                else:
                    if m.group(1) != "role main":
                        errors["base"] = "no_profile"
                    else:
                        return self.async_show_form(step_id="switch_done", data_schema=vol.Schema({}))
        return self.async_show_form(step_id="switch_to_main", errors=errors,
                                    data_schema=vol.Schema({
                                        vol.Required("method", default="second_controller"): vol.In(["second_controller"]),
                                        vol.Required("confirm", default=False): bool}))

    async def async_step_switch_done(self, user_input=None) -> ConfigFlowResult:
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
