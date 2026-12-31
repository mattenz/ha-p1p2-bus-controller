"""Home Assistant tests: config flow, entities from the status line, profile upload against an emulated ATmega."""
import gzip
import json
import os
import shutil

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_mqtt_message

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.const import EntityCategory
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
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
        self.desig = 0
        self.set = "1/61/22/24/11"

    def prof_ok(self):
        return check(bytes(self.ee))[0]

    def say(self, text):
        async_fire_mqtt_message(self.hass, S, f"* [MON] 2026-11-28 12:00:00 Main: {text}")

    def status(self):
        self.say(f"role={self.role} cfg={self.cfg} state={5 if self.role == 'main' else 0} src=HA T_cC=2200 "
                 f"HAage_s=3 intake_cC=2150 tmo_min={self.tmo} off_dC=0 noReply=0 noEcho=0 foreign=0 lost=0 "
                 f"werr=0 budget=10 anom=0 prof={1 if self.prof_ok() else 0} listen_s=10 sub=1 subch=0 g={self.g} "
                 f"set={self.set}")

    def handle(self, topic, payload, qos=0, retain=False, **_kw):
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
        elif c[:1] == "K":
            self.desig = int(c[1:])
            self.say(f"designation armed, start-up: {self.desig} s")
            return
        elif c[:1] == "G":
            self.g = int(c[1:])
        elif c[:1] == "O":
            self.tmo = int(c[1:])
        elif c[:1] == "S":
            self.set = "/".join(c[1:].split())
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
    # only the intake temperature is a main sensor; the status sensors are diagnostic, the rarely needed ones disabled
    reg = er.async_get(hass)
    sensors = {e.unique_id.removeprefix("P1P2MQTT_bridge0_"): e for e in er.async_entries_for_config_entry(
        reg, entry.entry_id) if e.domain in ("sensor", "binary_sensor")}
    assert sensors["intake_temperature"].entity_category is None and not sensors["intake_temperature"].disabled
    for k in ("temperature_source", "sub_present", "role", "write_budget"):
        assert sensors[k].entity_category == EntityCategory.DIAGNOSTIC and not sensors[k].disabled, k
    for k in ("main_state", "role_configured", "temperature_sent", "sub_changes"):
        assert sensors[k].entity_category == EntityCategory.DIAGNOSTIC and sensors[k].disabled, k
    assert hass.states.get("sensor.p1p2mqtt_bridge0_intake_temperature").state == "21.5"
    assert hass.states.get("sensor.p1p2mqtt_bridge0_temperature_source").state == "ha"
    assert hass.states.get("binary_sensor.p1p2mqtt_bridge0_sub_controller_present").state == "on"
    assert not {"settings", "learning", "profile_valid", "main_firmware"} & set(sensors)
    assert hass.states.get("sensor.p1p2mqtt_bridge0_role_mode").state == "sub"
    assert hass.states.get("sensor.p1p2mqtt_bridge0_bus_error_allowance").state == "10"
    assert hass.states.get("number.p1p2mqtt_bridge0_intake_temp_fallback_offset")
    assert hass.states.get("number.p1p2mqtt_bridge0_startup_role_conflict_timeout")
    assert float(hass.states.get("number.p1p2mqtt_bridge0_ha_temperature_timeout").state) == 30
    assert not entry.runtime_data.bridge.status["prof"]
    await hass.services.async_call("number", "set_value", {"entity_id": "number.p1p2mqtt_bridge0_ha_temperature_timeout",
                                                           "value": 45}, blocking=True)
    assert "BO45" in atmega.sent
    assert float(hass.states.get("number.p1p2mqtt_bridge0_ha_temperature_timeout").state) == 45
    # keeping a sub in step (BG) is always on: no switches for it, and the integration never sends BG
    assert not [e for e in er.async_entries_for_config_entry(reg, entry.entry_id) if e.domain == "switch"]
    assert not [c for c in atmega.sent if c.startswith("BG")]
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

    # upload through the pages a user sees: plain-language confirm and result
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "upload"})
    assert flow["step_id"] == "upload" and "profile" not in flow["description_placeholders"]
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"confirm": True})
    await hass.async_block_till_done()
    flow = await hass.config_entries.options.async_configure(flow["flow_id"])
    assert flow["step_id"] == "upload_result", flow
    res = flow["description_placeholders"]["result"]
    assert res.startswith("✅ **The profile is on the bridge.**") and "crc" not in res
    await hass.config_entries.options.async_configure(flow["flow_id"], {})
    assert atmega.prof_ok()
    assert bytes(atmega.ee[:len(rt.learning.profile_blob)]) == rt.learning.profile_blob
    assert max(len(bytes.fromhex(c.split()[1])) for c in atmega.sent if c.startswith("BPW")) == 8
    await rt.bridge.async_refresh()
    await hass.async_block_till_done()
    assert rt.bridge.status["prof"]

    flow = await hass.config_entries.options.async_init(entry.entry_id)
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "switch_to_main"})
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"method": "second_controller",
                                                                               "confirm": True})
    assert flow["step_id"] == "switch_done_second_controller"
    assert atmega.cfg == "main"

    # the bridge designates the wall controller: BR1 + a designation window for the next start-up
    atmega.sent.clear()
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "switch_to_main"})
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"method": "designate", "confirm": True})
    assert flow["step_id"] == "switch_done_designate"
    assert atmega.sent == ["BR1", "BK600"] and atmega.desig == 600

    # the wall controller is sub already: BR1, then the ATmega is restarted at once
    atmega.sent.clear()
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "switch_to_main"})
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"method": "already_sub",
                                                                               "confirm": True})
    assert flow["step_id"] == "switch_done_already_sub"
    assert atmega.sent == ["BR1", "A"]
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


