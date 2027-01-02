"""Treaties: with the invasion on (endgame.OPEN), who holds a sector may be won over.

The Vex hold the solar system, Shades each void sector, Magnars each magnetar's, Baryx each black hole's of its own sector, the Relic's machines its
own. A pilot who comes to where they are (Treaties._hosts) is swarmed, and the
swarm locks its weapons:

* without a diplomacy point it opens fire after WARN_TICKS. There is nothing to
  be had from it (Ship.unpaid): flee or fight.
* with one it holds its fire. A pilot who fires at nobody for HOLD_TICKS is
  hailed by the sector's boss, and may answer ([y=], panel.hail_panel) and spend
  a point on a treaty.

A treaty is for good, and the pilot's own (PlayerState.treaties, by sector): what
lives in that sector leaves them alone, and they cannot harm it; its boss does not
come for them, but flies with them, whenever they are in space (Ship.ally: the
pilot). It fights what they fight. In dock and at warp it is out of the world; a
pilot who docks gets it back whole. Destroyed, it returns after LOST seconds.
"""
from __future__ import annotations

import logging
import textwrap
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from . import pointdefense as PD
from . import protocol as P
from . import vec as V
from .clock import ticks
from .galaxy import HOME, MAGNETAR, RELIC, SINGULAR, VOID, danger

if TYPE_CHECKING:                                   # pragma: no cover
    from .sim import Boss, PlayerState, Ship, Sim

log = logging.getLogger("expance.treaty")

COMING, LOCKED, HAIL, TALK = "coming", "locked", "hail", "talk"
ARRIVE_TICKS = ticks(6)        # in their space before the swarm is there
WARN_TICKS = ticks(5)          # from the lock to the first shot, without a point
HOLD_TICKS = ticks(30)         # with one: this long without firing
HAIL_TICKS = ticks(180)        # how long the boss waits for an answer
TALK_TICKS = ticks(180)        # ... and on each page
LEAVE_TICKS = ticks(15)        # after a treaty the swarm goes home
REST_TICKS = ticks(600)        # after a fight or a hail refused, before they try again
SOON_TICKS = ticks(60)         # ... after the pilot just left
POST_R = 110_000.0             # m from a Vex post: their space (as far as they roam and see)
COLD_TICKS = ticks(10)         # guns silent this long, or there is no talking
SWARM_R = (4_000.0, 7_000.0)
SHADOW_R = 3_000.0             # m: a swarm that holds its fire stays this close
LOST = 1800.0                  # s until an ally shot down is back
WING_R = 450.0                 # m between ships flying together
WING_LEASH = 30_000.0          # m: further away it comes back alongside at once
FAST = 1_500.0                 # m/s: from here on it keeps its place exactly
REACH, GUARD_R = 25_000.0, 15_000.0    # m from the pilot: their target; whatever else fights them
TELL_TICKS = ticks(5)
COLUMNS = 38                   # characters of a line of the talk

SWARMS = {"Vex": 3, "Shade": 3, "Sentinel": 2, "Magnar": 2, "Baryx": 2}
OFFER = "Make peace"

# what they say: the hail, then page by page once the point is spent
COMMON = ("The outermost reaches are occupied by time shifters. They came when the Relic fell.",
          "Their weapons can reverse time, and their bases heal damage. Strike hard, and do not let go.",
          "Their bases build their fleet, once a day. What you destroy is gone until then. The fewer bases, the "
          "fewer ships.",
          "To win, destroy their bases. There are five. What they have taken falls with the last of them.")
HAILS = {
    "champion": "Hold your fire, pilot. We have fought over these worlds for years. What comes now wants all "
                "of them, yours and ours. The Vex would rather have you beside us than in our sights.",
    "corona": "You came this close to the fire and did not shoot. Few do. Something out there puts out suns, "
              "pilot. The Vex remember who their enemies were. We have a worse one now.",
    "relic": "PILOT. THIS UNIT KEPT THEM OUT. YOU BROKE THE LOCK. NO BLAME IS ASSIGNED. THE PURPOSE REMAINS. "
             "ASSISTANCE IS OFFERED, AND REQUESTED.",
    "void": "You see us. You do not shoot. Good. The dark was ours, and quiet. Now there are others in it, "
            "from before, from after. We do not like them.",
    "magnetar": "Your guns are quiet, pilot. So are ours, while you listen. The star feeds us, and something is "
                "coming that turns stars back into dust. We would sooner fight it than you.",
    "singularity": "You stand at the edge and your guns are cold. We know what falls and does not return. But something "
                   "has come out of the end of time, pilot, and nothing should come out. Help us close it.",
}
VOWS = {
    "champion": "The Champion flies with you now, and no Vex in this system will raise a gun to you.",
    "corona": "The Corona burns for you now, and no Vex in this system will raise a gun to you.",
    "relic": "THIS UNIT WILL ACCOMPANY YOU. THE SENTINELS KNOW YOUR NAME.",
    "magnetar": "The Dynamo flies at your side. No Magnar of this star will touch your ship again.",
    "singularity": "The Maw hunts at your side. No Baryx of this hole will leave you to it.",
    "void": "The Umbra goes where you go. Here, nothing will hunt you again.",
}


