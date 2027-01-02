"""Intel: what some planet missions pay instead of credits, and the PDA it is read on.

One offer in CHANCE (errands.py) pays in intel: a clue the pilot has not had yet. Which
one is drawn when the mission is done: most likely about the sector it was flown in,
less likely about another sector that is open, seldom about the Time-shifters (ODDS).
Each pilot takes at most one such mission a day; for whoever has had theirs, or has
nothing left to learn about any sector, the same offer pays credits.

A clue is a number, and that is all a pilot's file has of it (PlayerState.clues, in the
order they came). The words are put together when the PDA asks (read()):

    1 .. len(SHIFTER_CLUES)             about the Time-shifters: SHIFTER_CLUES
    ALLOY_FIRST .. ALLOY_FIRST + N - 1  about hull plating alloys: ALLOY_CLUES
    FIRST + (y * 256 + x) * SLOTS + k   about sector x,y: the k-th thing there is to know

so numbers must never change their meaning: add to the end of SHIFTER_CLUES / ALLOY_CLUES,
and give the slots of a sector (TOPICS) no other use.
"""
from __future__ import annotations

import textwrap
from typing import TYPE_CHECKING

from .galaxy import HOME, MAGNETAR, RELIC, SHIFTED, SINGULAR, VOID, ring_cells, ring_of
from .protocol import GALAXY_SIZE, BodyKind

if TYPE_CHECKING:                                   # pragma: no cover
    from .galaxy import SectorInfo
    from .sim import PlayerState, Sim

CHANCE = 0.08                  # of a planet mission: it pays in intel
HERE, ELSEWHERE, ALLOYS, SHIFTERS = "here", "elsewhere", "alloys", "shifters"
ODDS = {HERE: 0.57, ELSEWHERE: 0.25, ALLOYS: 0.11, SHIFTERS: 0.07}
BOSS_WEIGHT = 8                # another sector with a boss is this much likelier than one without
FAR = 2                        # sectors round the pilot, in a world that is all open (galaxy.WORLDS)
ALLOY_FIRST = 50
FIRST, SLOTS = 100, 8
MOST = 255                     # clues on the PDA: rows of a panel
WIDTH, LINES = 39, 3           # of the text on the screen (protocol: 104 characters in all)

SECTOR, PLACE, HOSTILES, BOSS, TECH, HELP, BOSS2, TECH2 = range(SLOTS)
TOPICS = ("The sector", "Environment", "Hostiles", "Boss", "Technology", "What helps", "Boss", "Technology")

