"""Binary main-controller profile, format version 1 (see docs/profile-format.md). No Home Assistant imports."""
from __future__ import annotations

from dataclasses import dataclass, field

MAGIC = b"P2"
VERSION = 1
EE_BASE = 0x060
EE_SIZE = 0x400 - EE_BASE          # 928 bytes
MAX_DESC = 32
MAX_PAYLOAD = 21
MAX_INPUTS = 5

# source flags
SRC_CYCLE, SRC_TEMPLATES, SRC_STARTUP, SRC_DISCOVERY, SRC_DESIGNATION = 1, 2, 4, 8, 16

# descriptor attributes
A_REPLY, A_LIVEFLAGS, A_BCAST, A_RAW = 1, 2, 4, 8

# operations
OP_SETC, OP_SETV, OP_FLAGOR, OP_FLAGSET, OP_COND, OP_FIRST = range(6)
OP_NAMES = ("SETC", "SETV", "FLAGOR", "FLAGSET", "COND", "FIRST")

# variables
V_POWER, V_MODE, V_ACT, V_SP, V_CSP, V_HSP, V_FAN, V_THI, V_TLO, V_CNT, V_FRESET = range(11)
V_IN0 = 11
VAR_NAMES = ("POWER", "MODE", "ACT", "SP", "CSP", "HSP", "FAN", "THI", "TLO", "CNT", "FRESET",
             "IN0", "IN1", "IN2", "IN3", "IN4")

# change-flag bits
F_POWER, F_MODE, F_CSP, F_CFAN, F_HSP, F_HFAN = range(6)

# slot kinds
SLOT_POLL = 0xFE
SLOT_ALT = 0x40

# optional section types
SEC_DESIGNATION = 1

# occasional-entry conditions
OCC_ALWAYS, OCC_SUB, OCC_NOSUB = 0, 1, 2


def crc16(data: bytes) -> int:
    c = 0xFFFF
    for b in data:
        c ^= b << 8
        for _ in range(8):
            c = ((c << 1) ^ 0x1021) & 0xFFFF if c & 0x8000 else (c << 1) & 0xFFFF
    return c


@dataclass
class Op:
    idx: int
    op: int
    v: int = 0
    arg: int = 0

    def pack(self) -> bytes:
        return bytes((self.idx, (self.op << 4) | (self.v & 0x0F), self.arg & 0xFF))

    def __str__(self):
        n = OP_NAMES[self.op]
        if self.op == OP_SETC:
            return f"b{self.idx}={self.arg:02X}"
        if self.op == OP_SETV:
            return f"b{self.idx}={VAR_NAMES[self.v]}" + ("" if self.arg == 0xFF else f"&{self.arg:02X}")
        if self.op in (OP_FLAGOR, OP_FLAGSET):
            return f"{n}(f{self.v}) b{self.idx}{'|=' if self.op == OP_FLAGOR else '='}{self.arg:02X}"
        if self.op == OP_COND:
            return f"if {VAR_NAMES[self.v]}=={self.arg:02X} (next {self.idx})"
        return f"FIRST b{self.idx}={self.arg:02X}"


@dataclass
class Desc:
    name: str                    # e.g. "00F038" or "00F038/sync1" (not stored)
    hdr: bytes
    length: int
    reply: bool = False
    live_flags: bool = False
    bcast: bool = False
    template: bytes | None = None    # raw template; None = all zero
    ops: list[Op] = field(default_factory=list)

    def pack(self) -> bytes:
        attr = (A_REPLY if self.reply else 0) | (A_LIVEFLAGS if self.live_flags else 0) | (A_BCAST if self.bcast else 0)
        body = b""
        tmpl = self.template if self.template and any(self.template) else None
        if tmpl is not None:
            # raw template, or sparse SETC ops if that is smaller
            nz = [(i, x) for i, x in enumerate(tmpl) if x]
            if 3 * len(nz) < len(tmpl):
                pre = [Op(i, OP_SETC, 0, x) for i, x in nz]
                ops = pre + self.ops
                tmpl = None
            else:
                ops = self.ops
                attr |= A_RAW
                body = bytes(tmpl)
        else:
            ops = self.ops
        out = bytes(self.hdr) + bytes((self.length, attr)) + body + b"".join(o.pack() for o in ops)
        return bytes((len(out) + 1,)) + out


