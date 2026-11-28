"""Streaming learner for the Daikin F-series P1/P2 bus (no Home Assistant imports).

Port of the offline prototype ``learner/p1p2_learn.py`` (2026-11-25). It learns, from packets seen while the
ORIGINAL controller is main and the bridge only listens (or acts as aux at F0), what the bridge needs to take
over as main: identity, request cycle (with and without a sub at F0), gaps, poll order, occasional requests,
per-byte packet templates and where the sub reports its settings.

Differences from the prototype: packets are fed one at a time (``Learner.feed``) and memory stays bounded:
payloads are kept as packed byte arrays per header, and the per-request context used to find byte sources is
kept only for a decimated sample (at most ``CTX_SAMPLES`` per header). ``Learner.result()`` returns the same
dict shape as the prototype's ``profile-learned.json`` plus a ``sub_reply`` section.
"""
from __future__ import annotations

import array
import collections
import re
import statistics
from datetime import datetime

CTX_SAMPLES = 3000          # per request header
POLL_KEEP = 60000           # poll targets kept for the poll-order search
OCC_TIMES_KEEP = 400

SRC_PKTS = ("000010", "400010", "400011", "400020", "40001F", "00F038")
SRC_INDEX = {h: k for k, h in enumerate(SRC_PKTS)}

# MQTT payload on P1P2/R/...:  "R 2026-11-24 00:00:00 T  0.160: 00F03A...A7"
PAYLOAD_RE = re.compile(r"^R\b.*\bT\s+([\d.]+):\s*([0-9A-Fa-f]+)\s*$")
# logger file line: "<iso time> P1P2/R/<dev>/<bridge> <payload>"
LOGLINE_RE = re.compile(r"^(\S+) P1P2/R/\S+ (R .*)$")


def crc(b, gen=0xD9, feed=0):
    c = feed
    for x in b:
        for _ in range(8):
            c = (c >> 1) ^ gen if (c ^ x) & 1 else c >> 1
            x >>= 1
    return c


def parse_payload(payload: str):
    """MQTT raw payload -> (gap_ms or None, packet bytes without CRC) or None (not a packet / bad CRC)."""
    m = PAYLOAD_RE.match(payload.strip())
    if not m:
        return None
    try:
        b = bytes.fromhex(m.group(2))
    except ValueError:
        return False
    if len(b) < 4 or crc(b[:-1]) != b[-1]:
        return False
    try:
        gap = round(float(m.group(1)) * 1000)
    except ValueError:
        gap = None
    return gap, b[:-1]


_INTERN = {}
_EMPTY = array.array("H")


def _intern(s):
    return _INTERN.setdefault(s, s)


def hx(b) -> str:
    return bytes(b).hex().upper()


def is_poll(h) -> bool:
    return (h[2] == 0x20 and h[0] == 0x00) or bytes(h) == b"\x80\x80\x00"


def sym(h) -> str:
    return "POLL" if is_poll(h) else hx(h)


def _ts(t) -> float:
    if isinstance(t, (int, float)):
        return float(t)
    return datetime.fromisoformat(t).timestamp()


class _Series:
    """all payloads of one request header and length, packed; plus a decimated sample with context."""

    __slots__ = ("n", "data", "count", "vals", "samples", "stride", "skip")

    def __init__(self, n):
        self.n = n
        self.data = bytearray()
        self.count = 0
        self.vals = [collections.Counter() for _ in range(n)]
        self.samples = []        # (payload bytes, ctx)
        self.stride = 1
        self.skip = 0

    def add(self, p, ctx_fn):
        self.data += p
        self.count += 1
        for i, x in enumerate(p):
            self.vals[i][x] += 1
        if self.skip:
            self.skip -= 1
            return
        self.skip = self.stride - 1
        self.samples.append((bytes(p), ctx_fn()))
        if len(self.samples) > CTX_SAMPLES:
            self.samples = self.samples[::2]
            self.stride *= 2

    def seq(self, i):
        return self.data[i::self.n]