REC_LINES = [
    "2026-11-21T16:50:33.101+13:00 ### logger start, session=test, topic=P1P2/#\n",
    "2026-11-21T16:50:33.206+13:00 P1P2/L/P1P2MQTT/bridge0 online\n",
    "2026-11-21T16:50:34.000+13:00 P1P2/R/P1P2MQTT/bridge0 R 2026-11-21 16:50:34 T  0.050: "
    "000010016101160011000200000000008140000000000089\n",
    "2026-11-21T16:50:35.000+13:00 P1P2/R/P1P2MQTT/bridge0 R 2026-11-21 16:50:35 T  0.050: "
    "000010016201160011000200000000008140000000000029\n",
]


async def _learn_from(hass, entry, name):
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "learn_intro"})
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"source": "recording", "understood": True})
    assert flow["step_id"] == "learn_recording"
    if name is None:
        return flow
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"recording": name})
    await hass.async_block_till_done()
    return await hass.config_entries.options.async_configure(flow["flow_id"])


async def test_learn_from_recording(hass: HomeAssistant, atmega) -> None:
    """a p1p2_logger recording in <config>/p1p2_bus_controller is fed to the same learner; nothing is sent"""
    d = hass.config.path("p1p2_bus_controller")
    await hass.async_add_executor_job(shutil.rmtree, d, True)    # the test config folder outlives a test run
    entry = await _setup(hass)
    lr = entry.runtime_data.learning
    atmega.sent.clear()
    flow = await _learn_from(hass, entry, None)
    assert flow["errors"] == {"base": "no_recordings"}

    def write_files():
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "plain.log"), "w", encoding="utf-8") as f:
            f.writelines(REC_LINES)
        with gzip.open(os.path.join(d, "packed.log.gz"), "wt", encoding="utf-8") as f:
            f.writelines(REC_LINES)
        with open(os.path.join(d, "notes.md"), "w") as f:      # not a recording: not offered
            f.write("x")
    await hass.async_add_executor_job(write_files)
    assert await hass.async_add_executor_job(lr.list_recordings) == ["packed.log.gz", "plain.log"]

    for name in ("plain.log", "packed.log.gz"):
        flow = await _learn_from(hass, entry, name)
        assert flow["step_id"] == "learn_status", flow
        assert lr.state == "idle" and lr.source == f"recording {name}"
        assert lr.learner.requests == 2 and lr.learner.modes == {"61", "62"}
    assert atmega.sent == []

    # the menu now offers analysis; the learned data survives a restart
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    assert "analyse" in flow["menu_options"]

    # the analysis page is in plain language: what is still needed, as things to do
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "analyse"})
    await hass.async_block_till_done()
    flow = await hass.config_entries.options.async_configure(flow["flow_id"])
    assert flow["step_id"] == "analyse_result", flow
    ph = flow["description_placeholders"]
    assert ph["verdict"] == "⚠ Not ready yet"
    assert "Modes: heat and cool" in ph["details"] and "Fan speed changes: Change the fan speed" in ph["details"]
    assert "000010" not in ph["details"] and "checklist:" not in ph["details"]
    await hass.config_entries.options.async_configure(flow["flow_id"], {})

    await _unload(hass, entry)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    lr = entry.runtime_data.learning
    assert lr.learner.requests == 2 and lr.source == "recording packed.log.gz"
    await lr.async_stop(keep=False)
    await _unload(hass, entry)
    await hass.async_add_executor_job(shutil.rmtree, d, True)