HOME_CLUES = {
    SECTOR: "Home. More of the map opens with time, ring by ring, and each ring is harder than the last.",
    PLACE: "Near the Sun it is heat that kills, not guns. Fit radiators before you go close.",
    HOSTILES: "The Vex posts are weakest near Earth. The further from the Sun, the tougher they are.",
    BOSS: "The Vex Champion holds Pluto: beams, burst lasers, one torpedo. Its shield is light.",
    TECH: "The Champion carries plans of the Advanced drive: warp 4, and more upgraded.",
    HELP: "Hand a blueprint in at a Waypoint: every pilot gains, and you earn a diplomacy point.",
    BOSS2: "The Vex Corona hunts near the Sun. Its pulses grow stronger the closer in you fight.",
    TECH2: "The Corona carries plans of the Corona drive, warp 7, and of the solar pulse.",
}
ENV_CLUES = {
    VOID: {
        SECTOR: "Void space: no star, no Waypoint. Bring all the rounds and gas you will need.",
        PLACE: "Readings fail there. ERR is not your ship breaking down: wait, and they come back.",
        HOSTILES: "Shades: cloaked until they fire. They come in four swarms, each larger than the last.",
        BOSS: "After the fourth swarm comes the Umbra, cloaked as well, with five more round it.",
        HELP: "One plain sensor array never finds a cloaked ship. Fit more of them, and upgrade them.",
    },
    MAGNETAR: {
        SECTOR: "A magnetar: a dead star whose magnetic field knocks out electronics.",
        PLACE: "It flares every 45 s. Behind a planet or a moon you feel nothing, nor at warp.",
        HOSTILES: "Magnars. Their arc cannons shut modules down. They come in three waves.",
        BOSS: "The Magnar Dynamo. Each flare feeds its shields: break them between two flares.",
        TECH: "The Dynamo carries plans of the arc cannon, and of the Fabricator for starbases.",
        HELP: "Titanium holds out best against its charge. Bring friends to fight on while you are dark.",
        TECH2: "Electrum gathers near the star. Forges electrum, neutronium and voidsteel plates.",
    },
    SINGULAR: {
        SECTOR: "A black hole, as heavy as {suns} Suns. No warp in its gravity well.",
        PLACE: "Gamma-ray bursts, about one a minute. Turn your best shield to it, or hide behind a moon.",
        HOSTILES: "Baryx: plain energy weapons, and one grav torpedo each. They come in three waves.",
        BOSS: "The Baryx Maw shoots out drives and reactors, then leaves you to fall in.",
        TECH: "The Maw carries plans of the grav torpedo. No shield or armor stops all of it.",
        HELP: "Two drives and two reactors, in different sections. Auto-repair can save you.",
        TECH2: "Electrum gathers near the hole. Forges electrum, neutronium and voidsteel plates.",
    },
    RELIC: {
        SECTOR: "The Relic: a machine as big as a moon. Something still guards it.",
        PLACE: "Nobody built the Relic to be visited. Was it meant to keep something out?",
        HOSTILES: "Sentinels. While one of them flies it feeds the Custodian's shields. They go first.",
        BOSS: "The Relic Custodian is not meant for one ship. Bring three or four good ones.",
        TECH: "The Custodian carries plans of the QI Drive: anywhere on the map, in an instant.",
        HELP: "The longer the fight, the more Sentinels it calls. Agree on one target, all of you.",
    },
}
NAMES = {VOID: "Void space", MAGNETAR: "Magnetar", SINGULAR: "Black hole", RELIC: "The Relic"}

# Hints, not a manual: how the end goes is for pilots to find out (endgame.py, treaty.py)
SHIFTER_CLUES = (
    ("Before", "Something waits beyond the ninth ring. It has seen this map end before."),
    ("The lock", "The Relic is no weapon. It is a lock, and what it locks out is patient."),
    ("The week", "When the Relic's guard falls, one week is all you will have. Use it."),
    ("Their fleet", "Their ships cost them dearly. What you destroy is gone until the next day's supply."),
    ("Flicker", "The Flicker is quick, and gone before it is beaten. Finish it while you can."),
    ("Paradox", "What a Paradox fires undoes the past. Even your upgrades may never have been."),
    ("Monolith", "A Monolith is slow and very hard to break. Do not trade blows with it alone."),
    ("Their bases", "Their bases turn back their own wounds. Strike hard, and do not let go."),
    ("Their number", "Five were there from the start. The rest is only borrowed from you."),
    ("Their aim", "They take the starbases furthest out, one by one. Do not let yours stand alone."),
    ("Old enemies", "Those you fought for years will fear them too. Hold your fire, and listen."),
    ("After", "A white light at the centre, and everything begins again. It is not the first time."),
)
assert len(SHIFTER_CLUES) < ALLOY_FIRST

# One clue per hull plating alloy (numbers ALLOY_FIRST .. ALLOY_FIRST + len - 1)
ALLOY_CLUES = (
    ("Steel", "Steel: basic and weak. Cheap to patch, with no real resistance to any weapon."),
    ("Titanium", "Titanium: lightest plate. Good for laser heat and EMP, slight resistance to most hits."),
    ("Durasteel", "Durasteel: heavy and tough. Resists slugs and blast well, but weak to heat and EMP."),
    ("Electrum", "Electrum: light titanium-electrum alloy. Solid all-round, best against EMP and arc hits."),
    ("Neutronium", "Neutronium: durasteel, electrum and deuterium. Heavy, tougher than electrum all-round."),
    ("Voidsteel", "Voidsteel: infused with void exotic matter. Resists temporal hits and jams homing."),
)
assert ALLOY_FIRST + len(ALLOY_CLUES) <= FIRST


def alloy_ids() -> range:
    return range(ALLOY_FIRST, ALLOY_FIRST + len(ALLOY_CLUES))


