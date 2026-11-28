"""Learned result (Learner.result()) -> binary Profile, plus a report of what was learned, what was filled from
documented defaults, and what is still missing. No Home Assistant imports.

Rules that cannot be learned from normal running traffic are DEFAULTS, taken from the hand-built sub7 firmware
(FDYAN125AV1 + Madoka BRC1H, 2026-11-23) and the Daikin F-series documents in the P1P2MQTT repo:
  - start-up sequence after the unit answers (needs a cold-start capture)
  - what to send when a sub controller appears (sync packets 1/2, model names), and the sync flag pattern
  - counter period / start value, and the first-packet variant of the counter packet (000012)
  - change-flag convention for the settings packet sent to the sub: power |02, mode |90, setpoint -> next byte 80,
    fan |80 (the learner checks that the learned flag bits agree)
  - 000010 layout: b0 power, b1 mode, b2 action, b3 active setpoint, b5 fan (same on all F-series systems
    documented upstream), b13 = unit status 400010 b14 (checked against the capture when possible)
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .profile import (OCC_NOSUB, OCC_SUB, OP_COND, OP_FIRST, OP_FLAGOR, OP_FLAGSET, OP_SETC, OP_SETV,
                      SLOT_ALT, SLOT_POLL, SRC_CYCLE, SRC_TEMPLATES, V_ACT, V_CNT, V_CSP, V_FAN, V_FRESET,
                      V_HSP, V_IN0, V_MODE, V_POWER, V_SP, V_THI, V_TLO, F_CFAN, F_CSP, F_HFAN, F_HSP,
                      F_MODE, F_POWER, Desc, Op, Profile)

L10 = {0: V_POWER, 1: V_MODE, 2: V_ACT, 3: V_SP, 5: V_FAN}
FAN_FIELDS = ("L62.b5", "L61.b5")

# defaults (see module doc)
D_START = [("000020", "34"), ("000023", ""), ("000021", ""), ("000020", "34"), ("000023", ""), ("000020", "34"),
           ("000023", ""), ("000021", ""), ("000016", "00" * 10), "00F030", "0000A1", "0000B1"]
D_CNT_PERIOD_MIN = 10
D_CNT_INIT = 0x70
D_FIRST_000012 = {1: 0x20, 8: 0, 9: 0, 10: 0, 11: 0, 12: 0, 13: 0}
D_SP_RANGE = (10, 35)
D_WATCH = ("400020", "400015")


@dataclass
class Report:
    learned: list[str] = field(default_factory=list)
    defaults: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.missing

    def as_dict(self):
        return dict(ok=self.ok, learned=self.learned, defaults=self.defaults, warnings=self.warnings,
                    missing=self.missing)


class _Inputs:
    def __init__(self):
        self.slots: list[tuple[int, int]] = []

    def get(self, hdr: str, idx: int) -> int:
        key = (int(hdr[4:6], 16), idx)
        if key not in self.slots:
            if len(self.slots) >= 5:
                raise ValueError("more than 5 unit-reply inputs needed")
            self.slots.append(key)
        return V_IN0 + self.slots.index(key)


def encode(prof: dict) -> tuple[Profile | None, Report]:
    rep = Report()
    T = prof.get("templates", {})
    cyc = prof.get("cycle", {})
    rd = prof.get("readiness", {})
    for k, v in rd.get("checks", {}).items():
        (rep.learned if v else rep.missing).append(f"checklist: {k}")
    if "noaux" not in cyc:
        rep.missing.append("request cycle without a sub")
    if "aux" not in cyc:
        rep.missing.append("request cycle with a sub at F0")
    if rep.missing:
        return None, rep

    P = Profile(source_flags=SRC_CYCLE | SRC_TEMPLATES)
    inp = _Inputs()

    # ---- modes, heat/cool codes, fans ----
    ma = {int(m, 16): int(a, 16) for m, a in prof.get("mode_act", {}).items()}
    P.modes = sorted(ma.items())
    heat = [m for m, a in ma.items() if a == 1]
    cool = [m for m, a in ma.items() if a == 2 and m in (0x62,)] or [m for m, a in ma.items() if a == 2]
    if not heat or not cool:
        rep.missing.append("heat and cool mode codes (000010 b1/b2) not both seen")
        return None, rep
    P.heat_code, P.cool_code = heat[0], sorted(cool)[0]
    P.fans = sorted(int(f, 16) for f in rd.get("fans", []))
    P.sp_min, P.sp_max = D_SP_RANGE
    rep.learned.append(f"modes/action {[(f'{m:02X}', a) for m, a in P.modes]}, heat {P.heat_code:02X}, cool {P.cool_code:02X}, fans {[f'{f:02X}' for f in P.fans]}")
    rep.defaults.append(f"setpoint range accepted from the sub {D_SP_RANGE[0]}-{D_SP_RANGE[1]} C")

    # ---- descriptors from the learned templates ----
    def tmpl(h):
        return bytearray.fromhex(T[h]["template"])

    answered = set(cyc["noaux"].get("answered", [])) | set(cyc["aux"].get("answered", []))

    def add(name, hdr, length, template=None, reply=None, ops=None, **kw):
        d = Desc(name=name, hdr=bytes.fromhex(hdr), length=length, template=bytes(template) if template else None,
                 reply=(hdr in answered) if reply is None else reply, ops=ops or [], **kw)
        P.descs.append(d)
        return d

    settings_hdr = "00F0%02X" % P.sub_type
    for h, t in T.items():
        if h.startswith("0000") and h[4:6] in ("80", "81", "82", "83", "84", "85", "86", "87", "88", "89", "8D"):
            continue                                    # start-up probes, not needed
        if h == "800010":
            continue
        n = int(max(t["lengths"], key=lambda k: t["lengths"][k]))
        tb = tmpl(h)
        ops: list[Op] = []
        flags = h == settings_hdr
        for b in t["bytes"]:
            i, cls = b["i"], b["cls"]
            if cls == "const":
                continue
            if cls == "const_flags":
                tb[i] = int(b["value"], 16)
                continue                                 # flag ops added below by convention
            tb[i] = 0
            src = b.get("src", "")
            if h == "000010":
                if i in L10:
                    ops.append(Op(i, OP_SETV, L10[i], 0xFF))
                elif i == 13:
                    sl = prof.get("status_link", {})
                    ops.append(Op(i, OP_SETV, inp.get("400010", 14), 0xFF))
                    if sl.get("consistency") is not None and sl["consistency"] >= 0.9:
                        rep.learned.append(f"000010 b13 = unit status 400010 b14 ({sl['consistency']:.1%})")
                    else:
                        rep.defaults.append(f"000010 b13 = unit status 400010 b14 (capture agreement {sl.get('consistency')})")
                else:
                    rep.missing.append(f"000010 b{i}: varies, no rule")
                continue
            if cls in ("copy", "masked_copy"):
                mask = int(b["mask"], 16) if b.get("mask") else 0xFF
                v = _var_for(src, inp)
                if v is None:
                    rep.missing.append(f"{h} b{i}: copy of {src}, no runtime variable for it")
                    continue
                ops.append(Op(i, OP_SETV, v, mask))
                if b.get("ambiguous_with"):
                    rep.warnings.append(f"{h} b{i}: copy of {src} (also matches {', '.join(b['ambiguous_with'][:2])})")
            elif cls == "copy_when_mode":
                ops.append(Op(i, OP_SETV, V_HSP if int(b["mode"], 16) == P.heat_code else V_CSP, 0xFF))
            elif cls == "map":
                v = _var_for(src, inp)
                if v is None:
                    rep.missing.append(f"{h} b{i}: map of {src}, no runtime variable")
                    continue
                mp = {int(a, 16): int(x, 16) for a, x in b["mapping"].items()}
                dflt = int(t["template"][2 * i:2 * i + 2], 16)     # most common value in the traffic
                ops.append(Op(i, OP_SETC, 0, dflt))
                for a, x in sorted(mp.items()):
                    if x != dflt:
                        ops.append(Op(1, OP_COND, v, a))
                        ops.append(Op(i, OP_SETC, 0, x))
                if b.get("ambiguous_with"):
                    rep.warnings.append(f"{h} b{i}: mapped from {src} (also matches {', '.join(b['ambiguous_with'][:2])})")
            elif cls == "weak_map":
                tb[i] = int(t["template"][2 * i:2 * i + 2], 16)
                rep.warnings.append(f"{h} b{i}: changes rarely ({len(b['mapping'])} values), sent as constant {tb[i]:02X}")
            elif cls == "counter":
                ops.append(Op(i, OP_SETV, V_CNT, 0xFF))
            elif cls == "sensor_f8.8":
                prev = t["bytes"][i - 1]["cls"] if i else ""
                ops.append(Op(i, OP_SETV, V_TLO if prev == "sensor_f8.8" else V_THI, 0xFF))
            else:
                rep.missing.append(f"{h} b{i}: {cls}, no rule")
        if h == "000011":
            b0 = t["bytes"][0]
            if b0["cls"] == "const_flags" and "02" in b0.get("flag_bits", {}):
                ops.append(Op(0, OP_SETV, V_FRESET, 0xFF))
                rep.learned.append("000011 b0 = 02 once: filter-timer reset (BX)")
        if h == "000012":
            for i, x in D_FIRST_000012.items():
                ops.append(Op(i, OP_FIRST, 0, x))
            rep.defaults.append("000012 first packet after start-up: b1=20, b8-b13=00")
        if flags:
            ops += _flag_ops(t, rep)
        add(h, h, n, tb, ops=ops, live_flags=flags, bcast=(h == "000010"))

    # broadcast copy of 000010 after a change
    if "000010" in T:
        d10 = P.descs[P.desc_id("000010")]
        add("800010", "800010", d10.length, d10.template, reply=False, ops=list(d10.ops))
        P.bcast_desc = P.desc_id("800010")
        rep.learned.append("800010 broadcast after a settings change")

    # ---- sync packets for a new sub (defaults, from the Madoka captures as implemented in sub7) ----
    if settings_hdr in T:
        base = P.descs[P.desc_id(settings_hdr)]
        s1 = Desc(name=settings_hdr + "/sync1", hdr=base.hdr, length=base.length, reply=True,
                  template=_with(base.template, {0: 0x02, 15: 0xC8}), ops=[])
        for o in base.ops:
            if o.op == OP_SETV and o.v == V_POWER:
                continue                                    # sync 1 sends b0 = 02
            if o.op == OP_FLAGOR and o.v in (F_CFAN, F_HFAN):
                o = Op(o.idx, OP_FLAGOR, o.v, 0x88)
            if o.op == OP_FLAGOR and o.v == F_POWER:
                continue
            s1.ops.append(o)
        P.descs.append(s1)
        rep.defaults.append("sub sync packet 1 (b0=02, b15=C8, all fields flagged, fans |88) and packet 2 (flags 17)")

    # ---- model names / other packets that may be missing from the cycle ----
    for h, length in (("0000A1", 16), ("0000B1", 18)):
        if h not in T:
            add(h, h, length, reply=True)
    for item in D_START:
        h, pay = (item if isinstance(item, tuple) else (item, None))
        name = h if pay is None else f"{h}/start" if h == "000020" else h
        if pay is None:
            continue
        if name not in [d.name for d in P.descs]:
            add(name, h, len(pay) // 2, bytes.fromhex(pay) if pay else None, reply=True)

    # ---- inputs: intake for the fallback ----
    P.intake_hi = inp.get("400011", 5) - V_IN0
    P.intake_lo = inp.get("400011", 6) - V_IN0
    rep.defaults.append("intake temperature for the fallback = 400011 b5-b6 (f8.8)")

    # ---- cycle ----
    def slot_kind(slot_syms):
        if slot_syms == ["POLL"]:
            return SLOT_POLL
        if len(slot_syms) == 1:
            return P.desc_id(slot_syms[0])
        a, b = sorted(slot_syms, key=lambda s: (s != "000011", s))     # 000011 first
        pair = (P.desc_id(a), P.desc_id(b))
        if pair not in P.alts:
            P.alts.append(pair)
        return SLOT_ALT | P.alts.index(pair)

    for name, attr in (("noaux", "frame0"), ("aux", "frame1")):
        c = cyc[name]
        fr = []
        for k, s in enumerate(c["slots"]):
            g = c["gaps"][k]
            ga = g["after_reply"] if g["after_reply"] is not None else g["after_no_reply"]
            gn = g["after_no_reply"] if g["after_no_reply"] is not None else g["after_reply"]
            fr.append((slot_kind(s), ga, gn))
        setattr(P, attr, fr)
        rep.learned.append(f"cycle {name}: {len(fr)} slots from {c['frames']} frames")
    P.start_slot = next((k for k, s in enumerate(cyc["noaux"]["slots"]) if s == ["000010"]), 0)

    order = cyc["noaux"].get("poll_order") or cyc["aux"].get("poll_order")
    if not order:
        rep.missing.append("poll order")
        return None, rep
    for p in order:
        if p == "808000":
            P.polls.append(0x80)
        else:
            a = int(p[2:4], 16)
            P.polls.append(a | (0x40 if a == 0 and "000020" in answered else 0))
    pp = cyc["noaux"].get("poll_payloads") or {}
    P.poll_payload = int(max(pp, key=pp.get), 16) if pp else 0xFF
    rep.learned.append(f"poll order ({len(order)} entries), payload {P.poll_payload:02X}")

    # ---- occasional: model names every N s (with a sub also passed on to it) ----
    trig = P.polls.index(0x80) if 0x80 in P.polls else 0
    iv = (cyc["noaux"].get("occasional_detail", {}).get("0000A1", {}) or {}).get("median_interval_s") or 300
    names = [P.desc_id("0000A1"), P.desc_id("0000B1")]
    P.occ.append((iv, trig, OCC_NOSUB, names))
    if "00F035" in T and "00F036" in T:
        P.occ.append((iv, trig, OCC_SUB, [names[0], P.desc_id("00F035"), names[1], P.desc_id("00F036")]))
    rep.learned.append(f"model names every {iv} s")

    # ---- start-up, sub discovery, designation announcement ----
    for item in D_START:
        if isinstance(item, tuple):
            h, pay = item
            P.start.append(P.desc_id(f"{h}/start" if h == "000020" else h))
        else:
            P.start.append(P.desc_id(item))
    rep.defaults.append("start-up sequence after the unit answers (sub7: 0020/0023/0021 probes, 0016, F030, A1, B1)")
    P.announce_desc = P.desc_id("00F030") if "00F030" in T else 0xFF
    if settings_hdr in T:
        sd = P.desc_id(settings_hdr)
        disc = [(P.desc_id(settings_hdr + "/sync1"), 1, 0x3F)]
        if "00F032" in T:
            disc.append((P.desc_id("00F032"), 0, 0))
        for h in ("0000A1", "00F035", "0000B1", "00F036"):
            if h in T:
                disc.append((P.desc_id(h), 2, 0))
        disc.append((sd, 1, 0x17))
        P.disc = disc

    # ---- sub reply positions ----
    sr = prof.get("sub_reply", {})
    pos = []
    for k in ("power", "mode", "cool_sp", "cool_fan", "heat_sp", "heat_fan"):
        pos.append(sr[k]["i"] if k in sr else 0xFF)
    P.sub_pos = tuple(pos)
    if 0xFF in pos:
        rep.missing.append(f"where the sub reports its settings (40F0{P.sub_type:02X}): {pos}")
    else:
        rep.learned.append(f"sub reply positions {pos} ({sr.get('samples')} samples)")

    # ---- counter, anomaly watch ----
    P.cnt_period_min, P.cnt_init = D_CNT_PERIOD_MIN, D_CNT_INIT
    rep.defaults.append(f"counter (000012) +1 every {D_CNT_PERIOD_MIN} min from {D_CNT_INIT:02X}")
    const = [h for h in prof.get("constant_replies", []) if h.startswith("4000")]
    w = [h for h in D_WATCH if h in const] or const[:2]
    P.watch = tuple((int(h[4:6], 16) for h in w)) + (0,) * (2 - len(w))
    P.watch = P.watch[:2]

    P.inputs = inp.slots
    try:
        size = len(P.pack())
    except ValueError as e:
        rep.missing.append(str(e))
        return None, rep
    rep.learned.append(f"profile size {size} bytes")
    return P, rep


def _var_for(src: str, inp: _Inputs):
    if src.startswith("000010.b"):
        return L10.get(int(src[8:]))
    if src in FAN_FIELDS:
        return V_FAN
    if src == "L62.b3":
        return V_CSP
    if src == "L61.b3":
        return V_HSP
    if src[:4] == "4000" and ".b" in src:
        h, b = src.split(".b")
        return inp.get(h, int(b))
    return None


def _with(t, changes):
    b = bytearray(t or b"")
    for i, x in changes.items():
        if i < len(b):
            b[i] = x
    return bytes(b)


def _flag_ops(t, rep: Report):
    """change-flag convention for the settings packet to the sub, checked against the learned flag bits."""
    by = {b["i"]: b for b in t["bytes"]}
    ops = []
    want = []
    # field positions from the copies: power, mode, cool sp, cool fan, heat sp, heat fan
    pos = {}
    for b in t["bytes"]:
        src = b.get("src", "")
        if b["cls"] == "copy" and src == "000010.b0":
            pos["power"] = b["i"]
        elif b["cls"] == "copy" and src == "000010.b1":
            pos["mode"] = b["i"]
        elif b["cls"] == "copy_when_mode":
            pos["heat_sp" if b["mode"] == "61" else "cool_sp"] = b["i"]
        elif b["cls"] == "copy" and src == "L62.b5":
            pos["cool_fan"] = b["i"]
        elif b["cls"] == "copy" and src == "L61.b5":
            pos["heat_fan"] = b["i"]
    rules = (("power", F_POWER, OP_FLAGOR, 0, 0x02), ("mode", F_MODE, OP_FLAGOR, 0, 0x90),
             ("cool_sp", F_CSP, OP_FLAGSET, 1, 0x80), ("cool_fan", F_CFAN, OP_FLAGOR, 0, 0x80),
             ("heat_sp", F_HSP, OP_FLAGSET, 1, 0x80), ("heat_fan", F_HFAN, OP_FLAGOR, 0, 0x80))
    for name, bit, op, off, val in rules:
        if name not in pos:
            rep.missing.append(f"settings packet: position of {name} not learned")
            continue
        i = pos[name] + off
        fb = by.get(i, {}).get("flag_bits", {}) or {}
        seen = any(int(x, 16) & val for x in fb)
        ops.append(Op(i, op, bit, val))
        want.append(f"{name}@b{i}{'' if seen else ' (not seen)'}")
    rep.defaults.append("change flags to the sub: " + ", ".join(want))
    return ops