def test_plain_analysis_ready() -> None:
    """the analysis of this system (capture2b) shown as a person reads it; no bus codes"""
    from custom_components.p1p2_bus_controller.config_flow import _plain_analysis
    rep = {"ok": True, "missing": [], "size": 732, "warnings": ["00F038 b0: copy of 000010.b0"],
           "defaults": ["counter (000012) +1 every 10 min from 70"],
           "identity": {"outdoor_model": "RZA125CV1", "indoor_model": "FDYAN125AV1"}}
    rd = {"modes": ["60", "61", "62", "67"], "setpoints": [18, 19, 21, 22, 23, 24, 26],
          "fans": ["01", "11", "31", "51"], "power": [0, 1], "requests": 387353,
          "checks": {"aux change flags seen (00F038)": True}}
    verdict, details = _plain_analysis(rep, rd)
    assert verdict == "✅ Ready to upload"
    assert "indoor unit FDYAN125AV1, outdoor unit RZA125CV1" in details
    assert "from 387,353 messages" in details
    assert "- Modes: fan, heat, cool and dry" in details
    assert "- Setpoints from 18 to 26 °C" in details
    assert "- Fan speeds: auto, low, medium and high" in details
    assert "000010" not in details and "counter" not in details


# ---- climate entity, active sensor, room temperature -------------------------------------------------------------
from custom_components.p1p2_bus_controller.learner.core import crc  # noqa: E402

R = "P1P2/R/P1P2MQTT/bridge0"
# the climate entity uses the native_* temperature API of HA 2026.11+; older test environments cannot run it
# (tests/check_climate_api.py checks it against the installed HA release without the pytest plugin)
from homeassistant.components.climate import ClimateEntity  # noqa: E402
needs_native = pytest.mark.skipif(not hasattr(ClimateEntity, "native_target_temperature"),
                                  reason="needs Home Assistant 2026.11+ (native climate temperatures)")
CLIMATE = "climate.p1p2mqtt_bridge0"


def bus(hass, hexstr):
    b = bytes.fromhex(hexstr)
    async_fire_mqtt_message(hass, R, f"R 2026-12-05 12:00:00 T  0.024: {(b + bytes([crc(b)])).hex().upper()}")


def unit_status(hass, st):
    bus(hass, f"40001001006101160011203A0000000000{st}0000000080")


@needs_native
async def test_climate_main_role(hass: HomeAssistant, atmega) -> None:
    atmega.role = atmega.cfg = "main"
    entry = await _setup(hass)
    s = hass.states.get(CLIMATE)
    assert s.state == "heat" and s.attributes["temperature"] == 22 and s.attributes["fan_mode"] == "low"
    assert s.attributes["current_temperature"] == 22.0          # T_cC until the bus shows 000011
    bus(hass, "000011000000000016C800000000000000000000")         # 22.78 sent to the unit
    unit_status(hass, "27")                                       # thermo-on, compressor
    await hass.async_block_till_done()
    s = hass.states.get(CLIMATE)
    assert s.attributes["current_temperature"] == 22.8 and s.attributes["hvac_action"] == "heating"
    assert hass.states.get("binary_sensor.p1p2mqtt_bridge0_active").state == "on"
    unit_status(hass, "81")                                       # idle, fan stopped
    await hass.async_block_till_done()
    assert hass.states.get(CLIMATE).attributes["hvac_action"] == "idle"
    assert hass.states.get("binary_sensor.p1p2mqtt_bridge0_active").state == "off"

    async def call(svc, **data):
        await hass.services.async_call("climate", svc, {"entity_id": CLIMATE, **data}, blocking=True)
        await hass.async_block_till_done()
        return atmega.sent[-1]
    assert await call("set_temperature", temperature=23) == "BS 1 61 23 24 11"
    assert await call("set_hvac_mode", hvac_mode="cool") == "BS 1 62 23 24 11"
    assert hass.states.get(CLIMATE).attributes["temperature"] == 24
    assert await call("set_fan_mode", fan_mode="high") == "BS 1 62 23 24 51"
    assert await call("set_hvac_mode", hvac_mode="off") == "BS 0 62 23 24 51"
    assert hass.states.get(CLIMATE).state == "off"
    assert await call("turn_on") == "BS 1 62 23 24 51"
    assert not [c for c in atmega.sent if c.startswith("F")]
    await _unload(hass, entry)


