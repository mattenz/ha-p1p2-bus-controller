"""Sensor finder (no Home Assistant imports): works out which bytes of the unit's replies carry which reading.

Nothing here knows the layout of a particular heat pump. It looks at how each byte (or byte pair) behaves and compares
that with what the reading must do physically:
  compressor frequency   0 when idle, changes in steps while running; often sent twice, fine and as a coarse step
  outdoor temperature    follows an outdoor temperature Home Assistant already has
  coil temperatures      one coil warms and the other cools when the compressor starts; they swap between heat and cool
  discharge temperature  the hottest one, warms in both heating and cooling
  hours since power-up   goes up by one every hour
  energy used            only goes up, faster while running; its unit comes from a power meter in Home Assistant
  filter sign            a flag that clears when the filter sign is reset
The result is a list of suggestions with their evidence. The user decides; nothing is used without that.

Known model-dependent inputs (the same ones the climate entity needs): 000010 b0 power and b1 mode.
"""
from __future__ import annotations

import statistics as st
from dataclasses import asdict, dataclass, field
from typing import Any

from .core import LOGLINE_RE, PAYLOAD_RE, crc

MAX_MINUTES = 21 * 1440
HEAT, COOL = 0x61, 0x62
# already decoded elsewhere in the integration: intake temperature, and the echo of the settings in 400010
KNOWN = {("400011", 5), ("400011", 6)} | {("400010", i) for i in range(20)}
SKIP = {"4000A1", "4000B1", "400020", "400005", "4000FF"}           # texts, capabilities, start-up

STRONG, LIKELY, POSSIBLE = "strong", "likely", "possible"
KEYS = ("compressor_frequency", "outdoor_temperature", "outdoor_coil_temperature", "indoor_coil_temperature",
        "discharge_temperature", "energy_used", "hours_since_power_up", "filter_sign")


def decode(p: bytes, pos: int, kind: str) -> float | None:
    """value of one field of a payload; kinds: u8, u16be, t88be / t88le (signed 1/256 °C), flag"""
    if pos + (1 if kind in ("u8", "flag") else 2) > len(p):
        return None
    if kind in ("u8", "flag"):
        return p[pos]
    a, b = p[pos], p[pos + 1]
    if a == b == 0xFF:
        return None                                           # "no value": sent while the unit starts up
    if kind == "u16be":
        return a << 8 | b
    hi, lo = (a, b) if kind == "t88be" else (b, a)
    v = hi << 8 | lo
    return (v - 65536 if v & 0x8000 else v) / 256


@dataclass
class Suggestion:
    key: str
    header: str
    pos: int
    kind: str
    scale: float = 1.0
    confidence: str = POSSIBLE
    evidence: list[str] = field(default_factory=list)
    alternatives: list[str] = field(default_factory=list)      # other places that fit about as well

    @property
    def place(self) -> str:
        return place(self.header, self.pos, self.kind)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def place(h: str, pos: int, kind: str) -> str:
    return f"{h} byte {pos}" if kind in ("u8", "flag") else f"{h} bytes {pos}-{pos + 1}"


def _corr(x, y) -> float:
    try:
        return st.correlation(x, y)
    except (st.StatisticsError, ZeroDivisionError):
        return 0.0


