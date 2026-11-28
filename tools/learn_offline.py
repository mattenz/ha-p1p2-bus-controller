"""Run the integration's learner on a p1p2_logger file (offline, no Home Assistant needed).

usage: python tools/learn_offline.py LOG --window START END [--window ...] [--out profile.json]
"""
import argparse, json, os, sys, time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "custom_components", "p1p2_bus_controller"))
from learner.core import Learner  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("log")
    ap.add_argument("--window", nargs=2, action="append", metavar=("START", "END"))
    ap.add_argument("--out", default="profile-learned.json")
    a = ap.parse_args()
    windows = sorted(a.window or [])
    lr = Learner()
    t0 = time.time()
    with open(a.log, encoding="utf-8", errors="replace") as f:
        for line in f:
            if not line[:4].isdigit():
                continue
            ts = line[:19]
            if windows:
                if ts >= windows[-1][1]:
                    break
                if not any(x <= ts < y for x, y in windows):
                    continue
            lr.feed_line(line)
    prof = lr.result()
    prof["windows"] = windows
    prof["source"] = os.path.basename(a.log)
    with open(a.out, "w") as f:
        json.dump(prof, f, indent=1)
    print(f"requests {prof['requests']}, bad {prof['crc_dropped']}, {time.time() - t0:.1f} s -> {a.out}")


if __name__ == "__main__":
    main()