@needs_native
async def test_climate_aux_role(hass: HomeAssistant, atmega) -> None:
    entry = await _setup(hass)
    assert hass.states.get(CLIMATE).state == "unavailable"        # nothing seen on the bus yet
    bus(hass, "000010016201170011000200000000008140000000000000")  # main: on, cool 23, fan low
    bus(hass, "00F038010062021700110014001101002A18C03880EB04")    # cool 23 / heat 20
    unit_status(hass, "05")
    await hass.async_block_till_done()
    s = hass.states.get(CLIMATE)
    assert s.state == "cool" and s.attributes["temperature"] == 23 and s.attributes["hvac_action"] == "idle"
    assert s.attributes["bridge_role"] == "aux"

    from homeassistant.exceptions import HomeAssistantError
    with pytest.raises(HomeAssistantError, match="auxiliary function is off"):
        await hass.services.async_call("climate", "set_temperature", {"entity_id": CLIMATE, "temperature": 22},
                                       blocking=True)
    bus(hass, "40F03801621700110014001101000000C0000000")         # bridge answering as aux (L1)
    await hass.async_block_till_done()

    async def call(svc, **data):
        await hass.services.async_call("climate", svc, {"entity_id": CLIMATE, **data}, blocking=True)
        return atmega.sent[-1]
    assert await call("set_temperature", temperature=22) == "F380216"
    assert await call("set_fan_mode", fan_mode="auto") == "F380401"
    assert await call("set_hvac_mode", hvac_mode="heat") == "F380001 380161"
    assert await call("set_hvac_mode", hvac_mode="off") == "F380000"
    await hass.services.async_call("climate", "set_temperature", {"entity_id": CLIMATE, "temperature": 21,
                                                                   "hvac_mode": "heat"}, blocking=True)
    assert atmega.sent[-2:] == ["F380001 380161", "F380615"]
    assert not [c for c in atmega.sent if c.startswith("BS")]
    await _unload(hass, entry)


async def test_room_temperature_dropdown(hass: HomeAssistant, atmega, freezer) -> None:
    from datetime import timedelta
    from pytest_homeassistant_custom_component.common import async_fire_time_changed
    from homeassistant.util import dt as dt_util
    atmega.role = atmega.cfg = "main"
    C = {"device_class": "temperature", "unit_of_measurement": "°C"}
    hass.states.async_set("sensor.rooms_mean", "22.5", {**C, "friendly_name": "Rooms mean"})
    hass.states.async_set("sensor.lounge", "21.0", {**C, "friendly_name": "Lounge"})
    hass.states.async_set("sensor.lounge_2", "21.1", {**C, "friendly_name": "Lounge"})
    hass.states.async_set("sensor.power", "5", {"unit_of_measurement": "W"})
    entry = await _setup(hass)
    SEL = "select.p1p2mqtt_bridge0_room_temperature_sensor"
    s = hass.states.get(SEL)
    assert s.state == "None"
    # °C temperature sensors by name (repeated names made unique), not this integration's own sensors
    assert s.attributes["options"] == ["None", "Lounge (sensor.lounge)", "Lounge (sensor.lounge_2)", "Rooms mean"]
    assert hass.config_entries.async_get_entry(entry.entry_id).options == {}
    await hass.services.async_call("select", "select_option", {"entity_id": SEL, "option": "Rooms mean"},
                                   blocking=True)
    await hass.async_block_till_done()
    assert entry.options == {"room_sensor": "sensor.rooms_mean"}
    assert hass.states.get(SEL).state == "Rooms mean"
    assert hass.states.get(SEL).attributes["entity_id"] == "sensor.rooms_mean"
    atmega.status()
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=1))
    await hass.async_block_till_done()
    assert atmega.sent[-1] == "BT1680"                             # 22.5 * 256
    hass.states.async_set("sensor.rooms_mean", "22.75", {"device_class": "temperature"})
    await hass.async_block_till_done()
    freezer.tick(timedelta(seconds=8))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert atmega.sent[-1] == "BT16C0"
    hass.states.async_set("sensor.rooms_mean", "unavailable")
    await hass.async_block_till_done()
    freezer.tick(timedelta(seconds=8))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert atmega.sent[-1] == "BTX"
    # aux role: nothing is sent
    atmega.role = "aux"
    atmega.status()
    n = len(atmega.sent)
    hass.states.async_set("sensor.rooms_mean", "21.0", {"device_class": "temperature"})
    freezer.tick(timedelta(seconds=310))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert not [c for c in atmega.sent[n:] if c.startswith("BT")]
    # back to None: sending stops and the choice survives a reload
    atmega.role = "main"
    atmega.status()
    await hass.services.async_call("select", "select_option", {"entity_id": SEL, "option": "Lounge (sensor.lounge)"},
                                   blocking=True)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(SEL).state == "Lounge (sensor.lounge)" and entry.runtime_data.room.entity_id == "sensor.lounge"
    await hass.services.async_call("select", "select_option", {"entity_id": SEL, "option": "None"}, blocking=True)
    assert entry.options == {} and entry.runtime_data.room is None
    await _unload(hass, entry)


