"""Home Assistant tests: config flow, entities from the status line, profile upload against an emulated ATmega."""
import json
import os

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_mqtt_message

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.mqtt import MqttServiceInfo

from custom_components.p1p2_bus_controller.const import DOMAIN
from custom_components.p1p2_bus_controller.learner.encoder import encode
from custom_components.p1p2_bus_controller.learner.profile import check

S, W = "P1P2/S/P1P2MQTT/bridge0", "P1P2/W/P1P2MQTT/bridge0"
DATA = {"prefix": "P1P2", "device_name": "P1P2MQTT", "bridge_name": "bridge0"}
FIX = os.path.join(os.path.dirname(__file__), "fixtures", "learned-fdyan125-brc1h.json")


class FakeATmega:
    """Answers 'B' commands like P1P2MainCtrl.h (status line, BP profile commands, BR)."""

    def __init__(self, hass, role="aux"):
        self.hass = hass
        self.role = role
        self.cfg = role
        self.ee = bytearray(b"\xff" * 928)
        self.g = 7
        self.tmo = 30
        self.sent = []

    def prof_ok(self):
        return check(bytes(self.ee))[0]

    def say(self, text):
        async_fire_mqtt_message(self.hass, S, f"* [MON] 2026-11-28 12:00:00 Main: {text}")

    def status(self):
        self.say(f"role={self.role} cfg={self.cfg} state={5 if self.role == 'main' else 0} src=HA T_cC=2200 "
                 f"HAage_s=3 intake_cC=2150 tmo_min={self.tmo} off_dC=0 noReply=0 noEcho=0 foreign=0 lost=0 "
                 f"werr=0 budget=10 anom=0 prof={1 if self.prof_ok() else 0} listen_s=10 sub=1 subch=0 g={self.g} "
                 "set=1/61/22/24/11")

    def handle(self, topic, payload, qos=0, retain=False):
        if topic != W:
            return
        self.sent.append(payload)
        c = payload
        if not c.startswith("B"):
            return
        c = c[1:]
        if c[:1] == "P":
            sub, rest = c[1:2], c[2:]
            if sub == "C":
                ok, why = check(bytes(self.ee))
                n = int.from_bytes(self.ee[4:6], "little")
                crc = int.from_bytes(self.ee[6:8], "little")
                self.say(f"profile ok v=1 len={n} crc={crc:X}" if ok else "profile bad (4)")
            elif sub == "R":
                a, n = rest.split()
                a, n = int(a, 16), int(n)
                self.say(f"BPR {a:X} {self.ee[a:a + n].hex().upper()}")
            elif self.role == "main":
                self.say("profile locked")
            elif sub == "E":
                self.ee[0] = 0xFF
                self.say("profile erased")
            elif sub == "W":
                a, hx = rest.split()
                a = int(a, 16)
                b = bytes.fromhex(hx)
                self.ee[a:a + len(b)] = b
                self.say(f"BPW {a:X} {len(b)}")
            return
        if c[:1] == "R":
            if c[1:] == "1" and not self.prof_ok():
                self.say("BR1 refused: no profile")
            else:
                self.cfg = "main" if c[1:] == "1" else "aux"
                self.say(f"role {self.cfg} (after power cycle)")
        elif c[:1] == "G":
            self.g = int(c[1:])
        elif c[:1] == "O":
            self.tmo = int(c[1:])
        self.status()


def get_fake(hass):
    return hass.data["p1p2_fake_atmega"]


@pytest.fixture
async def atmega(hass: HomeAssistant, mqtt_mock_entry):
    mqtt_mock = await mqtt_mock_entry()
    fake = FakeATmega(hass)
    hass.data["p1p2_fake_atmega"] = fake

    async def publish(*args, **kwargs):
        fake.handle(*args, **kwargs)

    mqtt_mock.async_publish.side_effect = publish
    return fake


async def _setup(hass):
    entry = MockConfigEntry(domain=DOMAIN, data=DATA, unique_id="P1P2MQTT/bridge0")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    # passive: nothing is sent to the bridge at set-up; status arrives with other traffic (e.g. an automation's BT)
    hass.data.setdefault("p1p2_sent_at_setup", []).append(list(get_fake(hass).sent))
    get_fake(hass).status()
    await hass.async_block_till_done()
    return entry


