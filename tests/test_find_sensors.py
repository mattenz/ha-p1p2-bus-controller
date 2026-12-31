"""Find sensors: the finder on a made-up heat pump whose readings are somewhere else than on ours, and the options flow."""
import math
import random
from unittest.mock import patch

import pytest

from custom_components.p1p2_bus_controller.const import CONF_FOUND
from custom_components.p1p2_bus_controller.learner.core import crc
from custom_components.p1p2_bus_controller.learner.finder import Finder
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_mqtt_message

from .test_integration import DATA, DOMAIN, _setup, _unload, atmega  # noqa: F401

T0 = 1_796_000_400 // 3600 * 3600
R = "P1P2/R/P1P2MQTT/bridge0"
PLACES = {"compressor_frequency": ("400031", 2), "outdoor_temperature": ("400031", 5),
          "outdoor_coil_temperature": ("400032", 0), "indoor_coil_temperature": ("400032", 7),
          "discharge_temperature": ("400031", 9), "energy_used": ("400033", 1), "hours_since_power_up": ("400033", 6),
          "filter_sign": ("400032", 4)}


def be(v):
    x = round(v * 256) & 0xFFFF
    return [x >> 8, x & 255]


def simulate(hours=96, seed=1):
    """cooling the first half, heating the second; 50 min on, 70 min off; returns finder, outdoor and power statistics"""
    rnd, f = random.Random(seed), Finder()
    out, power = {}, {}
    ocoil = icoil = disch = 20.0
    count = 700.0
    reset = T0 + 30 * 3600 + 30
    for m in range(hours * 60):
        ts = T0 + m * 60
        heat = m >= hours * 30
        air = (8 if heat else 22) + 5 * math.sin(m / 1440 * 2 * math.pi) + rnd.uniform(-.05, .05)
        on = m % 120 >= 70
        hz = rnd.choice((29, 35, 42, 51, 61, 72, 83, 89)) if on and m % 8 == 0 or on and m % 120 == 70 else (last if on else 0)
        last = hz
        for_o, for_i, for_d = ((air - 8, 42, 80) if heat else (air + 14, 8, 75)) if on else (air, 21, 25)
        ocoil += (for_o - ocoil) * .15
        icoil += (for_i - icoil) * .15
        disch += (for_d - disch) * .08
        count += (hz / 60 * 15 if on else .5) / 60
        p1 = [7, 0, hz, round(hz / 12), 0, *be(air), 3, 255, round(disch), 0]
        p2 = [*be(ocoil), 1, 0, 0 if ts > reset else 2, 0, 0, *be(icoil), 9]
        n = int(count)
        p3 = [0, n >> 8, n & 255, 0, 5, 0, 0, m // 60 + 3, 0, 0]
        for h, p in ((0x31, p1), (0x32, p2), (0x33, p3)):
            f.feed(ts, bytes([0x40, 0, h, *p]))
        f.feed(ts, bytes([0, 0, 0x10, 1, 0x61 if heat else 0x62]))
        hr = ts // 3600 * 3600
        out.setdefault(hr, []).append(air - .5)
        power.setdefault(hr, []).append(500 + rnd.uniform(-100, 100) + (hz / 60 * 1500 if on else 50))
    f.filter_reset(reset)
    mean = lambda d: {k: sum(v) / len(v) for k, v in d.items()}  # noqa: E731
    return f, mean(out), mean(power)


def test_finds_readings_in_other_places() -> None:
    f, out, power = simulate()
    r = f.analyse(out, power)
    found = {s.key: s for s in r["found"]}
    assert {k: (s.header, s.pos) for k, s in found.items()} == PLACES
    assert found["energy_used"].scale == 0.1
    assert all(s.confidence != "possible" for s in found.values())


def test_no_suggestions_from_noise() -> None:
    rnd, f = random.Random(3), Finder()
    for m in range(3000):
        f.feed(T0 + m * 60, bytes([0x40, 0, 0x31, *(rnd.randrange(256) for _ in range(12))]))
        f.feed(T0 + m * 60, bytes([0, 0, 0x10, m // 60 % 2, 0x62]))
    ref = {T0 + h * 3600: 15 + 5 * math.sin(h / 4) for h in range(50)}
    assert f.analyse(ref, ref)["found"] == []


def test_too_short() -> None:
    f, out, power = simulate(hours=4)
    r = f.analyse(out, power)
    assert r["found"] == [] and "6 hours" in r["notes"]["energy_used"]


def raw(hass, h, p):
    b = bytes([0x40, 0, h, *p])
    async_fire_mqtt_message(hass, R, f"R 2026-12-29 12:00:00 T  0.160: {(b + bytes([crc(b)])).hex().upper()}")


async def test_flow_adds_and_removes_sensors(hass, atmega) -> None:  # noqa: F811
    entry = await _setup(hass)
    flows = hass.config_entries.options

    async def menu(step):
        r = await flows.async_init(entry.entry_id)
        assert step in r["menu_options"]
        return await flows.async_configure(r["flow_id"], {"next_step_id": step})

    r = await menu("find_sensors")
    sent = list(atmega.sent)
    await flows.async_configure(r["flow_id"], {"outdoor": "sensor.outside", "power": "sensor.house"})
    fs = entry.runtime_data.finding
    assert fs.running and fs.outdoor == "sensor.outside"
    raw(hass, 0x31, [7] * 11)
    await hass.async_block_till_done()
    assert len(fs.finder.rows) == 1 and atmega.sent == sent          # listens, sends nothing

    fs.finder, out, power = await hass.async_add_executor_job(simulate)

    async def stats(self, entity_id, *_):
        return {"sensor.outside": out, "sensor.house": power}[entity_id]

    async def suggestions():
        r = await menu("find_status")
        with patch.object(type(fs), "_statistics", stats):
            r = await flows.async_configure(r["flow_id"], {"action": "suggest"})
            await hass.async_block_till_done()
            return await flows.async_configure(r["flow_id"]) if r["type"] != "form" else r

    r = await suggestions()
    assert r["step_id"] == "find_results"
    assert "Energy used" in r["description_placeholders"]["found"]
    await flows.async_configure(r["flow_id"], {"sensors": ["compressor_frequency", "energy_used", "filter_sign"]})
    await hass.async_block_till_done()
    assert [s["key"] for s in entry.options[CONF_FOUND]] == ["compressor_frequency", "energy_used", "filter_sign"]
    fs = entry.runtime_data.finding
    assert fs.running and len(fs.finder.rows) > 1000                  # survives the reload

    reg = er.async_get(hass)
    eid = lambda k, d="sensor": reg.async_get_entity_id(d, "p1p2_bus_controller", f"P1P2MQTT_bridge0_found_{k}")  # noqa: E731
    assert hass.states.get(eid("compressor_frequency")).state == "unavailable"
    raw(hass, 0x31, [7, 0, 61, 5, 0, 20, 0, 3, 255, 60, 0])
    raw(hass, 0x32, [9, 0, 1, 0, 2, 0, 0, 9, 0, 9])
    raw(hass, 0x33, [0, 3, 232, 0, 5, 0, 0, 9, 0, 0])
    await hass.async_block_till_done()
    assert float(hass.states.get(eid("compressor_frequency")).state) == 61
    assert float(hass.states.get(eid("energy_used")).state) == 100.0
    assert hass.states.get(eid("filter_sign", "binary_sensor")).state == "on"
    raw(hass, 0x31, [7, 0, 250, 5, 0, 20, 0, 3, 255, 60, 0])           # impossible: not shown
    raw(hass, 0x33, [255] * 10)                                       # "no value" at start-up
    await hass.async_block_till_done()
    assert hass.states.get(eid("compressor_frequency")).state == "unavailable"
    assert hass.states.get(eid("energy_used")).state == "unavailable"

    r = await suggestions()
    await flows.async_configure(r["flow_id"], {"sensors": ["energy_used"]})
    await hass.async_block_till_done()
    assert eid("compressor_frequency") is None and eid("energy_used")
    await _unload(hass, entry)


async def test_instant_analysis_still_shows_suggestions(hass, atmega) -> None:  # noqa: F811
    """a job that is done at once must not skip the suggestions, nor drop the sensors added earlier"""
    entry = await _setup(hass)
    old = [{"key": "energy_used", "header": "400033", "pos": 1, "kind": "u16be", "scale": 0.1}]
    hass.config_entries.async_update_entry(entry, options={CONF_FOUND: old})
    fs = entry.runtime_data.finding
    await fs.async_start(None, None)

    async def instant(self):
        self.result = {"hours": 1, "found": [], "notes": {}}
    flows = hass.config_entries.options
    r = await flows.async_init(entry.entry_id)
    r = await flows.async_configure(r["flow_id"], {"next_step_id": "find_status"})
    with patch.object(type(fs), "async_analyse", instant):
        r = await flows.async_configure(r["flow_id"], {"action": "suggest"})
    assert r["type"] == "form" and r["step_id"] == "find_results"
    assert entry.options[CONF_FOUND] == old
    await flows.async_configure(r["flow_id"], {"sensors": ["energy_used"]})
    await hass.async_block_till_done()
    assert entry.options[CONF_FOUND] == old
    await entry.runtime_data.finding.async_stop(keep=False)
    await _unload(hass, entry)


@pytest.mark.parametrize("action,running,kept", [("stop", False, True), ("discard", False, False), ("keep", True, True)])
async def test_status_actions(hass, atmega, action, running, kept) -> None:  # noqa: F811
    entry = await _setup(hass)
    fs = entry.runtime_data.finding
    await fs.async_start(None, None)
    r = await hass.config_entries.options.async_init(entry.entry_id)
    r = await hass.config_entries.options.async_configure(r["flow_id"], {"next_step_id": "find_status"})
    await hass.config_entries.options.async_configure(r["flow_id"], {"action": action})
    assert fs.running is running and (fs.finder is not None) is kept
    await fs.async_stop(keep=False)
    await _unload(hass, entry)


async def test_statistics_from_recorder(recorder_mock, hass) -> None:
    """hourly means come from the recorder, in °C / W whatever the entity's unit"""
    from datetime import timedelta

    from custom_components.p1p2_bus_controller.finding import FindSession
    from homeassistant.components.recorder import get_instance
    from homeassistant.components.recorder.statistics import async_import_statistics
    from homeassistant.util import dt as dt_util
    fs = FindSession(hass, None, "x")
    fs.finder = Finder()
    now = dt_util.utcnow().replace(minute=0, second=0, microsecond=0) - timedelta(hours=5)
    fs.finder.feed(now.timestamp() + 300, bytes([0x40, 0, 0x31, 1, 2]))
    for eid, unit, cls, v in (("sensor.outside", "°F", "temperature", 50), ("sensor.house", "kW", "power", 1.5)):
        async_import_statistics(hass, {"source": "recorder", "statistic_id": eid, "name": None, "has_sum": False,
                                       "mean_type": 1, "unit_class": cls, "unit_of_measurement": unit},
                                [{"start": now + timedelta(hours=h), "mean": v, "min": v, "max": v} for h in (-1, 0, 1)])
    await hass.async_block_till_done()
    await get_instance(hass).async_block_till_done()
    t = int(now.timestamp())
    assert await fs._statistics("sensor.outside", "temperature", "°C") == pytest.approx({t: 10, t + 3600: 10})
    assert await fs._statistics("sensor.house", "power", "W") == pytest.approx({t: 1500, t + 3600: 1500})
    assert await fs._statistics(None, "power", "W") == {}


async def test_device_info(hass, atmega) -> None:  # noqa: F811
    from homeassistant.helpers import device_registry as dr
    entry = MockConfigEntry(domain=DOMAIN, data=DATA, unique_id="P1P2MQTT/bridge0")
    entry.add_to_hass(hass)
    dr.async_get(hass).async_get_or_create(config_entry_id=entry.entry_id, identifiers={(DOMAIN, "P1P2MQTT/bridge0")},
                                           manufacturer="as set by an earlier version", model="old")
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    dev, = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert (dev.manufacturer, dev.model) == (None, "P1/P2 Bus Controller")
    await _unload(hass, entry)