def test_adjust() -> None:
    from custom_components.p1p2_bus_controller.roomtemp import adjust
    for t, sent in ((23.5, 23.5), (23.0, 23.0), (22.85, 22.75), (22.7, 22.5), (22.0, 21.8)):
        assert adjust(t, 23, 0.3) == pytest.approx(sent)
        assert adjust(t, 23, 0.5) == t                             # maximum: the unit's own behaviour


async def test_cooling_stop_margin(hass: HomeAssistant, atmega, freezer) -> None:
    from datetime import timedelta
    from pytest_homeassistant_custom_component.common import async_fire_time_changed
    atmega.role = atmega.cfg = "main"
    atmega.set = "1/62/22/23/11"                                   # cool 23
    C = {"device_class": "temperature", "unit_of_measurement": "°C"}
    hass.states.async_set("sensor.rooms", "22.7", {**C, "friendly_name": "Rooms"})
    entry = await _setup(hass)
    NUM = "number.p1p2mqtt_bridge0_cooling_stop_margin"

    async def sent():
        await hass.async_block_till_done()
        freezer.tick(timedelta(seconds=8))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        return [c for c in atmega.sent if c.startswith("BT")][-1]

    def bt(t):
        return f"BT{round(t * 256):04X}"
    assert hass.states.get(NUM).state == "unavailable"             # no room sensor chosen: no effect
    await hass.services.async_call("select", "select_option", {
        "entity_id": "select.p1p2mqtt_bridge0_room_temperature_sensor", "option": "Rooms"}, blocking=True)
    assert await sent() == bt(22.7)                                # default: unchanged
    atmega.status()
    await hass.async_block_till_done()
    s = hass.states.get(NUM)
    assert s.state == "0.5" and (s.attributes["min"], s.attributes["max"]) == (0.2, 0.5)
    assert er.async_get(hass).async_get(NUM).entity_category is None   # under Controls on the device page
    await hass.services.async_call("number", "set_value", {"entity_id": NUM, "value": 0.3}, blocking=True)
    assert await sent() == bt(22.5)                                # told 0.5 below, really 0.3 below
    assert entry.options == {"room_sensor": "sensor.rooms", "cooling_stop_margin": 0.3}
    assert entry.runtime_data.room.real_temp(22.5) == 22.7         # what the climate entity shows
    assert entry.runtime_data.room.real_temp(21.0) == 21.0         # e.g. the intake sensor: not ours
    hass.states.async_set("sensor.rooms", "23.4", C)
    assert await sent() == bt(23.4)                                # above the setpoint: unchanged
    hass.states.async_set("sensor.rooms", "22.7", C)
    assert await sent() == bt(22.5)
    # setpoint lowered on the wall controller: only the bus shows it; the real temperature is sent at once
    bus(hass, "000010016201160011000200000000008140000000000000")  # cool 22
    assert await sent() == bt(22.7)
    bus(hass, "000010016101170011000200000000008140000000000000")  # heat 23: not the cooling margin's business
    assert await sent() == bt(22.7)
    bus(hass, "000010016201170011000200000000008140000000000000")  # cool 23 again
    assert await sent() == bt(22.5)
    hass.states.async_set("sensor.rooms", "unavailable")
    assert await sent() == "BTX"
    hass.states.async_set("sensor.rooms", "22.7", C)
    # the setting survives a reload and changing the room sensor
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert await sent() == bt(22.5)                                # asks for the status first, so the mode is known
    await hass.services.async_call("select", "select_option", {
        "entity_id": "select.p1p2mqtt_bridge0_room_temperature_sensor", "option": "None"}, blocking=True)
    assert entry.options == {"cooling_stop_margin": 0.3}
    await _unload(hass, entry)


