"""The Fabricator (PartId.FABRICATOR): a starbase's own factory, from a blueprint.
No ship can carry one.

Its owner sets what it makes and how many to keep in the station's stock. It works
from the steel in the station's stores and what lies in its stock, on power the
station can spare. What a recipe needs and the stock lacks it makes first, if it can
(titanium for a torpedo). It goes on while its owner is away.

Anything the owner has access to can be made (`access`): what stations sell them,
and what they have had in their hold at least once (PlayerState.known). Electrum
plate needs a first piece of electrum, and four for every plate.

A recipe's materials are worth at least what a station pays for what it makes
(electrum plate aside: its mineral has to be fetched), and weigh at least as much, so
steel does not turn into credits by itself. How long a thing takes goes with its price
(tech.Fabricator.rate). Upgrades: Efficiency (less material and power), Speed, and
Work slots (1 → 2 → 3 simultaneous recipes; extra slots stored in f["extra"]).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

from . import advanced as AD
from .ships import ITEMS, PARTS, ItemId as I, PartId

if TYPE_CHECKING:                                   # pragma: no cover
    from .sim import Sim
    from .stations import Station

RESERVE = 0.5                  # of the station's capacitor it leaves for the rest
KEEP, KEEP_STEP, KEEP_MAX = 20, 5, 1000


@dataclass(frozen=True)
class Recipe:
    needs: dict[int, int]
    makes: int = 1             # units a batch


RECIPES: dict[int, Recipe] = {
    I.TITANIUM: Recipe({I.STEEL: 3}),
    I.DURASTEEL: Recipe({I.STEEL: 8}),
    I.ELECTRUM_PLATE: Recipe({I.TITANIUM: 2, I.ELECTRUM: 4}),
    I.NEUTRONIUM_PLATE: Recipe({I.DURASTEEL: 1, I.ELECTRUM: 2, I.DEUTERIUM: 2}),
    I.VOIDSTEEL_PLATE: Recipe({I.DURASTEEL: 1, I.ELECTRUM: 1, I.DEUTERIUM: 1, I.EXOTIC_PARTICLE: 2}),
    I.DART: Recipe({I.STEEL: 1}, 3),
    I.SALVO_ROCKET: Recipe({I.STEEL: 1}, 2),
    I.ROCKET: Recipe({I.STEEL: 1}),
    I.TORPEDO: Recipe({I.TITANIUM: 2, I.STEEL: 4}),
    I.HEAVY_TORPEDO: Recipe({I.TITANIUM: 4, I.STEEL: 10}),
    I.TEMPORAL: Recipe({I.ELECTRUM_PLATE: 4, I.STEEL: 12}),
    I.GRAV_TORPEDO: Recipe({I.TITANIUM: 4, I.STEEL: 20}),
    I.HARDPOINT_KIT: Recipe({I.TITANIUM: 10, I.STEEL: 20}),
    I.HYDROGEN: Recipe({I.STEEL: 1}, 20),
    I.DEUTERIUM: Recipe({I.STEEL: 1}, 8),
    I.HELIUM3: Recipe({I.STEEL: 1}, 4),
    I.EXOTIC_GAS: Recipe({I.STEEL: 1}, 1),
}
KEY = {
    I.ELECTRUM_PLATE: I.ELECTRUM,
    I.NEUTRONIUM_PLATE: I.ELECTRUM,
    I.VOIDSTEEL_PLATE: I.EXOTIC_PARTICLE,
}       # what teaches a recipe besides the thing itself


# ---- who may make what
def access(st, item: int) -> bool:
    """Can this pilot (PlayerState) have `item` made?"""
    return item in RECIPES and (AD.sold(st, ITEMS[item]) or item in st.known or KEY.get(item) in st.known)


def choices(st) -> list[int]:
    return [i for i in RECIPES if access(st, i)]


def learn(st, items) -> list[int]:
    """The pilot has these in their hands. What they can make for it that they
    could not before."""
    new = {int(i) for i in items if i in ITEMS and not ITEMS[i].stocked} - st.known
    if not new:
        return []
    had = set(choices(st))
    st.known |= new
    st.record_dirty = True
    return [i for i in choices(st) if i not in had]


# ---- a fabricator's record (Station.fabs, one for each fitted, in order)
def blank() -> dict:
    return {"make": 0, "keep": KEEP, "now": 0, "left": 0.0, "carry": {}, "extra": []}


def _blank_slot() -> dict:
    """One extra work slot's state (slot indices 1 and 2)."""
    return {"make": 0, "keep": KEEP, "now": 0, "left": 0.0, "carry": {}}


