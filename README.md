# P1/P2 Bus Controller for Home Assistant

This is a Home Assistant integration for Daikin F-series systems (VRV / Sky Air) that have a
[P1P2MQTT](https://github.com/Arnold-n/P1P2MQTT) bridge connected to the P1/P2 bus and running the modified firmware I have made (will link to the PR).

My goal for this was to give my heat pump a better temperature source other than the wall controller which was in a spot that didn't get a reading representative of the whole house. The Bridge needs to be the main controller to be able to send temperature data to the heat pump so the integration can learn how your wall controller does that job from your current wall controller and then have the bridge take over as main.

The integration also adds some useful sensors as described further down, and also sets up a climate entity for your heat pump, including a status of if it's actively working or idle.

So far it's only been tested on my own system, which is an FDYAN125AV1 indoor unit and RZA125CV1 outdoor unit with a Madoka
BRC1H62W wall controller. It should be able to learn other F-series systems but as I only have the one heatpump, I haven't been able to test that myself.

## Setting it up

### What you need

- Home Assistant 2026.11 or later with [HACS](https://hacs.xyz)
- The MQTT integration already set up in Home Assistant
- A P1P2MQTT bridge that's connected to the bus and sending to the same MQTT broker

The standard P1P2MQTT firmware is fine to start with. You only need the main controller firmware if you want the bridge to
be main (see [Bridge firmware](#bridge-firmware)).

### Install it

1. In HACS, open the ⋮ menu and choose **Custom repositories**.
2. Paste in `https://github.com/mattenz/ha-p1p2-bus-controller`, choose **Integration** as the type and add it.
3. Search for **P1/P2 Bus Controller** in HACS and download it.
4. Restart Home Assistant.
5. Go to **Settings → Devices & services**. Your bridge should show up as discovered, so just add it. If it doesn't, choose
   **Add integration**, search for **P1/P2 Bus Controller** and enter the MQTT prefix, device name and bridge name yourself.
   They're the parts of the bridge's status topic, which looks like `P1P2/S/P1P2MQTT/bridge0`.

You'll now have a climate entity that follows what the heat pump is doing. To control the heat pump from it while the wall
controller is still main, the bridge's auxiliary controller function needs to be on (the `L1` command).

### Find your sensors (optional)

1. Open the integration's **Configure** menu and choose **Find sensors**.
2. Pick an outdoor temperature sensor and a power sensor to compare with if you have them, then submit.
3. Leave it for about 2 days. It only listens, and it carries on after a restart.
4. Go back to **Configure**, choose **Find sensors: progress and suggestions** and then **Show suggestions**.
5. Tick the ones you want to add.

### Make the bridge the main controller (optional)

This lets you switch the bridge to be the main controller so you can send a temperature sensor from HA to the heatpump. Make sure you've read
[Learning to be main](#learning-to-be-main) first, as it changes how your system is controlled.

1. In **Configure**, choose **Learn to be main**. Leave your wall controller as main and let it listen for a day or two.
   **Learning: progress / stop** shows what it still needs you to do.
2. Choose **Analyse what has been learned**. If something is missing it'll tell you what.
3. Put the main controller firmware on the bridge if you haven't already.
4. Choose **Upload the learned profile to the bridge**. This doesn't change who's in charge yet.
5. Choose **Make the bridge the main controller** and follow the steps for turning your wall controller into a sub. This
   normally means switching the heat pump off and on at the isolator.
6. On the device page, set **Room temperature sensor** to the sensor you want the heat pump to use.

## The climate entity

Includes the modes "off, heat, cool, dry and fan only", a setpoint from 16 to 32 °C and three fan speeds plus auto. It works whether the
bridge is main or auxiliary.

The current temperature is the one the heat pump is regulating on. It shows heating, cooling or drying while the unit is
being asked to run and idle the rest of the time. I'm still waiting on winter so I can find which sensor is the defrost sensor to add that too.

## Room temperature

**Room temperature sensor** lists every °C temperature sensor you have. This sensor only applies while the bridge is main and will be sent
to the heat pump whenever it changes (at most every 7 seconds) and at least every 5 minutes.

If the sensor is unavailable, or reads below 5 °C or above 35 °C, the bridge goes back to the heat pump's own intake sensor.
It does the same if it doesn't hear from Home Assistant for a while, which you can set with **HA temperature timeout**.

**Cooling stop margin** and **Heating stop margin** set how far past the setpoint it goes before stopping. My unit always
goes 0.5 °C past, so the integration gets around that by sending a slightly adjusted
temperature once the room is past the setpoint. You can set them from 0.2 to 0.5 °C, where 0.5 leaves it as normal. The
climate entity still shows the real temperature. I've been running cooling at 0.3 but I haven't tried the heating one yet given that it's currently summer.

Both margins need the bridge to be main and a room temperature sensor to be chosen.

## Finding sensors

Every model puts its readings in different places on the bus. The "Find sensors" function works out where yours are by watching how the
values behave, and shows you why it picked each one.

| Sensor | How it's recognised |
|---|---|
| Compressor frequency | 0 when idle and varies while running |
| Outdoor temperature | follows the outdoor sensor you chose |
| Outdoor / indoor coil temperature | one warms and the other cools after a start, and they swap between heating and cooling |
| Discharge temperature | warms up in both modes and gets the hottest |
| Energy used | only counts up, and faster while running. The power sensor you chose is used to work out its unit |
| Hours since power-up | goes up by one every hour |
| Filter needs cleaning | clears when you reset the filter sign while it's listening |

It can get these wrong, so compare them with what you know before relying on them. It'll do a better job if it hears both
heating and cooling.

## Learning to be main

**Learn.** While your wall controller is still main, the integration listens to how it talks to your unit. You'll be asked to do a few things on the wall controller, like changing the mode, setpoint and fan and
switching it off and on, and to turn the bridge's auxiliary function off and on for a few minutes each. If you already have
a `p1p2_logger` recording from when the wall controller was main, it can learn from that instead.

**Analyse.** This builds a profile from what it learned. Some things never show up in normal running, like a cold start, so
those are filled in from documented defaults.

**Upload.** The profile is written to the bridge, read back and checked. The bridge has to be auxiliary at this point.

**Switch.** The bridge is set to main and the wall controller has to become a sub. After you do this, power off the heat pump at its breaker and power it on. The current wall controller should display a "U5" error after a moment, allowing you to hold down a button on the controller to switch it to sub. On mine (a BRC1H62W controller), the button to hold is "-" until it indicates its controller "2".

If you want to switch back to the controller being the main there is a  **Make the bridge auxiliary again** option. You might need to do this if the unit is being serviced and the service person wants to check the field settings.

The profile format is written up in [docs/profile-format.md](docs/profile-format.md).

## What it sends to the bridge

Most of what it does is listening. It only sends something when you use the climate entity, change a setting, press a button,
upload a profile, switch roles or have a room temperature sensor chosen.

## Entities

| Entity | What it's for |
|---|---|
| Climate | see above |
| Active | on while the unit is heating, cooling or drying |
| Room temperature sensor | the Home Assistant sensor to send to the heat pump, or None |
| Cooling / Heating stop margin | how far past the setpoint it goes before stopping |
| Intake temperature | the heat pump's own intake sensor |
| HA temperature timeout | how long without a temperature from Home Assistant before it uses the intake sensor |
| Intake temp fallback offset | added to the intake temperature while it's being used that way |
| Startup role conflict timeout | how long the bridge listens for another main at start-up before it acts as main |
| Reset filter sign, Refresh status, Restart ATmega, Restart ESP | buttons |
| Role mode | Main, or Sub if the bridge isn't the main controller |
| Temperature source | whether the heat pump is using Home Assistant or its intake sensor |
| Sub controller present | whether a wall controller is detected as a sub |
| HA temperature age | seconds since the last temperature from Home Assistant |
| Bus error allowance | how many more garbled or lost messages it'll take before the bridge stops acting as main. 10 means there haven't been any lately |

These ones are disabled by default: Main state, Role after power cycle, Temperature sent to unit, Changes made on the sub and
the error counters.

The settings and status entities that are about being main are unavailable until the bridge sends its first main controller
status. If you have the main controller firmware and they stay that way, press **Refresh status**.

It works alongside the entities the bridge creates itself and doesn't replace them.

## Bridge firmware

To be main, the bridge's ATmega needs P1P2Monitor built with the main controller mode (`-D F_MAIN`). Without a valid
profile, that firmware refuses to be main and behaves like the standard version.

A big thanks to Arnold for P1P2MQTT, as none of this would be possible without it.