def test_adjust_heating() -> None:
    from custom_components.p1p2_bus_controller.roomtemp import adjust
    for t, sent in ((21.5, 21.5), (22, 22), (22.15, 22.25), (22.3, 22.5), (22.8, 23.0)):
        assert adjust(t, 22, 0.3, heating=True) == pytest.approx(sent)
        assert adjust(t, 22, 0.5, heating=True) == t


async def test_heating_stop_margin(hass: HomeAssistant, atmega, freezer) -> None:
    """mirror image of the cooling margin, and independent of it"""
    from datetime import timedelta
    from pytest_homeassistant_custom_component.common import async_fire_time_changed
    atmega.role = atmega.cfg = "main"
    atmega.set = "1/61/22/23/11"                                   # heat 22
    C = {"device_class": "temperature", "unit_of_measurement": "°C"}
    hass.states.async_set("sensor.rooms", "22.3", C)
    entry = await _setup(hass)
    hass.config_entries.async_update_entry(entry, options={"room_sensor": "sensor.rooms", "cooling_stop_margin": 0.2})
    assert await hass.config_entries.async_reload(entry.entry_id)
    NUM = "number.p1p2mqtt_bridge0_heating_stop_margin"

    async def sent():
        await hass.async_block_till_done()
        freezer.tick(timedelta(seconds=8))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        return [c for c in atmega.sent if c.startswith("BT")][-1]

    def bt(t):
        return f"BT{round(t * 256):04X}"
    assert await sent() == bt(22.3)                                # default 0.5; the cooling margin does nothing here
    assert hass.states.get(NUM).state == "0.5"
    await hass.services.async_call("number", "set_value", {"entity_id": NUM, "value": 0.3}, blocking=True)
    assert await sent() == bt(22.5)                                # told 0.5 above, really 0.3 above
    assert entry.options == {"room_sensor": "sensor.rooms", "cooling_stop_margin": 0.2, "heating_stop_margin": 0.3}
    assert entry.runtime_data.room.real_temp(22.5) == 22.3
    hass.states.async_set("sensor.rooms", "21.6", C)
    assert await sent() == bt(21.6)                                # below the setpoint: the start point is unchanged
    bus(hass, "000010016201160011000200000000008140000000000000")  # cool 22: the cooling margin
    assert await sent() == bt(21.3)
    hass.states.async_set("sensor.rooms", "22.3", C)
    assert await sent() == bt(22.3)
    await _unload(hass, entry)


async def test_entities_of_earlier_versions_are_removed(hass: HomeAssistant, atmega) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data=DATA, unique_id="P1P2MQTT/bridge0")
    entry.add_to_hass(hass)
    reg = er.async_get(hass)
    old = [reg.async_get_or_create(d, DOMAIN, f"P1P2MQTT_bridge0_{k}", config_entry=entry).entity_id for d, k in (
        ("sensor", "learning"), ("sensor", "settings"), ("binary_sensor", "profile_valid"),
        ("binary_sensor", "main_firmware"), ("button", "learning_analyse"))]
    role = reg.async_get_or_create("sensor", DOMAIN, "P1P2MQTT_bridge0_role", config_entry=entry,
                                   suggested_object_id="heatpump_role").entity_id
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert not [e for e in old if reg.async_get(e)]
    assert reg.async_get(role).original_name == "Role mode"        # renamed, same entity id
    await _unload(hass, entry)
