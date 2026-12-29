"""Section-based damage model.

Every ship has six sections. Each section has structure points, armor and a
heat level, and holds the modules (parts) mounted there. Weapons deal a
:class:`Damage` packet with separate thermal, kinetic and explosive parts,
and each part interacts with armor, structure, heat and modules in its own way:

* **thermal** (lasers): mostly becomes heat in the struck section. Armor
  reflects some of it and ablates; once a section's armor is stripped the
  beam also burns its structure directly. A section above ``HEAT_LIMIT``
  is *overheating*: its modules stop working, and the excess heat
  burns structure every tick until radiators and conduction cool it.
* **kinetic** (slugs, rocket casings): punches through armor. Armor blunts
  only part of it.
* **heat** (solar pulses): only heats the struck section; armor does not
  help, cooling does.
* **electric** (arc cannons, a magnetar's flares): harms nothing. It charges the
  modules of the struck section, past armor; one charged past its
  :attr:`Module.holds` is *scrambled*, offline for a few seconds, and then holds
  any charge for REBOOT_GUARD. Charge leaks away by itself.
* **explosive** (rocket warheads): armor soaks it, then structure. A fraction
  splashes onto the four adjacent sections. Also adds a little heat.

The hull frame is built from an alloy too (Design.hull_alloy): its strength
scales every section's structure and the keel, and its resistance to the
kind of damage scales what structure and keel lose (the modules there are
hit by the damage as it arrived, before the frame's resistance).

Structure damage also damages the modules in that section, scaled by each
module's alloy resistance to the kind of damage (ships.ALLOYS). A section with
zero structure is *breached*: its modules are lost, and any further damage
there goes into the keel. The ship is destroyed when the keel reaches zero
or the bridge is lost. A destroyed Cargo hold carrying ammo detonates, and
so does an antimatter core, which strikes the sections next to it too.

Rates are per second (applied a tick at a time, x TICK) unless noted.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field

from .ships import (ALLOYS, AMPLIFIERS, FRAMES, NSECT, PARTS, Alloy, Design,
                    ADJACENT_PAIRS, PartId, Section, Stats, adjacent, derive, resist)
from .clock import TICK
from .tech import Tech

HEAT_LIMIT = 100.0            # above this a section overheats
HEAT_MAX = 250.0
HEAT_BASE_DISSIPATION = 3.0   # per s, every section, passive
HEAT_CONDUCTION = 0.15        # fraction of the difference per s to adjacent sections
OVERHEAT_BURN = 0.20          # structure lost per s per heat point above the limit
GENERATOR_SCRAM_HEAT = 150.0     # a generator in a section this hot stops

THERMAL_REFLECT_PER_ARMOR = 0.005  # reflect fraction per armor point (max 0.5)
THERMAL_ABLATION = 0.25            # armor lost per thermal point
BURN_THROUGH_ARMOR = 5.0           # below this much armor, lasers burn structure
BURN_THROUGH = 0.25                # structure damage per thermal point when burning through
KINETIC_ARMOR_STOP = 0.3           # fraction of kinetic armor can stop
KINETIC_ABLATION = 0.2
EXPLOSIVE_ARMOR_SOAK = 0.6         # fraction of blast armor can soak
EXPLOSIVE_ABLATION = 0.5           # armor lost per point soaked
EXPLOSIVE_SPLASH = 0.2             # of the blast, to each adjacent section
EXPLOSIVE_HEAT = 0.2               # heat per blast point
MODULE_SHARE = 0.7                 # structure damage copied to modules there
CHARGE_HOLD = 1.0                  # electric charge a module takes: x its hit points
CHARGE_LEAK = 0.1                  # of that leaks away a second
CHARGE_SPREAD = 0.35               # of what one module gets of a hit: the others in its section
SCRAMBLE_S, SCRAMBLE_MAX = 4.0, 8.0  # s offline: just past what it holds, and at most (in proportion)
REBOOT_GUARD = 6.0                 # s after that in which nothing scrambles it
HOLD_BLAST = 30.0                  # a destroyed Cargo hold carrying ammo

# damage-kind flags (EVENT HIT b high byte)
DK_THERMAL = 0x01
DK_KINETIC = 0x02
DK_EXPLOSIVE = 0x04
DK_ELECTRIC = 0x10
DK_SHIELDED = 0x08                 # the shield took (some of) it
DK_MODULE_LOST = 0x80


@dataclass(frozen=True)
class Damage:
    thermal: float = 0.0
    kinetic: float = 0.0
    explosive: float = 0.0
    heat: float = 0.0
    electric: float = 0.0

    @property
    def total(self) -> float:
        return self.thermal + self.kinetic + self.explosive + self.heat + self.electric

    def scaled(self, k: float) -> "Damage":
        return Damage(self.thermal * k, self.kinetic * k, self.explosive * k,
                      self.heat * k, self.electric * k)

    @property
    def flags(self) -> int:
        return ((DK_THERMAL if self.thermal + self.heat > 0 else 0)
                | (DK_KINETIC if self.kinetic > 0 else 0)
                | (DK_EXPLOSIVE if self.explosive > 0 else 0)
                | (DK_ELECTRIC if self.electric > 0 else 0))


@dataclass
class Module:
    part: int
    section: int
    slot: int
    hp: float
    max_hp: float
    alloy: int = Alloy.STEEL
    tech: Tech | None = None   # the part's tech as built (upgrades applied)

    charge: float = 0.0        # electric, gathered
    scrambled: float = 0.0     # s it is still offline ...
    guard: float = 0.0         # ... and then holds whatever comes
    off: bool = False          # switched off by the pilot (workshop.SWITCHABLE)

    @property
    def alive(self) -> bool:
        return self.hp > 0

    @property
    def online(self) -> bool:
        return self.hp > 0 and self.scrambled <= 0 and not self.off

    @property
    def holds(self) -> float:
        """The electric charge that scrambles it."""
        return self.max_hp * CHARGE_HOLD

    @property
    def health(self) -> float:
        """0..1 fraction of module hit points left."""
        return max(0.0, self.hp / self.max_hp) if self.max_hp else 0.0

    @property
    def efficiency(self) -> float:
        """1.0 healthy, 0.5 damaged (<50 %), 0.0 offline."""
        if not self.online:
            return 0.0
        return 1.0 if self.hp >= self.max_hp * 0.5 else 0.5


@dataclass
class SectionState:
    structure: float
    max_structure: float
    armor: float
    max_armor: float
    heat: float = 0.0

    @property
    def breached(self) -> bool:
        return self.structure <= 0

    @property
    def overheated(self) -> bool:
        return self.heat > HEAT_LIMIT


@dataclass
class HitReport:
    section: int
    flags: int
    structure: float = 0.0             # structure removed (all sections)
    lost: list[Module] = field(default_factory=list)
    scrambled: list[Module] = field(default_factory=list)
    destroyed: bool = False


class Hull:
    """Runtime damage state of one ship built from a Design."""

    def __init__(self, design: Design, rng: random.Random | None = None) -> None:
        self.design = design
        self.frame = FRAMES[design.frame]
        self.stats: Stats = derive(design)
        self.rng = rng or random.Random(0)
        k = ALLOYS[design.hull_alloy].strength
        self.sections = [SectionState(self.frame.structure * k, self.frame.structure * k,
                                      self.stats.armor[s], self.stats.armor[s])
                         for s in range(NSECT)]
        self.modules: list[Module] = []
        for sec, slot, p in design.parts():
            if p.hp:
                a = design.alloy(sec, slot)
                hp = p.hp * ALLOYS[a].strength
                self.modules.append(Module(p.id, int(sec), slot, hp, hp, a,
                                           design.tech_at(sec, slot)))
        # the modules of each part type (the list is fixed once built)
        self.by_part: dict[int, list[Module]] = {}
        for m in self.modules:
            self.by_part.setdefault(m.part, []).append(m)
        self.amps = [m for p in AMPLIFIERS for m in self.by_part.get(p, ())]
        self.gains = design.gains()        # the free levels its modules' techs have now
        self.keel = float(self.frame.keel * k)
        self.max_keel = float(self.frame.keel * k)
        self.dead = False
        self.cause = ""
        self.charged = False       # some module has a charge, or is scrambled (step_charge)
        self.volatile = False      # the hold carries explosives (set by the sim)
        self.heat_soak = 1.0       # heat it takes per point is divided by this (a boss's hull)

    # ---- queries
    def module_at(self, s: int, slot: int) -> Module | None:
        return next((m for m in self.modules if m.section == s and m.slot == slot), None)

    def rebuild(self, design: Design, s: int, slot: int) -> None:
        """A part at (s, slot) was rebuilt in another alloy: new stats, and
        a module comes back at full strength in its new alloy."""
        self.design = design
        self.stats = derive(design)
        for i, st in enumerate(self.sections):
            gain = self.stats.armor[i] - st.max_armor
            st.max_armor = float(self.stats.armor[i])
            st.armor = max(0.0, min(st.max_armor, st.armor + max(0.0, gain)))
        m = self.module_at(s, slot)
        if m is not None:
            m.alloy = design.alloy(s, slot)
            m.max_hp = PARTS[m.part].hp * ALLOYS[m.alloy].strength
            m.hp = m.max_hp

    def refresh(self, design: Design) -> None:
        """The same parts with new upgrades or an added (empty) slot: new
        stats and module techs; armor maxima follow, damage stays."""
        self.design = design
        self.stats = derive(design)
        for i, st in enumerate(self.sections):
            gain = self.stats.armor[i] - st.max_armor
            st.max_armor = float(self.stats.armor[i])
            st.armor = max(0.0, min(st.max_armor, st.armor + max(0.0, gain)))
        for m in self.modules:
            m.tech = design.tech_at(m.section, m.slot)
        self.gains = design.gains()
        self.amplify()

    def amplify(self) -> bool:
        """The shields and energy weapons have the free levels of the amplifiers
        that are online (Tech Amplifier). True if that changed any tech."""
        if not self.amps:
            return False
        now: dict[str, int] = {}
        for m in self.amps:
            if m.online:
                now[m.tech.feeds] = max(now.get(m.tech.feeds, 0), m.tech.gain)
        if now == self.gains:
            return False
        self.gains = now
        for m in self.modules:
            if m.tech.fed_by:
                m.tech = self.design.tech_at(m.section, m.slot, now)
        return True

    def jolt(self, s: int, amount: float, rep: HitReport) -> None:
        """Damage straight into the modules of section s (a disruptor), past
        armor and structure."""
        for m in self.in_section(s):
            if m.alive:
                self._hurt_module(m, amount, rep)
        self._check_dead(rep)

    def bite(self, s: int, parts: frozenset, amount: float, rep: HitReport) -> None:
        """Damage straight into one module of section s, one of `parts` (a boss that goes for them)."""
        mods = [m for m in self.in_section(s) if m.alive and m.part in parts]
        if mods:
            self._hurt_module(self.rng.choice(mods), amount, rep)
            self._check_dead(rep)

    def surge(self, s: int, amount: float, rep: HitReport, spread: float = CHARGE_SPREAD) -> None:
        """Electric charge into the modules of section s: all of it into one, `spread`
        of it into each of the others."""
        mods = [m for m in self.in_section(s) if m.alive and m.scrambled <= 0]    # (switched off or not)
        if amount <= 0 or not mods or self.dead:
            return
        victim = self.rng.choice(mods)
        self.charged = True
        for m in mods:
            if m.guard > 0:
                continue
            m.charge += amount * (1.0 if m is victim else spread) * resist(m.alloy, "electric")
            if m.charge >= m.holds:
                m.scrambled = min(SCRAMBLE_MAX, SCRAMBLE_S * m.charge / m.holds)
                m.charge = 0.0
                rep.scrambled.append(m)

    def step_charge(self, dt: float = TICK) -> None:
        """Charge leaks away, and what is scrambled comes back."""
        if not self.charged:
            return
        self.charged = False
        for m in self.modules:
            if m.scrambled > 0:
                m.scrambled = max(0.0, m.scrambled - dt)
                if m.scrambled <= 0:
                    m.guard = REBOOT_GUARD
            else:
                m.guard = max(0.0, m.guard - dt)
                m.charge = max(0.0, m.charge - m.holds * CHARGE_LEAK * dt)
            self.charged = self.charged or m.scrambled > 0 or m.guard > 0 or m.charge > 0

    def rebuild_hull(self, design: Design) -> None:
        """The hull frame was rebuilt in another alloy: new stats, and every
        section's structure and the keel come back whole at its strength."""
        self.design = design
        self.stats = derive(design)
        k = ALLOYS[design.hull_alloy].strength
        for st in self.sections:
            st.max_structure = st.structure = self.frame.structure * k
        self.max_keel = self.keel = float(self.frame.keel * k)

    def scale(self, k: float) -> None:
        """A tougher or weaker build of the same design (Vex garrisons by
        level): structure, keel, armor and module hit points times k."""
        for st in self.sections:
            st.max_structure *= k
            st.structure = st.max_structure
            st.max_armor *= k
            st.armor = st.max_armor
        self.max_keel *= k
        self.keel = self.max_keel
        for m in self.modules:
            m.max_hp *= k
            m.hp = m.max_hp

    def in_section(self, s: int) -> list[Module]:
        return [m for m in self.modules if m.section == s]

    def working(self, pid: int) -> list[Module]:
        """Online modules of a part type whose section is not overheated."""
        secs = self.sections
        return [m for m in self.by_part.get(pid, ()) if m.online
                and not secs[m.section].heat > HEAT_LIMIT]

    def capability(self, pid: int) -> float:
        """Sum of efficiencies of working modules of a type."""
        return sum(m.efficiency for m in self.working(pid))

    @property
    def integrity(self) -> float:
        """0..1 overall integrity (the HUD 'hull' number): keel plus section
        structure, so every structural hit shows. 0 once the keel is gone."""
        if self.dead or self.keel <= 0:
            return 0.0
        have = self.keel + sum(max(0.0, s.structure) for s in self.sections)
        full = self.max_keel + sum(s.max_structure for s in self.sections)
        return max(0.0, min(1.0, have / full))

    def repair_all(self) -> None:
        for st in self.sections:
            st.structure, st.armor, st.heat = st.max_structure, st.max_armor, 0.0
        for m in self.modules:
            m.hp = m.max_hp
            m.charge = m.scrambled = m.guard = 0.0
        self.keel = self.max_keel
        self.dead = False
        self.cause = ""

    def repair_step(self, rate: float, dt: float = TICK) -> None:
        """Dock repair: fraction of max restored this step (dt s long)."""
        for st in self.sections:
            st.structure = min(st.max_structure, st.structure + st.max_structure * rate)
            st.armor = min(st.max_armor, st.armor + st.max_armor * rate)
            st.heat = max(0.0, st.heat - 20.0 * dt)
        for m in self.modules:
            m.hp = min(m.max_hp, m.hp + m.max_hp * rate)
        self.keel = min(self.max_keel, self.keel + self.max_keel * rate)

    # ---- damage
    def apply(self, section: int, dmg: Damage, aim: frozenset = frozenset(),
              spare: bool = False) -> HitReport:
        """`aim`: the parts it goes for in the section it strikes, if some are there;
        `spare`: it does the bridge no harm (temper.py)."""
        rep = HitReport(section, dmg.flags)
        if self.dead:
            return rep
        st = self.sections[section]
        if dmg.heat > 0:
            self.add_heat(section, dmg.heat)
        if dmg.thermal > 0:
            reflect = min(0.5, st.armor * THERMAL_REFLECT_PER_ARMOR)
            self.add_heat(section, dmg.thermal * (1.0 - reflect))
            if st.armor < BURN_THROUGH_ARMOR:
                self._structure(section, dmg.thermal * BURN_THROUGH, rep, "thermal", aim=aim, spare=spare)
            st.armor = max(0.0, st.armor - dmg.thermal * THERMAL_ABLATION)
        if dmg.kinetic > 0:
            stopped = min(st.armor, dmg.kinetic * KINETIC_ARMOR_STOP)
            st.armor = max(0.0, st.armor - dmg.kinetic * KINETIC_ABLATION)
            self._structure(section, dmg.kinetic - stopped, rep, "kinetic", aim=aim, spare=spare)
        if dmg.explosive > 0:
            self._blast(section, dmg.explosive, rep, aim, spare)
            for adj in adjacent(Section(section)):
                self._blast(int(adj), dmg.explosive * EXPLOSIVE_SPLASH, rep, spare=spare)
        if dmg.electric > 0:
            self.surge(section, dmg.electric, rep)
        self._check_dead(rep)
        return rep

    def _blast(self, s: int, amount: float, rep: HitReport, aim: frozenset = frozenset(),
               spare: bool = False) -> None:
        st = self.sections[s]
        soaked = min(st.armor, amount * EXPLOSIVE_ARMOR_SOAK)
        st.armor = max(0.0, st.armor - soaked * EXPLOSIVE_ABLATION)
        self.add_heat(s, amount * EXPLOSIVE_HEAT)
        self._structure(s, amount - soaked, rep, "explosive", aim=aim, spare=spare)

    def add_heat(self, s: int, amount: float) -> None:
        st = self.sections[s]
        st.heat = min(HEAT_MAX, st.heat + amount / self.heat_soak)

    def _structure(self, s: int, amount: float, rep: HitReport, kind: str = "thermal",
                   modules: bool = True, aim: frozenset = frozenset(), spare: bool = False) -> None:
        if amount <= 0 or self.dead:
            return
        st = self.sections[s]
        # the frame's alloy: r of each point reaches structure (and keel)
        r = resist(self.design.hull_alloy, kind)
        take = min(st.structure / r, amount) if r > 0 else amount   # damage the section absorbs
        st.structure = max(0.0, st.structure - take * r)
        rep.structure += amount * r
        overflow = amount - take
        if take > 0 and modules:
            mods = [m for m in self.in_section(s) if m.alive
                    and not (spare and m.part == PartId.BRIDGE)]
            if mods:
                # Concentrated: one module takes the brunt, the rest a share.
                victim = self.rng.choice([m for m in mods if m.part in aim] or mods)
                for m in mods:
                    share = MODULE_SHARE if m is victim else MODULE_SHARE * 0.25
                    self._hurt_module(m, take * share * resist(m.alloy, kind), rep, spare)
        if st.breached:
            for m in self.in_section(s):
                if m.alive:
                    self._hurt_module(m, m.hp, rep, spare)
        if overflow > 0:
            self.keel -= overflow * r

    def _hurt_module(self, m: Module, amount: float, rep: HitReport, spare: bool = False) -> None:
        if not m.alive:
            return
        m.hp = max(0.0, m.hp - amount)
        if m.hp > 0:
            return
        rep.lost.append(m)
        rep.flags |= DK_MODULE_LOST
        if m.part == PartId.CARGO_HOLD and self.volatile:
            self._blast(m.section, HOLD_BLAST, rep, spare=spare)
        if (blast := getattr(m.tech, "blast", 0.0)) > 0:
            self._blast(m.section, blast, rep, spare=spare)
            for adj in adjacent(Section(m.section)):
                self._blast(int(adj), blast * EXPLOSIVE_SPLASH, rep, spare=spare)
        if m.part == PartId.BRIDGE and not self.dead:
            self.cause = "bridge lost"

    def _check_dead(self, rep: HitReport) -> None:
        if self.dead:
            return
        if self.keel <= 0:
            self.keel = 0.0
            self.cause = self.cause or "keel collapse"
        if self.keel <= 0 or (self.frame.bridge_fatal and not any(
                m.alive for m in self.modules if m.part == PartId.BRIDGE)):
            self.dead = True
            self.cause = self.cause or "bridge lost"
            rep.destroyed = True

    # ---- per-tick thermal simulation
    def step_heat(self, cooling_level: float = 1.0, dt: float = TICK) -> HitReport | None:
        """Cooling, conduction and overheat burn over dt s. cooling_level
        (0..1) is the power the radiators get. Returns a report if the burn
        did structure damage (so the sim can announce losses)."""
        TICK = dt                                     # noqa: N806 (the step)
        if self.dead:
            return None
        secs = self.sections
        # conduction between adjacent sections (symmetric, computed on a copy)
        heat = [s.heat for s in secs]
        for a, b in ADJACENT_PAIRS:
            flow = (heat[a] - heat[b]) * HEAT_CONDUCTION * TICK * 0.5
            secs[a].heat -= flow
            secs[b].heat += flow
        # passive dissipation
        for s in secs:
            s.heat = max(0.0, s.heat - HEAT_BASE_DISSIPATION * TICK)
        # radiators: a shared coolant loop that drains the hottest sections first
        budget = sum(m.tech.cooling * m.efficiency
                     for m in self.by_part.get(PartId.RADIATOR, ())) * TICK
        budget *= max(0.0, min(1.0, cooling_level))
        while budget > 1e-6:
            hot = max(range(NSECT), key=lambda i: secs[i].heat)
            if secs[hot].heat <= 0:
                break
            take = min(budget, secs[hot].heat)
            secs[hot].heat -= take
            budget -= take
        # overheat burn
        rep: HitReport | None = None
        for i, s in enumerate(secs):
            if s.heat > HEAT_LIMIT:
                rep = rep or HitReport(i, DK_THERMAL)
                self._structure(i, (s.heat - HEAT_LIMIT) * OVERHEAT_BURN * TICK, rep, "thermal")
        if rep is not None:
            self._check_dead(rep)
        return rep


    def strain(self, amount: float, kind: str = "kinetic", modules: bool = True) -> HitReport | None:
        """Structure damage to every section at once (tidal stress: the
        whole frame is pulled apart), and to what is in them (`modules`).
        A report if anything was done."""
        if amount <= 0 or self.dead:
            return None
        rep = HitReport(0, DK_KINETIC)
        for i in range(NSECT):
            self._structure(i, amount, rep, kind, modules)
        self._check_dead(rep)
        return rep


def section_hit(body_dir: tuple[float, float, float]) -> int:
    """Which section faces a hit arriving from body-frame direction
    (fwd, right, up) -- i.e. the direction from the ship toward the source.
    The dominant axis wins; flat sides (port/starboard) are weighted up a
    little because they present the largest silhouette."""
    f, r, u = body_dir
    af, ar, au = abs(f), abs(r) * 1.15, abs(u)
    if af >= ar and af >= au:
        return Section.FORE if f >= 0 else Section.AFT
    if ar >= au:
        return Section.STARBOARD if r >= 0 else Section.PORT
    return Section.DORSAL if u >= 0 else Section.VENTRAL


__all__ = ["Damage", "Hull", "HitReport", "Module", "SectionState", "section_hit",
           "PARTS"]