class Learner:
    def __init__(self):
        self.requests = 0
        self.bad = 0
        self.latest = [None] * len(SRC_PKTS)       # latest payload per source header
        self.latched = {}                          # 'L62.b3' -> value
        self.series = {}                           # (hdr hex, len) -> _Series
        self.lengths = collections.defaultdict(collections.Counter)
        self.hdr_count = collections.Counter()
        self.replies_last = {}                     # reply hdr hex -> last payload
        self.last = None                           # last request: [hdr, answered]
        self.frame = None                          # list of (sym, hdr hex, gap, prev_reply, answered)
        self.frames = {"noaux": _FrameStats(), "aux": _FrameStats()}
        self.f030 = collections.Counter()
        # sub (F0) replies: request payload of 00F038 and the 40F038 reply, sampled
        self.sub_pairs = []
        self.sub_stride = 1
        self.sub_skip = 0
        self.req38 = None
        # readiness (cheap, live)
        self.modes = set()
        self.setpoints = set()
        self.fans = set()
        self.power = set()
        self.flags38 = False
        self.poll_payloads = collections.Counter()
        self.mode_act = collections.Counter()      # (000010 b1, b2) pairs
        self.reply_variants = {}                   # reply hdr -> set of payloads (stops growing at 4)
        self.status_link = [0, 0]                  # 000010 b13 == latest 400010 b14: [hits, total]

    # ------------------------------------------------------------------------------------------
    def feed_line(self, line: str):
        """one line of a p1p2_logger file (other topics and non-packet lines are ignored)."""
        m = LOGLINE_RE.match(line)
        if not m:
            return
        r = parse_payload(m.group(2))
        if r is None:
            return
        if r is False:
            self.bad += 1
            return
        self.feed(m.group(1), r[0], r[1])

    def feed_payload(self, t, payload: str):
        r = parse_payload(payload)
        if r is None:
            return
        if r is False:
            self.bad += 1
            return
        self.feed(t, r[0], r[1])

    def _ctx(self):
        return (tuple(self.latest), dict(self.latched))

    def feed(self, t, gap, b: bytes):
        h, p = b[:3], b[3:]
        hh = hx(h)
        if h[0] in (0x00, 0x80):
            self.requests += 1
            self.hdr_count[hh] += 1
            if hh == "000010" and len(p) > 5:
                m = p[1] & 0x0F | 0x60
                self.latched[f"L{m:02X}.b3"] = p[3]
                self.latched[f"L{m:02X}.b5"] = p[5]
                self.modes.add(f"{p[1]:02X}")
                self.setpoints.add(p[3])
                self.fans.add(f"{p[5]:02X}")
                self.power.add(p[0])
                self.mode_act[(p[1], p[2])] += 1
                r10 = self.latest[SRC_INDEX["400010"]]
                if r10 is not None and len(r10) > 14 and len(p) > 13:
                    self.status_link[0] += (p[13] == r10[14])
                    self.status_link[1] += 1
            if hh == "00F038" and len(p) > 10:
                if p[0] & 0x02 or p[2] & 0x90 == 0x90 or p[5] & 0x80 or p[9] & 0x80:
                    self.flags38 = True
                self.req38 = p
            if hh == "00F030":
                self.f030[hx(p)] += 1
            prev_reply = bool(self.last is not None and self.last[1])
            if h[0] == 0x00 and h[2] == 0x20:
                self.poll_payloads[hx(p)] += 1
            if not is_poll(h) and hh != "800010":
                self.lengths[hh][len(p)] += 1
                key = (hh, len(p))
                s = self.series.get(key)
                if s is None:
                    s = self.series[key] = _Series(len(p))
                s.add(p, self._ctx)
            if hh in SRC_INDEX:
                self.latest[SRC_INDEX[hh]] = bytes(p)
            # frames: 800018 starts a frame
            ent = [sym(h), _intern(hh), gap, prev_reply, False, _ts(t)]
            if bytes(h) == b"\x80\x00\x18":
                self._close_frame()
                self.frame = [ent]
            elif self.frame is not None:
                self.frame.append(ent)
            self.last = [h, False, ent]
        elif h[0] == 0x40:
            self.replies_last[hh] = bytes(p)
            rv = self.reply_variants.setdefault(hh, set())
            if len(rv) < 4:
                rv.add(bytes(p))
            if hh in SRC_INDEX:
                self.latest[SRC_INDEX[hh]] = bytes(p)
            if self.last is not None and self.last[0][1:] == h[1:]:
                self.last[1] = True
                self.last[2][4] = True
                if hh == "40F038" and self.req38 is not None:
                    if self.sub_skip:
                        self.sub_skip -= 1
                    else:
                        self.sub_skip = self.sub_stride - 1
                        self.sub_pairs.append((bytes(self.req38), bytes(p)))
                        if len(self.sub_pairs) > CTX_SAMPLES:
                            self.sub_pairs = self.sub_pairs[::2]
                            self.sub_stride *= 2

    def _close_frame(self):
        fr = self.frame
        if not fr:
            return
        kind = "aux" if any(e[1] == "00F038" for e in fr) else "noaux"
        self.frames[kind].add(fr)

    # ------------------------------------------------------------------------------------------
    def readiness(self, prof=None):
        checks = {
            "identity (model names)": bool(self.replies_last.get("4000A1") and self.replies_last.get("4000B1")),
            "cycle without aux (>=50 frames)": self.frames["noaux"].nframes >= 50,
            "cycle with aux at F0 (>=50 frames)": self.frames["aux"].nframes >= 50,
            "modes seen >= 4": len(self.modes) >= 4,
            "setpoint changes seen": len(self.setpoints) >= 2,
            "fan changes seen": len(self.fans) >= 2,
            "power on and off seen": len(self.power) >= 2,
            "aux change flags seen (00F038)": self.flags38,
        }
        return dict(checks=checks, modes=sorted(self.modes), setpoints=sorted(self.setpoints),
                    fans=sorted(self.fans), power=sorted(self.power), ready=all(checks.values()))

    def identity(self):
        a1, b1, r20 = (self.replies_last.get(k) for k in ("4000A1", "4000B1", "400020"))

        def name(p):
            if not p:
                return None
            if p[0] == 0:
                p = p[1:]
            return p.split(b"\x00")[0].decode("ascii", "replace")
        rule = None
        if self.f030 and r20:
            p = bytes.fromhex(self.f030.most_common(1)[0][0])
            rule = dict(last_400020=hx(r20), last_00F030=hx(p),
                        equal_bytes=[k for k in range(min(len(p), len(r20))) if p[k] == r20[k]])
        return dict(outdoor_model=name(a1), indoor_model=name(b1), raw_4000A1=hx(a1) if a1 else None,
                    raw_4000B1=hx(b1) if b1 else None, f030_variants=dict(self.f030.most_common(5)),
                    f030_vs_400020=rule)

    def templates(self):
        out = {}
        for hh in sorted(self.lengths):
            lens = self.lengths[hh]
            n = lens.most_common(1)[0][0]
            s = self.series[(hh, n)]
            tmpl, classes = [], []
            ctxv = [_ctx_values(c) for _, c in s.samples] if hh != SRC_PKTS[0] else None
            for i in range(n):
                vals = s.vals[i]
                tmpl.append(vals.most_common(1)[0][0])
                if len(vals) == 1:
                    classes.append(dict(i=i, cls="const"))
                else:
                    classes.append(_classify(i, s, ctxv, vals, hh))
            _mark_temperatures(classes, s)
            out[hh] = dict(count=self.hdr_count[hh], lengths={str(k): v for k, v in lens.items()},
                           template=hx(bytes(tmpl)), bytes=classes)
        return out

    def sub_reply(self):
        """where the sub (40F038 reply) reports each settings field of the main's 00F038 request.
        Field positions in 00F038: power b0 (&01), mode b2 (&6F), cool sp b4, cool fan b6 (&77), heat sp b8,
        heat fan b10 (&77). For each, the reply byte that equals it most often (masked the same way)."""
        fields = (("power", 0, 0x01), ("mode", 2, 0x6F), ("cool_sp", 4, 0x7F), ("cool_fan", 6, 0x77),
                  ("heat_sp", 8, 0x7F), ("heat_fan", 10, 0x77))
        out = dict(samples=len(self.sub_pairs))
        if len(self.sub_pairs) < 20:
            return out
        for name, j, mk in fields:
            best = None
            for k in range(len(self.sub_pairs[0][1])):
                pairs = [(q[j] & mk, r[k] & mk) for q, r in self.sub_pairs if len(q) > j and len(r) > k]
                if not pairs or len({a for a, _ in pairs}) < 2:
                    continue
                hit = sum(1 for a, b in pairs if a == b) / len(pairs)
                if best is None or hit > best[0]:
                    best = (hit, k)
            if best and best[0] >= 0.9:
                out[name] = dict(i=best[1], consistency=round(best[0], 3))
        return out

    def result(self):
        prof = dict(requests=self.requests, crc_dropped=self.bad, identity=self.identity(), cycle={})
        for name in ("noaux", "aux"):
            fs = self.frames[name]
            if fs.nframes >= 10:
                prof["cycle"][name] = fs.learn(self)
        prof["templates"] = self.templates()
        prof["sub_reply"] = self.sub_reply()
        prof["answered_replies"] = sorted(self.replies_last)
        prof["constant_replies"] = sorted(h for h, v in self.reply_variants.items() if len(v) == 1 and len(next(iter(v))))
        prof["mode_act"] = {f"{m:02X}": f"{a:02X}" for (m, a), _ in sorted(self.mode_act.items(), key=lambda x: -x[1])
                            if self.mode_act[(m, a)] >= 0.9 * sum(c for (m2, _), c in self.mode_act.items() if m2 == m)}
        hits, tot = self.status_link
        prof["status_link"] = dict(rule="000010.b13 = 400010.b14", consistency=round(hits / tot, 3) if tot else None, samples=tot)
        prof["readiness"] = self.readiness()
        return prof