async def _unload(hass, entry):
    rt = entry.runtime_data
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert rt.bridge._unsubs == [] and rt.bridge._raw_unsub is None
    assert rt.learning._unsub_raw is None and rt.learning._unsub_save is None


async def test_mqtt_discovery(hass: HomeAssistant, atmega) -> None:
    info = MqttServiceInfo(topic=S, payload="* [ESP] uptime", qos=0, retain=False, subscribed_topic="P1P2/S/#",
                           timestamp=0)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_MQTT},
                                                       data=info)
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "confirm"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == DATA


async def test_entities_from_status(hass: HomeAssistant, atmega) -> None:
    entry = await _setup(hass)
    assert hass.data["p1p2_sent_at_setup"] == [[]]
    assert hass.states.get("sensor.p1p2mqtt_bridge0_role").state == "aux"
    assert float(hass.states.get("number.p1p2mqtt_bridge0_ha_temperature_timeout").state) == 30
    assert hass.states.get("binary_sensor.p1p2mqtt_bridge0_profile_valid").state == "off"
    assert hass.states.get("sensor.p1p2mqtt_bridge0_learning").state == "idle"
    await hass.services.async_call("number", "set_value", {"entity_id": "number.p1p2mqtt_bridge0_ha_temperature_timeout",
                                                           "value": 45}, blocking=True)
    assert "BO45" in atmega.sent
    assert float(hass.states.get("number.p1p2mqtt_bridge0_ha_temperature_timeout").state) == 45
    await hass.services.async_call("switch", "turn_off", {"entity_id": "switch.p1p2mqtt_bridge0_change_flags_to_sub"},
                                   blocking=True)
    assert "BG3" in atmega.sent
    await _unload(hass, entry)


async def test_upload_and_role(hass: HomeAssistant, atmega, monkeypatch) -> None:
    monkeypatch.setattr("custom_components.p1p2_bus_controller.bridge.UPLOAD_PAUSE_S", 0)
    entry = await _setup(hass)
    rt = entry.runtime_data
    with open(FIX) as f:
        prof, rep = encode(json.load(f))
    rt.learning.profile_blob = prof.pack()
    rt.learning.profile_text = prof.describe()

    # BR1 is refused without a profile
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "switch_to_main"})
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"method": "second_controller",
                                                                               "confirm": True})
    assert flow["errors"] == {"base": "no_profile"}

    line = await rt.learning.async_upload()
    assert line.startswith("profile ok") and atmega.prof_ok()
    assert bytes(atmega.ee[:len(rt.learning.profile_blob)]) == rt.learning.profile_blob
    assert max(len(bytes.fromhex(c.split()[1])) for c in atmega.sent if c.startswith("BPW")) == 8
    await rt.bridge.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("binary_sensor.p1p2mqtt_bridge0_profile_valid").state == "on"

    flow = await hass.config_entries.options.async_init(entry.entry_id)
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "switch_to_main"})
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"method": "second_controller",
                                                                               "confirm": True})
    assert flow["step_id"] == "switch_done"
    assert atmega.cfg == "main"
    await _unload(hass, entry)


async def test_learning_is_opt_in(hass: HomeAssistant, atmega) -> None:
    entry = await _setup(hass)
    lr = entry.runtime_data.learning
    assert lr.state == "idle" and lr.learner is None
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "learn_intro"})
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"understood": False})
    assert flow["errors"] == {"base": "confirm_required"} and lr.state == "idle"
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"understood": True})
    assert flow["type"] is FlowResultType.CREATE_ENTRY and lr.state == "learning"
    # raw packets are fed to the learner (a Madoka-main 000010 request + unit reply)
    async_fire_mqtt_message(hass, "P1P2/R/P1P2MQTT/bridge0",
                            "R 2026-11-28 12:00:00 T  0.050: 000010016101160011000200000000008140000000000089")
    await hass.async_block_till_done()
    assert lr.learner.requests == 1 and lr.learner.modes == {"61"}
    await lr.async_stop(keep=True)
    await lr.async_start(resume=True)
    await _unload(hass, entry)
    # learning resumes after a restart with what was learned
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    lr = entry.runtime_data.learning
    assert lr.state == "learning" and lr.learner.requests == 1
    await lr.async_stop(keep=False)
    assert lr.learner is None
    await _unload(hass, entry)