class Finder:
    """feed() packets with their time; keeps one sample a minute of every unit reply"""

    def __init__(self) -> None:
        self.minutes: list[int] = []                         # unix time // 60
        self.rows: list[dict[str, bytes]] = []
        self.filter_resets: list[float] = []
        self._intern: dict[bytes, bytes] = {}

    # ---- input ---------------------------------------------------------------------------------
    def feed(self, ts: float, b: bytes) -> None:
        """one packet without its CRC"""
        if not (b[0] == 0x40 and b[1] == 0 or b[:3] == b"\x00\x00\x10"):
            return
        m = int(ts // 60)
        if not self.minutes or m > self.minutes[-1]:
            self.minutes.append(m)
            self.rows.append({})
            if len(self.minutes) > MAX_MINUTES + 1440:
                del self.minutes[:1440], self.rows[:1440]
        p = bytes(b[3:])
        self.rows[-1][b[:3].hex().upper()] = self._intern.setdefault(p, p)

    def feed_payload(self, ts: float, payload: str) -> None:
        m = PAYLOAD_RE.match(payload.strip())
        if not m or not m[2].startswith(("4000", "000010")) or len(m[2]) % 2:
            return
        b = bytes.fromhex(m[2])
        if len(b) > 4 and crc(b[:-1]) == b[-1]:
            self.feed(ts, b[:-1])

    def feed_line(self, line: str) -> None:
        """a line of a p1p2_logger recording"""
        from datetime import datetime
        m = LOGLINE_RE.match(line.rstrip("\r\n"))
        if m:
            self.feed_payload(datetime.fromisoformat(m[1]).timestamp(), m[2])

    def filter_reset(self, ts: float) -> None:
        self.filter_resets.append(ts)

    # ---- helpers -------------------------------------------------------------------------------
    def _series(self, h: str, pos: int, kind: str) -> list[float | None]:
        return [None if (p := r.get(h)) is None else decode(p, pos, kind) for r in self.rows]

    def _fields(self):
        """(header, payload length) of the unit's replies seen in at least half of the minutes"""
        n: dict[str, list[int]] = {}
        for r in self.rows:
            for h, p in r.items():
                if h.startswith("40") and h not in SKIP:
                    x = n.setdefault(h, [0, len(p)])
                    x[0] += 1
                    x[1] = min(x[1], len(p))
        return [(h, ln) for h, (c, ln) in sorted(n.items()) if c > len(self.rows) / 2]

    def _starts(self, on: list[bool]) -> list[tuple[int, int]]:
        """(row index, mode) of every start after at least 10 idle minutes that then ran at least 15 minutes"""
        out = []
        for i in range(10, len(on) - 15):
            if (on[i] and not any(on[i - 10:i]) and all(on[i:i + 15])
                    and self.minutes[i + 14] - self.minutes[i - 10] < 30):
                c = self.rows[i].get("000010")
                if c and len(c) > 1 and c[1] in (HEAT, COOL):
                    out.append((i, c[1]))
        return out

    # ---- analysis ------------------------------------------------------------------------------
    def analyse(self, outdoor: dict[int, float] | None = None, power: dict[int, float] | None = None) -> dict[str, Any]:
        """outdoor (°C) and power (W): hourly means by start of the hour (unix time), from Home Assistant's statistics"""
        self.notes: dict[str, str] = {}
        found: list[Suggestion] = []
        hours = len(self.rows) / 60
        if hours < 6:
            return {"hours": round(hours, 1), "found": [], "notes": {k: "Keep listening: at least 6 hours are needed."
                                                                       for k in KEYS}, "starts": {"heat": 0, "cool": 0}}
        fields = self._fields()
        comp, on = self._compressor(fields)
        if comp:
            found.append(comp)
        starts = self._starts(on) if on else []
        nh, nc = sum(m == HEAT for _, m in starts), sum(m == COOL for _, m in starts)
        temps = self._temperatures(fields)
        used: set[tuple[str, int]] = {(comp.header, comp.pos)} if comp else set()
        air = self._outdoor(temps, on, outdoor, starts)
        if air:
            found.append(air)
            used |= {(h, pos) for h, pos, *_ in self._aliases(temps, air)}
        found += self._coils([t for t in temps if (t[0], t[1]) not in used], starts, nh, nc)
        found += self._counters(fields, on, power)
        if (f := self._filter(fields)):
            found.append(f)
        order = {k: i for i, k in enumerate(KEYS)}
        found.sort(key=lambda s: order[s.key])
        for s in found:
            self.notes.pop(s.key, None)
        return {"hours": round(hours, 1), "found": found, "notes": self.notes, "starts": {"heat": nh, "cool": nc}}

    # compressor -----------------------------------------------------------------------------------
    def _compressor(self, fields) -> tuple[Suggestion | None, list[bool] | None]:
        load, coarse = {}, {}
        for h, ln in fields:
            for pos in range(ln):
                if (h, pos) in KNOWN:
                    continue
                s = self._series(h, pos, "u8")
                v = [x for x in s if x is not None]
                zero = v.count(0) / len(v)
                if not 0.05 < zero < 0.98 or len(v) - v.count(0) < 30:
                    continue
                spells = sum(1 for a, b in zip(v, v[1:]) if a == 0 < b)
                kinds, top = len(set(v)), max(v)
                if spells < 2 or spells > len(v) / 20:
                    continue
                if 25 <= top <= 150 and kinds >= 6:
                    load[h, pos] = s
                elif 3 <= top <= 15:
                    coarse[h, pos] = s
        if not load:
            self.notes["compressor_frequency"] = "No byte was 0 when idle and changed while running."
            return None, None
        # running = most of the candidates are above 0 (they all follow the compressor)
        cols = list(load.values())
        on = [sum(bool(c[i]) for c in cols) * 2 > len(cols) for i in range(len(self.rows))]
        score = {}
        for k, s in load.items():
            best, twin = 0.0, None
            for kc, c in coarse.items():
                q = [(a, b) for a, b, o in zip(s, c, on) if o and a and b]
                if len(q) >= 30 and len({b for _, b in q}) >= 3:
                    r = _corr([a for a, _ in q], [b for _, b in q])
                    if r > best:
                        best, twin = r, kc
            score[k] = (best, twin)
        rank = sorted(score, key=lambda k: -score[k][0])
        k = rank[0]
        best, twin = score[k]
        second = score[rank[1]][0] if len(rank) > 1 else 0.0
        clear = best >= 0.85 and best - second >= 0.3
        s = Suggestion("compressor_frequency", *k, "u8", confidence=STRONG if clear else POSSIBLE)
        top = max(x for x in load[k] if x is not None)
        s.evidence.append(f"0 when idle, up to {top:.0f} while running")
        if clear:
            s.evidence.append(f"the unit also sends it as a coarse step ({place(*twin, 'u8')}, match {best:.2f})")
        else:
            s.alternatives = [place(*x, "u8") for x in rank[1:4]]
        return s, on

    # temperatures ---------------------------------------------------------------------------------
    def _temperatures(self, fields):
        """[(header, pos, kind, series)] of everything that behaves like a temperature"""
        out, taken = [], set()
        for kind in ("t88be", "t88le", "u8"):
            for h, ln in fields:
                for pos in range(ln - (kind != "u8")):
                    span = {(h, pos)} if kind == "u8" else {(h, pos), (h, pos + 1)}
                    if span & KNOWN or span & taken:
                        continue
                    s = self._series(h, pos, kind)
                    v = sorted(x for x in s if x is not None)
                    n = len(v)
                    if n < len(self.rows) / 4:
                        continue
                    lo, hi = v[n // 200], v[-1 - n // 200]
                    if lo < -30 or hi > 125 or hi - lo < 4 or len(set(v)) < 12 or abs(st.median(v)) < 0.5:
                        continue
                    d = sorted(abs(a - b) for a, b, m1, m0 in zip(s[1:], s, self.minutes[1:], self.minutes)
                               if a is not None and b is not None and m1 - m0 == 1)
                    if not d or d[int(len(d) * .5)] > 0.6 or d[int(len(d) * .97)] > 0.2 * (hi - lo):
                        continue                                  # jumps about: not a temperature
                    if kind != "u8":
                        # both bytes must matter: the fraction byte takes many values, and when the whole part changes
                        # by one the total mostly changes by less than half (an unrelated byte would manage that 1 in 8)
                        frac = {round(x % 1 * 256) for x in v}
                        whole = [(a, b) for a, b in zip(s[1:], s) if a is not None and b is not None and abs(a // 1 - b // 1) == 1]
                        wrap = sum(abs(a - b) < 0.5 for a, b in whole)
                        if len(frac) < 12 or len(whole) < 5 or wrap < 0.3 * len(whole):
                            continue
                    elif v.count(0) > 0.05 * n:
                        continue                                  # 0 when idle: a speed or load
                    taken |= span
                    out.append((h, pos, kind, s))
        return out

    def _aliases(self, temps, s: Suggestion):
        """the same reading in other packets"""
        ref = next(t[3] for t in temps if (t[0], t[1]) == (s.header, s.pos))
        out = []
        for h, pos, kind, c in temps:
            d = [abs(a - b) for a, b in zip(ref, c) if a is not None and b is not None]
            if d and st.median(d) < 0.3 and sorted(d)[int(len(d) * .95)] < 1.0:
                out.append((h, pos, kind))
        return out

    @staticmethod
    def _change(s, i) -> float | None:
        """change from just before a start (row i) to 10-15 minutes into the run"""
        a, b = s[i - 3], s[i + 10:i + 15]
        return None if a is None or None in b else st.fmean(b) - a

    def _hourly(self, s, keep=None) -> dict[int, float]:
        g: dict[int, list[float]] = {}
        for i, (m, v) in enumerate(zip(self.minutes, s)):
            if v is not None and (keep is None or keep[i]):
                g.setdefault(m // 60 * 3600, []).append(v)
        return {k: st.fmean(v) for k, v in g.items() if len(v) >= 30}

    def _outdoor(self, temps, on, ref, starts) -> Suggestion | None:
        if not ref:
            self.notes["outdoor_temperature"] = "Choose an outdoor temperature sensor to compare with."
            return None
        idle = [not x for x in on] if on else None
        best = []
        for h, pos, kind, s in temps:
            hr = self._hourly(s, idle)
            k = [x for x in hr if x in ref]
            if len(k) < 12:
                continue
            r = _corr([hr[x] for x in k], [ref[x] for x in k])
            off = st.median(hr[x] - ref[x] for x in k)
            err = st.median(abs(hr[x] - ref[x]) for x in k)
            jump = [abs(x) for i, _ in starts if (x := self._change(s, i)) is not None]
            if len(jump) >= 3 and st.median(jump) > 3:
                continue                                          # outdoor air doesn't jump when the compressor starts
            best.append((err, -r, h, pos, kind, off, len(k)))
        best = sorted(b for b in best if -b[1] >= 0.85 and b[0] < 4)
        if not best:
            self.notes["outdoor_temperature"] = ("Nothing followed the chosen outdoor sensor. It needs at least 12 idle "
                                                   "hours with a change in outdoor temperature.")
            return None
        err, r, h, pos, kind, off, n = best[0]
        s = Suggestion("outdoor_temperature", h, pos, kind, confidence=STRONG if -r >= 0.95 else LIKELY)
        s.evidence.append(f"follows the chosen outdoor sensor (match {-r:.2f} over {n} idle hours), "
                          f"reading {abs(off):.1f} °C {'higher' if off >= 0 else 'lower'}")
        same = self._aliases(temps, s)
        s.alternatives = [place(*b[2:5]) for b in best[1:] if (b[2], b[3], b[4]) not in same and b[0] < err + 0.5]
        if s.alternatives:
            s.confidence = LIKELY
        if len(same) > 1:
            s.evidence.append("the same value is also in " + ", ".join(place(*x) for x in same if x[:2] != (h, pos)))
        return s

    def _coils(self, temps, starts, nh, nc) -> list[Suggestion]:
        keys = ("outdoor_coil_temperature", "indoor_coil_temperature", "discharge_temperature")
        if nh < 1 and nc < 1:
            self.notes |= dict.fromkeys(keys, "Needs at least one start in heating and one in cooling.")
            return []
        resp = []
        for h, pos, kind, s in temps:
            d = {}
            for mode in (HEAT, COOL):
                x = []
                for i, m in starts:
                    if m == mode and (c := self._change(s, i)) is not None:
                        x.append(c)
                d[mode] = st.median(x) if x else None
            v = sorted(x for x in s if x is not None)
            resp.append((h, pos, kind, d[HEAT], d[COOL], v[-1 - len(v) // 200]))
        both = nh > 0 and nc > 0
        out = []

        def add(key, cand, why):
            if not cand:
                self.notes[key] = ("Nothing behaved like it." if both else
                                    f"Needs a start in {'heating' if nc else 'cooling'} as well.")
                return
            h, pos, kind, dh, dc, _ = cand[0]
            s = Suggestion(key, h, pos, kind)
            s.confidence = (STRONG if min(nh, nc) >= 3 else LIKELY) if both and len(cand) == 1 else (
                LIKELY if both else POSSIBLE)
            ev = [f"{name} {x:+.0f} °C" for name, x in (("heating", dh), ("cooling", dc)) if x is not None]
            s.evidence = [f"{why}: change about 12 minutes after a start: {', '.join(ev)} ({nh} heating, {nc} cooling starts)"]
            s.alternatives = [place(*c[:3]) for c in cand[1:3]]
            out.append(s)

        def sg(x, sign, least):
            return x is None or x * sign >= least

        if both:
            add(keys[0], sorted([r for r in resp if sg(r[3], -1, 3) and sg(r[4], 1, 3)], key=lambda r: r[3] - r[4]),
                "cools in heating and warms in cooling")
            add(keys[1], sorted([r for r in resp if sg(r[3], 1, 5) and sg(r[4], -1, 5)], key=lambda r: r[4] - r[3]),
                "warms in heating and cools in cooling")
            hot = sorted([r for r in resp if r[3] >= 5 and r[4] >= 5], key=lambda r: -r[5])
        else:
            # one mode only: the indoor coil is the one that goes against the others in cooling
            if nc:
                add(keys[1], sorted([r for r in resp if sg(r[4], -1, 5)], key=lambda r: r[4]), "cools in cooling")
            else:
                self.notes[keys[1]] = "Needs a start in cooling as well."
            self.notes[keys[0]] = f"Needs a start in {'heating' if nc else 'cooling'} as well."
            hot = sorted([r for r in resp if (r[4] if nc else r[3]) >= 5], key=lambda r: -r[5])
        if hot and hot[0][5] >= 60:
            add(keys[2], hot[:1], f"warms in both modes and is the hottest, up to {hot[0][5]:.0f} °C" if both else
                f"the hottest, up to {hot[0][5]:.0f} °C")
        else:
            self.notes[keys[2]] = "Nothing got above 60 °C. Needs a longer run."
        return out

    # counters -------------------------------------------------------------------------------------
    def _counters(self, fields, on, power) -> list[Suggestion]:
        hours, energy = [], []
        for h, ln in fields:
            for pos in range(ln - 1):
                if (h, pos) in KNOWN:
                    continue
                s = self._series(h, pos, "u16be")
                steps, run, idle, up, down, big = [], [0, 0], [0, 0], 0, 0, 0
                last = None
                for i in range(1, len(s)):
                    a, b = s[i - 1], s[i]
                    if a is None or b is None or self.minutes[i] - self.minutes[i - 1] > 1:
                        last = None
                        continue
                    t = run if on and on[i] else idle
                    t[0] += 1
                    if b == a:
                        continue
                    if b < a:
                        down += 1
                        last = None
                        continue
                    up += 1
                    big += b - a > 2
                    t[1] += b - a
                    if last is not None:
                        steps.append(self.minutes[i] - last)
                    last = self.minutes[i]
                if up < 4 or down > max(3, up // 50) or big > max(3, up // 50):
                    continue
                same = sum(58 <= x <= 62 for x in steps)
                if len(steps) >= 4 and same >= 0.9 * len(steps):
                    hours.append((h, pos, len(steps), same))
                elif on and up >= 20 and run[0] >= 60 and idle[0] >= 60:
                    rr, ri = run[1] / run[0] * 60, idle[1] / idle[0] * 60
                    if rr > 3 * ri and rr > 1:
                        energy.append((h, pos, rr, ri, s))
        out = []
        if hours:
            h, pos, n, same = hours[0]
            out.append(Suggestion("hours_since_power_up", h, pos, "u16be", confidence=STRONG if n >= 12 else LIKELY,
                                  evidence=[f"went up by one every hour ({same} of {n} times)"],
                                  alternatives=[place(*x[:2], "u16be") for x in hours[1:3]]))
        else:
            self.notes["hours_since_power_up"] = "Nothing went up by one every hour."
        if not energy:
            self.notes["energy_used"] = "Nothing counted up faster while running."
        elif not power:
            self.notes["energy_used"] = (f"{place(*energy[0][:2], 'u16be')} counts like an energy meter; choose a power "
                                          "sensor to work out its unit.")
        else:
            best = None
            for h, pos, rr, ri, s in energy:
                w, n = self._watts_per_count(s, power)
                if w is None:
                    continue
                unit = min((1, 0.5, 0.2, 0.1, 0.05, 0.01), key=lambda u: abs(w / 1000 / u - 1))
                miss = abs(w / 1000 / unit - 1)
                if best is None or miss < best[0]:
                    best = miss, unit, h, pos, rr, ri, w, n
            if best is None:
                self.notes["energy_used"] = "Something counts like an energy meter, but more hours are needed to work out its unit."
            else:
                miss, unit, h, pos, rr, ri, w, n = best
                s = Suggestion("energy_used", h, pos, "u16be", scale=unit, confidence=LIKELY if miss < 0.3 and n >= 20 else POSSIBLE)
                s.evidence = [f"counts up {rr:.0f} an hour while running and {ri:.1f} when idle",
                              f"the power sensor gives {w / 1000:.3f} kWh per count ({n} comparisons), so probably {unit} kWh"]
                out.append(s)
        return out

    def _watts_per_count(self, s, power):
        """W per (count an hour): median over neighbouring hours, so other loads in a house meter mostly cancel out"""
        first: dict[int, float] = {}
        for m, v in zip(self.minutes, s):
            if v is not None:
                first.setdefault(m // 60 * 3600, v) if m % 60 < 3 else None
        c = {k: first[k + 3600] - v for k, v in first.items() if first.get(k + 3600, -1) >= v}
        x = []
        for k in c:
            for j in (1, 2, 3):
                o = k + 3600 * j
                if o in c and k in power and o in power and abs(c[o] - c[k]) >= 6:
                    x.append((power[o] - power[k]) / (c[o] - c[k]))
        return (st.median(x), len(x)) if len(x) >= 10 else (None, len(x))

    # filter sign ----------------------------------------------------------------------------------
    def _filter(self, fields) -> Suggestion | None:
        self.notes["filter_sign"] = "Can't be found by listening: reset the filter sign while it is showing."
        for ts in self.filter_resets:
            m = int(ts // 60)
            i = next((k for k, x in enumerate(self.minutes) if x > m), None)
            j = next((k for k in range(len(self.minutes) - 1, -1, -1) if self.minutes[k] < m), None)
            if i is None or j is None:
                continue
            hit = []
            for h, ln in fields:
                for pos in range(ln):
                    s = self._series(h, pos, "u8")
                    a = {x for x in s[max(0, j - 60):j + 1] if x is not None}
                    b = {x for x in s[i:i + 60] if x is not None}
                    if len(a) == 1 and 0 not in a and b == {0}:
                        hit.append((h, pos, a.pop()))
            if hit:
                h, pos, v = hit[0]
                return Suggestion("filter_sign", h, pos, "flag", confidence=STRONG if len(hit) == 1 else LIKELY,
                                  evidence=[f"was {v} and went to 0 when the filter sign was reset"],
                                  alternatives=[place(x[0], x[1], "u8") for x in hit[1:4]])
        return None
