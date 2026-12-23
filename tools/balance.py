#!/usr/bin/env python3
"""Dev tool: headless duels (scripted pilot vs Vex AI) for combat balance.

    python3 tools/balance.py [--seeds 20] [--level 1.0]

Prints win/loss per starter template, 1v1 and 1v2, at two pilot skill levels.
The scripted pilot keeps its nose on the nearest Vex, fires when aligned, uses
rockets beyond 2.5 km and lasers inside. See SHIPS.md for target numbers.
"""
from __future__ import annotations

import argparse
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from expance_server import protocol as P  # noqa: E402
from expance_server import ships as SH  # noqa: E402
from expance_server import sim as S  # noqa: E402
from expance_server import vec as V  # noqa: E402
from expance_server.clock import seconds, ticks  # noqa: E402
from expance_server.galaxy import Galaxy  # noqa: E402
from expance_server.protocol import Controls  # noqa: E402


def duel(template: int, seed: int, nvex: int = 1, dist: float = 4000.0,
         skill: float = 1.0, max_ticks: int = ticks(300), level: float = 1.0):
    sim = S.Sim(Galaxy(7470), seed=seed)
    rng = random.Random(seed)
    pid = sim.add_player("Pilot")
    me = sim.launch(pid, SH.TEMPLATES[template].design)
    me.docked = None
    vs = []
    for _ in range(nvex):
        off = V.add(V.mul(me.frame.fwd, dist), (rng.uniform(-1500, 1500),
                                               rng.uniform(-1500, 1500),
                                               rng.uniform(-500, 500)))
        vs.append(sim.spawn_vex(me.sx, me.sy, V.add(me.pos, off), level=level))
    for t in range(max_ticks):
        alive = [v for v in vs if v.id in sim.ships]
        if not alive:
            left = sum(s.structure / s.max_structure for s in me.hull.sections) / 6
            return "win", seconds(t), round(left * 100)
        if me.destroyed:
            return "loss", seconds(t), 0
        v = min(alive, key=lambda v: V.dist(v.pos, me.pos))
        me.target = v.id
        c = 0
        b = me.frame.to_body(V.sub(v.pos, me.pos))
        d = V.length(b)
        if rng.random() < skill:
            if b[1] > d * 0.02:
                c |= Controls.YAW_RIGHT
            elif b[1] < -d * 0.02:
                c |= Controls.YAW_LEFT
            if b[2] > d * 0.02:
                c |= Controls.PITCH_UP
            elif b[2] < -d * 0.02:
                c |= Controls.PITCH_DOWN
        me.set_speed = 150.0 if d > 1200 else 60.0      # m/s, dogfight speeds
        if b[0] > 0 and abs(b[1]) < d * 0.08 and abs(b[2]) < d * 0.08:
            c |= Controls.FIRE
        grp = me.weapons[me.weapon_sel].part
        want = SH.PartId.ROCKET_POD if (d > 2500 and any(
            w.mag > 0 for w in me.weapons if w.part == SH.PartId.ROCKET_POD)) else SH.PartId.LASER
        if grp != want and any(w.part == want for w in me.weapons):
            sim.action(pid, P.Action.NEXT_WEAPON)
        sim.set_input(pid, 0, int(c))
        sim.step()
        sim.drain(pid)
    return "draw", seconds(max_ticks), 0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=20)
    ap.add_argument("--level", type=float, default=1.0,
                    help="Vex garrison level (Moon 0.4, Mars 1.0, Pluto 3.0)")
    a = ap.parse_args()
    n = a.seeds
    for nvex in (1, 2):
        for tpl in range(len(SH.TEMPLATES)):
            for skill in (1.0, 0.6):
                res = [duel(tpl, s, nvex, skill=skill, level=a.level) for s in range(n)]
                w = [r for r in res if r[0] == "win"]
                lo = [r for r in res if r[0] == "loss"]
                print(f"1v{nvex} {SH.TEMPLATES[tpl].name:16} skill {skill:.1f}  "
                      f"win {len(w):2}/{n} loss {len(lo):2}  "
                      f"avg {sum(r[1] for r in res) / n:5.1f}s  "
                      f"structure left {sum(r[2] for r in w) / max(1, len(w)):3.0f}%",
                      flush=True)


if __name__ == "__main__":
    main()
