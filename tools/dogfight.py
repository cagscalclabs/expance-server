#!/usr/bin/env python3
"""Dev tool: a headless dogfight between a bot pilot and one Vex.

The bot flies a player ship with nothing but the player's controls
(pitch/yaw keys, fire, the speed ladder, next target), the way someone
on the calculator would: it turns toward the target (circling back when
it is behind), keeps a fighting speed, fires when the target is in the
laser mounts' reach and breaks hard when the Vex sits on its tail. It
reports what the Vex did (time in each AI mode, how much it moved around
the pilot), hits both ways and who won, and can draw the two tracks from
above (--plot, Pillow).

    python3 tools/dogfight.py --seeds 5
    python3 tools/dogfight.py --plot /tmp/dogfight.png --seconds 60
"""
from __future__ import annotations

import argparse
import math
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from expance_server import ships as SH  # noqa: E402
from expance_server import sim as S  # noqa: E402
from expance_server import vec as V  # noqa: E402
from expance_server.galaxy import Galaxy  # noqa: E402
from expance_server.protocol import Action, Controls, ContactKind  # noqa: E402

FIGHT_SPEED = 150.0        # m/s the bot holds (speed ladder rung)
DEADBAND_DEG = 1.5


class Bot:
    """A pilot using only player inputs. human=True: it acts on what it saw
    LAG ticks ago (the calculator shows ~6-10 frames/s, plus the network),
    with a coarser deadband."""

    LAG = 4

    def __init__(self, sim: S.Sim, pid: int, human: bool = False) -> None:
        self.sim, self.pid, self.human = sim, pid, human
        self.seen: list[tuple] = []

    @property
    def ship(self) -> S.Ship:
        return self.sim.ships[self.pid]

    def step(self) -> None:
        sim, s = self.sim, self.ship
        if not s.in_space:
            sim.set_input(self.pid, sim.ticks, 0)
            return
        t = sim.ships.get(s.target)
        if t is None or not t.in_space:
            sim.action(self.pid, Action.NEXT_TARGET)
            t = sim.ships.get(s.target)
        # speed ladder: + / - toward the fighting speed
        if s.set_speed < FIGHT_SPEED - 1:
            sim.action(self.pid, Action.SPEED_UP)
        elif s.set_speed > FIGHT_SPEED + 1:
            sim.action(self.pid, Action.SPEED_DOWN)
        c = 0
        if t is not None:
            rel = sim.rel(s, t)
            tfwd = t.frame.fwd
            if self.human:                 # what the screen showed LAG ticks ago
                self.seen.append((s.frame.to_body(rel), tfwd, rel))
                self.seen = self.seen[-(self.LAG + 1):]
                b, tfwd, rel = self.seen[0]
                dead = 4.0
            else:
                b, dead = s.frame.to_body(rel), DEADBAND_DEG
            d = V.length(rel)
            # on our tail? break hard across its line of fire
            tail = (b[0] < 0 and d < 1500 and
                    math.degrees(V.angle_between(tfwd, V.mul(rel, -1.0))) < 15)
            if tail:
                c |= Controls.YAW_RIGHT | Controls.PITCH_UP
            else:
                yaw = math.degrees(math.atan2(b[1], b[0]))
                pitch = math.degrees(math.atan2(b[2], b[0]))
                if b[0] < 0:                       # behind: turn the short way round
                    yaw = 180.0 if b[1] >= 0 else -180.0
                if yaw > dead:
                    c |= Controls.YAW_RIGHT
                elif yaw < -dead:
                    c |= Controls.YAW_LEFT
                if pitch > dead:
                    c |= Controls.PITCH_UP
                elif pitch < -dead:
                    c |= Controls.PITCH_DOWN
                if sim._gimbal_target(s) is not None:
                    c |= Controls.FIRE
        sim.set_input(self.pid, sim.ticks, c)