# ----------------------------------------------------------------------------------------------
class _FrameStats:
    """frames of one class: counts per distinct frame shape, sampled gaps, poll sequence, occasional times."""

    def __init__(self):
        self.nframes = 0
        self.shapes = collections.Counter()          # tuple of syms -> count
        self.gaps = {}                               # (shape, pos) -> ([after reply], [after no reply])
        self.present = collections.Counter()         # sym -> frames containing it
        self.polls = collections.deque(maxlen=POLL_KEEP)
        self.poll_pay = collections.Counter()
        self.seen = collections.Counter()
        self.answered = collections.Counter()
        self.times = {}                              # sym -> deque of times (plain dict: picklable)

    def add(self, fr):
        self.nframes += 1
        shape = tuple(e[0] for e in fr)
        self.shapes[shape] += 1
        for s in set(shape):
            self.present[s] += 1
        for k, e in enumerate(fr):
            a, n = self.gaps.setdefault((shape, k), (array.array("H"), array.array("H")))
            if e[2] is not None:
                (a if e[3] else n).append(min(e[2], 65535))
            self.seen[e[1]] += 1
            self.answered[e[1]] += e[4]
            if e[0] == "POLL":
                self.polls.append(e[1])            # header strings are interned below
            self.times.setdefault(e[0], collections.deque(maxlen=OCC_TIMES_KEEP)).append(e[5])

    def learn(self, learner):
        nfr = self.nframes
        occasional = {h for h, c in self.present.items() if c < 0.25 * nfr}
        core = collections.Counter()
        core_map = collections.defaultdict(list)      # core shape -> [(full shape, keep positions)]
        for shape, c in self.shapes.items():
            keep = [k for k, s in enumerate(shape) if s not in occasional]
            cs = tuple(shape[k] for k in keep)
            core[cs] += c
            core_map[cs].append((shape, keep))
        top, ntop = core.most_common(1)[0]
        L = len(top)
        same = [cs for cs in core if len(cs) == L]
        nsame = sum(core[cs] for cs in same)
        pos = [collections.Counter() for _ in range(L)]
        for cs in same:
            for i, s in enumerate(cs):
                pos[i][s] += core[cs]
        slots = [sorted(s for s, k in c.items() if k >= 0.1 * nsame) for c in pos]
        alt = {}
        for i, s in enumerate(slots):
            if len(s) > 1:
                # alternation rate: consecutive same-length frames differ at this slot
                alt[str(i)] = round(min(pos[i][x] for x in s) * 2 / max(1, nsame), 3)
        gaps = []
        for i in range(L):
            a, n = array.array("H"), array.array("H")
            for cs in same:
                for shape, keep in core_map[cs]:
                    ga, gn = self.gaps.get((shape, keep[i]), (_EMPTY, _EMPTY))
                    a += ga
                    n += gn
            gaps.append(dict(after_reply=int(statistics.median(a)) if a else None, n_a=len(a),
                             after_no_reply=int(statistics.median(n)) if n else None, n_n=len(n)))
        polls = [h for h in self.polls]
        period, order = _find_period(polls)
        answered = sorted(h for h in self.seen if self.answered[h] > 0.5 * self.seen[h])
        occ = {}
        for h in sorted(occasional):
            ts = list(self.times.get(h, ()))
            d = [b - a for a, b in zip(ts, ts[1:]) if b - a > 1]
            occ[h] = dict(count=self.present[h], median_interval_s=round(statistics.median(d)) if d else None)
        return dict(frames=nfr, frames_matching_top=ntop, frames_same_length=nsame, slots=slots,
                    alternation=alt, gaps=gaps, poll_period=period, poll_order=order,
                    poll_payloads=dict(learner.poll_payloads), occasional=sorted(occasional),
                    answered=answered, occasional_detail=occ)