def is_alloy(clue: int) -> bool:
    return ALLOY_FIRST <= clue < ALLOY_FIRST + len(ALLOY_CLUES)


def number(sx: int, sy: int, slot: int) -> int:
    return FIRST + (sy * GALAXY_SIZE + sx) * SLOTS + slot


def place_of(clue: int) -> tuple[int, int, int] | None:
    """(x, y, slot) of a clue about a sector."""
    if clue < FIRST:
        return None
    at, slot = divmod(clue - FIRST, SLOTS)
    return at % GALAXY_SIZE, at // GALAXY_SIZE, slot


def clean(raw) -> list[int]:
    """The clues in a pilot's file."""
    last = number(GALAXY_SIZE - 1, GALAXY_SIZE - 1, SLOTS - 1)
    good = [c for c in raw if type(c) is int and (1 <= c <= len(SHIFTER_CLUES)
                                                  or is_alloy(c)
                                                  or FIRST <= c <= last)] \
        if isinstance(raw, list) else []
    return list(dict.fromkeys(good))


def _count(n: int, name: str) -> str:
    return f"{n} {name}{'' if n == 1 else 's'}" if n else f"no {name}"


def about(sim: Sim, info: SectorInfo) -> dict[int, str]:
    """What there is to know of a sector: slot -> text. (Of a Time-shifter base's: nothing
    here. That is what SHIFTER_CLUES are for.)"""
    if sim.galaxy.single and (info.sx, info.sy) == HOME:
        return HOME_CLUES
    if info.env == SHIFTED:
        return {}
    if info.env in ENV_CLUES:
        out = dict(ENV_CLUES[info.env])
        if info.env == VOID:
            from .void import DROP_RING
            from .ships import PartId
            far = ring_of(info.sx, info.sy) >= DROP_RING[PartId.SLIPSTREAM]
            out[TECH] = ("The Umbra carries plans of a cloaking device" +
                         (", and of the slipstream drive: warp 10." if far else ". Further out it has more."))
        if info.env == SINGULAR:
            from .singularity import suns
            out[SECTOR] = out[SECTOR].format(suns=f"{suns(info):,.0f}")
        return out
    return _ordinary(sim, info)


def _ordinary(sim: Sim, info: SectorInfo) -> dict[int, str]:
    """(Of one with nothing in it to go there for: nothing.)"""
    from . import advanced as AD
    from . import gas as GA
    from .ships import ITEMS
    from .sim import body_name
    ring, shop = ring_of(info.sx, info.sy), bool(info.stations())
    if not shop and not info.count(BodyKind.PLANET):
        return {}
    out = {SECTOR: f"{'A Waypoint' if shop else 'No Waypoint'}, {_count(info.count(BodyKind.PLANET), 'planet')}, "
                   f"{_count(info.count(BodyKind.ASTEROIDS), 'asteroid field')}."}
    gas = {g: i for i, b in reversed(list(enumerate(info.bodies))) if (g := GA.gas_of(info, b)) is not None}
    if gas:
        best = max(gas, key=lambda g: ITEMS[g].price)
        out[PLACE] = f"Reactor gas: {ITEMS[best].name.lower()}, at {body_name(info, gas[best])}. Collecting it is free."
    if info.garrisons:
        g = max(info.garrisons, key=lambda g: g.level * g.count)
        out[HOSTILES] = f"The strongest hostile post is at {body_name(info, g.body)}: up to {_count(g.count, 'ship')}."
    if shop and sim.galaxy.single and (new := AD.opened(ring - 1, ring)):
        out[TECH] = f"Dock there once, and every station sells you: {', '.join(new)}."
    return out


def title(sim: Sim, clue: int) -> tuple[str, str, str]:
    """(what about, of what, where) of a clue."""
    if is_alloy(clue):
        return ALLOY_CLUES[clue - ALLOY_FIRST][0], "Hull plating", "-"
    at = place_of(clue)
    if at is None:
        return SHIFTER_CLUES[clue - 1][0], "Time-shifters", "?"
    sx, sy, slot = at
    name = ""
    if sim.galaxy.valid(sx, sy):
        name = "Home" if sim.galaxy.single and (sx, sy) == HOME else \
            NAMES.get(sim.galaxy.sector(sx, sy).env, f"Ring {ring_of(sx, sy)}" if sim.galaxy.single else "Sector")
    return TOPICS[slot], name, f"{sx},{sy}"


