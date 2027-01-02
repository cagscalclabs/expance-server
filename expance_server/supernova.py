"""Late-stage stars, supernovae, and ejected fragment defense events.

Each newly opened ring (from Galaxy.supernova_from on) has a small chance
(galaxy.SUPERNOVA_PERCENT) of containing an UNSTABLE late-stage star:
a red supergiant (collapses to pulsar or magnetar), a blue supergiant
(collapses to a feeding black hole), or a close white-dwarf binary (Type Ia
total detonation with no central star left, or a recurring classical nova).

1-2 weeks after the ring opens, the star detonates after escalating warnings
and flares, destroying unprotected player starbases in its sector, blasting
exposed ships, transforming the sector into its remnant, and ejecting 3-5
massive high-HP fragments on collision courses with outer-ring planets or
player starbases in other sectors.

Each fragment has a material composition that sets its resistance to thermal,
kinetic, explosive, and electric weapons, and travels over a mix of fast
(6-24 h), medium (24-72 h), and slow (3-7 d) trajectories. Faster fragments
carry larger credit pools around a 1,000,000 cr baseline; slower ones carry
smaller pools. When a fragment is destroyed, contributors (including player
starbases planted in its path) split the pool in proportion to their damage.
While a fragment threatens a hostile-patrolled sector, local hostiles hold
fire; destroying it awards every attacking pilot in that sector +1 diplomacy
point and 7 days of non-aggression in that sector.

State is persisted in supernovae.json (atomic write) so countdowns, remnants,
shattered worlds, active fragments, offline payouts, and 7-day truces survive
restarts.
"""
from __future__ import annotations

import json
import logging
import math
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from . import fx as FX
from . import protocol as P
from . import stations as SN
from . import treaty as TY
from . import vec as V
from .clock import TICK, TICK_RATE
from .combat import DK_ELECTRIC, DK_EXPLOSIVE, DK_KINETIC, DK_THERMAL, Damage, HitReport
from .galaxy import (HOME, MAGNETAR, RELIC, SINGULAR, UNSTABLE, VOID, Rng,
                     generate_remnant, mix32, ring_cells, ring_of, unstable_spec)
from .protocol import BodyKind, Channel, ContactKind, CreditReason
from .ships import VEX_DESIGN
from .store import _write

if TYPE_CHECKING:                                   # pragma: no cover
    from .sim import Ship, Sim

log = logging.getLogger("expance.supernova")

DAY = 86_400.0
HOUR = 3_600.0
MINUTE = 60.0

COLLAPSE_MIN_S = 7.0 * DAY
COLLAPSE_MAX_S = 14.0 * DAY
PRE_GLOW_S = 24.0 * HOUR          # final 24h: escalating flares & ambient glow
FLASH_S = 10.0                    # intense flash duration right after detonation

WARNINGS = (
    (3.0 * DAY, "3 days"),
    (1.0 * DAY, "1 day"),
    (6.0 * HOUR, "6 hours"),
    (1.0 * HOUR, "1 hour"),
    (10.0 * MINUTE, "10 minutes"),
    (1.0 * MINUTE, "1 minute"),
)

BASE_POOL = 1_000_000
MIN_POOL = 500_000
MAX_POOL = 2_000_000
REF_FLIGHT_S = 48.0 * HOUR        # 48 h -> 1,000,000 cr baseline

TRUCE_DURATION_S = 7.0 * DAY
FRAG_RADIUS = 450.0               # m: massive rock target
FRAG_DETECT_RANGE = 500_000.0     # m: visible on tactical sensors from far out
SAVE_EVERY_S = 60.0

# Speed tiers: (min_s, max_s, speed_m_s, max_hp)
SPEED_TIERS = (
    (6.0 * HOUR, 24.0 * HOUR, 1200.0, 45_000.0),    # fast: high urgency, highest payout
    (24.0 * HOUR, 72.0 * HOUR, 650.0, 65_000.0),    # medium: baseline 1M cr
    (3.0 * DAY, 7.0 * DAY, 320.0, 85_000.0),        # slow: multi-day siege, lower payout
)


@dataclass(frozen=True)
class Material:
    key: str
    name: str
    thermal: float
    kinetic: float
    explosive: float
    electric: float
    heat: float
    hint: str


MATERIALS: dict[str, Material] = {m.key: m for m in (
    Material("iron_nickel", "Iron-Nickel", 1.45, 0.35, 0.75, 1.00, 1.20,
             "Weak: thermal/lasers. Resists kinetic."),
    Material("silicate", "Silicate-Carbon", 0.40, 1.05, 1.50, 0.70, 0.50,
             "Weak: explosive. Resists thermal."),
    Material("crystalline", "Vitrified Crystal", 0.25, 1.50, 1.35, 0.50, 0.30,
             "Weak: kinetic/explosive. Resists lasers."),
    Material("degenerate", "Degenerate Alloy", 1.20, 0.40, 0.45, 1.80, 1.00,
             "Weak: electric/thermal. Resists kinetic."),
    Material("volatile", "Volatile Bolide", 1.50, 0.60, 1.60, 0.90, 1.40,
             "Weak: explosive/thermal. Resists kinetic."),
)}
MATERIAL_KEYS = tuple(MATERIALS)