def _clean_slot(raw) -> dict:
    """Validate one extra slot dict."""
    s = _blank_slot()
    if not isinstance(raw, dict):
        return s
    def num(v, top) -> bool:
        return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and 0 <= v <= top
    for k in ("make", "now"):
        if isinstance(raw.get(k), int) and raw[k] in RECIPES:
            s[k] = raw[k]
    if num(raw.get("keep"), KEEP_MAX) and raw["keep"] >= 1:
        s["keep"] = int(raw["keep"])
    if s["now"] and num(raw.get("left"), 1e9):
        s["left"] = float(raw["left"])
    carry = raw.get("carry")
    for k, v in (carry.items() if isinstance(carry, dict) else ()):
        if isinstance(k, str) and k.isdigit() and int(k) in ITEMS and num(v, 1.0):
            s["carry"][int(k)] = float(v)
    return s


def clean(raw) -> dict:
    """One from the file; anything odd is dropped."""
    f = blank()
    if not isinstance(raw, dict):
        return f
    def num(v, top) -> bool:
        return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and 0 <= v <= top
    for k in ("make", "now"):
        if isinstance(raw.get(k), int) and raw[k] in RECIPES:
            f[k] = raw[k]
    if num(raw.get("keep"), KEEP_MAX) and raw["keep"] >= 1:
        f["keep"] = int(raw["keep"])
    if f["now"] and num(raw.get("left"), 1e9):
        f["left"] = float(raw["left"])
    carry = raw.get("carry")
    for k, v in (carry.items() if isinstance(carry, dict) else ()):
        if isinstance(k, str) and k.isdigit() and int(k) in ITEMS and num(v, 1.0):
            f["carry"][int(k)] = float(v)
    extra = raw.get("extra")
    if isinstance(extra, list):
        f["extra"] = [_clean_slot(e) for e in extra[:2]]    # at most 2 extra slots (max total 3)
    return f


def to_json(f: dict) -> dict:
    def _slot_json(s: dict) -> dict:
        return {**s, "left": round(s["left"], 2),
                "carry": {str(int(k)): round(v, 4) for k, v in s["carry"].items()}}
    j = _slot_json(f)
    j["extra"] = [_slot_json(e) for e in f.get("extra", [])]
    return j


def work_of(item: int) -> float:
    """Credits' worth of work in a batch (over tech.Fabricator.rate: seconds)."""
    return float(ITEMS[item].price * RECIPES[item].makes)


def have(stn: Station, item: int) -> int:
    return stn.steel if item == I.STEEL else stn.stock.get(item, 0)


def _wanted(f: dict, item: int, material: float) -> dict[int, int]:
    """Whole units a batch takes now: what upgrades save adds up (carry)."""
    return {k: int(f["carry"].get(k, 0.0) + n * material + 1e-9) for k, n in RECIPES[item].needs.items()}


def plan(stn: Station, f: dict, item: int, material: float) -> tuple[int, int]:
    """(what to make next toward `item`, 0) or (0, the material that is lacking)."""
    for k, n in _wanted(f, item, material).items():
        if have(stn, k) < n:
            # (a part of it that is itself made of rarer things is never made unasked)
            return plan(stn, f, k, material) if k in (I.TITANIUM, I.DURASTEEL, I.DEUTERIUM) else (0, k)
    return item, 0


def begin(stn: Station, f: dict, item: int, material: float) -> None:
    """Take the materials of a batch and start on it."""
    for k, n in _wanted(f, item, material).items():
        f["carry"][k] = max(0.0, f["carry"].get(k, 0.0) + RECIPES[item].needs[k] * material - n)
        if k == I.STEEL:
            stn.steel -= n
        elif n:
            stn.stock[k] -= n
            if not stn.stock[k]:
                del stn.stock[k]
    f["now"], f["left"] = item, work_of(item) + min(0.0, f["left"])     # (what the last one had to spare)


def set_make(stn: Station, f: dict, item: int) -> None:
    """Something else from now on. A batch under way is finished first."""
    f["make"] = item


# ---- at work
def units(sim: Sim, stn: Station) -> list:
    """The fitted modules (combat.Module), in the order of Station.fabs."""
    ship = sim.ships.get(stn.ship)
    return [ship.hull.module_at(*stn.site(k)) if ship is not None else None
            for k, entry in enumerate(stn.modules) if entry[0] == PartId.FABRICATOR]


