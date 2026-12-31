# P1/P2 Bus Controller for Home Assistant

A Home Assistant integration for a [P1P2MQTT](https://github.com/Arnold-n/P1P2MQTT) bridge that I made for mod to the firmware that allows the bridge to act as the main controller on a **Daikin F-series**
(VRV / Sky Air, P1/P2 bus) system. It:

- manages the settings of a bridge that runs the **main-controller firmware** (a modified P1P2Monitor for the
  bridge's ATmega, see below), and shows its status;
- can, **if you choose to**, *learn to be main*: learn from your existing wall controller how the main controller
  drives your unit, write that to the bridge, and guide you through making the bridge the main controller.

It works alongside the bridge's own MQTT discovery entities; it does not replace them.

## What it sends to the bridge

Status comes from what the bridge already publishes: the main-mode status line on `P1P2/S/...` (printed after
every `B…` command) and the raw bus packets on `P1P2/R/...` (the bridge's raw output, on by default). Until the
first status line arrives the main-mode entities are unavailable; *Refresh status* asks for one.

The integration sends a command only when you use the climate entity, change a setting, press a button, go
through the profile upload or role-switch steps, or choose a room temperature sensor (see below).

## Climate entity

One climate entity for the indoor unit: off / heat / cool / dry / fan only, setpoint 16–32 °C, fan auto / low /
medium / high. It works in both bridge roles and picks the method from the role the bridge reports:

- **Bridge is main:** settings are sent with `BS` and confirmed by the bridge's status line.
- **Bridge is auxiliary:** the stock P1P2MQTT auxiliary writes (`F38…`), the same as the bridge's own climate
  entities use; the wall controller (main) takes them over. This needs the bridge's auxiliary function on (`L1`).

Its state is read from the bus, so it also shows changes made on the wall controller. The current temperature is
the one the unit regulates on (what the main controller sends it). *hvac_action* shows heating / cooling / drying
while the unit is asked to run (thermo-on), idle otherwise. The **Active** binary sensor shows the same, with the
compressor state and the raw unit status code as attributes.

Unit status bits used (`400010` byte 14, checked against the compressor speed in recordings): `0x20` thermo-on,
`0x02` compressor running, `0x80` indoor fan stopped. Defrost has not been recorded yet, so there is no defrost
sensor.

**Room temperature sensor** (dropdown on the device page, lists every °C temperature sensor by name; *None* = not
sent): while the bridge is main, the integration sends this sensor to the bridge (`BT…`) on every change (at most every 7 s) and every 5 minutes; unavailable or
outside 5–35 °C sends `BTX`. Nothing is sent while the bridge is auxiliary. Turn off any automation that already
sends `BT`.

**Cooling stop margin** and **Heating stop margin** (0.2–0.5 °C, default 0.5): how far past the setpoint cooling or
heating stops. The unit itself stops 0.5 °C below (cooling) or above (heating), measured on FDYAN125AV1, and has no
setting for less. With a smaller margin, the integration sends a room that is past the setpoint as up to 0.3 °C colder
(cooling) or warmer (heating) than it is, so the unit stops sooner. Each applies only in its own mode, and cooling and
heating start at the same points as before. The climate entity keeps showing the real temperature; *Temperature sent to
unit* shows the adjusted one. They need the bridge as main and a room temperature sensor.

## Why make the bridge the main controller?

Only the **main** controller tells the indoor unit which room temperature to regulate on. With a wall controller
as main, the unit regulates on the wall controller's own sensor. With the bridge as main, Home Assistant can send
its temperature sensors (for example the average of selected rooms) and the unit regulates on those; if Home
Assistant goes quiet, the bridge falls back to the unit's intake sensor after a timeout.

If you only want to monitor and change mode / setpoint / fan, you don't need this: the bridge as an auxiliary
controller already does that. Learning is off unless you start it.

## Install

HACS → Integrations → ⋮ → Custom repositories → add this repository (category *Integration*) → install
*P1/P2 Bus Controller* → restart Home Assistant. The MQTT integration must already be set up. Bridges are discovered
from their `P1P2/S/<device>/<bridge>` topic, or add one under *Settings → Devices & services → Add integration*.

## Entities

| Entity | What |
|---|---|
| Climate (named after the device) | see above |
| Active | on while the unit is heating, cooling or drying |
| Room temperature sensor (configuration) | the HA sensor sent to the bridge as the room temperature, or None |
| Cooling stop margin, Heating stop margin | how far past the setpoint cooling or heating stops, see above |
| Intake temperature | the unit's own intake sensor |
| Temperature source, Sub controller present (diagnostic) | what the unit regulates on; whether the wall controller is connected as sub |
| Role mode (diagnostic) | Main, or Sub when the bridge is not the main controller |
| HA temperature age, Bus error allowance (diagnostic) | seconds since the last temperature from HA; garbled or lost messages left before the bridge stops acting as main (10 = none lately) |
| Main state, Role after power cycle, Temperature sent to unit, Changes made on the sub (diagnostic, disabled by default) | status of the main-controller mode |
| Error counters (diagnostic, disabled by default) | unanswered requests, missing echoes, foreign main packets, … |
| HA temperature timeout (`BO`) | without a temperature from HA for this long, the bridge uses the intake sensor |
| Intake temp fallback offset (`BF`) | added to the intake temperature while it is used that way |
| Startup role conflict timeout (`BL`) | how long the bridge listens for another main at start-up before acting as main |
| Reset filter sign (`BX`), Refresh status, Restart ATmega, Restart ESP | |

A sub wall controller is always kept in step: when it connects it gets the current settings and the unit's model
names, and changes made in Home Assistant are flagged so it shows them (the bridge's `BG` setting, left at its
default of all on; the integration has no switches for it).

Role changes, profile upload and learning are only in the integration's **Configure** menu, each behind its own
confirmation.

## Find sensors
Heat pump models put their readings in different places on the bus. *Configure → Find sensors* listens for a few days
(it sends nothing), works out where yours are, and suggests sensors with the evidence for each. You tick the ones to add.

| Sensor | How it is recognised |
|---|---|
| Compressor frequency | 0 when idle, varies while running, often also sent as a coarse step |
| Outdoor temperature | follows an outdoor temperature sensor you choose |
| Outdoor / indoor coil temperature | one warms and the other cools after a start; they swap between heating and cooling |
| Discharge temperature | warms in both modes and is the hottest |
| Energy used | only counts up, faster while running; its unit comes from a power sensor you choose |
| Hours since power-up | goes up by one every hour |
| Filter needs cleaning | clears when you reset the filter sign while it is listening |

Allow at least 2 days, with both heating and cooling if possible. Suggestions can be wrong: compare them with what you
know. So far this has only been tested on one system (FDYAN125AV1), on recordings and live, while cooling.

## Learn to be main

*Configure → Learn to be main.* The first page explains what follows; learning starts only when you tick the box.

1. **Learn** (a day or two). With your wall controller still main, the integration only *listens* to the bus.
   The learning page in *Configure* lists what it still needs: switch modes, change setpoints in heat and cool, change the
   fan, switch off and on, and run the bridge's auxiliary function off and on for a few minutes each. Learning
   survives Home Assistant restarts.
2. **Analyse.** Builds the profile and shows what was learned, what is filled from documented defaults (things
   that never show up in normal running, such as the cold-start sequence) and anything still missing.
3. **Upload.** Writes the profile to the bridge's ATmega in small chunks, reads it back and has the bridge check
   its CRC. The bridge must be auxiliary at that point. The role does not change.
4. **Switch to main.** Sets the role for the next power-up. The wall controller then has to become a **sub**
   controller. The only proven way today is to pair it with a second controller first (steps shown in the
   menu). A way for the bridge to do this itself is reserved in the profile format and will be added once it
   has been learned from a bus capture with two controllers and the bridge.

The profile format is documented in [docs/profile-format.md](docs/profile-format.md).

## Bridge firmware

The ATmega must run P1P2Monitor built with `-D F_MAIN` (main-controller mode driven by the profile). Without a
valid profile that firmware refuses the main role and behaves as the stock auxiliary/monitor firmware. Its
source is a modification of Arnold Niessen's P1P2MQTT (CC BY-NC-ND 4.0 with exceptions) and is published only as
a fork of that project under the same licence (github.com/mattenz/P1P2MQTT, to be published); this repository
contains only the Home Assistant side (MIT). The profile format ([docs/profile-format.md](docs/profile-format.md))
is shared by both.

Tested on: FDYAN125AV1 + RZA125CV1 with a Madoka BRC1H62W. Other F-series systems use different packet sets
(see the upstream protocol documents); the learner makes no assumption about which, but only this system has
been run.

## Development

```
pip install pytest-homeassistant-custom-component
pytest
python tools/learn_offline.py <p1p2_logger file> --window START END --out learned.json
python tests/check_climate_api.py     # climate entity against the installed HA release, fails on deprecations
```

Requires Home Assistant 2026.11 or later (the climate entity uses the `native_*` temperature API, see the
[developer docs](https://contributors.home-assistant.io/core/entities/climate/)). The climate tests in `pytest` are
skipped until `pytest-homeassistant-custom-component` has a release for 2026.11; `check_climate_api.py` covers them
against `homeassistant==2026.11.x` meanwhile.
