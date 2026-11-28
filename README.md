# P1/P2 Bus Controller for Home Assistant

A Home Assistant integration for a [P1P2MQTT](https://github.com/Arnold-n/P1P2MQTT) bridge on a **Daikin F-series**
(VRV / Sky Air, P1/P2 bus) system. It:

- manages the settings of a bridge that runs the **main-controller firmware** (a modified P1P2Monitor for the
  bridge's ATmega, see below), and shows its status;
- can, **if you choose to**, *learn to be main*: learn from your existing wall controller how the main controller
  drives your unit, write that to the bridge, and guide you through making the bridge the main controller.

It works alongside the bridge's own MQTT discovery entities; it does not replace them.

## What it sends to the bridge

Nothing on its own. Status comes only from what the bridge already publishes on `P1P2/S/...`: the ATmega prints
its main-mode status line after every `B…` command it receives, so an automation that sends the room temperature
(`BT…`) or a climate entity that sends settings (`BS…`) keeps it current. Until the first status line arrives the
entities are unavailable; *Refresh status* asks for one.

The integration sends a command only when you change a setting, press a button, or go through the profile upload
or role-switch steps. It does not send room temperatures or unit settings itself, so it does not double up with
an existing `BT`/`BS` automation.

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
| Main state, Role, Role after power cycle | status of the main-controller mode |
| Temperature sent to unit, Temperature source, HA temperature age, Intake temperature | what the unit regulates on |
| HA temperature timeout (`BO`), Fallback offset (`BF`), Listen before talk (`BL`) | settings, read back from the bridge |
| Sub sync packets / Model names at sub discovery / Change flags to sub (`BG` bits) | how the bridge keeps a sub wall controller in step |
| Sub controller present, Profile valid, Main-controller firmware | |
| Reset filter sign (`BX`), Refresh status, Restart ATmega, Restart ESP | |
| Learning, Analyse learned data | learning progress (checklist in the attributes) |
| Error counters (diagnostic, disabled by default) | unanswered requests, missing echoes, foreign main packets, … |

Role changes, profile upload and learning are only in the integration's **Configure** menu, each behind its own
confirmation.

## Learn to be main

*Configure → Learn to be main.* The first page explains what follows; learning starts only when you tick the box.

1. **Learn** (a day or two). With your wall controller still main, the integration only *listens* to the bus.
   The *Learning* sensor lists what it still needs: switch modes, change setpoints in heat and cool, change the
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
```