def step(sim: Sim, stn: Station) -> None:
    """Once a second for a finished station."""
    if not stn.fabs or not stn.opened or stn.moving or sim.drills.at(stn) is not None:
        return
    ship = sim.ships.get(stn.ship)
    if ship is None or ship.blackout:
        return
    changed = False
    for f, m in zip(stn.fabs, units(sim, stn)):
        f["why"] = ""
        if m is None or m.efficiency <= 0:
            f["why"] = "Knocked out."
            for e in f.get("extra", []):
                e["why"] = "Knocked out."
            continue
        # slot 0 (main)
        if not f["now"] and not _next(sim, stn, f, m.tech):
            pass
        else:
            draw = PARTS[PartId.FABRICATOR].power * -m.tech.material
            spare = max(0.0, ship.capacitor - RESERVE * ship.hull.stats.capacitor)
            share = min(1.0, spare / draw)
            if share < 0.05:
                f["why"] = "Waiting for power."
            else:
                ship.capacitor -= draw * share
                f["left"] -= m.tech.rate * m.efficiency * share
                sim.book.dirty = True
                if f["left"] <= 0:
                    done, f["now"] = f["now"], 0
                    stn.put(done, RECIPES[done].makes)
                    changed = True
        # extra slots (slots 1 and 2, if upgraded)
        active_extra = f.get("extra", [])[:max(0, m.tech.slots - 1)]
        # ensure f["extra"] has enough blank slots for the current upgrade level
        while len(f.get("extra", [])) < m.tech.slots - 1:
            f.setdefault("extra", []).append(_blank_slot())
        for e in active_extra:
            e["why"] = ""
            if not e["now"] and not _next(sim, stn, e, m.tech):
                continue
            draw = PARTS[PartId.FABRICATOR].power * -m.tech.material
            spare = max(0.0, ship.capacitor - RESERVE * ship.hull.stats.capacitor)
            share = min(1.0, spare / draw)
            if share < 0.05:
                e["why"] = "Waiting for power."
                continue
            ship.capacitor -= draw * share
            e["left"] -= m.tech.rate * m.efficiency * share
            sim.book.dirty = True
            if e["left"] <= 0:
                done, e["now"] = e["now"], 0
                stn.put(done, RECIPES[done].makes)
                changed = True
    if changed:
        push_inv(sim, stn)


def _next(sim: Sim, stn: Station, f: dict, tech) -> bool:
    """Start the next batch. False: there is nothing to do, or it cannot."""
    from .stations import _warn, stock_capacity
    item = f["make"]
    if not item:
        f["why"] = "Pick what it makes."
        return False
    if stn.stock.get(item, 0) >= f["keep"]:
        f["why"] = "Done: enough in stock."
        return False
    now, lack = plan(stn, f, item, tech.material)
    _warn(sim, stn, "fab", bool(lack), f"fabricator stopped: it needs {ITEMS[lack or I.STEEL].name.lower()}.",
          alert=False)                                   # (work, not danger)
    if lack:
        f["why"] = f"Needs {ITEMS[lack].name.lower()}."
        return False
    grows = ITEMS[now].mass_kg * RECIPES[now].makes \
        - sum(ITEMS[k].mass_kg * n for k, n in _wanted(f, now, tech.material).items())
    if grows > 0 and stn.kept_kg() + grows > stock_capacity(sim, stn):       # (what it takes makes room)
        f["why"] = "The stock is full."
        return False
    begin(stn, f, now, tech.material)
    return True


def says(f: dict) -> str:
    """What it is doing, for its owner (slot 0)."""
    if f.get("why"):
        return f["why"]
    if f["now"]:
        return f"{ITEMS[f['now']].name}: {100 * (1 - f['left'] / work_of(f['now'])):.0f}% done."
    return "Idle."


def says_slot(e: dict) -> str:
    """Status for an extra slot dict (slots 1 and 2)."""
    if e.get("why"):
        return e["why"]
    if e["now"]:
        return f"{ITEMS[e['now']].name}: {100 * (1 - e['left'] / work_of(e['now'])):.0f}% done."
    return "Idle."


def push_inv(sim: Sim, stn: Station) -> None:
    """Push a fresh Base Inv panel to every member currently watching it."""
    from . import panel as PN
    for pid, st in sim.players.items():
        if st.ui is None:
            continue
        s = sim.ships.get(pid)
        if s is None or s.docked != stn.ship:
            continue
        if st.ui.panel != PN.PanelId.STATION:
            continue
        tabs = PN._tabs(sim, s)
        if st.ui.tab < len(tabs) and tabs[st.ui.tab][0] == "inv":
            msg = PN.build(sim, pid)
            if msg is not None:
                sim.send(pid, msg)


__all__ = ["KEEP_MAX", "KEEP_STEP", "RECIPES", "Recipe", "access", "blank", "choices", "clean", "learn",
           "push_inv", "says", "says_slot", "set_make", "step", "to_json", "work_of"]
