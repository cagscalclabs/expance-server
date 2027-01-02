"""Void space (SectorInfo.env == VOID): a dark sector with no Waypoint where
sensors keep failing, and what hunts there.

Shades come out of nowhere at pilots who stay out of warp, in waves (WAVES:
at least, at most), the next REST_TICKS after the last of one is gone. After
the waves comes the Umbra with ESCORT more. Beaten, the sector is quiet for
QUIET_TICKS; with nobody there for RESET_TICKS it starts over. All of them
are cloaked (cloak.py), out of sight but while they fire.
"""
from __future__ import annotations

import dataclasses
import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from . import protocol as P
from . import vec as V
from .clock import ticks
from .galaxy import HOME, LS, SECTOR_HALF, VOID, Rng, danger, mix32, ring_of
from .protocol import BodyKind
from .ships import ITEMS, ItemId, PartId, cargo_kg
from .treaty import land_key

if TYPE_CHECKING:                                   # pragma: no cover
    from .sim import Ship, Sim

WAVES = ((1, 2), (2, 3), (3, 4), (4, 5))
ESCORT = 5
ARRIVE_TICKS = ticks(20)       # in the sector before the first wave
REST_TICKS = ticks(15)
RESET_TICKS = ticks(300)
QUIET_TICKS = ticks(1800)
SPAWN_R = (6_000.0, 9_000.0)   # m from the pilot they come for
LEASH = 60_000.0               # m: further from every pilot, they turn up near one again
ERR_TICKS = ticks(1.5)         # a reading holds or fails for this long ...
ERR_PERCENT = 35               # ... and fails this often
CLOUD_ERR_PERCENT = 75         # ... inside a dark-energy cloud
SHADE, UMBRA = "Shade", "Umbra"
STEALTH_POINTS = 5             # for the Umbra, once in each void sector
DROP_RING = {PartId.SLIPSTREAM: 2}     # a blueprint of its that only comes this far out
VOID_SCANS_FEAT = "void_scans" # unlocked by defeating an Umbra in ring 5+
VOID_SCAN_RING = 5
PARTICLE_S = 20                # s idling in a dark-energy cloud per exotic particle
IDLE_SPEED = 500.0             # m/s: slow enough to harvest exotic particles
POCKET_RADIUS = 250_000_000.0  # m (~0.83 ls): dark-energy pocket radius


@dataclass
class Void:
    wave: int = 0              # waves sent (len(WAVES) + 1: the Umbra's too)
    ids: set[int] = field(default_factory=set)
    due: int = 0               # tick the next one comes (0: not set)
    seen: int = 0              # tick a pilot was last here
    quiet: int = 0             # tick until which it is beaten