def _find_period(seq):
    for p in range(1, 64):
        if len(seq) < 3 * p:
            break
        ok = sum(1 for i in range(p, len(seq)) if seq[i] == seq[i - p])
        if ok >= 0.97 * (len(seq) - p):
            ph = [collections.Counter(seq[k::p]).most_common(1)[0][0] for k in range(p)]
            o = ph
            if "808000" in o:
                k = o.index("808000")
                o = o[k + 1:] + o[:k + 1]
            return p, o
    return None, []


# ----------------------------------------------------------------------------------------------
def _ctx_values(ctx):
    latest, latched = ctx
    v = dict(latched)
    for k, p in enumerate(latest):
        if p is None:
            continue
        name = SRC_PKTS[k]
        for j, x in enumerate(p):
            v[f"{name}.b{j}"] = x
    return v


def _classify(i, s, ctxv, vals, h):
    seq = s.seq(i)
    steps = [(b - a) & 0xFF for a, b in zip(seq, seq[1:]) if a != b]
    if len(vals) >= 3 and steps and sum(1 for x in steps if 1 <= x <= 8) >= 0.9 * len(steps):
        return dict(i=i, cls="counter", values=len(vals), changes=len(steps))
    base, nb = vals.most_common(1)[0]
    runs, k = [], 0
    for v in seq:
        if v != base:
            k += 1
        elif k:
            runs.append(k)
            k = 0
    if all(v & base == base for v in vals) and (nb >= 0.99 * len(seq) or (nb >= 0.95 * len(seq) and runs and statistics.median(runs) <= 20)):
        return dict(i=i, cls="const_flags", value=f"{base:02X}",
                    flag_bits={f"{v ^ base:02X}": k for v, k in vals.items() if v != base})
    best = None
    cands = []
    rs_s = [p for p, _ in s.samples]
    if ctxv:
        tgt = [p[i] for p in rs_s]
        names = set().union(*[c.keys() for c in ctxv[:: max(1, len(ctxv) // 50)]])
        for src in sorted(names):
            if src.startswith(h + "."):
                continue
            pairs = [(c[src], b) for c, b in zip(ctxv, tgt) if src in c]
            if len(pairs) < 0.5 * len(tgt):
                continue
            if len({a for a, _ in pairs}) < 2:
                continue
            m = collections.defaultdict(collections.Counter)
            for a, b in pairs:
                m[a][b] += 1
            score = sum(c.most_common(1)[0][1] for c in m.values()) / len(pairs)
            ident = sum(1 for a, b in pairs if a == b) / len(pairs)
            mask = None
            for mk in (0x7F, 0x3F, 0xBF, 0x0F, 0x02):
                if sum(1 for a, b in pairs if a & mk == b) / len(pairs) >= 0.97 * score and len({a & mk for a, _ in pairs}) > 1:
                    mask = mk
                    break
            kind = 2 if ident >= 0.97 * score else 1 if mask else 0
            key = (round(score, 2), kind, -len(m), src.startswith("L"), src.startswith("000010"))
            cands.append((key, src))
            if best is None or key > best[0]:
                mapping = {f"{a:02X}": f"{c.most_common(1)[0][0]:02X}" for a, c in sorted(m.items())}
                dev = collections.Counter()
                for a, b in pairs:
                    e = int(mapping[f"{a:02X}"], 16)
                    if b != e:
                        dev[f"{b ^ e:02X}"] += 1
                best = (key, dict(i=i, cls="copy" if kind == 2 else "masked_copy" if kind == 1 else "map",
                                  src=src, consistency=round(score, 3),
                                  mask=None if kind != 1 else f"{mask:02X}",
                                  mapping=None if kind else mapping,
                                  flag_bits=dict(dev.most_common(4))))
    weak = best is not None and best[1]["mapping"] is not None and len(best[1]["mapping"]) > 8
    if (not best or best[0][0] < 0.95 or weak) and ctxv:
        cm = _cond_copy(i, rs_s, ctxv)
        if cm:
            return cm
    if best and best[0][0] >= 0.95:
        res = best[1]
        alts = sorted([c for c in cands if c[0][0] >= best[0][0] - 0.005 and c[1] != res["src"]], reverse=True)
        if alts:
            res["ambiguous_with"] = [a[1] for a in alts[:4]]
        if res["cls"] == "map" and len(res["mapping"]) > 8:
            res["cls"] = "weak_map"
        return res
    return dict(i=i, cls="varies", values={f"{v:02X}": k for v, k in vals.most_common(6)},
                best_link=None if not best else f"{best[1]['src']} {best[0][0]:.2f}")


def _cond_copy(i, rs_s, ctxv):
    best = None
    for j in (3, 5):
        by_mode = collections.defaultdict(lambda: [0, 0])
        for p, c in zip(rs_s, ctxv):
            if "000010.b1" not in c or f"000010.b{j}" not in c:
                continue
            m = c["000010.b1"] & 0x0F | 0x60
            v = p[i] & 0x7F
            by_mode[m][0] += 1
            by_mode[m][1] += (v == c[f"000010.b{j}"])
        for m, (n, hit) in by_mode.items():
            if n >= 50 and hit / n >= 0.97 and (best is None or hit / n > best[0]):
                others = {f"{k:02X}": round(h_ / max(1, nn), 2) for k, (nn, h_) in by_mode.items() if k != m}
                best = (hit / n, dict(i=i, cls="copy_when_mode", src=f"000010.b{j}", mode=f"{m:02X}",
                                      consistency=round(hit / n, 3), samples=n,
                                      match_in_other_modes=others,
                                      note="value held by the main while another mode is active"))
    return best[1] if best else None


def _mark_temperatures(classes, s):
    for c in classes:
        i = c["i"]
        if c["cls"] != "varies" or i + 1 >= len(classes) or classes[i + 1]["cls"] != "varies":
            continue
        hi = set(s.vals[i])
        lo = set(s.vals[i + 1])
        if hi and min(hi) >= 10 and max(hi) <= 40 and len(lo) > 50:
            c["cls"] = classes[i + 1]["cls"] = "sensor_f8.8"
            c["note"] = "temperature hi byte (main must supply its own value)"
