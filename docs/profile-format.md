# P1P2 main-controller profile, format version 1

The profile tells the bridge's ATmega everything that is specific to one Daikin system when the bridge runs as
**main controller**: which requests to send, in which order, with which gaps, and how each byte of each request is
filled. The firmware itself contains no unit-specific tables; it refuses the main role until a valid profile is
stored.

The profile is produced by the Home Assistant integration (`custom_components/p1p2_bus_controller/learner/encoder.py`)
from what it learned while the existing controller was main, and is written to the bridge with the `BP` commands
below. Items the learner cannot see in normal running traffic (cold-start sequence, sub-discovery sequence,
counter period) are filled from documented defaults and marked as such in the learning report.

## Storage

| | |
|---|---|
| Location | ATmega EEPROM `0x060`–`0x3FF` (928 bytes). Stock firmware uses `0x00`–`0x1F`, main mode `0x40`–`0x4A`. |
| Byte order | little-endian for 16-bit values |
| Integrity | CRC-16/CCITT-FALSE (poly `0x1021`, init `0xFFFF`, no reflection, no final XOR) over bytes `[8, length)` |
| Valid | magic, version, length ≤ 928 and CRC all correct. Checked at start-up and by `BPC`. |

## Layout

All offsets below are relative to the profile start (`0x060`). Section offsets point to the start of each block.

### Header (8 bytes)

| Off | Size | Field |
|---|---|---|
| 0 | 2 | magic `'P' '2'` (`0x50 0x32`) |
| 2 | 1 | format version = `1` |
| 3 | 1 | source flags: bit 0 cycle learned, bit 1 templates learned, bit 2 start-up learned, bit 3 sub discovery learned, bit 4 sub designation present (others 0) |
| 4 | 2 | total length in bytes (header included) |
| 6 | 2 | CRC-16 over bytes 8 … length-1 |

### Fixed block (directly after the header, offset 8)

| Size | Field |
|---|---|
| 1 | `nDesc` number of packet descriptors (≤ 32) |
| 2 | offset of the descriptor area |
| 2 | offset of the optional-section area (= length if none) |
| 1 | `startSlot`: frame slot index to continue with after the start-up sequence |
| 1 | `bcastDesc`: descriptor sent once after a settings change (e.g. `800010`), `0xFF` none |
| 1 | `announceDesc`: descriptor sent early and often in designation mode (e.g. `00F030`), `0xFF` none |
| 1 | `discType`: reply type from the sub address that means "sub found" (e.g. `0x30`) |
| 1 | `subType`: reply type from the sub that carries its settings (e.g. `0x38`) |
| 1 | `cntPeriodMin`: counter variable increment period in minutes (`0` = never) |
| 1 | `cntInit`: counter start value |
| 1 | `intakeHi` input slot holding the intake temperature high byte (`0xFF` none) |
| 1 | `intakeLo` input slot holding the low byte |
| 2 | `watch`: two reply types whose payload is expected constant (anomaly counter), `0` unused |
| 1 | `heatCode` mode code that uses the heat setpoint (e.g. `0x61`) |
| 1 | `coolCode` mode code used for cool / auto-cool (e.g. `0x62`) |
| 1 | `spMin`, 1 `spMax` accepted setpoints (°C) from the sub |
| 1 | `nModes`, then `nModes` × (mode code, action byte) — e.g. `60 00`, `61 01`, `62 02`, `67 02` |
| 1 | `nFans`, then `nFans` × fan code accepted from the sub — e.g. `01 11 31 51` |
| 6 | sub reply positions (payload index, `0xFF` none): power, mode, cool sp, cool fan, heat sp, heat fan |
| 1 | `nInputs` (≤ 5), then `nInputs` × (reply type, payload index) |
| 1 | `nAlt`, then `nAlt` × (descriptor A, descriptor B): alternating slots, A first |
| 1 | `nPoll`, 1 poll payload byte (`0xFF` = no payload), then `nPoll` poll entries |
| 1 | `nFrame0`, then `nFrame0` × slot — frame without a sub |
| 1 | `nFrame1`, then `nFrame1` × slot — frame with a sub present |
| 1 | `nStart`, then `nStart` × descriptor id — start-up sequence after the unit answered |
| 1 | `nDisc`, then `nDisc` × (descriptor id, required `BG` bits, flags override) — sent when a sub appears |
| 1 | `nOcc`, then per entry: interval in 10-s units, trigger poll index, condition (0 always, 1 only with sub, 2 only without sub), `n`, `n` × descriptor id |

