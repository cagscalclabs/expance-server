#!/usr/bin/env python3
"""Summarise the server log's fight lines (expance_server/fights.py) for
tuning weapons and the Vex.

    python3 tools/combat_report.py server.log [more.log ...]
    docker compose logs expance | python3 tools/combat_report.py

Per weapon: rounds fired, hits, accuracy. Per opponent: fights, hits on it.
Per outcome: how fights end. Practice fights (against a practice drone) are
reported apart from real ones.
"""

from __future__ import annotations

import argparse
import re
import shlex
import sys
from collections import Counter, defaultdict

FIELD = re.compile(r"\bfight (pilot=.*)$")


def parse(line: str) -> dict[str, str] | None:
    m = FIELD.search(line)
    if not m:
        return None
    try:
        parts = shlex.split(m.group(1))
    except ValueError:
        return None
    out = {}
    for p in parts:
        k, _, v = p.partition("=")
        if k:
            out[k] = v
    return out if "weapons" in out else None


def pairs(field: str) -> list[tuple[str, str]]:
    if not field or field == "-":
        return []
    return [tuple(x.rsplit(":", 1)) for x in field.split(",") if ":" in x]


def report(fights: list[dict[str, str]], title: str) -> None:
    if not fights:
        return
    print(f"== {title}: {len(fights)} fights, "
          f"{len({f.get('pilot') for f in fights})} pilots ==")
    secs = [float(f.get("secs", 0)) for f in fights]
    dealt = sum(float(f.get("dealt", 0)) for f in fights)
    taken = sum(float(f.get("taken", 0)) for f in fights)
    kills = sum(int(f.get("kills", 0)) for f in fights)
    deaths = sum(int(f.get("deaths", 0)) for f in fights)
    print(f"length: mean {sum(secs) / len(secs):.0f} s, longest {max(secs):.0f} s")
    print(f"damage: dealt {dealt:.0f}, taken {taken:.0f} "
          f"(ratio {dealt / taken:.2f})" if taken else f"damage: dealt {dealt:.0f}, taken 0")
    print(f"kills {kills}, ships lost {deaths}")
    print("outcomes: " + ", ".join(f"{k} {v}" for k, v in
                                   Counter(f.get("outcome", "?") for f in fights).most_common()))

    shots: Counter = Counter()
    hits: Counter = Counter()
    for f in fights:
        for w, sh in pairs(f.get("weapons", "")):
            s, _, h = sh.partition("/")
            shots[w] += int(s or 0)
            hits[w] += int(h or 0)
    if shots or hits:
        print(f"{'weapon':<16}{'fired':>8}{'hits':>8}{'acc':>7}")
        for w in sorted(set(shots) | set(hits), key=lambda w: -shots[w]):
            acc = f"{100 * hits[w] / shots[w]:.0f}%" if shots[w] else "-"
            print(f"{w.replace('_', ' '):<16}{shots[w]:>8}{hits[w]:>8}{acc:>7}")

    foes: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for f in fights:
        for foe, n in pairs(f.get("foes", "")):
            foes[foe][0] += 1
            foes[foe][1] += int(n or 0)
    if foes:
        print("opponents: " + ", ".join(f"{k.replace('_', ' ')} ({v[0]} fights, {v[1]} hits on them)"
                                        for k, v in sorted(foes.items())))
    designs = Counter(f.get("design", "?").replace("_", " ") for f in fights)
    print("designs: " + ", ".join(f"{d} {n}" for d, n in designs.most_common(5)))
    print()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("logs", nargs="*", help="log files (default: stdin)")
    args = ap.parse_args()
    lines: list[str] = []
    if args.logs:
        for path in args.logs:
            with open(path, encoding="utf-8", errors="replace") as fh:
                lines.extend(fh)
    else:
        lines.extend(sys.stdin)
    fights = [f for f in (parse(x) for x in lines) if f]
    if not fights:
        print("no fight lines found (the server logs one per fight at INFO)")
        return 1
    report([f for f in fights if f.get("practice") != "1"], "real fights")
    report([f for f in fights if f.get("practice") == "1"], "practice")
    return 0


if __name__ == "__main__":
    sys.exit(main())