def read(sim: Sim, clue: int) -> str:
    """The words of a clue, in lines as the screen has them ('|')."""
    if is_alloy(clue):
        text = ALLOY_CLUES[clue - ALLOY_FIRST][1]
    else:
        at = place_of(clue)
        if at is None:
            text = SHIFTER_CLUES[clue - 1][1]
        else:
            text = about(sim, sim.galaxy.sector(*at[:2])).get(at[2], "") if sim.galaxy.valid(*at[:2]) else ""
    return "|".join(textwrap.wrap(text or "This is out of date.", WIDTH)[:LINES])


# ---- which clue
def _of(sim: Sim, sx: int, sy: int) -> list[int]:
    return [number(sx, sy, k) for k in about(sim, sim.galaxy.sector(sx, sy))]


def _of_here(sim: Sim, sx: int, sy: int) -> list[int]:
    """... for somebody who is there: what an ordinary sector has in it they can see."""
    env = sim.galaxy.sector(sx, sy).env
    plain = not env and not (sim.galaxy.single and (sx, sy) == HOME)
    return [c for c in _of(sim, sx, sy) if not (plain and place_of(c)[2] == SECTOR)]


def _open(sim: Sim, sx: int, sy: int):
    """The other sectors there are."""
    g = sim.galaxy
    if g.single:
        cells = [HOME, *(c for r in range(1, g.rings + 1) for c in ring_cells(r))]
    else:
        cells = [(x, y) for x in range(sx - FAR, sx + FAR + 1) for y in range(sy - FAR, sy + FAR + 1)]
    return (c for c in cells if c != (sx, sy) and g.valid(*c))


def any_left(sim: Sim, st: PlayerState, sx: int, sy: int) -> bool:
    """Is there a sector the pilot has something to learn about? (The Time-shifters do not
    count: with nothing else left, intel would be of nothing but them.)"""
    had = set(st.clues)
    return len(had) < MOST and (any(c not in had for c in _of_here(sim, sx, sy)) or
                                any(c not in had for at in _open(sim, sx, sy) for c in _of(sim, *at)))


def draw(sim: Sim, st: PlayerState, sx: int, sy: int) -> int | None:
    """A clue the pilot has not had, for a mission flown in sector (sx, sy). None: there is none."""
    had, rng = set(st.clues), sim.rng
    if len(had) >= MOST:
        return None

    def here() -> int | None:
        new = [c for c in _of_here(sim, sx, sy) if c not in had]
        return rng.choice(new) if new else None

    def elsewhere() -> int | None:
        new = {at: left for at in _open(sim, sx, sy) if (left := [c for c in _of(sim, *at) if c not in had])}
        if not new:
            return None
        cells = list(new)
        boss = [BOSS_WEIGHT if any(place_of(c)[2] == BOSS for c in _of(sim, *at)) else 1 for at in cells]
        return rng.choice(new[rng.choices(cells, boss)[0]])

    def alloys() -> int | None:
        new = [c for c in alloy_ids() if c not in had]
        return rng.choice(new) if new else None

    def shifters() -> int | None:
        new = [c for c in range(1, len(SHIFTER_CLUES) + 1) if c not in had]
        return rng.choice(new) if new else None
    tiers = {HERE: here, ELSEWHERE: elsewhere, ALLOYS: alloys, SHIFTERS: shifters}
    first = rng.choices(list(ODDS), list(ODDS.values()))[0]
    for tier in (first, HERE, ELSEWHERE):              # (what is used up falls back on the sectors)
        if (clue := tiers[tier]()) is not None:
            return clue
    return None


__all__ = ["ALLOY_CLUES", "ALLOY_FIRST", "CHANCE", "ODDS", "SHIFTER_CLUES", "about", "alloy_ids",
           "any_left", "clean", "draw", "is_alloy", "number", "place_of", "read", "title"]