def land_key(sx: int, sy: int) -> str:
    return f"{sx},{sy}"


def land(v: Ship) -> str:
    """The sector a hostile belongs to ("": to none: Ghosts, Time-shifters, drones)."""
    if v.training or v.practice or v.raid or v.ally or v.errand or v.clan not in SWARMS:
        return ""
    return land_key(*(v.post[:2] if v.post else (v.sx, v.sy)))


def side(s: Ship) -> int:
    """The pilot a ship fights for: itself, or whose ally it is (0: nobody)."""
    return s.id if s.is_player else s.ally


def _kind(boss: Boss) -> str:
    return boss.key.split(":")[0]


@dataclass
class Talk:
    sx: int
    sy: int
    boss: Boss
    state: str = COMING
    at: int = 0                # tick this state began
    held: bool = False         # they hold their fire: the pilot had a point
    ids: set[int] = field(default_factory=set)
    page: int = 0

    @property
    def land(self) -> str:
        return land_key(self.sx, self.sy)

    @property
    def pages(self) -> tuple[str, ...]:
        return (HAILS[_kind(self.boss)], *COMMON, VOWS[_kind(self.boss)])


class Treaties:
    def __init__(self, sim: Sim) -> None:
        self.sim = sim
        self.talks: dict[int, Talk] = {}
        self.rest: dict[tuple[int, str], int] = {}       # (pilot, sector): tick they may come again
        self.wing: dict[int, dict[str, Ship]] = {}       # pilot -> sector -> its boss
        self.out: dict[int, Ship] = {}                   # allies in space, by id
        self.going: dict[int, int] = {}                  # swarm ships no talk needs: gone from this tick on,
        #                                                  once they fight nobody

    # ---- who fights whom
    def calm(self, p: Ship, where: str) -> bool:
        """Do those of this sector leave p alone (a treaty, talks, or supernova defense)?"""
        return bool(where) and (
            where in p.peace or where == p.truce
            or (where == land_key(p.sx, p.sy)
                and (self._meet(p) or self.sim.novae.threatens_sector(p.sx, p.sy)))
            or self.sim.novae.has_truce(p.name, where)
        )

    def fight(self, a: Ship, b: Ship) -> bool | None:
        """May a fire at b, with an ally or a treaty in it? None: neither is."""
        if not (a.ally or b.ally or a.peace or b.peace):
            return None
        sa, sb = side(a), side(b)
        if sa and sb:
            return sa != sb and self.sim.pvp if a.ally or b.ally else None
        for pid, o in ((sa, b), (sb, a)):
            p = self.sim.ships.get(pid) if pid else None
            if p is not None and p.peace and o.kind == P.ContactKind.HOSTILE and land(o) in p.peace:
                return False
        if (a.ally or b.ally) and P.ContactKind.STARBASE not in (a.kind, b.kind):
            return True
        return None

    def spared(self, target: Ship, attacker: int) -> bool:
        """Does a hit by `attacker` do nothing: a friend's, or on those of a treaty?"""
        a = self.sim.ships.get(attacker)
        if a is None or self.fight(a, target) is not False:
            return False
        if a.is_player and self.sim.ticks - self.sim.safe_warned.get(a.id, -10_000) >= TELL_TICKS:
            self.sim.safe_warned[a.id] = self.sim.ticks
            self._say(a.id, f"{target.name}: not a foe of yours. Your fire does nothing.")
        return True

    def nearer(self, v: Ship, d: float, p: Ship) -> tuple[float, Ship]:
        """Who a hostile goes for: the pilot p at d metres, or an ally closer by."""
        best = (d, p)
        for a in self.out.values():
            if a.ally in v.hostile and a.in_space and self.sim.near(v, a.sx, a.sy) \
                    and (x := self.sim.dist(v, a)) < best[0]:
                best = (x, a)
        return best

    def provoked(self, pid: int, target: Ship) -> None:
        """A pilot (or their ally) has hit this hostile."""
        t = self.talks.get(pid)
        if t is not None and t.state in (LOCKED, HAIL) and land(target) == t.land:
            self._open_fire(pid, t)

    def _meet(self, s: Ship) -> bool:
        """A pilot comes to those who hold the sector: do they swarm (and not just attack)?
        Asked as soon as one of them sees the pilot, else once a second."""
        from .endgame import OPEN
        sim, now, key = self.sim, self.sim.ticks, land_key(s.sx, s.sy)
        if sim.endgame.phase != OPEN or s.id in self.talks or key in s.peace \
                or now < self.rest.get((s.id, key), 0) or now - s.last_fire < COLD_TICKS \
                or not self._clear(s) or (h := self._hosts(s)) is None \
                or any(s.id in v.hostile and land(v) == key for v in sim.ships.values()):
            return False
        self.talks[s.id] = Talk(s.sx, s.sy, h, at=now)
        s.truce = key
        return True

    def _clear(self, s: Ship) -> bool:
        st = self.sim.players.get(s.id)
        return st is not None and s.in_space and s.docked is None and not s.warp and st.practice is None and not s.spar \
            and not self.sim.in_safe_zone(s)

    # ---- once a second
    def step(self) -> None:
        from .endgame import OPEN
        sim, now, on = self.sim, self.sim.ticks, self.sim.endgame.phase == OPEN
        for pid, st in list(sim.players.items()):
            s = sim.ships.get(pid)
            if s is None:
                continue
            if st.treaties:
                self._fly_out(s, st)
            t = self.talks.get(pid)
            if t is not None:
                self._run(s, st, t, on and self._clear(s))
            elif on:
                self._meet(s)
        for i, at in list(self.going.items()):
            o = sim.ships.get(i)
            if o is None or now >= at and not o.hostile:
                del self.going[i]
                sim.discard(i)

    def _hosts(self, s: Ship) -> Boss | None:
        """The boss of whoever holds the space where s is."""
        from .sim import BOSS_SUN_ZONE, BOSSES
        from .magnetar import dynamo
        from .singularity import maw
        from .void import umbra
        sim = self.sim
        info = sim.galaxy.sector(s.sx, s.sy)
        by = {b.key: b for b in BOSSES}
        if info.env == VOID:
            return None if sim.voids.beaten(s.sx, s.sy) else umbra(s.sx, s.sy)[0]
        if info.env == MAGNETAR:
            return None if sim.magnetars.beaten(s.sx, s.sy) else dynamo(s.sx, s.sy)[0]
        if info.env == SINGULAR:
            return None if sim.singulars.beaten(s.sx, s.sy) else maw(s.sx, s.sy)[0]
        if info.env == RELIC:
            return by["relic"]
        if (s.sx, s.sy) != HOME or not info.garrisons:
            return None
        if info.bodies[0].name == "Sun" and V.length(sim.rel_to(s, s.sx, s.sy, sim.body_pos(info, 0))) \
                <= sim.star_stop(info.bodies[0]) * BOSS_SUN_ZONE:
            return by["corona"]
        return by["champion"] if any(V.length(sim.rel_to(s, s.sx, s.sy, sim.garrison_pos(info, g))) <= POST_R
                                     for g in info.garrisons) else None

    def _say(self, pid: int, text: str, channel: int = P.Channel.SYSTEM) -> None:
        for line in textwrap.wrap(text, 96):
            self.sim.send(pid, P.Msg(channel, line))

    # ---- the stand-off
    def _run(self, s: Ship, st: PlayerState, t: Talk, clear: bool) -> None:
        now = self.sim.ticks
        if not clear or land_key(s.sx, s.sy) != t.land:
            if t.state == TALK:
                return self._finish(s.id, t)
            if t.state != COMING:
                self._say(s.id, "They break off their lock and let you go.")
            return self._end(s.id, t, SOON_TICKS)
        if t.state == COMING:
            if now - t.at >= ARRIVE_TICKS:
                self._surround(s, st, t)
            return
        if t.state in (LOCKED, HAIL) and s.last_fire > t.at:
            return self._open_fire(s.id, t)
        if t.state == LOCKED:
            if not t.held:
                if now - t.at >= WARN_TICKS:
                    self._open_fire(s.id, t)
            elif now - t.at >= HOLD_TICKS:
                t.state, t.at = HAIL, now
                self._say(s.id, "Hostile ships are disengaging target lock.", P.Channel.ALERT)
                self._say(s.id, f"{t.boss.name} is hailing you. [y=] answers.", P.Channel.HAIL)
        elif t.state == HAIL and now - t.at >= HAIL_TICKS:
            self._say(s.id, f"{t.boss.name} has stopped hailing. They withdraw.", P.Channel.HAIL)
            self._end(s.id, t, REST_TICKS)
        elif t.state == TALK and now - t.at >= TALK_TICKS:
            self._finish(s.id, t)

    def _surround(self, s: Ship, st: PlayerState, t: Talk) -> None:
        from .relic import SENTINEL, TOUGH
        from .ships import MAGNAR_DESIGN, SENTINEL_DESIGN
        from .singularity import baryx
        sim, kind = self.sim, _kind(t.boss)
        name = {"void": "Shade", "relic": SENTINEL, "magnetar": "Magnar", "singularity": "Baryx"}.get(kind, "Vex")
        for _ in range(SWARMS[name]):
            at = sim.endgame._around(s.pos, SWARM_R)
            level, might = danger(s.sx, s.sy, at)
            if name == "Shade":
                o = sim.spawn_shade(s.sx, s.sy, at, level, might)
            elif name == "Baryx":
                o = baryx(sim, s.sx, s.sy, at, level, might)
            elif name == "Magnar":
                o = sim.spawn_vex(s.sx, s.sy, at, level=level, name=name, design=MAGNAR_DESIGN, might=might)
            elif name == "Vex":
                o = sim.spawn_vex(s.sx, s.sy, at, level=level, might=might)
            else:
                o = sim.spawn_vex(s.sx, s.sy, at, level=level * TOUGH, name=name, design=SENTINEL_DESIGN, might=might)
            o.vel, o.ref, o.frame = s.vel, -2, V.Frame(V.sub(s.pos, at))
            o.parley, o.unpaid, o.target = s.id, True, s.id
            t.ids.add(o.id)
        t.state, t.at, t.held = LOCKED, sim.ticks, st.points["diplomacy"] > 0
        self._say(s.id, f"{len(t.ids)} {name} ships swarm you and lock weapons. They are becoming hostile!",
                  P.Channel.ALERT)

    def _open_fire(self, pid: int, t: Talk) -> None:
        sim = self.sim
        self._say(pid, "They open fire!", P.Channel.ALERT)
        ids = set(t.ids)
        self._end(pid, t, REST_TICKS)
        for i in ids:
            if (o := sim.ships.get(i)) is not None:
                o.parley, o.awake = 0, True
                o.cloak_on = o.clan == "Shade"
                o.hostile.add(pid)

    def _end(self, pid: int, t: Talk, rest: int, stay: int = 0) -> None:
        """No more talk; the swarm goes (but for those that fight)."""
        now = self.sim.ticks
        self.talks.pop(pid, None)
        self.rest[(pid, t.land)] = now + rest
        if (s := self.sim.ships.get(pid)) is not None:
            s.truce = ""
        for i in t.ids:
            self.going[i] = now + stay

    def hold(self, v: Ship) -> None:
        """The step of a swarm ship that holds its fire: it stays with the pilot, nose on them."""
        sim = self.sim
        sim._step_power(v)
        p = sim.ships.get(v.parley)
        if p is None or not p.in_space or p.warp or not sim.near(v, p.sx, p.sy):
            v.set_speed, v.target = 0.0, 0
            return sim._thrust(v)
        d = sim.dist(v, p)
        v.set_speed = max(0.0, p.speed + (d - SHADOW_R) / 4.0) if d > SHADOW_R else 0.0
        sim._steer(v, sim.rel(v, p))

    # ---- the hail (panel.hail_panel)
    def hailed(self, pid: int) -> Talk | None:
        t = self.talks.get(pid)
        return t if t is not None and t.state in (HAIL, TALK) else None

    def accept(self, pid: int) -> str:
        """The pilot spends a point. Returns the panel's note."""
        sim, t = self.sim, self.hailed(pid)
        st, s = sim.players[pid], sim.ships.get(pid)
        if t is None or t.state != HAIL or s is None:
            return ""
        if st.points["diplomacy"] < 1:
            return "!You have no diplomacy point."
        sim.award(pid, "diplomacy", -1)
        # (at once, with the point: the talk that follows may be cut short)
        st.treaties[t.land] = {"boss": _kind(t.boss), "back": 0.0}
        st.record_dirty = True
        s.peace = s.peace | {t.land}
        for v in list(sim.ships.values()):
            if v.kind == P.ContactKind.HOSTILE and pid in v.hostile and land(v) == t.land:
                v.hostile.discard(pid)
        if st.mission is not None and land_key(*st.mission.sector) == t.land:
            st.mission = None
            self._say(pid, "Patrol orders cancelled: they are allies now.", P.Channel.MISSION)
        log.info("%s has a treaty with the %s of sector %s", st.name, t.boss.name, t.land)
        t.state = TALK
        self.turn(pid)
        return ""

    def turn(self, pid: int) -> None:
        """The next page of the talk. What it says goes to the pilot's log too."""
        t = self.hailed(pid)
        if t is None or t.state != TALK or t.page >= len(t.pages) - 1:
            return
        t.page, t.at = t.page + 1, self.sim.ticks
        self._say(pid, f"{t.boss.name}: {t.pages[t.page]}", P.Channel.HAIL)

    def decline(self, pid: int) -> None:
        if (t := self.hailed(pid)) is not None and t.state == HAIL:
            self._say(pid, f"{t.boss.name}: As you wish. We will not wait forever.", P.Channel.HAIL)
            self._end(pid, t, REST_TICKS)

    def closed(self, pid: int) -> None:
        """The pilot has left the screen."""
        if (t := self.hailed(pid)) is not None and t.state == TALK:
            self._finish(pid, t)

    def _finish(self, pid: int, t: Talk) -> None:
        while t.page < len(t.pages) - 1:           # cut short: the rest is in the log
            self.turn(pid)
        self._end(pid, t, 0, LEAVE_TICKS)

    # ---- the allies
    def launched(self, s: Ship, st: PlayerState) -> None:
        s.peace = frozenset(st.treaties)

    def _boss(self, where: str, key: str) -> tuple[Boss, float]:
        from .sim import BOSSES
        from .void import umbra
        if key == "void":
            return umbra(*map(int, where.split(",")))
        if key == "magnetar":
            from .magnetar import dynamo
            return dynamo(*map(int, where.split(",")))
        if key == "singularity":
            from .singularity import maw
            return maw(*map(int, where.split(",")))
        b = next(b for b in BOSSES if b.key == key)
        return b, b.might

    def _fly_out(self, s: Ship, st: PlayerState) -> None:
        """The pilot's allies are in space when the pilot is."""
        sim, wing = self.sim, self.wing.setdefault(s.id, {})
        want = s.in_space and s.docked is None and not s.warp and st.practice is None and not s.spar
        t = self.talks.get(s.id)
        for k, (where, pact) in enumerate(sorted(st.treaties.items())):
            v = wing.get(where)
            if v is None:
                if not want or sim.endgame.clock() < pact["back"] or t is not None and t.land == where:
                    continue
                boss, might = self._boss(where, pact["boss"])
                v = wing[where] = sim._boss_ship(boss, s.sx, s.sy, s.pos)
                v.ally, v.might, v.post, v.ref = s.id, might, None, -2
                self._say(s.id, f"{v.name} is with you.", P.Channel.HAIL)
            there = self.out.get(v.id) is v
            if want and not there:
                v.id = sim._alloc_id()
                self.out[v.id] = sim.ships[v.id] = v
            if want and (not there or not sim.near(v, s.sx, s.sy) or sim.dist(v, s) > WING_LEASH):
                self._alongside(v, s, k)
            elif not want and there:
                del self.out[v.id]
                sim.discard(v.id)
            if s.docked is not None:
                self._mend(v)

    def _mend(self, v: Ship) -> None:
        from .ships import LAUNCHERS
        v.hull.repair_all()
        v.shield, v.capacitor, v.facets = v.hull.stats.shields, v.hull.stats.capacitor, {}
        for w in v.weapons:
            if w.ammo is not None:
                w.mag, w.reload = LAUNCHERS[w.part].mag, 0

    @staticmethod
    def _slot(p: Ship, k: int) -> V.Vec:
        """Where ally k flies, from the pilot: right, left, further out ..., a little behind."""
        out = WING_R * (k // 2 + 1) * (1 if k % 2 == 0 else -1)
        return V.add(V.mul(p.frame.right, out), V.mul(p.frame.fwd, -abs(out) * 0.5))

    def _alongside(self, v: Ship, p: Ship, k: int) -> None:
        v.sx, v.sy, v.pos = p.sx, p.sy, V.add(p.pos, self._slot(p, k))
        v.vel, v.fall, v.ref, v.frame = p.vel, V.ZERO, -2, p.frame.copy()
        v.set_speed = p.speed
        self.sim._wrap(v)

    def _fights(self, p: Ship, o: Ship) -> bool:
        """Is o in a fight with the pilot p?"""
        from . import stations as SN
        from .sim import FOE_MEMORY
        sim = self.sim
        if o.kind == P.ContactKind.STARBASE:
            st = sim.station_ships.get(o.id)
            return st is not None and (bool(st.faction) or SN.is_foe(sim, st, p.id))
        other = side(o)
        if not other:
            return p.id in o.hostile
        a, b = sim.players.get(p.id), sim.players.get(other)
        return sim.pvp and other != p.id and a is not None and b is not None and sim.ticks - max(
            a.attacked_by.get(other, -10_000), b.attacked_by.get(p.id, -10_000)) <= FOE_MEMORY

    def _quarry(self, v: Ship, p: Ship) -> Ship | None:
        """The pilot's target; else what it was at; else the nearest that fights the pilot."""
        from .cloak import sees
        sim = self.sim

        def good(o: Ship | None, reach: float) -> bool:
            return o is not None and o.in_space and not o.warp and o.docked is None and sim.near(p, o.sx, o.sy) \
                and sim.dist(p, o) <= reach and self._fights(p, o) and sees(p, o) and not sim.in_safe_zone(o)
        if sim.in_safe_zone(p):
            return None
        for sid, reach in ((p.target, REACH), (v.target, GUARD_R)):
            if sid and good(sim.ships.get(sid), reach):
                return sim.ships[sid]
        if not sim.every(ticks(0.5), v.id):
            return None
        return min((o for o in sim.ships.values() if o is not p and o is not v and good(o, GUARD_R)),
                   key=lambda o: sim.dist(p, o), default=None)

    def fly(self, v: Ship) -> None:
        """An ally's step."""
        sim, p = self.sim, self.sim.ships.get(v.ally)
        sim._step_power(v)
        sim._reload(v)
        if v.boss is not None:
            PD.step(sim, v)
        if p is None or not p.in_space or p.warp or not sim.near(v, p.sx, p.sy):
            return                                 # (it is taken out within a second)
        t = self._quarry(v, p)
        if t is not None:
            v.target = t.id
            return sim._vex_dogfight(v, t, sim.dist(v, t))
        v.target = 0
        k = next((k for k, x in enumerate(sorted(self.wing.get(p.id, {}).items())) if x[1] is v), 0)
        if p.speed > FAST:
            return self._alongside(v, p, k)
        rel = V.add(sim.rel(v, p), self._slot(p, k))
        d = V.length(rel)
        if d > 2 * WING_R:
            v.set_speed = p.speed + d / 5.0
            sim._steer(v, rel)
        else:                                      # in its place: as the pilot flies
            v.set_speed = max(0.0, p.speed + V.dot(rel, p.frame.fwd) / 5.0) if p.speed > 1.0 else 0.0
            sim._steer(v, V.add(V.mul(p.frame.fwd, 4 * WING_R), rel) if p.speed > 1.0 else p.frame.fwd)

    def lost(self, v: Ship) -> None:
        """An ally has been destroyed."""
        self.out.pop(v.id, None)
        st = self.sim.players.get(v.ally)
        wing = self.wing.get(v.ally, {})
        for where in [w for w, x in wing.items() if x is v]:
            del wing[where]
            if st is not None and where in st.treaties:
                st.treaties[where]["back"] = self.sim.endgame.clock() + LOST
                st.record_dirty = True
        self._say(v.ally, f"{v.name} is out of the fight. It will be back in {LOST / 60:.0f} minutes.",
                  P.Channel.ALERT)

    def left(self, pid: int) -> None:
        """A pilot signs off."""
        t = self.talks.pop(pid, None)
        for i in t.ids if t is not None else ():
            self.sim.discard(i)
        for v in self.wing.pop(pid, {}).values():
            if self.out.pop(v.id, None) is not None:
                self.sim.discard(v.id)
        for k in [k for k in self.rest if k[0] == pid]:
            del self.rest[k]


__all__ = ["HAIL", "LOCKED", "OFFER", "TALK", "Talk", "Treaties", "land", "land_key", "side"]
