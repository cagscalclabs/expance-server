"""Testing a station's defenses: the Station tab's "Test defenses, AI waves" and
"Test defenses, self".

A pilot docked at their station (or one they are a member of) has it attacked,
by waves of ships, each better than the last (WAVES), and watches from
outside: the view goes round the station with the steering keys, and STATUS
shows the station's hull, shields and weapons for the ship's own (Ship.watch).
After each wave a PANEL tells how it stands; ENTER brings the next. Half the
damage is repaired between waves; the rest, and the rounds spent, carry over.
All of it is undone when the test ends.

Or the pilot attacks it themselves (start_self): their ship is put START_R out,
undocked, and it fights them as it would anyone: once they have hit it (Ship.spar is the station's ship meanwhile, as in a
dogfight: spar.py says what that holds up). It ends when either is destroyed, with
[y=], at warp, LEASH away or after QUIET_TICKS without a hit; a panel tells how both
stood, and the station, the ship, its hold, gas and berth are as they were.

Nobody else has a part in it: the attackers (Ship.drill) hurt only that station
and only it hurts them, they pay nothing, and they are spared the heat and the
tides of the place (it is the station's weapons that have to beat them). The
station is a real one all the while: a real attack ends the test before it does
any harm, and what is saved is the station as it was before.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, NamedTuple

from . import fx as FX
from . import protocol as P
from . import spar as SP
from . import vec as V
from .clock import TICK_RATE, ticks
from .protocol import Channel, PanelId, PanelKey, UiClass, UiSub, UiMask, UI_F_SEL
from .ships import ATTACK_SHIPS, ITEMS, MUNITIONS, PARTS, Design, PartId

if TYPE_CHECKING:                                   # pragma: no cover
    from .sim import Ship, Sim
    from .stations import Station

START_R = 7000.0               # m from the station: where a wave appears ...
APART = 900.0                  # ... and between its ships
WAVE_TICKS = ticks(120)        # one that has not won by then gives up
MENDED = 0.5                   # of the damage a wave did, before the next: every module, section, plate, the keel
SPARE_MAGS = 3                 # what an attacker's launchers have aboard, in magazines
WATCH_BACK, WATCH_UP, WATCH_AIM = 1700.0, 450.0, 150.0     # m: the camera, from the station
WATCH_TURN = 60.0              # deg/s the view goes round
LEASH = SP.LEASH               # m from the station: a pilot attacking it themselves has left
QUIET_TICKS = SP.QUIET_TICKS   # no hit for this long, either way: over
FIGHT, REPORT, DONE = range(3)
BUSY = "Testing defenses: [y=] ends it."


class Wave(NamedTuple):
    name: str
    n: int
    design: Design

    @property
    def text(self) -> str:
        return f"{self.n} {self.name}s"


WAVES = tuple(Wave(*w) for w in ATTACK_SHIPS)


@dataclass
class Before:
    """The station as it was."""
    hull: object
    facets: dict
    capacitor: float
    blackout: bool
    weapons: list
    loadout: dict
    last_hit: int
    alarm: int

    @classmethod
    def of(cls, o: Ship, st: Station) -> Before:
        return cls(*copy.deepcopy((o.hull, o.facets, o.capacitor, o.blackout, o.weapons, o.loadout,
                                   o.last_hit, st.alarm)))

    def restore(self, o: Ship, st: Station) -> None:
        o.hull, o.facets, o.capacitor, o.blackout = self.hull, self.facets, self.capacitor, self.blackout
        o.weapons, o.loadout, o.last_hit, st.alarm = self.weapons, self.loadout, self.last_hit, self.alarm
        o.cargo, o.target = st.stock, 0


@dataclass(eq=False)
class Drill:
    pid: int
    st: Station
    before: Before
    off: V.Vec                     # the pilot's ship, from the station
    frame: V.Frame
    stock: dict[int, int]          # what its launchers load from meanwhile
    wave: int = 0
    state: int = FIGHT
    foes: set[int] = field(default_factory=set)      # still flying ...
    sent: set[int] = field(default_factory=set)      # ... of this wave
    since: int = 0
    done: list[tuple[str, str]] = field(default_factory=list)     # (wave, how it went)
    rows: list[tuple[int, str]] = field(default_factory=list)     # how it stands: (flags, cells)
    head: str = ""
    fallen: bool = False
    start: list[tuple] = field(default_factory=list)     # as the wave began: (what, its field, value, most)
    # the pilot attacks it themselves:
    ship: SP.Snapshot | None = None                  # their ship as it was
    was_hit: tuple[int, int] = (0, 0)                # ... and when it was last hit, and last fired
    lost: bool = False                               # it is destroyed
    last: int = 0                                    # tick of the last hit
    mine: list[tuple[int, str]] = field(default_factory=list)     # how it stood at the end


class Drills:
    def __init__(self, sim: Sim) -> None:
        self.sim = sim
        self.by_pilot: dict[int, Drill] = {}

    # ---- who asks
    def at(self, st: Station) -> Drill | None:
        """The test under way there."""
        return next((d for d in self.by_pilot.values() if d.st is st and d.state != DONE), None)

    def watching(self, pid: int) -> bool:
        d = self.by_pilot.get(pid)
        return d is not None and d.state == FIGHT

    def reporting(self, pid: int) -> Drill | None:
        d = self.by_pilot.get(pid)
        return d if d is not None and d.state != FIGHT else None

    def paused(self, st: Station) -> bool:
        d = self.at(st)
        return d is not None and d.state == REPORT

    # ---- the test
    def start(self, pid: int, st: Station, alone: bool = False) -> str:
        """The note for the pilot ("!": why not). `alone`: they attack it themselves."""
        from . import stations as SN
        sim = self.sim
        s, o = sim.ships[pid], sim.ships.get(st.ship)
        if o is None or not st.opened:
            return "!It is not finished yet."
        if self.at(st) is not None:
            return "!Someone is testing it already."
        if any(SN.is_foe(sim, st, k) for k in st.foes):
            return "!Not while it is under attack."
        if alone and not s.weapons:
            return "!Your ship has no weapons."
        d = Drill(pid, st, Before.of(o, st), V.sub(s.pos, o.pos), s.frame.copy(), dict(st.stock))
        self.by_pilot[pid] = d
        o.hull.repair_all()                      # (its best, whatever it is recovering from)
        o.capacitor, o.blackout, o.shield = o.hull.stats.capacitor, False, sim.shield_max(o)
        s.controls = 0
        if alone:
            self._send_pilot(d)
            return "Weapons free."
        s.watch, s.target = o.id, 0
        self._send_wave(d)
        return "Here they come."

    def _send_pilot(self, d: Drill) -> None:
        """Out they go, to attack it themselves."""
        sim, pid = self.sim, d.pid
        s, o, st = sim.ships[pid], sim.ships[d.st.ship], sim.players[pid]
        if st.practice is not None:
            sim._end_practice(pid, "cancelled")
        sim.end_fight(pid, "quiet")
        d.ship, d.was_hit = SP.Snapshot.of(s, st), (s.last_hit, s.last_fire)
        way = self._way(o)
        s.docked, s.berth, s.dock_req = None, 0, None
        s.pos, s.sx, s.sy = V.add(o.pos, V.mul(way, START_R)), o.sx, o.sy
        sim._wrap(s)
        s.vel = s.fall = V.ZERO
        s.set_speed, s.ref = 0.0, -2
        s.frame = V.Frame(V.mul(way, -1.0))
        s.spar = s.target = o.id
        d.since = d.last = sim.ticks
        sim.send(pid, sim.status_msg(pid))       # out of the panel, into the view
        sim.send(pid, P.Msg(Channel.HAIL, f"Attack {d.st.name}: it fires back once you hit it. "
                                          "[y=] ends it, all is undone."))

    def _way(self, o: Ship) -> V.Vec:
        """A random direction to come at it from: not out of the planet below."""
        rng = self.sim.rng
        way = V.norm((rng.uniform(-1, 1), rng.uniform(-1, 1), rng.uniform(-0.4, 0.4)), (1.0, 0.0, 0.0))
        return V.mul(way, -1.0) if V.dot(way, V.norm(self.sim.gravity(o)[0])) > 0 else way

    # ---- a pilot attacking it themselves
    def flying(self, pid: int) -> Drill | None:
        """Their test, while they are out there."""
        d = self.by_pilot.get(pid)
        return d if d is not None and d.ship is not None and d.state == FIGHT else None

    def saved(self, pid: int) -> SP.Snapshot | None:
        """What to save of their ship and hold meanwhile."""
        d = self.flying(pid)
        return d.ship if d is not None else None

    def attacks(self, st: Station, attacker: int) -> bool:
        """Is this friend's hit on it part of a test?"""
        d = self.flying(attacker)
        return d is not None and d.st is st

    def beaten(self, s: Ship) -> bool:
        """A pilot's ship is destroyed: in a test it is not."""
        d = self.flying(s.id)
        if d is None:
            return False
        s.hull.dead = False
        if not d.lost:
            d.lost = True                        # (step() ends it)
            self.sim._effect(s.sx, s.sy, s.pos, FX.DEATH, s.radius * 2.0)
        return True

    def break_off(self, pid: int) -> bool:
        """[y=]: True if they were at it."""
        d = self.flying(pid)
        if d is not None:
            self._flown(d, "You broke off after")
        return d is not None

    def _step_self(self, d: Drill, s: Ship, o: Ship) -> None:
        sim = self.sim
        if d.fallen:                             # (both in one tick: the pilot has won)
            self._flown(d, "You brought it down in")
        elif d.lost:
            self._flown(d, "It brought you down in")
        elif s.warp or (s.sx, s.sy) != (o.sx, o.sy) or sim.dist(s, o) > LEASH:
            self._flown(d, "You left it after")
        elif sim.ticks - d.last > QUIET_TICKS:
            self._flown(d, "Over, no hit for 2 min:")

    def _flown(self, d: Drill, how: str) -> None:
        sim = self.sim
        s, o = sim.ships[d.pid], sim.ships[d.st.ship]
        d.head = f"{how} {(sim.ticks - d.since) // TICK_RATE} s"
        d.rows, d.mine = self._standing(o), self._standing(s)
        if d.lost:
            d.mine[0] = (P.PANEL_ROW_WARN, "Hull|0%")
        sim.end_fight(d.pid, "won" if d.fallen else "lost" if d.lost else "quiet")
        self._clear(d)
        self._put_back(d)
        d.state = DONE
        self._show(d)

    def _ship_back(self, d: Drill, s: Ship, o: Ship | None) -> None:
        """The pilot's ship and hold as they were, docked where it was."""
        from .protocol import WarpDrop
        sim = self.sim
        sim._drop_warp(s, WarpDrop.PILOT)
        d.ship.ship(s, sim.players[d.pid])
        d.ship.hold(sim, s)
        s.spar, s.extra, s.controls, s.destroyed_ticks = 0, [], 0, 0
        s.course = s.ap_warp = s.orbit = s.dock_req = None
        s.vel = s.fall = V.ZERO
        s.set_speed, s.shield_cd, s.ref = 0.0, 0, -2
        s.cloak_on = s.cloaked = False
        s.last_hit, s.last_fire = d.was_hit
        if o is None:
            return
        moved = (s.sx, s.sy) != (o.sx, o.sy)
        s.sx, s.sy = o.sx, o.sy
        s.docked = sim._chart_index(d.st)
        s.berth = d.st.id if s.docked is not None else 0
        if moved:
            sim.arrived(s)

    def next(self, d: Drill) -> None:
        for x, name, was, top in d.start:        # half of what the last wave did is mended
            now = getattr(x, name)
            if now < was:
                setattr(x, name, min(top, now + (was - now) * MENDED))
        d.wave += 1
        self._send_wave(d)

    def _send_wave(self, d: Drill) -> None:
        sim, w = self.sim, WAVES[d.wave]
        o = sim.ships[d.st.ship]
        h = o.hull
        d.start = [*((m, "hp", m.hp, m.max_hp) for m in h.modules),
                   *((x, "structure", x.structure, x.max_structure) for x in h.sections),
                   *((x, "armor", x.armor, x.max_armor) for x in h.sections),
                   (h, "keel", h.keel, h.max_keel)]
        way = self._way(o)
        side = V.norm(V.cross(way, (0.0, 0.0, 1.0)))
        d.foes, d.state, d.since = set(), FIGHT, sim.ticks
        for k in range(w.n):
            at = V.add(V.mul(way, START_R), V.mul(side, APART * (k - (w.n - 1) / 2)))
            v = sim.spawn_vex(o.sx, o.sy, V.add(o.pos, at), name=w.name, design=w.design)
            sim._wrap(v)
            v.practice, v.drill, v.raid, v.ref = True, d.st.id, d.st.id, -2
            v.frame = V.Frame(V.mul(way, -1.0))
            for x in v.weapons:
                if x.ammo is not None:
                    v.cargo[x.ammo] = v.cargo.get(x.ammo, 0) + SPARE_MAGS * x.tech.mag
            d.foes.add(v.id)
        d.sent = set(d.foes)
        sim.ships[d.pid].target = min(d.foes)
        sim.send(d.pid, sim.status_msg(d.pid))   # out of the panel, into the view
        sim.send(d.pid, P.Msg(Channel.HAIL, f"Test wave {d.wave + 1} of {len(WAVES)}: {w.text}. "
                                            "Arrows turn the view, [y=] ends the test."))

    def fly(self, v: Ship) -> None:
        """An attacker's step."""
        sim = self.sim
        d = next((x for x in self.by_pilot.values() if v.id in x.foes), None)
        o = sim.ships.get(d.st.ship) if d is not None else None
        if o is None:
            sim.discard(v.id)
            return
        sim._step_power(v)
        sim._reload(v)
        v.hostile.clear()
        v.target = o.id
        sim._vex_dogfight(v, o, sim.dist(v, o))

    def step(self) -> None:
        """Every tick, before the ships' steps."""
        sim = self.sim
        for d in list(self.by_pilot.values()):
            s, o = sim.ships.get(d.pid), sim.ships.get(d.st.ship)
            if s is not None and o is not None and self.flying(d.pid) is d:
                self._step_self(d, s, o)
                continue
            if s is None or s.docked is None or s.berth != d.st.id:
                self._close(d)
                continue
            if d.state == DONE:
                continue
            if o is None:
                self._close(d)
                continue
            s.pos, s.sx, s.sy = o.pos, o.sx, o.sy          # the view is from here
            if d.state != FIGHT:
                continue
            d.foes = {i for i in d.foes if i in sim.ships}
            for i in d.foes:
                d.st.foes[i] = sim.ticks
            if d.fallen:
                self._wave_over(d, "station lost")
            elif not d.foes:
                self._wave_over(d, "beaten")
            elif sim.ticks - d.since > WAVE_TICKS:
                self._wave_over(d, "gave up")
            elif s.target not in d.foes:
                s.target = min(d.foes)

    def hurt(self, target: Ship, attacker: int) -> bool:
        """Before a hit counts. True: it does nothing. (A real one on a
        station under test ends the test first.)"""
        if (d := self.flying(target.id)) is not None or (d := self.flying(attacker)) is not None:
            both = (d.pid, d.st.ship)            # (the pilot and the station: nobody else's hits, on nobody else)
            if target.id == d.st.ship and attacker != d.pid:
                return False                     # (a real attack on it: stations.attacked)
            if target.id not in both or attacker not in both:
                return True
            d.last = self.sim.ticks
            return False
        if target.drill:
            st = self.sim.station_ships.get(attacker)
            return st is None or st.id != target.drill
        # (a round may outlive the ship that fired it)
        d = next((d for d in self.by_pilot.values() if attacker in d.sent), None)
        return d is not None and target.id != d.st.ship

    def real(self, st: Station) -> None:
        """A real attack on it."""
        d = self.at(st)
        if d is not None:
            self.stop(d.pid, f"{st.name} is under a real attack! The test is off.")

    def fell(self, o: Ship) -> bool:
        """Station o is destroyed: in a test it is not."""
        st = self.sim.station_ships.get(o.id)
        d = self.at(st) if st is not None else None
        if d is None:
            return False
        if not d.fallen:
            d.fallen = True                      # (step() ends it: shots are being gone through now)
            self.sim._effect(o.sx, o.sy, o.pos, FX.DEATH, o.radius * 2.0)
        return True

    def _wave_over(self, d: Drill, how: str) -> None:
        sim = self.sim
        o = sim.ships[d.st.ship]
        secs = (sim.ticks - d.since) // TICK_RATE
        name, lost = WAVES[d.wave].name, how == "station lost"
        d.done.append((name, ""))
        if how == "gave up":
            how = f"{len(d.foes)} left"
        d.done[-1] = (name + "s", f"{how}, {secs} s")
        d.head = f"Wave {d.wave + 1}: {how}, {secs} s"
        d.rows = self._standing(o)
        self._clear(d)
        if lost or d.wave + 1 == len(WAVES):
            beat = sum(x.startswith("beaten") for _, x in d.done)
            d.head = f"It fell to the {name}s." if lost else f"It stands: {beat} of {len(WAVES)} waves beaten."
            self._put_back(d)
            d.state = DONE
        else:
            d.state = REPORT
        self._show(d)

    def _show(self, d: Drill) -> None:
        sim = self.sim
        ui = sim.panel_ui(d.pid)
        ui.panel, ui.sel = PanelId.STATION, 0
        sim.send(d.pid, sim.status_msg(d.pid))   # (docked again: the client keeps the panel up)
        sim.send(d.pid, self.panel(d, show=True))

    def _clear(self, d: Drill) -> None:
        """The attackers gone, and everything still in flight."""
        sim, ids = self.sim, d.sent
        if d.ship is not None:
            for shots in (sim.bolts, sim.rockets):
                for k in [k for k, b in shots.items() if b.owner in (d.pid, d.st.ship)]:
                    del shots[k]
            d.st.foes.pop(d.pid, None)
            return
        for shots in (sim.bolts, sim.rockets):
            for k in [k for k, b in shots.items() if b.owner in ids or b.target in ids
                      or b.owner == d.st.ship and b.target not in sim.players]:
                del shots[k]
        for i in ids:
            sim.discard(i)
            d.st.foes.pop(i, None)
        for i in [i for i in d.st.foes if i not in sim.ships]:
            del d.st.foes[i]
        d.foes, d.sent = set(), set()

    def _put_back(self, d: Drill) -> None:
        """The station and the pilot's ship as they were."""
        sim = self.sim
        o, s = sim.ships.get(d.st.ship), sim.ships.get(d.pid)
        if o is not None:
            d.before.restore(o, d.st)
        if s is not None:
            if d.ship is not None:
                self._ship_back(d, s, o)
            s.watch, s.target, s.frame = 0, 0, d.frame
            if o is not None:
                s.pos = V.add(o.pos, d.off)

    def _close(self, d: Drill) -> None:
        if d.state != DONE:
            self._clear(d)
            self._put_back(d)
        self.by_pilot.pop(d.pid, None)

    def stop(self, pid: int, text: str = "Test over: all is as it was.") -> None:
        """End it now (or put the last report away)."""
        d = self.by_pilot.get(pid)
        if d is None:
            return
        told = d.state != DONE
        self._close(d)
        if told and pid in self.sim.ships:
            self.sim.send(pid, self.sim.status_msg(pid))
            self.sim.send(pid, P.Msg(Channel.ALERT, text))

    # ---- how it stands
    def _standing(self, o: Ship) -> list[tuple[int, str]]:
        h, sim = o.hull, self.sim
        smax = sim.shield_max(o)

        def row(name: str, k: float) -> tuple[int, str]:
            pct = max(0, min(100, round(100 * k)))
            return (0 if pct >= 100 else P.PANEL_ROW_WARN if pct < 50 else P.PANEL_ROW_DIM, f"{name}|{pct}%")
        out = [row("Hull", 0.0 if h.dead else h.integrity)]
        if h.stats.shields:
            out.append(row("Shields", o.shield / smax if smax else 0.0))
        out.append(row("Capacitor", o.capacitor / max(1e-9, h.stats.capacitor)))
        for part, n in sorted(self._rounds(o).items()):
            out.append((0 if n else P.PANEL_ROW_WARN, f"{part} left|{n}"))
        out += [row("Control hub" if m.part == PartId.BRIDGE else PARTS[m.part].name, m.hp / m.max_hp) for m in h.modules if m.max_hp]
        return out

    @staticmethod
    def _rounds(o: Ship) -> dict[str, int]:
        """Its launchers' rounds, loaded and in the stock."""
        out: dict[str, int] = {}
        for kind in {w.munition for w in o.weapons if w.munition in MUNITIONS}:
            out[ITEMS[kind].name] = o.cargo.get(kind, 0) + sum(w.mag for w in o.weapons if w.munition == kind)
        return out

    def _lines(self, d: Drill) -> list[tuple[int, str, str, str]]:
        """(flags, cells, what ENTER does, about it)"""
        if d.state == REPORT:
            top = [(P.PANEL_ROW_GOOD, f"Next wave: {WAVES[d.wave + 1].text}", "next",
                    "[enter] when you are ready.|Half this wave's damage heals first."),
                   (0, "End the test", "end", "The station goes back to how it was|before it.")]
            return top + [(P.PANEL_ROW_HEAD, f"{d.st.name} now", "", "")] + [
                (f, c, "", "") for f, c in d.rows]
        top = [(P.PANEL_ROW_GOOD, "Back to the station", "end", "All damage is undone, and no rounds|were spent.")]
        if d.ship is not None:
            return top + [(P.PANEL_ROW_HEAD, f"{d.st.name} at the end", "", "")] + [(f, c, "", "") for f, c in d.rows] + [
                (P.PANEL_ROW_HEAD, "Your ship at the end", "", "")] + [(f, c, "", "") for f, c in d.mine]
        return top + [(P.PANEL_ROW_HEAD, "Waves", "", "")] + [
            (0, f"{name}|{how}", "", "") for name, how in d.done] + [
            (P.PANEL_ROW_HEAD, f"{d.st.name} at the end", "", "")] + [(f, c, "", "") for f, c in d.rows]

    def panel(self, d: Drill, note: str = "", show: bool = False) -> P.Ui:
        from .panel import WINDOW, _selectable, Row
        lines = self._lines(d)
        ui = self.sim.panel_ui(d.pid)
        ui.sel = _selectable([Row(f, c) for f, c, _, _ in lines], ui.sel, 1)
        first = max(0, min(ui.sel - WINDOW // 2, len(lines) - WINDOW))
        km = int(UiMask.SELECT | UiMask.ENTER)
        return P.Ui(UiClass.DOCK, UiSub.STATION, 0, ["Test"], ui.sel, UI_F_SEL, km,
                    "Defense test", "You attack" if d.ship is not None else f"Wave {d.wave + 1} of {len(WAVES)}", d.head[:52], [0], "",
                    len(lines), first, [P.PanelRow(f, c[:P.PANEL_CELL]) for f, c, _, _ in lines[first:first + WINDOW]],
                    lines[ui.sel][3][:104], note[:52], "[enter] choose  [clear] end the test"
                    if d.state == REPORT else "[enter] choose  [clear] back")

    def op(self, d: Drill, msg: P.PanelOp | P.UiAck) -> P.Ui | None:
        """A key on that panel. None: it is closed (the caller shows the station's)."""
        from .panel import Row, _selectable
        ui = self.sim.panel_ui(d.pid)
        lines = self._lines(d)
        if msg.key in (PanelKey.SELECT, PanelKey.ENTER):
            ui.sel = _selectable([Row(f, c) for f, c, _, _ in lines], msg.row, 1 if msg.row >= ui.sel else -1)
        if msg.key == PanelKey.ENTER:
            act = lines[ui.sel][2]
            if act == "end":
                self.stop(d.pid)
                return None
            if act == "next":
                panel = self.panel(d, "Here they come.")
                self.next(d)
                return panel
        return self.panel(d)