def pool_for_duration(duration_s: float) -> int:
    """Credit pool scaled inversely with travel time around 1,000,000 cr at 48 h."""
    d = max(HOUR, float(duration_s))
    raw = BASE_POOL * (REF_FLIGHT_S / d) ** 0.45
    rounded = int(round(raw / 10_000.0)) * 10_000
    return max(MIN_POOL, min(MAX_POOL, rounded))


def format_eta(seconds: float) -> str:
    s = max(0, int(round(seconds)))
    if s >= int(DAY):
        return f"{s // int(DAY)}d {(s % int(DAY)) // int(HOUR)}h"
    if s >= int(HOUR):
        return f"{s // int(HOUR)}h {(s % int(HOUR)) // 60}m"
    return f"{max(1, (s + 59) // 60)}m"


def _sector_key(sx: int, sy: int) -> str:
    return f"{sx},{sy}"


class Supernovae:
    """Tracks late-stage stars, detonations, ejected fragments, payouts, and truces."""

    def __init__(self, path: str | None = None, clock=time.time) -> None:
        self.path = Path(path) if path else None
        self.clock = clock
        self.sim: Sim | None = None
        self.stars: dict[str, dict] = {}               # "sx,sy" -> star record
        self.fragments: dict[int, dict] = {}           # frag_id -> fragment record
        self.next_frag_id: int = 1
        self.shattered: dict[str, list[int]] = {}      # "sx,sy" -> [body_idx, ...]
        self.truces: dict[str, dict[str, float]] = {}  # pilot_lower -> {"sx,sy": until_ts}
        self.pending: dict[str, list[dict]] = {}       # pilot_lower -> [{credits, diplomacy, text}]
        self._frag_ships: dict[int, int] = {}          # frag_id -> ship.id
        self._last_save: float = 0.0
        self._dirty: bool = False
        self._load()

    def _load(self) -> None:
        if self.path is None or not self.path.is_file():
            return
        try:
            raw = json.loads(self.path.read_text())
            self.stars = {str(k): dict(v) for k, v in raw.get("stars", {}).items() if isinstance(v, dict)}
            self.fragments = {int(k): dict(v) for k, v in raw.get("fragments", {}).items() if isinstance(v, dict)}
            self.next_frag_id = max(int(raw.get("next_frag_id", 1)),
                                    max(self.fragments, default=0) + 1)
            self.shattered = {str(k): [int(i) for i in v]
                              for k, v in raw.get("shattered", {}).items() if isinstance(v, list)}
            self.truces = {str(p).lower(): {str(sk): float(ts) for sk, ts in d.items()}
                           for p, d in raw.get("truces", {}).items() if isinstance(d, dict)}
            self.pending = {str(p).lower(): list(items)
                            for p, items in raw.get("pending", {}).items() if isinstance(items, list)}
        except (OSError, ValueError, TypeError, KeyError) as e:
            log.error("could not read %s: %s (starting fresh)", self.path, e)

    def _save(self, force: bool = False) -> None:
        if self.path is None:
            return
        now = self.clock()
        if not force and (not self._dirty or now - self._last_save < SAVE_EVERY_S):
            return
        self._dirty = False
        self._last_save = now
        _write(self.path, json.dumps({
            "v": 1,
            "stars": self.stars,
            "fragments": {str(k): v for k, v in self.fragments.items()},
            "next_frag_id": self.next_frag_id,
            "shattered": self.shattered,
            "truces": self.truces,
            "pending": self.pending,
        }), ".nova-")

    # ---- lifecycle & discovery

    def attach(self, sim: Sim) -> None:
        self.sim = sim
        g = sim.galaxy
        # 1. Re-apply already collapsed remnants
        for rec in self.stars.values():
            if rec.get("collapsed"):
                sx, sy = int(rec["sx"]), int(rec["sy"])
                if g.valid(sx, sy):
                    remnant = generate_remnant(g.ring_seed(sx, sy), sx, sy, rec["outcome"],
                                               sim.ticks * TICK)
                    g.replace_sector(sx, sy, remnant)
        # 2. Re-apply shattered planets
        for sk, idxs in self.shattered.items():
            sx, sy = (int(x) for x in sk.split(","))
            if g.valid(sx, sy):
                for bi in idxs:
                    g.shatter_body(sx, sy, bi)
        # 3. Discover any UNSTABLE late-stage stars in open rings
        if g.single:
            start_ring = max(1, g.supernova_from, g.odd_from)
            for ring in range(start_ring, min(g.rings, 9) + 1):
                for sx, sy in ring_cells(ring):
                    key = _sector_key(sx, sy)
                    if key in self.stars:
                        continue
                    info = g.sector(sx, sy)
                    if info.env == UNSTABLE:
                        self._register_star(sx, sy, ring)
        # 4. Re-spawn Ship entities for active fragments
        for fid, frag in list(self.fragments.items()):
            if frag.get("alive", True):
                self._spawn_fragment_ship(fid, frag)
        self._save(force=True)

    def _register_star(self, sx: int, sy: int, ring: int) -> dict:
        assert self.sim is not None
        g = self.sim.galaxy
        seed = g.ring_seed(sx, sy)
        progenitor, _look, name, outcome = unstable_spec(seed, sx, sy)
        rng = Rng(mix32(seed, sx, sy, 0x50FC))
        opened = g.ring_opened_at(ring)
        if opened is None:
            opened = self.clock()
        delay = COLLAPSE_MIN_S + rng.unit() * (COLLAPSE_MAX_S - COLLAPSE_MIN_S)
        rec = {
            "sx": sx,
            "sy": sy,
            "ring": ring,
            "progenitor": progenitor,
            "name": name,
            "outcome": outcome,
            "explode_at": opened + delay,
            "collapsed": False,
            "warned": [],
            "flash_until": 0.0,
            "eruptions": 0,
            "last_flare_at": 0.0,
        }
        self.stars[_sector_key(sx, sy)] = rec
        self._dirty = True
        return rec

    def register_custom_star(self, sx: int, sy: int, explode_at: float,
                             outcome: str = "pulsar", name: str = "Red supergiant",
                             progenitor: str = "red_supergiant") -> dict:
        """Explicitly register an unstable star (useful for tests/admin)."""
        rec = {
            "sx": sx,
            "sy": sy,
            "ring": ring_of(sx, sy),
            "progenitor": progenitor,
            "name": name,
            "outcome": outcome,
            "explode_at": float(explode_at),
            "collapsed": False,
            "warned": [],
            "flash_until": 0.0,
            "eruptions": 0,
            "last_flare_at": 0.0,
        }
        self.stars[_sector_key(sx, sy)] = rec
        self._dirty = True
        self._save(force=True)
        return rec

    # ---- queries used by sim, treaty, glow, stations, panel

    def threatens_sector(self, sx: int, sy: int) -> bool:
        """True if an active fragment is currently heading for a target in (sx, sy)."""
        for frag in self.fragments.values():
            if frag.get("alive") and frag["tx"] == sx and frag["ty"] == sy:
                return True
        return False

    def has_truce(self, pilot_name: str, sector_key: str) -> bool:
        """True if pilot has an active 7-day non-aggression truce in `sector_key`."""
        by_pilot = self.truces.get(pilot_name.lower())
        if not by_pilot:
            return False
        until = by_pilot.get(sector_key, 0.0)
        return until > self.clock()

    def active_fragments(self) -> list[dict]:
        """All live incoming fragments, soonest impact first."""
        out = [f for f in self.fragments.values() if f.get("alive")]
        out.sort(key=lambda f: f["impact_at"])
        return out

    def active_stars(self) -> list[dict]:
        """All uncollapsed late-stage stars, soonest detonation first."""
        out = [r for r in self.stars.values() if not r.get("collapsed")]
        out.sort(key=lambda r: r["explode_at"])
        return out

    def fragment_ship(self, frag_id: int) -> Ship | None:
        if self.sim is None:
            return None
        sid = self._frag_ships.get(frag_id)
        return self.sim.ships.get(sid) if sid is not None else None

    def fragments_in_sector(self, sx: int, sy: int) -> list[Ship]:
        if self.sim is None:
            return []
        out = []
        for fid, frag in self.fragments.items():
            if frag.get("alive") and frag["tx"] == sx and frag["ty"] == sy:
                sh = self.fragment_ship(fid)
                if sh is not None and not sh.destroyed:
                    out.append(sh)
        return out

    def glow_boost(self, sx: int, sy: int) -> float:
        """Extra star brightness (0..1) from an imminent or detonating supernova."""
        rec = self.stars.get(_sector_key(sx, sy))
        if rec is None:
            return 0.0
        now = self.clock()
        if rec.get("flash_until", 0.0) > now:
            return min(1.0, (rec["flash_until"] - now) / FLASH_S)
        if rec.get("collapsed"):
            return 0.0
        left = rec["explode_at"] - now
        if 0.0 < left <= PRE_GLOW_S:
            return 0.15 + 0.70 * (1.0 - left / PRE_GLOW_S) ** 2
        return 0.0

    def is_hostile_sector(self, sx: int, sy: int) -> bool:
        """True if sector (sx, sy) is patrolled by hostiles (Vex, Shades, Magnars, Baryx, Sentinels)."""
        if self.sim is None or not self.sim.galaxy.valid(sx, sy):
            return False
        info = self.sim.galaxy.sector(sx, sy)
        if info.garrisons or info.env in (VOID, MAGNETAR, SINGULAR, RELIC):
            return True
        lk = TY.land_key(sx, sy)
        return any(v.kind == ContactKind.HOSTILE and not v.destroyed and not v.fragment
                   and TY.land(v) == lk for v in self.sim.ships.values())

    # ---- step (called once per second from Sim.step)

    def step(self) -> None:
        if self.sim is None:
            return
        now = self.clock()
        self._prune_truces(now)
        for rec in list(self.stars.values()):
            if rec.get("collapsed"):
                continue
            self._step_star(rec, now)
        for fid, frag in list(self.fragments.items()):
            if not frag.get("alive"):
                continue
            self._step_fragment(fid, frag, now)
        self._save()

    def _prune_truces(self, now: float) -> None:
        for p in list(self.truces):
            d = self.truces[p]
            expired = [k for k, ts in d.items() if ts <= now]
            for k in expired:
                del d[k]
                self._dirty = True
            if not d:
                del self.truces[p]

    def _step_star(self, rec: dict, now: float) -> None:
        assert self.sim is not None
        left = rec["explode_at"] - now
        sx, sy = int(rec["sx"]), int(rec["sy"])
        if left <= 0.0:
            self._detonate(rec, now)
            return
        # Warning milestones
        warned = set(rec.get("warned", []))
        for thresh, label in WARNINGS:
            if left <= thresh and label not in warned:
                warned.add(label)
                rec["warned"] = sorted(warned)
                self._dirty = True
                kind_txt = "nova eruption" if rec["outcome"] == "classical_nova" else "supernova"
                msg = (f"Warning: {rec['name']} in sector {sx},{sy} shows critical instability — "
                       f"{kind_txt} estimated in {label}!")
                self.sim.announce(msg, "map")
                for st in self.sim.book.in_sector(sx, sy):
                    SN.tell_friends(self.sim, st,
                                    f"ALERT: {st.name} in sector {sx},{sy} faces {kind_txt} in {label}!",
                                    f"{st.name} is in sector {sx},{sy}: {kind_txt} in {label}.",
                                    f"{st.name}: {kind_txt} warning")
                self._save(force=True)
        # Escalating pre-detonation thermal pulses in final 24 h
        if left <= PRE_GLOW_S:
            gap = max(15.0, 300.0 * (left / PRE_GLOW_S))
            if now - rec.get("last_flare_at", 0.0) >= gap:
                rec["last_flare_at"] = now
                self._pre_flare(sx, sy, rec["name"], 1.0 - left / PRE_GLOW_S)

    def _pre_flare(self, sx: int, sy: int, name: str, severity: float) -> None:
        assert self.sim is not None
        heat = 25.0 + 60.0 * severity
        for s in list(self.sim.ships.values()):
            if s.sx != sx or s.sy != sy or not s.in_space or s.docked is not None or s.warp or s.fragment:
                continue
            d = max(1.0, V.length(s.pos))
            scaled = heat * min(1.5, (500.0 * 299_792_458.0) / max(d, 100.0 * 299_792_458.0))
            if scaled < 3.0:
                continue
            from_w = V.norm(V.mul(s.pos, -1.0), (1.0, 0.0, 0.0))
            if s.is_player:
                self.sim.send(s.id, P.Msg(Channel.ALERT,
                                          f"{name}: violent pre-collapse thermal surge!"))
            self.sim.damage(s, from_w, Damage(heat=scaled), 0, weapon="supernova surge")

    # ---- detonation

    def _detonate(self, rec: dict, now: float) -> None:
        assert self.sim is not None
        sim = self.sim
        sx, sy = int(rec["sx"]), int(rec["sy"])
        outcome = rec["outcome"]
        rec["flash_until"] = now + FLASH_S
        self._dirty = True

        # 1. Destroy all player starbases in this sector
        for st in list(sim.book.in_sector(sx, sy)):
            ship = sim.ships.get(st.ship)
            if ship is not None:
                ship.hull.cause = "vaporized by a supernova"
                SN.destroyed(sim, ship, 0)
            else:
                SN.collapse(sim, st)
            SN.tell_friends(sim, st,
                            f"{st.name} in sector {sx},{sy} was vaporized by the {rec['name']} detonation.",
                            f"{st.name} was destroyed by a supernova in sector {sx},{sy}.",
                            f"{st.name} vaporized")

        # 2. Blast exposed ships in-sector (shadow behind a planet softens the shockwave)
        info = sim.galaxy.sector(sx, sy)
        where = sim.where(sx, sy)
        for s in list(sim.ships.values()):
            if s.sx != sx or s.sy != sy or not s.in_space or s.docked is not None or s.warp or s.fragment:
                continue
            shaded = self._in_planet_shadow(info, where, s.pos)
            dmg = Damage(thermal=180.0, explosive=120.0) if shaded else Damage(thermal=1200.0, explosive=1200.0)
            from_w = V.norm(V.mul(s.pos, -1.0), (1.0, 0.0, 0.0))
            if s.is_player:
                sim.send(s.id, P.Msg(Channel.ALERT,
                                     f"{rec['name']} has detonated!" + (
                                         " Planet shadow blunts the blast!" if shaded else "")))
            s.hull.cause = f"vaporized by {rec['name']}'s supernova"
            sim.damage(s, from_w, dmg, 0, weapon="supernova")

        # 3. Transform sector (or reschedule classical nova)
        if outcome == "classical_nova":
            rec["eruptions"] = int(rec.get("eruptions", 0)) + 1
            rng = Rng(mix32(sim.galaxy.ring_seed(sx, sy), sx, sy, 0xA0BA + rec["eruptions"]))
            rec["explode_at"] = now + COLLAPSE_MIN_S + rng.unit() * (COLLAPSE_MAX_S - COLLAPSE_MIN_S)
            rec["warned"] = []
            sim.announce(f"Nova eruption in sector {sx},{sy}! {rec['name']} blasts the sector "
                         f"and ejects debris fragments across neighboring systems.", "map")
            self._spawn_fragments(rec, now, count=rng.randint(2, 3))
        else:
            rec["collapsed"] = True
            remnant = generate_remnant(sim.galaxy.ring_seed(sx, sy), sx, sy, outcome,
                                       sim.ticks * TICK)
            sim.galaxy.replace_sector(sx, sy, remnant)
            sim.chart_changed(sx, sy)
            # Clear orbit for any surviving ship whose old body changed
            for s in sim.ships.values():
                if s.sx == sx and s.sy == sy and s.orbit is not None:
                    s.orbit = None
            remnant_desc = {
                "pulsar": "a spinning pulsar and glowing remnant nebula",
                "magnetar": "a volatile magnetar and remnant nebula",
                "black_hole": "a feeding black hole",
                "type_ia": "a starless Type Ia remnant nebula and debris field",
            }.get(outcome, "a stellar remnant")
            sim.announce(f"Supernova in sector {sx},{sy}! {rec['name']} has collapsed into "
                         f"{remnant_desc}. Massive ejecta fragments detected on collision courses!",
                         "map")
            rng = Rng(mix32(sim.galaxy.ring_seed(sx, sy), sx, sy, 0xF4A6))
            self._spawn_fragments(rec, now, count=rng.randint(3, 5))
        self._save(force=True)

    @staticmethod
    def _in_planet_shadow(info, where, pos: V.Vec) -> bool:
        far = V.length(pos)
        if far <= 1.0:
            return False
        way = V.mul(pos, -1.0 / far)          # ship -> origin (star)
        for i, b in enumerate(info.bodies):
            if b.kind != BodyKind.PLANET:
                continue
            rel = V.sub(where[i], pos)
            along = V.dot(rel, way)
            if 0.0 < along < far and V.length(V.sub(rel, V.mul(way, along))) < b.radius:
                return True
        return False

    # ---- fragment spawning & trajectory

    def _pick_targets(self, sx: int, sy: int, rng: Rng, count: int) -> list[dict]:
        """Select up to `count` distinct collision targets in other valid sectors.
        Never targets HOME (Sol) or Waypoint stations/planets hosting Waypoints."""
        assert self.sim is not None
        g = self.sim.galaxy
        planet_cands: list[dict] = []
        base_cands: list[dict] = []
        # Gather finished player starbases in other sectors (not HOME, not source)
        for st in self.sim.book.stations.values():
            if st.faction or not st.complete(self.clock()):
                continue
            if (st.sx, st.sy) in (HOME, (sx, sy)):
                continue
            base_cands.append({
                "target_kind": "starbase",
                "tx": st.sx,
                "ty": st.sy,
                "target_id": st.id,
                "target_name": st.name,
            })
        # Gather outer-ring planets in valid sectors (never HOME, never source, never Waypoint host)
        sectors: list[tuple[int, int]] = []
        if g.single:
            for r in range(1, g.rings + 1):
                for c in ring_cells(r):
                    if c != (sx, sy) and c != HOME and g.valid(*c):
                        sectors.append(c)
        else:
            for dx in range(-4, 5):
                for dy in range(-4, 5):
                    c = (sx + dx, sy + dy)
                    if c != (sx, sy) and c != HOME and g.valid(*c):
                        sectors.append(c)
        for tx, ty in sectors:
            info = g.sector(tx, ty)
            # Protect planets hosting a Waypoint station
            waypoint_parents = {b.parent for b in info.bodies if b.kind == BodyKind.STATION}
            for bi, b in enumerate(info.bodies):
                if b.kind == BodyKind.PLANET and bi not in waypoint_parents:
                    planet_cands.append({
                        "target_kind": "planet",
                        "tx": tx,
                        "ty": ty,
                        "target_id": bi,
                        "target_name": b.name or f"Planet {bi}",
                    })
        picked: list[dict] = []
        used_sectors: set[tuple[int, int]] = set()
        # Give player starbases a real roll chance (~25% per slot when any exist, max 1-2)
        if base_cands:
            for _ in range(min(len(base_cands), max(1, count // 2))):
                if rng.chance(25) and len(picked) < count:
                    idx = rng.next() % len(base_cands)
                    cand = base_cands.pop(idx)
                    picked.append(cand)
                    used_sectors.add((cand["tx"], cand["ty"]))
        # Fill remaining slots from planets, preferring distinct sectors first
        rng_order = list(planet_cands)
        # Deterministic Fisher-Yates shuffle using Rng
        for i in range(len(rng_order) - 1, 0, -1):
            j = rng.next() % (i + 1)
            rng_order[i], rng_order[j] = rng_order[j], rng_order[i]
        for cand in rng_order:
            if len(picked) >= count:
                break
            if (cand["tx"], cand["ty"]) not in used_sectors:
                picked.append(cand)
                used_sectors.add((cand["tx"], cand["ty"]))
        # Fallback if fewer distinct sectors than count
        if len(picked) < count:
            for cand in rng_order:
                if len(picked) >= count:
                    break
                if cand not in picked:
                    picked.append(cand)
        return picked

    def _spawn_fragments(self, rec: dict, now: float, count: int) -> list[dict]:
        assert self.sim is not None
        sx, sy = int(rec["sx"]), int(rec["sy"])
        rng = Rng(mix32(self.sim.galaxy.ring_seed(sx, sy), sx, sy, 0xE1EC + int(rec.get("eruptions", 0))))
        targets = self._pick_targets(sx, sy, rng, count)
        spawned: list[dict] = []
        for idx, tgt in enumerate(targets):
            # Spread across fast, medium, slow speed tiers
            tier_idx = idx % len(SPEED_TIERS) if idx < len(SPEED_TIERS) else (rng.next() % len(SPEED_TIERS))
            lo_s, hi_s, speed, max_hp = SPEED_TIERS[tier_idx]
            duration = lo_s + rng.unit() * (hi_s - lo_s)
            mat_key = MATERIAL_KEYS[rng.next() % len(MATERIAL_KEYS)]
            frag = self.spawn_fragment(
                origin=(sx, sy),
                target_kind=tgt["target_kind"],
                tx=tgt["tx"],
                ty=tgt["ty"],
                target_id=tgt["target_id"],
                target_name=tgt["target_name"],
                duration=duration,
                speed=speed,
                max_hp=max_hp,
                material=mat_key,
                now=now,
            )
            spawned.append(frag)
        return spawned

    def spawn_fragment(self, origin: tuple[int, int], target_kind: str,
                       tx: int, ty: int, target_id: int, target_name: str,
                       duration: float, speed: float = 650.0, max_hp: float = 60_000.0,
                       material: str = "iron_nickel", now: float | None = None,
                       pool: int | None = None) -> dict:
        """Create and spawn a single fragment on a collision course (also used by tests)."""
        assert self.sim is not None
        t0 = self.clock() if now is None else float(now)
        fid = self.next_frag_id
        self.next_frag_id += 1
        dx, dy = tx - origin[0], ty - origin[1]
        if dx == 0 and dy == 0:
            dx = 1
        dn = math.hypot(dx, dy)
        dir_vec = (dx / dn, dy / dn, 0.0)
        credit_pool = pool_for_duration(duration) if pool is None else int(pool)
        frag = {
            "id": fid,
            "origin": [origin[0], origin[1]],
            "tx": tx,
            "ty": ty,
            "target_kind": target_kind,
            "target_id": target_id,
            "target_name": target_name,
            "material": material if material in MATERIALS else "iron_nickel",
            "launched_at": t0,
            "duration": float(duration),
            "impact_at": t0 + float(duration),
            "speed": float(speed),
            "dir": [dir_vec[0], dir_vec[1], dir_vec[2]],
            "max_hp": float(max_hp),
            "hp": float(max_hp),
            "pool": credit_pool,
            "damage_by": {},            # pilot_lower -> damage dealt
            "sector_attackers": [],     # pilot_lower list
            "alive": True,
        }
        self.fragments[fid] = frag
        self._dirty = True
        self._spawn_fragment_ship(fid, frag)
        self._pacify_sector_hostiles(tx, ty)
        mat = MATERIALS[frag["material"]]
        self.sim.announce(
            f"Incoming {mat.name} fragment heading for {target_name} in sector {tx},{ty}! "
            f"ETA {format_eta(duration)}, bounty pool {credit_pool:,} cr.",
            "map",
        )
        if target_kind == "starbase":
            st = self.sim.book.stations.get(target_id)
            if st is not None:
                SN.tell_friends(
                    self.sim, st,
                    f"ALERT: Supernova fragment on collision course with {st.name} in {format_eta(duration)}!",
                    f"Incoming {mat.name} fragment aimed at {st.name} (sector {tx},{ty}), ETA {format_eta(duration)}.",
                    f"{st.name}: incoming fragment",
                )
        self._save(force=True)
        return frag

    def _pacify_sector_hostiles(self, sx: int, sy: int) -> None:
        """Hostiles in a threatened sector hold fire while the fragment threatens it."""
        if self.sim is None:
            return
        lk = TY.land_key(sx, sy)
        for v in self.sim.ships.values():
            if v.kind == ContactKind.HOSTILE and not v.destroyed and not v.fragment \
                    and TY.land(v) == lk:
                v.hostile.clear()
                v.target = 0

    def _target_pos(self, frag: dict) -> V.Vec | None:
        assert self.sim is not None
        tx, ty = int(frag["tx"]), int(frag["ty"])
        if frag["target_kind"] == "starbase":
            st = self.sim.book.stations.get(int(frag["target_id"]))
            if st is None:
                return None
            sh = self.sim.ships.get(st.ship)
            return sh.pos if sh is not None else tuple(st.pos)
        if not self.sim.galaxy.valid(tx, ty):
            return None
        info = self.sim.galaxy.sector(tx, ty)
        bi = int(frag["target_id"])
        if not (0 <= bi < len(info.bodies)):
            return None
        return self.sim.where(tx, ty)[bi]

    def _fragment_pos(self, frag: dict, now: float) -> V.Vec | None:
        tpos = self._target_pos(frag)
        if tpos is None:
            return None
        rem = max(0.0, frag["impact_at"] - now)
        d = frag["dir"]
        dist = frag["speed"] * rem
        # Approach along `dir` toward `tpos`
        return (tpos[0] - d[0] * dist, tpos[1] - d[1] * dist, tpos[2] - d[2] * dist)

    def _spawn_fragment_ship(self, fid: int, frag: dict) -> Ship | None:
        assert self.sim is not None
        pos = self._fragment_pos(frag, self.clock())
        if pos is None:
            return None
        mat = MATERIALS[frag["material"]]
        s = self.sim._make_ship(
            self.sim._alloc_id(), ContactKind.HOSTILE, f"{mat.name[:16]} Frag",
            int(frag["tx"]), int(frag["ty"]), pos, VEX_DESIGN,
        )
        s.fragment = fid
        s.facets = {}
        d = tuple(frag["dir"])
        s.frame = V.Frame(d)
        s.vel = V.mul(d, frag["speed"])
        self._sync_ship_hull(s, frag)
        self.sim.ships[s.id] = s
        self._frag_ships[fid] = s.id
        return s

    @staticmethod
    def _sync_ship_hull(s: Ship, frag: dict) -> None:
        frac = max(0.0, min(1.0, frag["hp"] / max(1.0, frag["max_hp"])))
        s.hull.keel = max(0.01 if frag["hp"] > 0 else 0.0, s.hull.max_keel * frac)
        for sec in s.hull.sections:
            sec.structure = max(0.01 if frag["hp"] > 0 else 0.0, sec.max_structure * frac)
            sec.armor = 0.0

    # ---- flight & impact

    def fly(self, s: Ship) -> None:
        """Advance a fragment Ship smoothly along its real-time collision path."""
        if self.sim is None:
            return
        frag = self.fragments.get(s.fragment)
        if frag is None or not frag.get("alive"):
            self.sim.ships.pop(s.id, None)
            return
        now = self.clock()
        pos = self._fragment_pos(frag, now)
        if pos is None:
            # Target no longer exists (e.g. starbase already gone/moved); fragment passes harmlessly
            frag["alive"] = False
            self._remove_fragment_ship(s.fragment)
            self._dirty = True
            return
        d = tuple(frag["dir"])
        s.pos = pos
        s.vel = V.mul(d, frag["speed"])
        s.frame = V.Frame(d)
        s.g = V.ZERO
        s.fall = V.ZERO
        self._sync_ship_hull(s, frag)

    def _step_fragment(self, fid: int, frag: dict, now: float) -> None:
        assert self.sim is not None
        if now >= frag["impact_at"]:
            self._fragment_impact(fid, frag, now)
            return
        sh = self.fragment_ship(fid)
        if sh is None:
            sh = self._spawn_fragment_ship(fid, frag)
        if sh is not None:
            self.fly(sh)

    def _remove_fragment_ship(self, fid: int) -> None:
        if self.sim is None:
            return
        sid = self._frag_ships.pop(fid, None)
        if sid is None:
            return
        self.sim.ships.pop(sid, None)
        for s in self.sim.ships.values():
            if s.target == sid:
                s.target = 0

    # ---- combat damage, resistances, payout, and diplomacy

    def apply_damage(self, target: Ship, dmg: Damage, attacker: int, jolt: float = 0.0) -> HitReport | None:
        """Apply material-resistant weapon damage to a fragment Ship."""
        assert self.sim is not None
        frag = self.fragments.get(target.fragment)
        if frag is None or not frag.get("alive"):
            return None
        mat = MATERIALS[frag["material"]]
        eff = (dmg.thermal * mat.thermal
               + dmg.kinetic * mat.kinetic
               + dmg.explosive * mat.explosive
               + dmg.heat * mat.heat
               + (dmg.electric + jolt) * mat.electric)
        flags = 0
        if dmg.thermal + dmg.heat > 0:
            flags |= DK_THERMAL
        if dmg.kinetic > 0:
            flags |= DK_KINETIC
        if dmg.explosive > 0:
            flags |= DK_EXPLOSIVE
        if dmg.electric + jolt > 0:
            flags |= DK_ELECTRIC
        dealt = min(frag["hp"], max(0.0, eff))
        if dealt > 0.0:
            frag["hp"] = max(0.0, frag["hp"] - dealt)
            self._dirty = True
            pilot = self._credit_owner(attacker)
            if pilot is not None:
                dmg_by = frag["damage_by"]
                dmg_by[pilot] = dmg_by.get(pilot, 0.0) + dealt
                by = self.sim.ships.get(attacker)
                if by is not None and by.sx == frag["tx"] and by.sy == frag["ty"]:
                    if pilot not in frag["sector_attackers"]:
                        frag["sector_attackers"].append(pilot)
        self._sync_ship_hull(target, frag)
        rep = HitReport(0, flags)
        if frag["hp"] <= 0.0:
            target.hull.keel = 0.0
            target.hull.dead = True
            self._fragment_destroyed(target.fragment, frag, self.clock())
        return rep

    def _credit_owner(self, attacker: int) -> str | None:
        """Resolve an attacker ship/player id to a lowercase pilot callsign."""
        assert self.sim is not None
        if attacker in self.sim.players:
            return self.sim.players[attacker].name.lower()
        by = self.sim.ships.get(attacker)
        if by is None:
            return None
        if by.ally and by.ally in self.sim.players:
            return self.sim.players[by.ally].name.lower()
        if by.kind == ContactKind.STARBASE:
            st = self.sim.station_ships.get(by.id)
            if st is not None and st.owner:
                return st.owner.lower()
        return None

    def _fragment_destroyed(self, fid: int, frag: dict, now: float) -> None:
        assert self.sim is not None
        sim = self.sim
        frag["alive"] = False
        self._dirty = True
        sh = self.fragment_ship(fid)
        if sh is not None:
            sim._effect(sh.sx, sh.sy, sh.pos, FX.DEATH, sh.radius * 2.5, victim=sh.id)
        self._remove_fragment_ship(fid)

        tx, ty = int(frag["tx"]), int(frag["ty"])
        hostile = self.is_hostile_sector(tx, ty)
        lk = TY.land_key(tx, ty)

        # 1. Proportional credit pool payout
        dmg_by: dict[str, float] = frag.get("damage_by", {})
        tot = sum(dmg_by.values())
        pool = int(frag["pool"])
        by_name = {p.name.lower(): pid for pid, p in sim.players.items()}
        if tot > 0.0 and pool > 0:
            for pilot_low, amt in sorted(dmg_by.items()):
                share = int(round(pool * (amt / tot)))
                if share <= 0:
                    continue
                pct = amt / tot * 100.0
                msg = (f"Fragment targeting {frag['target_name']} destroyed! "
                       f"Your share ({pct:.1f}% dmg): {share:,} cr.")
                if pilot_low in by_name:
                    sim.pay(by_name[pilot_low], share, CreditReason.MISSION, msg)
                else:
                    self.pending.setdefault(pilot_low, []).append({"credits": share, "text": msg})

        # 2. Hostile-sector diplomacy point + 7-day non-aggression truce
        if hostile:
            for pilot_low in frag.get("sector_attackers", []):
                self.truces.setdefault(pilot_low, {})[lk] = now + TRUCE_DURATION_S
                dmsg = (f"Hostiles in sector {tx},{ty} stand down for 7 days in gratitude "
                        f"for stopping the fragment!")
                if pilot_low in by_name:
                    pid = by_name[pilot_low]
                    sim.award(pid, "diplomacy", 1)
                    sim.send(pid, P.Msg(Channel.SYSTEM, dmsg))
                    for v in sim.ships.values():
                        if v.kind == ContactKind.HOSTILE and not v.destroyed and not v.fragment \
                                and TY.land(v) == lk:
                            v.hostile.discard(pid)
                else:
                    self.pending.setdefault(pilot_low, []).append({"diplomacy": 1, "text": dmsg})

        sim.announce(
            f"Threat averted: the fragment aimed at {frag['target_name']} (sector {tx},{ty}) "
            f"was destroyed! {pool:,} cr pool distributed.",
            "map",
        )
        self._save(force=True)

    def _fragment_impact(self, fid: int, frag: dict, now: float) -> None:
        assert self.sim is not None
        sim = self.sim
        frag["alive"] = False
        self._dirty = True
        tx, ty = int(frag["tx"]), int(frag["ty"])
        tpos = self._target_pos(frag)
        self._remove_fragment_ship(fid)
        if tpos is not None:
            sim._effect(tx, ty, tpos, FX.DEATH, 5000.0)

        if frag["target_kind"] == "starbase":
            st = sim.book.stations.get(int(frag["target_id"]))
            if st is not None:
                ship = sim.ships.get(st.ship)
                if ship is not None:
                    ship.hull.cause = "struck by a supernova fragment"
                    SN.destroyed(sim, ship, 0)
                else:
                    SN.collapse(sim, st)
                SN.tell_friends(sim, st,
                                f"{st.name} in sector {tx},{ty} was destroyed by a supernova fragment!",
                                f"{st.name} was struck by an unstopped supernova fragment.",
                                f"{st.name} destroyed by fragment")
            sim.announce(
                f"Impact in sector {tx},{ty}: starbase {frag['target_name']} was destroyed "
                f"by a supernova fragment!",
                "map",
            )
        else:
            bi = int(frag["target_id"])
            if sim.galaxy.shatter_body(tx, ty, bi):
                sk = _sector_key(tx, ty)
                lst = self.shattered.setdefault(sk, [])
                if bi not in lst:
                    lst.append(bi)
                for s in sim.ships.values():
                    if s.sx == tx and s.sy == ty and s.orbit is not None and s.orbit.body == bi:
                        s.orbit = None
                        if s.is_player:
                            sim.send(s.id, P.Msg(Channel.ALERT,
                                                 f"{frag['target_name']} shattered beneath you! Orbit lost."))
                sim.chart_changed(tx, ty)
                sim.announce(
                    f"Catastrophic impact in sector {tx},{ty}: {frag['target_name']} was "
                    f"shattered into rubble by a supernova fragment!",
                    "map",
                )
        self._save(force=True)

    # ---- offline payout & diplomacy delivery on launch

    def deliver_pending(self, pid: int, pilot_name: str) -> None:
        if self.sim is None:
            return
        items = self.pending.pop(pilot_name.lower(), None)
        if not items:
            return
        self._dirty = True
        for item in items:
            cr = int(item.get("credits", 0))
            dip = int(item.get("diplomacy", 0))
            text = str(item.get("text", ""))
            if cr > 0:
                self.sim.pay(pid, cr, CreditReason.MISSION, text)
            elif text:
                self.sim.send(pid, P.Msg(Channel.SYSTEM, text))
            if dip > 0:
                self.sim.award(pid, "diplomacy", dip)
        self._save(force=True)


__all__ = [
    "BASE_POOL", "COLLAPSE_MAX_S", "COLLAPSE_MIN_S", "FRAG_DETECT_RANGE", "FRAG_RADIUS",
    "MATERIALS", "MATERIAL_KEYS", "MAX_POOL", "MIN_POOL", "SPEED_TIERS", "TRUCE_DURATION_S",
    "Material", "Supernovae", "format_eta", "pool_for_duration",
]