def garbled(sim: Sim, viewer: Ship, key: int) -> bool:
    """Does the viewer's reading of thing `key` fail just now?"""
    if sim.galaxy.sector(viewer.sx, viewer.sy).env != VOID:
        return False
    pct = CLOUD_ERR_PERCENT if getattr(viewer, "void_cloud", None) is not None else ERR_PERCENT
    return mix32(viewer.id, key, sim.ticks // ERR_TICKS) % 100 < pct


def has_scans(sim: Sim, pid: int) -> bool:
    """True once this pilot has recovered Umbra dark-energy scans (ring 5+)."""
    st = sim.players.get(pid)
    return st is not None and VOID_SCANS_FEAT in st.feats


def unlock_scans(sim: Sim, pid: int) -> bool:
    """Grant Umbra dark-energy scan detection to pilot `pid`. True if newly unlocked."""
    st = sim.players.get(pid)
    if st is None or VOID_SCANS_FEAT in st.feats:
        return False
    st.feats.add(VOID_SCANS_FEAT)
    st.record_dirty = True
    sim.send(pid, P.Msg(P.Channel.ALERT,
                        "Umbra's computer recovered: its scans reveal dark energy clusters "
                        "hidden inside void sectors!"))
    return True


def dark_clouds(sim: Sim, sx: int, sy: int) -> list[tuple[int, V.Vec, float]]:
    """Dark-energy clusters in a VOID sector: [(cluster_id, pos, radius), ...]."""
    info = sim.galaxy.sector(sx, sy)
    if info.env != VOID:
        return []
    where = sim.where(sx, sy)
    out: list[tuple[int, V.Vec, float]] = []
    cid = 0
    for i, b in enumerate(info.bodies):
        if b.kind == BodyKind.NEBULA:
            out.append((cid, where[i], b.radius))
            cid += 1
    rng = Rng(mix32(info.seed16, sx, sy, 0xDA4C))
    for _ in range(2):
        pos = (rng.randint(-7000, 7000) * LS, rng.randint(-7000, 7000) * LS,
               rng.randint(-600, 600) * LS)
        out.append((cid, pos, POCKET_RADIUS))
        cid += 1
    return out


def in_dark_cloud(sim: Sim, s: Ship) -> int | None:
    """Cluster id if `s` is inside a dark-energy cloud in a VOID sector, else None."""
    for cid, pos, rad in dark_clouds(sim, s.sx, s.sy):
        if V.dist(s.pos, pos) <= rad:
            return cid
    return None


def step_exotic(sim: Sim, s: Ship) -> None:
    """Once a second for a pilot's ship: dark-energy cluster detection,
    exotic-matter anomalies, and exotic-particle harvesting while idling."""
    from .gas import _practising
    info = sim.galaxy.sector(s.sx, s.sy)
    if info.env != VOID or s.warp or s.docked is not None or s.destroyed or _practising(sim, s):
        if s.void_got:
            sim.send(s.id, P.Msg(P.Channel.SYSTEM,
                                 f"Collected {s.void_got} exotic particle{'s' if s.void_got != 1 else ''}."))
        s.void_cloud, s.void_got, s.void_s, s.void_full = None, 0, 0, False
        s.void_exposure = max(0, s.void_exposure - 2)
        if info.env != VOID:
            s.void_pinged = None
        return

    unlocked = has_scans(sim, s.id)
    if unlocked and s.void_pinged != (s.sx, s.sy):
        s.void_pinged = (s.sx, s.sy)
        sim.send(s.id, P.Msg(P.Channel.SYSTEM,
                             "Umbra scans: dark energy detected in this void's dark cloud. "
                             "Idle inside to collect exotic particles."))

    cid = in_dark_cloud(sim, s)
    if cid is None:
        if s.void_got:
            sim.send(s.id, P.Msg(P.Channel.SYSTEM,
                                 f"Collected {s.void_got} exotic particle{'s' if s.void_got != 1 else ''}."))
        s.void_cloud, s.void_got, s.void_s, s.void_full = None, 0, 0, False
        s.void_exposure = max(0, s.void_exposure - 2)
        return

    if s.void_cloud != cid:
        s.void_cloud = cid
        sim.send(s.id, P.Msg(P.Channel.ALERT,
                             "Exotic matter field: sensors destabilizing inside dark energy."))

    s.void_exposure += 1
    exp = s.void_exposure
    # Gradual, non-fatal exotic-matter anomalies so lingering feels uncanny
    if exp >= 12 and exp % 10 == 2:
        s.frame.pitch(sim.rng.uniform(-0.06, 0.06))
        s.frame.yaw(sim.rng.uniform(-0.06, 0.06))
        s.frame.roll(sim.rng.uniform(-0.08, 0.08))
        if exp == 12 or exp % 30 == 2:
            sim.send(s.id, P.Msg(P.Channel.ALERT,
                                 "Exotic matter distortion: phantom torque tugs at the hull."))
    if exp >= 20 and exp % 12 == 8 and not s.blackout:
        cap_max = s.hull.stats.capacitor
        floor = cap_max * 0.15
        if s.capacitor > floor:
            drain = min(s.capacitor - floor, cap_max * sim.rng.uniform(0.04, 0.10))
            s.capacitor = max(floor, s.capacitor - drain)
            if exp == 20 or exp % 36 == 8:
                sim.send(s.id, P.Msg(P.Channel.ALERT,
                                     "Dark energy interference: capacitor output fluctuates."))
    if exp >= 40 and exp % 18 == 4:
        cands = [m for m in s.hull.modules if m.online and m.part != PartId.BRIDGE and m.scrambled <= 0]
        if cands and sim.rng.random() < 0.6:
            m = sim.rng.choice(cands)
            m.scrambled = max(m.scrambled, 3.0)
            from .ships import PARTS
            sim.send(s.id, P.Msg(P.Channel.ALERT,
                                 f"Exotic matter surge: {PARTS[m.part].name.lower()} flickers offline."))
        else:
            kick = V.mul(V.norm((sim.rng.uniform(-1, 1), sim.rng.uniform(-1, 1),
                                 sim.rng.uniform(-1, 1)), (1.0, 0.0, 0.0)), 15.0)
            s.vel = V.add(s.vel, kick)
            sim.send(s.id, P.Msg(P.Channel.ALERT,
                                 "Exotic inertia ripple shifts your drift."))

    if not unlocked:
        return
    if s.speed > IDLE_SPEED:
        if exp % 15 == 1:
            sim.send(s.id, P.Msg(P.Channel.SYSTEM,
                                 "Slow to idle inside the dark energy cloud to collect exotic particles."))
        return
    s.void_s += 1
    if s.void_s < PARTICLE_S:
        return
    s.void_s = 0
    if cargo_kg(s.cargo) + ITEMS[ItemId.EXOTIC_PARTICLE].mass_kg > sim.hold_capacity(s):
        if not s.void_full:
            s.void_full = True
            sim.send(s.id, P.Msg(P.Channel.SYSTEM, "No room in the hold for exotic particles."))
        return
    s.void_full = False
    s.void_got += 1
    s.cargo[ItemId.EXOTIC_PARTICLE] = s.cargo.get(ItemId.EXOTIC_PARTICLE, 0) + 1
    sim._cargo_changed(s)


def umbra(sx: int, sy: int, pos=(0.0, 0.0, 0.0)):
    """The Umbra of a void sector, met at pos: (its sim.Boss, the damage it does)."""
    from .sim import SHADE_BOSS
    level, might = danger(sx, sy, pos)
    k = level / danger(HOME[0] + 1, HOME[1], (SECTOR_HALF, 0.0, 0.0))[0]   # (its plain self: at ring 1's edge)
    return dataclasses.replace(SHADE_BOSS, key=f"void:{sx},{sy}", toughness=SHADE_BOSS.toughness * k,
                               bounty=round(SHADE_BOSS.bounty * k),
                               drops=tuple(d for d in SHADE_BOSS.drops
                                           if ring_of(sx, sy) >= DROP_RING.get(d, 1))), might


class Voids:
    """(magnetar.Magnetars is another such hunt, and says what differs.)"""
    ENV, KIND = VOID, "void"
    WAVES, ESCORT, ARRIVE_TICKS = WAVES, ESCORT, ARRIVE_TICKS
    CLOAKED = True
    HELLO = "Sensors: ERR. Something is wrong with this sector."
    COMING, BOSS = "Sensors: ERR ERR. Contacts, then nothing.", "Sensors: ERR. Something big, and it is not alone!"
    OVER = "The readings clear. Nothing else is out there, for now."

    def _spawn(self, key: tuple[int, int], p: Ship) -> Ship:
        return self.sim.spawn_shade(*key, V.ZERO, *danger(*key, p.pos))

    def _boss(self, key: tuple[int, int], p: Ship):
        return umbra(*key, p.pos)

    def __init__(self, sim: Sim) -> None:
        self.sim = sim
        self.at: dict[tuple[int, int], Void] = {}

    def beaten(self, sx: int, sy: int) -> bool:
        v = self.at.get((sx, sy))
        return v is not None and self.sim.ticks < v.quiet

    def step(self) -> None:
        """Once a second."""
        sim = self.sim
        here: dict[tuple[int, int], list[Ship]] = {}
        for pid in sim.players:
            s = sim.ships.get(pid)
            if s is not None and s.in_space and s.docked is None and not s.warp \
                    and sim.galaxy.sector(s.sx, s.sy).env == self.ENV \
                    and not sim.treaties.calm(s, land_key(s.sx, s.sy)) \
                    and not sim.tempers.spared(pid, land_key(s.sx, s.sy)):
                here.setdefault((s.sx, s.sy), []).append(s)
        for key, pilots in here.items():
            v = self.at.setdefault(key, Void())
            v.seen = sim.ticks
            self._run(key, v, pilots)
        for key, v in list(self.at.items()):
            if key not in here and sim.ticks - v.seen >= RESET_TICKS and sim.ticks >= v.quiet:
                for i in v.ids:
                    if i in sim.ships:
                        sim.discard(i)
                sim.bosses.pop(f"{self.KIND}:{key[0]},{key[1]}", None)
                del self.at[key]

    def _run(self, key: tuple[int, int], v: Void, pilots: list[Ship]) -> None:
        sim, now = self.sim, self.sim.ticks
        if now < v.quiet:
            return
        had = bool(v.ids)
        v.ids = {i for i in v.ids if (o := sim.ships.get(i)) is not None and not o.destroyed}
        if v.ids:
            for i in v.ids:
                self._hunt(sim.ships[i], pilots)
            return
        if had and v.wave > len(self.WAVES):
            v.wave, v.due, v.quiet = 0, 0, now + QUIET_TICKS
            self._tell(pilots, self.OVER)
            return
        if not v.due:
            v.due = now + (REST_TICKS if v.wave else self.ARRIVE_TICKS)
            if not v.wave:
                self._tell(pilots, self.HELLO)
        elif now >= v.due:
            v.due = 0
            self._send(key, v, pilots)

    def _tell(self, pilots: list[Ship], text: str) -> None:
        for p in pilots:
            self.sim.send(p.id, P.Msg(P.Channel.ALERT, text))

    def _send(self, key: tuple[int, int], v: Void, pilots: list[Ship]) -> None:
        sim = self.sim
        boss = v.wave >= len(self.WAVES)
        n = self.ESCORT if boss else sim.rng.randint(*self.WAVES[v.wave])
        v.wave += 1
        for _ in range(n):
            p = sim.rng.choice(pilots)
            v.ids.add(self._place(self._spawn(key, p), p))
        if boss:
            p = sim.rng.choice(pilots)
            b, might = self._boss(key, p)
            o = sim.spawn_boss(b, *key, V.ZERO)
            o.might = might
            v.ids.add(self._place(o, p))
        for i in v.ids:
            self._hunt(sim.ships[i], pilots)
        self._tell(pilots, self.BOSS if boss else self.COMING)

    def _place(self, o: Ship, p: Ship) -> int:
        """o turns up near pilot p (cloaked)."""
        rng = self.sim.rng
        off = V.norm((rng.uniform(-1, 1), rng.uniform(-1, 1), rng.uniform(-0.5, 0.5)))
        o.sx, o.sy = p.sx, p.sy
        o.pos = V.add(p.pos, V.mul(off, rng.uniform(*SPAWN_R)))
        o.vel, o.ref, o.fall = p.vel, -2, V.ZERO
        o.post = (o.sx, o.sy, o.pos)
        o.waypoint = None
        o.cloak_on = o.cloaked = self.CLOAKED
        o.cloak_at = self.sim.ticks
        o.frame = V.Frame(V.sub(p.pos, o.pos))
        return o.id

    def _hunt(self, o: Ship, pilots: list[Ship]) -> None:
        sim = self.sim
        o.awake = True
        d, p = min(((sim.dist(o, p), p) for p in pilots), key=lambda x: x[0])
        if d > LEASH and (o.cloaked or not self.CLOAKED):
            self._place(o, p)
        for p in pilots:
            o.hostile.add(p.id)


__all__ = ["CLOUD_ERR_PERCENT", "ESCORT", "IDLE_SPEED", "PARTICLE_S", "SHADE", "STEALTH_POINTS",
           "UMBRA", "VOID_SCANS_FEAT", "VOID_SCAN_RING", "Void", "Voids", "WAVES",
           "dark_clouds", "garbled", "has_scans", "in_dark_cloud", "step_exotic", "umbra", "unlock_scans"]