def duel(seed: int, seconds: float, training: bool = False, track: list | None = None,
         human: bool = False):
    sim = S.Sim(Galaxy(seed, "alpha"), seed=seed)
    for sid in [i for i, x in sim.ships.items() if x.kind == ContactKind.HOSTILE]:
        del sim.ships[sid]
    pid = sim.add_player("Bot")
    s = sim.launch(pid, SH.TEMPLATES[0].design)
    s.docked = None
    s.pos = (200_000_000.0, -150_000_000.0, 0.0)    # clear of the station's no-fire zone
    s.frame = V.Frame((1.0, 0.0, 0.0))
    v = sim.spawn_vex(s.sx, s.sy, V.add(s.pos, (3000.0, 800.0, 200.0)), training=training)
    bot = Bot(sim, pid, human)
    modes: Counter = Counter()
    bearing, last_b = 0.0, None
    seps = []
    hits_on_vex = hits_on_pilot = 0
    v_hit, s_hit = v.last_hit, s.last_hit
    result = "time"
    for tick in range(int(seconds * 10)):
        bot.step()
        sim.step()
        sim.drain(pid)
        if v.id not in sim.ships or v.destroyed:
            result = "pilot"
            break
        if s.destroyed:
            result = "vex"
            break
        modes[S.AI_NAMES[v.ai]] += 1
        rel = sim.rel(s, v)
        seps.append(V.length(rel))
        b = math.atan2(rel[1], rel[0])
        if last_b is not None:
            bearing += abs((b - last_b + math.pi) % math.tau - math.pi)
        last_b = b
        hits_on_vex += v.last_hit != v_hit
        hits_on_pilot += s.last_hit != s_hit
        v_hit, s_hit = v.last_hit, s.last_hit
        if track is not None:
            track.append((s.pos, v.pos, v.ai))
    return dict(result=result, seconds=len(seps) / 10, modes=modes,
                bearing_deg=math.degrees(bearing), min_sep=min(seps) if seps else 0,
                mean_sep=sum(seps) / max(1, len(seps)), hits_on_vex=hits_on_vex,
                hits_on_pilot=hits_on_pilot,
                pilot_hull=round(s.hull.integrity * 100), vex_hull=round(v.hull.integrity * 100))


MODE_RGB = [(160, 160, 160), (240, 60, 60), (240, 160, 40), (80, 200, 255), (200, 120, 255)]


def plot(track, path: str) -> None:
    from PIL import Image, ImageDraw
    fight = track[min(len(track) // 4, 100):]          # fit the fight, not the approach
    xs = [p[0] for a, b, _ in fight for p in (a, b)]
    ys = [p[1] for a, b, _ in fight for p in (a, b)]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    span = max(x1 - x0, y1 - y0, 1.0)
    W = 800
    im = Image.new("RGB", (W, W), (8, 10, 24))
    d = ImageDraw.Draw(im)

    def px(p):
        return (40 + (p[0] - x0) / span * (W - 80), W - 40 - (p[1] - y0) / span * (W - 80))
    for i in range(1, len(track)):
        d.line((px(track[i - 1][0]), px(track[i][0])), fill=(80, 230, 120), width=2)
        d.line((px(track[i - 1][1]), px(track[i][1])), fill=MODE_RGB[track[i][2]], width=2)
    for i in range(0, len(track), 50):                    # who was where, every 5 s
        d.line((px(track[i][0]), px(track[i][1])), fill=(60, 60, 90))
    d.text((10, 10), "pilot (green); Vex by mode: attack red, circle orange, "
           "evade blue, extend violet; grey lines join them every 5 s", fill=(220, 220, 220))
    d.text((10, W - 20), f"{span:.0f} m across", fill=(220, 220, 220))
    im.save(path)
    print(f"plot -> {path}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=5)
    ap.add_argument("--seconds", type=float, default=120)
    ap.add_argument("--training", action="store_true", help="a training drone (half fire rate)")
    ap.add_argument("--human", action="store_true",
                    help="the pilot reacts 0.4 s late with a 4 deg deadband (calculator-like)")
    ap.add_argument("--plot", help="PNG of the first duel's tracks from above")
    a = ap.parse_args()
    wins = Counter()
    for seed in range(1, a.seeds + 1):
        track = [] if (a.plot and seed == 1) else None
        r = duel(seed, a.seconds, a.training, track, a.human)
        wins[r["result"]] += 1
        tot = sum(r["modes"].values()) or 1
        modes = " ".join(f"{k} {100 * n // tot}%" for k, n in sorted(r["modes"].items()))
        print(f"seed {seed}: {r['result']:5} after {r['seconds']:5.1f}s  "
              f"hits on vex {r['hits_on_vex']:3} on pilot {r['hits_on_pilot']:3}  "
              f"hull pilot {r['pilot_hull']:3}% vex {r['vex_hull']:3}%  "
              f"sep min {r['min_sep']:4.0f} mean {r['mean_sep']:5.0f} m  "
              f"circled {r['bearing_deg']:5.0f} deg  [{modes}]")
        if track is not None:
            plot(track, a.plot)
    print("results:", dict(wins))


if __name__ == "__main__":
    main()