@dataclass
class Profile:
    source_flags: int = 0
    start_slot: int = 0
    bcast_desc: int = 0xFF
    announce_desc: int = 0xFF
    disc_type: int = 0x30
    sub_type: int = 0x38
    cnt_period_min: int = 0
    cnt_init: int = 0
    intake_hi: int = 0xFF
    intake_lo: int = 0xFF
    watch: tuple[int, int] = (0, 0)
    heat_code: int = 0x61
    cool_code: int = 0x62
    sp_min: int = 10
    sp_max: int = 35
    modes: list[tuple[int, int]] = field(default_factory=list)       # (code, act)
    fans: list[int] = field(default_factory=list)
    sub_pos: tuple = (0xFF,) * 6     # power, mode, csp, cfan, hsp, hfan
    inputs: list[tuple[int, int]] = field(default_factory=list)      # (reply type, payload index)
    alts: list[tuple[int, int]] = field(default_factory=list)
    poll_payload: int = 0xFF
    polls: list[int] = field(default_factory=list)
    frame0: list[tuple[int, int, int]] = field(default_factory=list)  # (kind, gap after reply ms, after no reply ms)
    frame1: list[tuple[int, int, int]] = field(default_factory=list)
    start: list[int] = field(default_factory=list)
    disc: list[tuple[int, int, int]] = field(default_factory=list)   # (desc, BG bits, flags override)
    occ: list[tuple[int, int, int, list[int]]] = field(default_factory=list)  # (interval s, poll idx, cond, descs)
    descs: list[Desc] = field(default_factory=list)
    sections: list[tuple[int, bytes]] = field(default_factory=list)

    def desc_id(self, name: str) -> int:
        for k, d in enumerate(self.descs):
            if d.name == name:
                return k
        raise KeyError(name)

    # ------------------------------------------------------------------------------------------
    def pack(self) -> bytes:
        if len(self.descs) > MAX_DESC:
            raise ValueError("too many descriptors")
        if len(self.inputs) > MAX_INPUTS:
            raise ValueError("too many inputs")
        for d in self.descs:
            if d.length > MAX_PAYLOAD:
                raise ValueError(f"{d.name}: payload {d.length} bytes, the bridge can send at most {MAX_PAYLOAD}")

        def frame(fr):
            out = bytes((len(fr),))
            for kind, ga, gn in fr:
                out += bytes((kind, min(255, (ga + 1) // 2), min(255, (gn + 1) // 2)))
            return out

        fixed = bytearray()
        fixed += bytes((self.start_slot, self.bcast_desc, self.announce_desc, self.disc_type, self.sub_type,
                        self.cnt_period_min, self.cnt_init, self.intake_hi, self.intake_lo,
                        self.watch[0], self.watch[1], self.heat_code, self.cool_code, self.sp_min, self.sp_max))
        fixed += bytes((len(self.modes),)) + b"".join(bytes(m) for m in self.modes)
        fixed += bytes((len(self.fans),)) + bytes(self.fans)
        fixed += bytes(self.sub_pos)
        fixed += bytes((len(self.inputs),)) + b"".join(bytes(i) for i in self.inputs)
        fixed += bytes((len(self.alts),)) + b"".join(bytes(a) for a in self.alts)
        fixed += bytes((len(self.polls), self.poll_payload)) + bytes(self.polls)
        fixed += frame(self.frame0) + frame(self.frame1)
        fixed += bytes((len(self.start),)) + bytes(self.start)
        fixed += bytes((len(self.disc),)) + b"".join(bytes(d) for d in self.disc)
        fixed += bytes((len(self.occ),))
        for iv, pi, cond, ds in self.occ:
            fixed += bytes((min(255, iv // 10), pi, cond, len(ds))) + bytes(ds)
        descs = b"".join(d.pack() for d in self.descs)
        secs = b"".join(bytes((t,)) + len(b).to_bytes(2, "little") + b for t, b in self.sections)
        head_fixed = 8 + 1 + 2 + 2
        desc_off = head_fixed + len(fixed)
        sec_off = desc_off + len(descs)
        total = sec_off + len(secs)
        if total > EE_SIZE:
            raise ValueError(f"profile is {total} bytes, EEPROM area holds {EE_SIZE}")
        body = bytes((len(self.descs),)) + desc_off.to_bytes(2, "little") + sec_off.to_bytes(2, "little") + bytes(fixed) + descs + secs
        hdr = MAGIC + bytes((VERSION, self.source_flags)) + total.to_bytes(2, "little")
        return hdr + crc16(body).to_bytes(2, "little") + body

    # ------------------------------------------------------------------------------------------
    def describe(self) -> str:
        """human-readable dump (for the learning report / diagnostics)"""
        def slot(k):
            kind = k[0]
            name = "POLL" if kind == SLOT_POLL else (
                f"ALT({self.descs[self.alts[kind & 0x3F][0]].name}|{self.descs[self.alts[kind & 0x3F][1]].name})"
                if kind & SLOT_ALT else self.descs[kind].name)
            return f"{name}@{k[1]}/{k[2]}"
        lines = [f"profile v{VERSION}, {len(self.pack())} bytes, source flags {self.source_flags:#04x}",
                 f"frame without sub: {', '.join(slot(k) for k in self.frame0)}",
                 f"frame with sub:    {', '.join(slot(k) for k in self.frame1)}",
                 f"polls: {' '.join(f'{p:02X}' for p in self.polls)} payload {self.poll_payload:02X}",
                 f"start-up: {', '.join(self.descs[d].name for d in self.start)} (continue at slot {self.start_slot})",
                 f"sub found: {', '.join(f'{self.descs[d].name}[g{g}{f' f={o:02X}' if o else ''}]' for d, g, o in self.disc)}",
                 f"occasional: {[(iv, pi, cond, [self.descs[d].name for d in ds]) for iv, pi, cond, ds in self.occ]}",
                 f"modes {[(f'{c:02X}', a) for c, a in self.modes]} fans {[f'{f:02X}' for f in self.fans]} "
                 f"heat {self.heat_code:02X} cool {self.cool_code:02X} sp {self.sp_min}-{self.sp_max}",
                 f"sub reply positions (power, mode, csp, cfan, hsp, hfan): {list(self.sub_pos)}",
                 f"inputs: {[f'40xx{t:02X}.b{i}' for t, i in self.inputs]}"]
        for k, d in enumerate(self.descs):
            tm = "" if not d.template or not any(d.template) else f" tmpl {bytes(d.template).hex().upper()}"
            attrs = "".join(a for a, on in (("R", d.reply), ("F", d.live_flags), ("B", d.bcast)) if on)
            lines.append(f"  [{k:2}] {d.name:<16} {bytes(d.hdr).hex().upper()} len {d.length} {attrs}{tm}")
            if d.ops:
                lines.append("        " + "; ".join(str(o) for o in d.ops))
        return "\n".join(lines)


def check(blob: bytes) -> tuple[bool, str]:
    """validate a packed profile the way the firmware does (BPC)."""
    if len(blob) < 13 or blob[:2] != MAGIC:
        return False, "magic"
    if blob[2] != VERSION:
        return False, "version"
    n = int.from_bytes(blob[4:6], "little")
    if n > EE_SIZE or n > len(blob) or n < 13:
        return False, "length"
    if crc16(blob[8:n]) != int.from_bytes(blob[6:8], "little"):
        return False, "crc"
    return True, "ok"