**Poll entry** (1 byte): bit 7 set = broadcast poll `808000`; otherwise bits 0–4 = address `xx` of `00xx20`.
Bit 6 set = a reply is expected.

**Slot** (3 bytes): kind, gap after a reply (ms / 2), gap after no reply (ms / 2). The gap used is the bus
silence before the request, chosen by whether the previous request was answered. Kind: `0x00`–`0x1F` descriptor
id; `0x40 | k` alternating pair `k`; `0xFE` next poll entry.

**Flags override** in the discovery list: `0` = the descriptor's normal behaviour (live change flags if it has
them), otherwise this fixed change-flag set is used for that one packet (bit 0 power, 1 mode, 2 cool sp,
3 cool fan, 4 heat sp, 5 heat fan).

### Packet descriptors

`nDesc` descriptors follow each other; the id is the position (0 …). Each:

| Size | Field |
|---|---|
| 1 | `size`: total bytes of this descriptor |
| 3 | header bytes (e.g. `00 F0 38`) |
| 1 | payload length (≤ 21: the ATmega write buffer is 25 bytes incl. header and CRC) |
| 1 | attributes: bit 0 reply expected, bit 1 uses live change flags (and is the packet whose reply clears them), bit 2 sending it queues `bcastDesc` if settings changed, bit 3 raw template follows |
| len | raw template (only if attribute bit 3); otherwise the payload starts all zero |
| 3 × n | operations, applied in order |

**Operation** (3 bytes): `idx`, `op << 4 | v`, `arg`.

| op | name | effect |
|---|---|---|
| 0 | SETC | `p[idx] = arg` |
| 1 | SETV | `p[idx] = V[v] & arg` |
| 2 | FLAGOR | if change flag bit `v` is set: `p[idx] |= arg` |
| 3 | FLAGSET | if change flag bit `v` is set: `p[idx] = arg` |
| 4 | COND | if `V[v] != arg`, skip the next `idx` operations |
| 5 | FIRST | if this descriptor has not been sent since start-up: `p[idx] = arg` |

**Variables `V[v]`**

| v | name | value |
|---|---|---|
| 0 | POWER | 0 / 1 |
| 1 | MODE | mode code; auto (`00`) resolved to `heatCode`/`coolCode` by the firmware's changeover logic |
| 2 | ACT | action byte for MODE, from the mode table |
| 3 | SP | heat setpoint if MODE = `heatCode`, else cool setpoint |
| 4 | CSP | cool setpoint |
| 5 | HSP | heat setpoint |
| 6 | FAN | fan code |
| 7 | THI | control temperature (HA value or intake fallback), f8.8 high byte |
| 8 | TLO | … low byte |
| 9 | CNT | counter (`cntInit`, +1 every `cntPeriodMin`) |
| 10 | FRESET | `0x02` once after `BX` (filter reset), else 0; cleared after the packet that used it is sent |
| 11–15 | IN0–IN4 | latest value of input slot 0–4 (reply type, payload index), 0 until seen |

### Optional sections

From the optional-section offset to the end: type (1), length (2), data. Unknown types are skipped.

| type | content |
|---|---|
| 1 | **Sub designation sequence** — reserved. How a main makes a wall controller offer U5 ("become sub") is not known yet; it will be learned from a capture with two controllers and the bridge on the bus. Firmware ignores the section until it supports it. |

## Commands (ATmega, via the bridge's command topic)

| Command | Effect | Reply line |
|---|---|---|
| `BPE` | invalidate the stored profile (clears the magic) | `* Main: profile erased` |
| `BPW<addr> <hex>` | write up to 32 bytes at profile offset `addr` (hex). Each EEPROM byte blocks the ATmega ~3.4 ms, so the integration writes 8 bytes per command with a pause between commands | `* Main: BPW <addr> <n>` |
| `BPR<addr> <n>` | read back `n` ≤ 32 bytes | `* Main: BPR <addr> <hex>` |
| `BPC` | check magic, version, length, CRC | `* Main: profile ok v=<ver> len=<len> crc=<crc>` or `* Main: profile bad (<reason>)` |

`BPW`, `BPE` are refused (`* Main: profile locked (running as main)`) while the bridge runs as main. `BR1` is
refused unless the profile is valid. The `B` status line includes `prof=<0|1>` (1 = valid).

## Upload procedure (integration)

1. `BPE`
2. `BPW` in 32-byte chunks from offset 0
3. `BPR` every chunk and compare
4. `BPC`; expect `profile ok` with the same CRC the encoder computed.
