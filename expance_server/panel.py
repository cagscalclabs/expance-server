"""PANEL screens (1.21): list screens the server lays out and the client
draws, sending back the keys pressed (PANEL_OP). One renderer on the
calculator covers every station screen, so new ones cost it nothing.

Panels and their tabs ([left]/[right] on the calculator):

* STATION ([y=] docked). At a Waypoint: Buy | Sell | Vault | Refit. At a
  player station (only its owner and members dock): Vault (its owner's) |
  Refit | Base Inv | Base Build, and Buy before those once there is something to buy there
  (ships.OUTER_ITEMS, for who has docked far enough out, and ITEM_PRINTS).
  - Buy and Sell are carts: +/- put things in and take them out, nothing
    changes hands until [enter] (so a torpedo too many costs nothing).
  - Vault moves items between the hold and the pilot's vault (+ into it, -
    back aboard; [enter] does it): one vault of VAULT_KG, the same at every
    Waypoint and every station of the pilot's own, and lost with nothing.
  - Refit opens the shipyard (PANEL_REFIT), and hands in the blueprints
    aboard: at a Waypoint for every pilot, at the pilot's own station for
    them alone (Sim.redeem_blueprint).
  - Base Inv: its name; its inventory (what is kept in the station itself and
    goes with it: rounds, what fabricators use and make, and the steel that
    slots and modules are built from; + puts in, - takes out, free for the
    owner, Station.price_for members), the pool, the supply orders and the
    members.
  - Base Build: "Build in the shipyard" (yard.py: a ship's refit screen, for the
    station), its modules section by section, one line each, with what there is
    room for, the alloy of its frame, and the tests. A row may have a page of its
    own (UiState.page), which [stat] opens and [stat] or [clear] leaves: a
    module's condition, upgrades, alloy and orders; the supply orders (what
    the daily run buys and sells); the modules there are to add.
    (stations.py has the rules.)
* CARGO (Systems [left]/[right]): Systems | Cargo; the hold,
  the blueprints aboard and the pilot's points.
* MISSIONS (sensors [left]/[right]): Sector | Tactical | Missions | PDA; the patrol,
  the planet mission under way, and in orbit what the planet offers (else which
  planets have work). [enter] sets a course or takes a job, [del] twice gives
  the mission up (errands.py).
* PDA (the page after Missions): the intel planet missions have paid, the newest
  first; up / down turns from one clue to the next (clues.py).
* INTEL ([math], PANEL_SHOW): the locked ship, once a scan has read it: its
  shields, and the state of its modules, section by section (intel.py).
* SPACE ([y=] in space with nothing in range, PANEL_SHOW): found a
  station, deliver steel to your construction site, or have your station
  move here.

Rows are rebuilt for every key, so the row index the client sends is
looked up against what the pilot was shown (a list that changed under
them acts on the row now at that index, which is the same kind of thing).
"""
from __future__ import annotations

import math
import textwrap
from dataclasses import dataclass, field

from . import advanced as AD
from . import clues as CU
from . import endgame as EG
from . import errands as ER
from . import fabricator as FB
from . import gas as GA
from . import harvest as HV
from . import intel as IN
from . import protocol as P
from . import stations as SN
from . import treaty as TY
from .protocol import PanelId, PanelKey, UiClass, UiSub, UiKey, UiMask, UI_F_BACK, UI_F_SEL, UI_F_REFIT
from .ships import (ALLOYS, BASE_PARTS, BLUEPRINT_PAY, GENERATORS, ITEMS, MODULE_ITEM, OUTER_PARTS, PARTS, PERSONAL, PartId, print_name,
                    PRACTICE_ITEM, STATION_MODULES, ItemCat, ItemId, build_plates, buildable,
                    SECTION_NAMES, amount, cargo_kg, fit_module)
from .store import POINTS
from .tech import STATS

ORDERED_ITEMS = tuple(sorted(ITEMS.values(), key=lambda i: (i.cat, i.id)))

# ---- UI class/sub helpers (1.31) ------------------------------------------------

_UI_TO_PANEL = {
    (UiClass.DOCK, UiSub.WAYPOINT): PanelId.STATION,
    (UiClass.DOCK, UiSub.STATION):  PanelId.STATION,
    (UiClass.DOCK, UiSub.SPACE):    PanelId.SPACE,
    (UiClass.CARGO, UiSub.HOLD):    PanelId.CARGO,
    (UiClass.CARGO, UiSub.MISSIONS):PanelId.MISSIONS,
    (UiClass.CARGO, UiSub.PDA):     PanelId.PDA,
    (UiClass.SENSORS, UiSub.SCAN):  PanelId.INTEL,
    (UiClass.TRANSPORT, 0):         PanelId.TRANSPORT,      # (what the calculator sends)
    (UiClass.TRANSPORT, 1):         PanelId.TRANSPORT,
}

_KEYMASK = {
    UiClass.DOCK:      int(UiMask.SELECT | UiMask.TAB | UiMask.ADD | UiMask.SUB |
                           UiMask.ENTER | UiMask.DEL | UiMask.SECOND | UiMask.TYPE),
    UiClass.CARGO:     int(UiMask.SELECT | UiMask.TAB | UiMask.ENTER | UiMask.DEL | UiMask.SECOND),
    UiClass.SENSORS:   int(UiMask.SELECT | UiMask.SECOND),
    UiClass.TRANSPORT: int(UiMask.SELECT | UiMask.ENTER | UiMask.SECOND),
}


def _dock_sub(sim, s) -> int:
    b = _berth(sim, s)
    if b is None or b[0] == "w":
        return UiSub.WAYPOINT
    return UiSub.STATION


def _ui_class_sub(sim, s, ui) -> tuple[int, int]:
    if ui.panel == PanelId.INTEL:      return UiClass.SENSORS,   UiSub.SCAN
    if ui.panel == PanelId.MISSIONS:   return UiClass.CARGO,     UiSub.MISSIONS
    if ui.panel == PanelId.PDA:        return UiClass.CARGO,     UiSub.PDA
    if ui.panel == PanelId.CARGO:      return UiClass.CARGO,     UiSub.HOLD
    if ui.panel == PanelId.SPACE:      return UiClass.DOCK,      UiSub.SPACE
    if ui.panel == PanelId.TRANSPORT:  return UiClass.TRANSPORT, 1
    return UiClass.DOCK, _dock_sub(sim, s)


def _panel_id_from(msg) -> int:
    """Normalize PanelOp or UiAck to a PanelId for internal routing."""
    if isinstance(msg, P.UiAck):
        return _UI_TO_PANEL.get((msg.class_, msg.sub), PanelId.NONE)
    return msg.panel
POINT_HELP = {"diplomacy": "Share blueprints, help the attacked.|Hostiles may spare you. Attacks cost 1.",
              "combat": "Beat a pilot (each one once a week), or|help destroy a boss, once for each.",
              "stealth": "Destroy the Umbra in void space.|A cloak level costs one."}
SCAN_FLAGS = {"head": P.PANEL_ROW_HEAD, "ok": 0, "warn": P.PANEL_ROW_WARN, "lost": P.PANEL_ROW_DIM}
WINDOW = 16                  # rows sent at a time: the 10 the calculator shows, and where its cursor
                             # gets to while the answer is on its way
GIVE_STEP = 1_000            # cr a press when giving credits to a station
STEEL_STEP = 10              # plates a press, into a station's inventory or out of it
VAULT_KG = 50_000            # what a pilot's vault holds
KEEP_STEP = 5                # rounds a press on the supply list (one, of those of 100 cr and more)

OWN = ("inv", "build")       # a player station's own tabs

HEAD, DIM, GOOD, WARN, TEXT = (P.PANEL_ROW_HEAD, P.PANEL_ROW_DIM, P.PANEL_ROW_GOOD,
                               P.PANEL_ROW_WARN, P.PANEL_ROW_TEXT)
CAT_NAMES = {ItemCat.MATERIALS: "Materials", ItemCat.MODULES: "Modules",
             ItemCat.AMMUNITION: "Ammunition", ItemCat.UPGRADES: "Upgrades",
             ItemCat.SERVICES: "Services", ItemCat.GAS: "Gas (kg)"}


@dataclass
class Row:
    flags: int
    cells: str
    act: tuple = ()          # what the keys on it do (see the _keys_* handlers)
    detail: str = ""


@dataclass
class UiState:
    """What a pilot has open, and the carts on it (kept while they are docked)."""
    panel: int = PanelId.NONE
    tabs: dict = field(default_factory=dict)      # each panel's tab (they number them alike)
    sel: int = 0
    cart: dict = field(default_factory=dict)      # Buy: ("item", id) / ("mod", part) -> n
    sell: dict = field(default_factory=dict)      # Sell: the same keys
    moves: dict = field(default_factory=dict)     # Vault: item -> n (+ into it)
    take: dict = field(default_factory=dict)      # Station: inventory item -> n to take aboard (-: put in)
    budget: int | None = None                     # Station: the daily budget being set
    give_cr: int = 0
    page: tuple = ()                              # Station: the page open: ("module", k, part), ("supply",), ("add", section)
    yard: bool = False                            # the shipyard was just opened for the station (yard.py)
    say: str = ""                                 # what came of it, for the panel it goes back to
    back: int = 0                                 # ... and the row it was opened from
    sure: bool | tuple = False                    # Missions: [del] was pressed once; a move: the row [enter] was
    where: object = None                          # the berth these carts are for

    @property
    def tab(self) -> int:
        """The open panel's tab."""
        return self.tabs.get(self.panel, 0)

    @tab.setter
    def tab(self, tab: int) -> None:
        self.tabs[self.panel] = tab


def _fmt(n: int) -> str:
    return f"{n:,}"


def _plural(n: int, name: str) -> str:
    return f"{n} {name.lower()}{'s' if n != 1 else ''}"


# ---- where the pilot is ---------------------------------------------------------------


def _berth(sim, s):
    """('w', info, idx) docked at a Waypoint, ('p', station) at a player
    station, None if not docked."""
    if s is None or s.docked is None:
        return None
    info = sim.galaxy.sector(s.sx, s.sy)
    if s.docked < len(info.bodies):
        return ("w", info, s.docked)
    st = sim.station_at(info, s.docked)
    return ("p", st) if st is not None else None


def _tabs(sim, s) -> list[tuple[str, str]]:
    b = _berth(sim, s)
    if b is None:
        return []
    if b[0] == "w":
        return [("buy", "Buy"), ("sell", "Sell"), ("vault", "Vault"), ("refit", "Refit")]
    st = sim.players.get(s.id)
    buy = [("buy", "Buy")] if any(AD.sold(st, i) for i in ITEMS.values() if not i.stocked) else []
    vault = [("vault", "Vault")] if st is not None and b[1].owned_by(st.name) else []
    return [*vault, ("refit", "Refit"), *buy, ("inv", "Base Inv"), ("build", "Base Build")]


def _ui(sim, pid) -> UiState:
    st = sim.players[pid]
    if st.ui is None:
        st.ui = UiState()
    s = sim.ships.get(pid)
    here = (s.sx, s.sy, s.docked) if s is not None else None
    if st.ui.where != here:                  # a new berth: empty carts
        st.ui = UiState(st.ui.panel, st.ui.tabs, 0, where=here)
    return st.ui


# ---- entry points (Sim.panel_op, Sim._dock_or_orbit) -----------------------------------


def op(sim, pid: int, msg: P.PanelOp | P.UiAck) -> P.Ui | None:
    st = sim.players.get(pid)
    s = sim.ships.get(pid)
    if st is None or s is None:
        return None
    ui = _ui(sim, pid)
    ui.yard, said = False, ui.say
    ui.say = ""
    key = msg.key
    panel_id = _panel_id_from(msg)
    if panel_id == PanelId.STATION and (test := sim.drills.reporting(pid)) is not None:
        if key == PanelKey.CLOSE:
            sim.drills.stop(pid)
        else:
            ui.panel = PanelId.STATION
            if (shown := sim.drills.op(test, msg)) is not None:
                return shown
            ui.tab, ui.sel, ui.page = len(_tabs(sim, s)) - 1, 0, ()
            return build(sim, pid)
    if key == PanelKey.CLOSE:
        ui.panel, ui.page = PanelId.NONE, ()
        sim.treaties.closed(pid)
        return None
    if key == PanelKey.OPEN and panel_id == PanelId.INTEL:
        return sim.intel.press(pid)
    if key == PanelKey.OPEN:
        if panel_id == PanelId.TRANSPORT:
            from .ships import PartId as _PId
            if ui.panel != panel_id:                     # (a refusal shows on its own page)
                ui.panel, ui.sel, ui.page = panel_id, 0, ()
            if not s.hull.working(_PId.QTEL):
                off = any(m.off for m in s.hull.by_part.get(_PId.QTEL, ()))
                return build(sim, pid, "!The quantum teleporter is switched off." if off
                             else "!No quantum teleporter installed.")
            if bool(s.facets):
                return build(sim, pid, "!Lower your shields to use the transporter.")
        if panel_id not in (PanelId.STATION, PanelId.CARGO, PanelId.SPACE,
                            PanelId.MISSIONS, PanelId.PDA, PanelId.TRANSPORT):
            return None
        if ui.panel != panel_id:
            ui.sel = 0
        if ui.page:
            ui.page, ui.sel = (), ui.back
        ui.panel = panel_id
        ui.sure = False
        if panel_id == PanelId.CARGO:
            ui.tab = 1
        elif panel_id == PanelId.MISSIONS:
            ui.tab = 2
        elif panel_id == PanelId.PDA:
            ui.tab = 3
        elif panel_id == PanelId.STATION and (ui.tab >= len(_tabs(sim, s)) or msg.tab == 0xFF):
            ui.tab = 0
        if panel_id == PanelId.SPACE:
            return space_panel(sim, s, show=False)
        return build(sim, pid, said)
    if s.spar and key in (PanelKey.ENTER, PanelKey.DEL, PanelKey.TEXT):
        note = "!Not during a dogfight."
        return space_panel(sim, s, note, show=False) if ui.panel == PanelId.SPACE else build(sim, pid, note)
    if not ui.panel:
        return None
    if panel_id != ui.panel:
        return build(sim, pid, "!That screen is closed.")
    if ui.panel == PanelId.SPACE:
        return space_op(sim, pid, msg)
    if key != PanelKey.DEL:
        ui.sure = False
    if key == PanelKey.TAB:
        # (the map's pages are the client's to turn: it opens Missions or the PDA)
        n = 0 if ui.panel in (PanelId.MISSIONS, PanelId.PDA) else len(_tabs(sim, s)) if ui.panel == PanelId.STATION else \
            2 if ui.panel == PanelId.CARGO else 1
        if 0 <= msg.tab < n:
            ui.tab, ui.sel, ui.page = msg.tab, 0, ()
        return build(sim, pid)
    rows = _rows(sim, pid)
    if not rows:
        return build(sim, pid)
    if key == PanelKey.SELECT:
        ui.sel = _selectable(rows, msg.row, 1 if msg.row >= ui.sel else -1)
        return build(sim, pid)
    i = min(msg.row, len(rows) - 1)
    ui.sel = _selectable(rows, i, 1)
    row = rows[ui.sel]
    if row.act in (("refit",), ("yard",)) and key == PanelKey.ENTER:
        ui.yard = row.act == ("yard",)
        sub = _dock_sub(sim, s)
        return P.Ui(UiClass.DOCK, sub, ui.tab, [], 0, UI_F_REFIT, 0, "Refit")
    if key == PanelKey.STAT and ui.page:
        _leave(ui)
        return build(sim, pid)
    if (page := _page_of(row, key)) and not ui.page:
        _open(sim, pid, ui, page)
        return build(sim, pid)
    note = _act(sim, pid, ui, row, key, msg.text)
    return build(sim, pid, note or "")


def _page_of(row: Row, key: int) -> tuple:
    """The page that key opens on this row, () for none."""
    if key not in (PanelKey.STAT, PanelKey.ENTER) or not row.act:
        return ()
    if row.act[0] == "module":
        return row.act
    return row.act[1:] if row.act[0] == "page" else ()


def _open(sim, pid: int, ui: UiState, page: tuple) -> None:
    ui.back, ui.page = ui.sel, page
    ui.sel = next((i for i, r in enumerate(_rows(sim, pid)) if r.act), 0)


def _leave(ui: UiState) -> None:
    ui.page, ui.sel, ui.budget = (), ui.back, None


def _selectable(rows: list[Row], i: int, step: int) -> int:
    i = max(0, min(len(rows) - 1, i))
    j = i
    while 0 <= j < len(rows) and rows[j].flags & HEAD:
        j += step
    if not 0 <= j < len(rows):
        j = i
        while 0 <= j < len(rows) and rows[j].flags & HEAD:
            j -= step
    return max(0, min(len(rows) - 1, j))


def build(sim, pid: int, note: str = "", flags: int = 0) -> P.Ui:
    """The panel the pilot has open, as it stands."""
    st = sim.players[pid]
    s = sim.ships.get(pid)
    ui = _ui(sim, pid)
    if ui.panel == PanelId.SPACE:
        return space_panel(sim, s, note=note, show=False)
    if ui.panel == PanelId.STATION and _berth(sim, s) is None:
        ui.panel = PanelId.NONE
        return P.Ui(UiClass.DOCK, UiSub.WAYPOINT, 0, [], 0, 0, 0, "Not docked", note="!Not docked.")
    rows = _rows(sim, pid)
    ui.sel = _selectable(rows, ui.sel, 1) if rows else 0
    if ui.panel == PanelId.MISSIONS:
        tabs = MAP_TABS
        title, cols, heads = "Missions", [92, 0], "Mission|How hard|Pay"
        keys = "[enter] take / course  [del] give up|[<][>] tabs  [graph] or [clear] back"
    elif ui.panel == PanelId.PDA:
        tabs = MAP_TABS
        title, cols, heads = "PDA", [52, 0], "Intel|About|Sector"
        keys = "[^][v] read  [<][>] tabs|[graph] or [clear] back"
    elif ui.panel == PanelId.INTEL:
        tabs, cols, heads = [], [72, 0], "Module|State|Built of"
        keys = "[math] or [clear] back"
    elif ui.panel == PanelId.TRANSPORT:
        tabs = []
        title, cols, heads = "Transporter", [80, 60, 0], "Ship|Dist|State"
        keys = "[2nd] intrude  [alpha] send cargo"
        if ui.page:
            cols, heads = [104, 0], "Your hold|Qty|Power, each"
            keys = "[enter] send 1  [2nd] send 10|[clear] back"
    elif ui.panel == PanelId.CARGO:
        tabs = ["Systems", "Cargo"]
        title, cols, heads = "Cargo hold", [104, 0], "Item|Qty|kg"
        keys = "[<][>] tabs|[clear] Systems  [window] close"
    else:
        tabs = [t for _, t in _tabs(sim, s)]
        kind = _tabs(sim, s)[ui.tab][0]
        title, cols, heads, keys = _layout(sim, s, kind, ui.page)
        if kind == "refit":
            keys = "[enter] choose  [<][>] tabs"
    if ui.panel == PanelId.INTEL:
        title, corner, info = sim.intel.header(pid)
    elif ui.panel == PanelId.PDA:
        n = len(st.clues)
        corner, info = f"{n} clue{'' if n == 1 else 's'}", "From planet missions that pay in intel"
    elif ui.panel == PanelId.TRANSPORT:
        from . import transport as TR
        from .ships import PartId as _PId
        mods = s.hull.working(_PId.QTEL)
        tech = mods[0].tech if mods else None
        rng_km = f"{tech.range_m / 1000:.0f} km" if tech else "-"
        pool_str = f"{s.active_intrusion['pool']} uses left" if s.active_intrusion else "ready"
        corner, info = rng_km, pool_str
    else:
        corner, info = _header(sim, pid, ui)
    total = len(rows)
    first = max(0, min(ui.sel - WINDOW // 2, total - WINDOW))
    window = rows[first:first + WINDOW]
    detail = rows[ui.sel].detail if rows else ""
    class_, sub = _ui_class_sub(sim, s, ui)
    km = _KEYMASK.get(class_, int(UiMask.SELECT | UiMask.ENTER))
    ui_flags = UI_F_SEL | (UI_F_BACK if ui.panel in (PanelId.STATION, PanelId.TRANSPORT) and ui.page else 0)
    if flags & P.PANEL_REFIT:
        ui_flags |= UI_F_REFIT
    return P.Ui(class_, sub, ui.tab, tabs, min(255, ui.sel), ui_flags, km, title[:26],
                corner[:18], info[:52], cols, heads,
                min(255, total), min(255, first),
                [P.PanelRow(r.flags, r.cells[:P.PANEL_CELL]) for r in window],
                detail[:104], note[:52], keys[:120])


def _layout(sim, s, kind: str, page: tuple = ()) -> tuple[str, list[int], str, str]:
    b = _berth(sim, s)
    name = sim.galaxy.sector(s.sx, s.sy).bodies[b[2]].name or "Waypoint" if b[0] == "w" \
        else b[1].name
    if kind == "buy":
        return (f"{name}: buy", [96, 118, 140], "Item|Price|Have|Cart",
                "[+][-] cart  [enter] buy|[del] empty cart  [<][>] tabs")
    if kind == "sell":
        return (f"{name}: sell", [96, 118, 140], "Item|Pays|Have|Sell",
                "[+][-] cart  [enter] sell|[del] empty cart  [<][>] tabs")
    if kind == "vault":
        return ("Your vault", [84, 108, 0], "Item|Ship|Vault|Move",
                "[+] into it  [-] aboard|[enter] move  [del] clear  [<][>] tabs")
    if kind in OWN and page:
        back = "[stat] or [clear] back"
        if page[0] == "module":
            return (PARTS[page[2]].name, [92, 0], "", f"[+][-] level / amount  [enter] do it|{back}")
        if page[0] == "supply":
            return (f"{name}: supply", [92, 0], "", f"[+][-] amount  [enter] do it|{back}")
        return (f"Add to {SECTION_NAMES[page[1]].lower()}", [92, 0], "Module||Price", f"[enter] fits it|{back}")
    if kind in OWN:
        return (f"{name}: {kind}", [84, 108, 0], "",
                "[+][-] amount [enter] do [stat] stats|[del] remove / clear  [<][>] tabs")
    return (f"{name}: refit", [], "", "")


def _header(sim, pid: int, ui: UiState) -> tuple[str, str]:
    st = sim.players[pid]
    s = sim.ships.get(pid)
    cap = sim.hold_capacity(s)
    used = cargo_kg(s.cargo)
    info = f"{_fmt(st.credits)} cr  Hold {_fmt(used)}/{_fmt(cap)} kg"
    corner = ""
    if ui.panel == PanelId.STATION:
        kind = _tabs(sim, s)[ui.tab][0]
        if kind == "buy":
            cr, kg = _cart_total(sim, s, ui.cart)
            corner = f"Cart {_fmt(cr)} cr"
        elif kind == "sell":
            corner = f"Pays {_fmt(_sell_total(sim, s, ui.sell))} cr"
        elif kind == "vault":
            corner = f"{_fmt(cargo_kg(st.vault))}/{_fmt(VAULT_KG)} kg"
        elif kind in OWN or _berth(sim, s)[0] == "p":
            stn = _berth(sim, s)[1]
            corner = f"Pool {_fmt(stn.credits)} cr"
        elif _berth(sim, s)[0] == "w":
            corner = "Unaligned"
    return corner, info


# ---- the rows of each tab --------------------------------------------------------------


def _rows(sim, pid: int) -> list[Row]:
    st = sim.players[pid]
    s = sim.ships.get(pid)
    ui = st.ui
    if ui.panel == PanelId.CARGO:
        return _rows_cargo(sim, s)
    if ui.panel == PanelId.MISSIONS:
        return _rows_missions(sim, pid, s)
    if ui.panel == PanelId.PDA:
        return _rows_pda(sim, st)
    if ui.panel == PanelId.INTEL:
        return [Row(SCAN_FLAGS[k], cells, (), more) for k, cells, more in IN.rows(sim.intel.read(pid))]
    if ui.panel == PanelId.TRANSPORT:
        return _rows_transport(sim, pid, s)
    if ui.panel != PanelId.STATION or _berth(sim, s) is None:
        return []
    tabs = _tabs(sim, s)
    ui.tab = min(ui.tab, len(tabs) - 1)
    kind = tabs[ui.tab][0]
    return {"buy": _rows_buy, "sell": _rows_sell, "vault": _rows_vault,
            "refit": _rows_refit, "inv": _rows_station, "build": _rows_station}[kind](sim, pid, s, ui)


GAS_STEP = 10                  # kg a press adds or takes


def _step(item: int) -> int:
    return GAS_STEP if ITEMS[item].cat == ItemCat.GAS else 1


def _item_detail(it) -> str:
    if it.cat == ItemCat.GAS:
        return f"A fusion reactor runs {GA.KINDS[it.id].minutes:.0f} min on 1 kg.|10 kg a press; the tank fills first."
    if it.id == ItemId.ELECTRUM:
        return "10 kg each. For electrum, neutronium|and voidsteel plates (fabricator)."
    if it.id == ItemId.EXOTIC_PARTICLE:
        return "2 kg each. Harvested in void clouds.|Forges voidsteel plates (fabricator)."
    if it.id == ItemId.NEUTRONIUM_PLATE:
        return "115 kg each. Dense alloy plate forged|from durasteel, electrum & deuterium."
    if it.id == ItemId.VOIDSTEEL_PLATE:
        return "110 kg each. Resists temporal hits and|disrupts incoming homing projectiles."
    if it.id == ItemId.GRAV_TORPEDO:
        return f"{it.mass_kg:,} kg, explosive. A third of its|yield passes shields and armor."
    if it.id == ItemId.FREIGHT:
        return f"{it.mass_kg} kg each. A planet mission's:|not yours to sell."
    what = "explosive" if it.explosive else "not explosive"
    return f"{it.mass_kg} kg each, {what}.|Sells back at half price."


MAP_TABS = ["Sector", "Tactical", "Missions", "PDA"]
SURE = "!Give it up? Press [del] again."


def _wrap(text: str) -> str:
    """For `detail`: two lines, as wide as the screen."""
    return "|".join(textwrap.wrap(text, 39)[:2])


def _rows_invasion(sim) -> list[Row]:
    """What Command knows of the invasion: enough to see how to fight it, not how to
    end it (endgame.py)."""
    end = sim.endgame
    f, r, now = end.fleet, end.raid, end.clock()
    head = [Row(HEAD, "The invasion")]
    if end.phase == EG.COUNTDOWN_ON:
        return head + [Row(WARN, f"Something is coming||in {end._left(end.at)}", ("intel",),
                           "The outer rings will feel it first. Arm|your stations there, and fly together.")]
    if end.phase == EG.WON:
        return head + [Row(GOOD, f"Beaten. White hole||in {end._left(end.until)}" if end.until else "Beaten||",
                           ("intel",))]
    if end.phase != EG.OPEN:
        return []
    rows = head
    if r is not None:
        sx, sy = r["where"][:2]
        when = f"in {max(1, math.ceil((r['at'] - now) / 60))} min" if r["state"] == "coming" else \
            "under attack" if r["state"] == "fight" else "fallen"
        rows.append(Row(WARN, f"Raid: {r['name'][:18]}||{when}", ("raid", sx, sy),
                        f"Sector {sx},{sy}. [enter] sets a course.|" + (
                            "Destroy its guard, or it is theirs." if r["state"] == "hold" else
                            "Fight close to it: its guns help you.")))
    rows += [Row(0, f"Their fleet||{f.strength()}", ("intel",),
                 "It has an end. What you destroy is gone|until they are supplied again."),
             Row(0, f"Destroyed since their last supply||{f.lost}", ("intel",),
                 "Badly hurt ones slip away to be mended.|Finish them before they are gone."),
             Row(0, f"Next supply||in {end._left(f.next_supply)}", ("intel",),
                 "Once a day. Where does it come from?|Former enemies may know, and may help.")]
    return rows


def _rows_transport(sim, pid: int, s) -> list[Row]:
    """Ships in QTEL beam range, or (a page) what of the hold can go to one."""
    from . import transport as TR
    from .ships import PartId as _PId
    mods = s.hull.working(_PId.QTEL)
    if not mods:
        return [Row(DIM, "No working teleporter.", (), "Install a Quantum Teleporter.")]
    tech = mods[0].tech
    if (page := sim.players[pid].ui.page):
        to = sim.players.get(page[1])
        rows = [Row(0, f"{ITEMS[i].name}|{s.cargo[i]:,}|{TR.beam_cost(i, 1, tech):.0f} PU", ("beam", page[1], i),
                    f"To {to.name if to else 'nobody'}.|[enter] sends 1, [2nd] 10.") for i in TR.sendable(s)]
        return rows or [Row(DIM, "Nothing in the hold to send.", ())]
    rows = []
    for other_pid, other in sim.ships.items():
        if not TR.reaches(sim, s, other, tech):
            continue
        dist_km = sim.dist(s, other) / 1000.0
        shields_up = bool(other.facets)
        name = sim.players[other_pid].name if other_pid in sim.players else other.name
        state = "shielded" if shields_up else ("ACTIVE" if s.active_intrusion
                                                and s.active_intrusion.get("target") == other_pid
                                                else "open")
        flag = P.PANEL_ROW_WARN if shields_up else 0
        rows.append(Row(flag, f"{name[:20]}|{dist_km:.1f} km|{state}",
                        ("transport", other_pid), f"Range {dist_km:.1f} km  {'shields up' if shields_up else 'shields down'}"))
    if not rows:
        return [Row(DIM, "No ships in range.", (), f"Beam range: {tech.range_m / 1000:.0f} km.")]
    return rows


def _rows_pda(sim, st) -> list[Row]:
    """The pilot's intel, the newest first; what it says is below the list."""
    rows = [Row(0, "|".join(CU.title(sim, c)), (), CU.read(sim, c)) for c in reversed(st.clues[-CU.MOST:])]
    return rows or [Row(DIM, "Nothing yet.", (), "Some planet missions pay in intel. Look|for Intel instead of the credits.")]


def _rows_supernovae(sim) -> list[Row]:
    """Active late-stage stars and incoming supernova fragments (supernova.py)."""
    from . import supernova as SNV
    nv = sim.novae
    now = nv.clock()
    frags = nv.active_fragments()
    stars = nv.active_stars()
    if not frags and not stars:
        return []
    rows = [Row(HEAD, "Supernova alerts")]
    for f in frags:
        mat = SNV.MATERIALS[f["material"]]
        hp_pct = max(1, int(round(100.0 * f["hp"] / max(1.0, f["max_hp"]))))
        eta = SNV.format_eta(f["impact_at"] - now)
        rows.append(Row(WARN, f"{f['target_name'][:16]}|{hp_pct}%|{eta}", ("frag", f["id"]),
                        f"Sec {f['tx']},{f['ty']} {mat.name} {f['pool']:,}cr|{mat.hint}"))
    for r in stars:
        eta = SNV.format_eta(r["explode_at"] - now)
        rows.append(Row(WARN, f"{r['name'][:16]}|{r['sx']},{r['sy']}|{eta}", ("star", r["sx"], r["sy"]),
                        f"Sector {r['sx']},{r['sy']} unstable star.|[enter] sets a course."))
    return rows


def _rows_missions(sim, pid: int, s) -> list[Row]:
    from .sim import body_name, patrol_pay
    st = sim.players[pid]
    er = sim.errands
    rows = [*_rows_invasion(sim), *_rows_supernovae(sim), Row(HEAD, "Patrol, from the Waypoint")]
    m = st.mission
    if m is None:
        rows.append(Row(DIM, "New orders soon.", ()))
    else:
        info = sim.galaxy.sector(*m.sector)
        g = next((g for g in info.garrisons if g.body == m.body), None)
        pay = patrol_pay(sim.patrol_rate(g) * m.required, *m.sector)
        rows.append(Row(0, f"Destroy {m.required} at {body_name(info, m.body)[:14]}|{m.progress}/{m.required}|{pay:,} cr",
                        ("patrol",), f"Sector {m.sector[0]},{m.sector[1]}.|[enter] sets a course there."))
    rows.append(Row(HEAD, "Planet mission"))
    e = st.errand
    if e is None:
        rows.append(Row(DIM, "None. Take one below.", ()))
    else:
        left = f"{int(e.left) // 60}:{int(e.left) % 60:02d}" if e.limit else er.rating(e)
        rows.append(Row(GOOD, f"{ER.KINDS[e.kind].title}|{left}|{er.reward(st, e)}", ("errand",), _wrap(er.says(e))))
        rows.append(Row(DIM, er.progress(e, pid)[:P.PANEL_CELL], ("errand",), _wrap(er.says(e))))
    i = er.orbiting(s)
    if i is not None:
        info = sim.galaxy.sector(s.sx, s.sy)
        rows.append(Row(HEAD, f"{body_name(info, i)} has today"))
        jobs = er.open_offers(st, s.sx, s.sy, i)
        rows += [Row(0, f"{ER.KINDS[o.kind].title}|{er.rating(o)}|{er.reward(st, o)}", ("take", o), _wrap(er.says(o, s)))
                 for o in jobs]
        if not jobs:
            rows.append(Row(DIM, "Nothing more. Ask again tomorrow.", ()))
        return rows
    info = sim.galaxy.sector(s.sx, s.sy)
    where = sim.where(s.sx, s.sy)
    there = sorted(((k, n) for k in ER.givers(info) if (n := len(er.open_offers(st, s.sx, s.sy, k)))),
                   key=lambda x: ((where[x[0]][0] - s.pos[0]) ** 2 + (where[x[0]][1] - s.pos[1]) ** 2))
    rows.append(Row(HEAD, "Planets with work, nearest first"))
    rows += [Row(0, f"{body_name(info, k)}||{n} job{'' if n == 1 else 's'}", ("goto", k),
                 "[enter] sets a course. Orbit it ([y=])|to see what they need.") for k, n in there]
    if not there:
        rows.append(Row(DIM, "None in this sector today.", ()))
    return rows


def _act_transport(sim, pid: int, s, ui: UiState, row: Row, key: int) -> str:
    """[2nd] on a ship breaks into it, [alpha] opens the hold to send a pilot
    something; there [enter] and [2nd] send."""
    from . import transport as TR
    if not row.act:
        return ""
    if row.act[0] == "beam":
        if key not in (PanelKey.ENTER, PanelKey.SECOND):
            return ""
        _, to, item = row.act
        n, why = TR.beam_cargo(sim, pid, to, item, 10 if key == PanelKey.SECOND else 1)
        return f"!{why}" if why else f"Sent {amount(item, n)}."
    target_pid: int = row.act[1]
    if key == PanelKey.SECOND:
        err = TR.begin_intrusion(sim, pid, target_pid)
        return f"!{err}" if err else "Intrusion started."
    if key == PanelKey.ALPHA:
        if target_pid in sim.players:
            _open(sim, pid, ui, ("beam", target_pid))
            return ""
        err = TR.pacify(sim, pid, target_pid)
        return f"!{err}" if err else "Diplomacy: ceasefire offered."
    return ""


def _act_missions(sim, pid: int, ui: UiState, row: Row, key: int) -> str:
    st, s = sim.players[pid], sim.ships.get(pid)
    what = row.act[0]
    if key == PanelKey.DEL and what == "errand":
        if not ui.sure:
            ui.sure = True
            return SURE
        ui.sure = False
        return sim.errands.give_up(pid)
    ui.sure = False
    if key != PanelKey.ENTER:
        return ""
    if s.destroyed:
        return "!Not without a ship."
    if what == "take":
        note = sim.errands.take(pid, row.act[1])
        if st.errand is not None and not note.startswith("!"):
            ui.sel = next(i for i, r in enumerate(_rows_missions(sim, pid, s)) if r.act == ("errand",))
        return note
    if what == "errand":
        return sim.errands.course(pid) if st.errand is not None else ""
    if what == "raid":
        return "Course set." if sim.set_course(pid, row.act[1], row.act[2], 0xFF) else "!Course refused."
    if what == "star":
        return "Course set." if sim.set_course(pid, row.act[1], row.act[2], 0xFF) else "!Course refused."
    if what == "frag":
        sh = sim.novae.fragment_ship(row.act[1])
        if sh is None or sh.destroyed:
            return "!Fragment gone."
        sim.seek(s, sh, 2000.0)
        return "Course set: intercepting fragment."
    if what == "goto":
        return "Course set." if sim.set_course(pid, s.sx, s.sy, row.act[1]) else "!Course refused."
    if what == "patrol" and st.mission is not None:
        return "Course set." if sim.set_course(pid, *st.mission.sector, st.mission.body) else "!Course refused."
    return ""


def _rows_cargo(sim, s) -> list[Row]:
    rows = []
    for it in ORDERED_ITEMS:
        n = s.cargo.get(it.id, 0)
        if n > 0:
            rows.append(Row(0, f"{it.name}|{n}|{_fmt(n * it.mass_kg)}", (), _item_detail(it)))
    if not rows:
        rows.append(Row(DIM, "The hold is empty.", ()))
    p = sim.players[s.id]
    if p.blueprints:
        rows.append(Row(HEAD, "Blueprints aboard"))
        rows += [Row(0, print_name(k), (), "Yours alone: unlock it at a Waypoint or|"
                                           "your own station. Lost if the ship is."
                     if k in PERSONAL else "Hand it in at a Waypoint or your own|"
                                           "station. Lost if the ship is.")
                 for k in sorted(p.blueprints)]
    rows.append(Row(HEAD, "Your points"))
    rows += [Row(0, f"{k.capitalize()}|{p.points[k]}|", (), POINT_HELP[k]) for k in POINTS]
    return rows


def _cart_total(sim, s, cart: dict) -> tuple[int, int]:
    cr = kg = 0
    st = sim.players[s.id]
    for (kind, k), n in cart.items():
        if kind == "item":
            cr += AD.item_price(st, ITEMS[k]) * n
            kg += ITEMS[k].mass_kg * n
        else:
            cr += AD.part_price(st, k) * n
    return cr, kg


def _sell_total(sim, s, cart: dict) -> int:
    from .ships import SELL_RATE
    out = 0
    for (kind, k), n in cart.items():
        out += int((ITEMS[k].price if kind == "item" else PARTS[k].cost) * SELL_RATE) * n
    return out


def _rows_buy(sim, pid, s, ui) -> list[Row]:
    st = sim.players[pid]
    rows: list[Row] = []
    cat = None
    base = _berth(sim, s)[0] == "p"              # (a starbase sells only what is new out there)
    for it in ORDERED_ITEMS:
        if not AD.sold(st, it) or base and it.stocked:
            continue
        if it.cat != cat:
            cat = it.cat
            rows.append(Row(HEAD, CAT_NAMES.get(cat, "Items")))
        n = ui.cart.get(("item", it.id), 0)
        rows.append(Row(GOOD if n else 0,
                        f"{it.name}|{_fmt(AD.item_price(st, it))}|{s.cargo.get(it.id, 0)}|{n or ''}",
                        ("item", it.id), _item_detail(it)))
    if base:
        return rows
    rows.append(Row(HEAD, "Modules (fitted on the spot)"))
    for part in STATION_MODULES:
        pt = PARTS[part]
        n = ui.cart.get(("mod", part), 0)
        rows.append(Row(GOOD if n else 0,
                        f"{pt.name}|{_fmt(AD.part_price(st, part))}|{s.design.count(part)}|{n or ''}",
                        ("mod", part), f"{pt.blurb}|{pt.mass} t, into a free slot."))
    rows.append(Row(HEAD, "Services"))
    booked = st.practice is not None
    rows.append(Row(GOOD if booked else 0,
                    f"Practice drone|free|{'booked' if booked else ''}|",
                    ("practice",), "A drone to fight once clear of the|station. [enter] books or cancels it."))
    return rows


def _rows_sell(sim, pid, s, ui) -> list[Row]:
    from .ships import SELL_RATE
    rows: list[Row] = []
    cat = None
    for it in ORDERED_ITEMS:
        have = s.cargo.get(it.id, 0)
        if have <= 0 or it.id == ItemId.FREIGHT:           # (somebody else's)
            continue
        if it.cat != cat:
            cat = it.cat
            rows.append(Row(HEAD, CAT_NAMES.get(cat, "Items")))
        n = ui.sell.get(("item", it.id), 0)
        rows.append(Row(WARN if n else 0,
                        f"{it.name}|{_fmt(int(it.price * SELL_RATE))}|{have}|{n or ''}",
                        ("item", it.id), _item_detail(it)))
    mods = [p for p in STATION_MODULES if s.design.count(p)]
    if mods:
        rows.append(Row(HEAD, "Modules fitted"))
    for part in mods:
        pt = PARTS[part]
        n = ui.sell.get(("mod", part), 0)
        rows.append(Row(WARN if n else 0,
                        f"{pt.name}|{_fmt(int(pt.cost * SELL_RATE))}|{s.design.count(part)}|"
                        f"{n or ''}", ("mod", part), f"{pt.blurb}|Taken out of its slot."))
    if not rows:
        rows.append(Row(DIM, "Nothing aboard to sell."))
    return rows


def _rows_vault(sim, pid, s, ui) -> list[Row]:
    st = sim.players[pid]
    rows = []
    for it in ORDERED_ITEMS:
        have, kept = s.cargo.get(it.id, 0), st.vault.get(it.id, 0)
        if have <= 0 and kept <= 0 or it.id == ItemId.FREIGHT:
            continue
        m = ui.moves.get(it.id, 0)
        rows.append(Row(GOOD if m else 0, f"{it.name}|{have}|{kept}|{f'{m:+}' if m else ''}", ("vault", it.id),
                        f"{it.mass_kg} kg each. Reach your vault at any|Waypoint, and at bases you own."))
    return rows or [Row(DIM, "Nothing aboard or in your vault.")]


def _held(stn, item: int) -> int:
    """How many the station has (its steel is counted apart)."""
    return stn.steel if item == ItemId.STEEL else stn.stock.get(item, 0)


def _rows_inventory(sim, st, s, ui, stn) -> list[Row]:
    """What is kept in the station itself, beside what is in the hold, and its pool."""
    owner = stn.owned_by(st.name)
    rows = [Row(HEAD, "Inventory|Ship|Here|Move")]
    for it in ORDERED_ITEMS:
        have, n = s.cargo.get(it.id, 0), _held(stn, it.id)
        if have <= 0 and n <= 0 or it.id == ItemId.FREIGHT:
            continue
        k = ui.take.get(it.id, 0)
        if it.id == ItemId.STEEL:
            text = "Slots and modules are built from it." if owner else "Only the owner takes steel out."
        elif price := stn.price_for(st.name, it.id):
            text = f"{_fmt(price)} cr each (Waypoint: {_fmt(it.price)})."
        else:
            text = "Free for you, the owner."
        rows.append(Row(GOOD if k else 0, f"{it.name}|{have}|{n}|{f'{-k:+}' if k else ''}", ("take", it.id),
                        f"[+] put in, [-] take out; [enter].|{text}"))
    rows.append(Row(GOOD if ui.give_cr else 0, f"Give credits|pool {_fmt(stn.credits)}||"
                    f"{f'+{_fmt(ui.give_cr)}' if ui.give_cr else ''}", ("give_cr",),
                    f"[+][-] {_fmt(GIVE_STEP)} cr, [enter] gives.|"
                    "The pool pays for slots and modules."))
    if not owner:
        rows.append(Row(DIM, f"Your pool share|{stn.share(st.name):.0%}", ("share",),
                        "Of all ever given to it. The more you|give, the less you pay for its goods."))
    rows.append(Row(DIM, f"In use|||{_fmt(stn.kept_kg())}/{_fmt(SN.stock_capacity(sim, stn))} kg", (),
                    "Plates count until they are built in.|Cargo holds fitted here add room."))
    return rows


def _rows_supply(sim, st, stn, ui) -> list[Row]:
    """The daily supply run: its budget, and what it buys and sells."""
    owner = stn.owned_by(st.name)
    budget = stn.budget if ui.budget is None else ui.budget
    pend = ui.budget is not None and ui.budget != stn.budget
    rows = []
    if owner:
        rows.append(Row(GOOD if pend else 0, f"Daily supply|{'set?' if pend else ''}|{_fmt(budget)} cr", ("budget",),
                        f"[+][-] {_fmt(SN.SUPPLY_STEP)} cr, [enter] sets it.|"
                        "The pool buys rounds once a day."))
        k, have_pt = sim.book.deals_of(st.name), st.points["diplomacy"] > 0
        top = k >= SN.SUPPLY_DEALS
        rows.append(Row(DIM if top or not have_pt else GOOD,
                        f"Supply discount|{k}/{SN.SUPPLY_DEALS}|{SN.SUPPLY_OFF * k:.0%}", ("deal",),
                        ("As low as prices go," if top else
                         f"[enter]: 1 diplomacy point, {SN.SUPPLY_OFF:.0%} off" if have_pt else
                         f"1 diplomacy point takes {SN.SUPPLY_OFF:.0%} off")
                        + "|for good, at every station you own."))
    else:
        rows.append(Row(DIM, f"Daily supply||{_fmt(stn.budget)} cr", ("budget",),
                        "The owner sets what the pool spends|on rounds each day."))
    if (stn.budget or stn.selling()) and stn.restock_at:
        h = max(0.0, stn.restock_at - sim.book.now()) / 3600
        rows.append(Row(DIM, f"Next run in {h:.0f} h" if h >= 1 else "Next run within the hour"))
    if not owner:
        return rows
    rows.append(Row(HEAD, "Supply list|Have|Keep"))
    for it in [*SN.SUPPLY_ITEMS, *sorted({i for i, n in stn.stock.items() if n > 0 and i not in SN.SUPPLY_ITEMS}
                                         | {i for i in stn.selling() if i not in SN.SUPPLY_ITEMS})]:
        what, keep = stn.order(it)
        text = {SN.BUY: "The daily supply buys it.|[enter] changes it. [+][-] how many.",
                SN.HOLD: "Neither bought nor sold.|[enter] changes it.",
                SN.SELL: f"The next run sells all, {SN.BUYBACK:.0%} of cost.|[enter] changes it."}[what]
        rows.append(Row(GOOD if what == SN.BUY else WARN if what == SN.SELL else DIM,
                        f"{SN.ORDER_NAMES[what]}: {ITEMS[it].name}|{stn.stock.get(it, 0)}|"
                        f"{(keep or 'any') if what == SN.BUY else ''}", ("order", it), text))
    return rows


def _rows_refit(sim, pid, s, ui) -> list[Row]:
    rows = [Row(0, "Refit in the shipyard", ("refit",),
                "Change the frame and the parts; parts|that stay keep their alloy and levels."),
            Row(DIM, "Docked ships are repaired as they wait.")]
    p = sim.players[pid]
    if not p.blueprints:
        return rows + _rows_advanced(sim, p, s)
    where = sim._blueprint_place(s)
    rows.append(Row(HEAD, "Blueprints aboard"))
    for k in sorted(p.blueprints):
        name = print_name(k)
        if where and k in PERSONAL and k not in p.unlocked:
            rows.append(Row(GOOD, f"{name}|unlock", ("blueprint", k),
                            "[enter]: you alone can buy it then.|It came with your ship: never shared."))
        elif k in PERSONAL:
            rows.append(Row(DIM, f"{name}|{'yours already' if where else ''}", (),
                            "Unlock it at a Waypoint or your own|station. Nobody else can use it."))
        elif where == "share":
            rows.append(Row(GOOD, f"{name}|share: +{_fmt(BLUEPRINT_PAY)} cr", ("blueprint", k),
                            ("[enter]: every starbase can fit it then.|" if k in BASE_PARTS else
                             "[enter]: every pilot can buy it then.|") +
                            "Pays you, and 1 diplomacy point."))
        elif where == "own" and k not in p.unlocked:
            rows.append(Row(GOOD, f"{name}|unlock", ("blueprint", k),
                            ("[enter]: only yours can fit it. (Shared|" if k in BASE_PARTS else
                             "[enter]: you alone can buy it. (Shared|") +
                            f"at a Waypoint it pays {_fmt(BLUEPRINT_PAY)} cr.)"))
        else:
            rows.append(Row(DIM, f"{name}|{'yours already' if where else ''}", (),
                            f"Shared at a Waypoint it pays|{_fmt(BLUEPRINT_PAY)} cr "
                            "and 1 diplomacy point."))
    return rows + _rows_advanced(sim, p, s)


def _rows_advanced(sim, p, s) -> list[Row]:
    """Advanced Defense and Combat: what the pilot has and the next rank."""
    ring = max(p.reach, AD.ring_of(s.sx, s.sy))
    rows = [Row(HEAD, "Advanced training")]
    for b in AD.BRANCHES.values():
        rank = p.advanced.get(b.key, 0)
        if rank >= len(AD.COSTS):
            rows.append(Row(DIM, f"{b.name} {AD.ROMAN[rank]}|learned"))
            continue
        why = AD.blocked(p, b.key, ring)
        cost = f"{AD.COSTS[rank]} {b.points}"
        rows.append(Row(DIM if why else GOOD, f"{b.name} {AD.ROMAN[rank + 1]}|{cost}",
                        ("advanced", b.key),
                        (why or f"[enter] spends {cost} points.")
                        + f"|+{AD.LEVELS_PER_RANK} levels, {AD.DISCOUNT:.0%} off {b.helps}."))
    if p.name.lower() in sim.book.advanced:
        rows.append(Row(DIM, "Advanced starbases|learned"))
    else:
        why = SN.advanced_problem(sim, s.id)
        rows.append(Row(DIM if why else GOOD, f"Advanced starbases|{_fmt(SN.ADVANCED_COST)} cr", ("advanced_bases",),
                        (why or "[enter] buys it, for good.")
                        + f"|Yours: combat x{SN.ADVANCED_POWER:g}, {SN.ADVANCED_SLOTS} more slots."))
    return rows


def _rows_fab(stn, i: int, owner: bool, ship=None, module_k: int | None = None) -> list[Row]:
    """What a fabricator is set to make, and how it is getting on.
    Shows one block of rows per active work slot (1-3 depending on the upgrade).
    i: fab index into stn.fabs; module_k: module slot index for stn.site() (same as i when omitted)."""
    from . import fabricator as _FB
    f = stn.fabs[i]
    # determine how many slots are active from the tech level
    site_k = module_k if module_k is not None else i
    m = ship.hull.module_at(*stn.site(site_k)) if ship is not None else None
    n_slots = m.tech.slots if m is not None and hasattr(m.tech, "slots") else 1

    def _slot_rows(slot: dict, j: int) -> list[Row]:
        item = slot["make"]
        takes = " + ".join(f"{n} {ITEMS[k].name.lower().removesuffix(' plate')}"
                           for k, n in _FB.RECIPES[item].needs.items()) if item else ""
        n = _FB.RECIPES[item].makes if item else 0
        how = f"Takes {takes}{f' for {n}' if n > 1 else ''}." if item else "It works from the inventory's steel."
        label = f"Slot {j + 1} makes" if n_slots > 1 else "Makes"
        status = _FB.says_slot(slot) if j > 0 else _FB.says(f)
        return [Row(GOOD if item else 0, f"{label}||{ITEMS[item].name if item else 'nothing'}", ("make", i, j),
                    ("[+][-] what it makes.|" if owner else "The owner sets it.|") + how),
                Row(0, f"Keep in stock|{stn.stock.get(item, 0) if item else ''}|{slot['keep']}",
                    ("keep", i, j), f"[+][-] {_FB.KEEP_STEP}: it stops when the|inventory has that many."),
                Row(DIM, status, ("fab", i, j), "The inventory feeds it, and what it|makes goes in there.")]

    rows = _slot_rows(f, 0)
    for j, e in enumerate(f.get("extra", [])[:n_slots - 1], start=1):
        rows += [Row(HEAD, ""), *_slot_rows(e, j)]
    return rows


def _rows_station(sim, pid, s, ui) -> list[Row]:
    """Base Inv and Base Build, or the page open on one of them."""
    st = sim.players[pid]
    stn = _berth(sim, s)[1]
    if ui.page[:1] == ("module",) and not _module_there(stn, ui.page):
        _leave(ui)                               # (another member took it off)
    if ui.page:
        if ui.page[0] == "module":
            return _rows_module(sim, pid, s, stn, ui.page[1])
        return _rows_supply(sim, st, stn, ui) if ui.page[0] == "supply" else _rows_add(sim, pid, stn, ui.page[1])
    owner = stn.owned_by(st.name)
    return (_rows_inv if _tabs(sim, s)[ui.tab][0] == "inv" else _rows_build)(sim, st, s, ui, stn, owner)


def _rows_inv(sim, st, s, ui, stn, owner: bool) -> list[Row]:
    rows = [Row(TEXT if owner else 0, f"Name: {stn.name}", ("rename",) if owner else ("name",),
                "[enter], type a name (at most 12),|then [enter]." if owner else f"{stn.owner}'s station."),
            Row(HEAD, ""), *_rows_inventory(sim, st, s, ui, stn)]
    rows.append(Row(0, f"Supply orders|||{_fmt(stn.budget)} cr/day", ("page", "supply"),
                    "[enter]: what the pool buys and sells|for the inventory, once a day."))
    rows += [Row(HEAD, ""), Row(HEAD, f"Members {len(stn.members)}/{SN.MAX_MEMBERS}")]
    for k, name in enumerate(stn.members):
        rows.append(Row(0, name, ("member", k), "[del] removes them." if owner else ""))
    if owner:
        rows.append(Row(TEXT, "Add a member...", ("add_member",),
                        "[enter], type their callsign, [enter].|Members dock, refit, "
                        "give and upgrade."))
    return rows


def _rows_build(sim, st, s, ui, stn, owner: bool) -> list[Row]:
    rows = [Row(0, "Build in the shipyard", ("yard",),
                "[enter]: as a ship's refit, section by|section. Add, swap and move modules."),
            Row(HEAD, ""), Row(HEAD, f"Modules {len(stn.modules)}/{stn.slots}")]
    ship = sim.ships.get(stn.ship)
    free, places = stn.slots - len(stn.modules), stn.places()
    for sec, name in enumerate(SECTION_NAMES):
        here = sorted((SN.SITES[place][1], k) for k, place in enumerate(places) if SN.SITES[place][0] == sec)
        room = len(stn.free_places(sec))
        rows.append(Row(HEAD, f"{name.capitalize()}||{len(here)} of {len(here) + room}"))
        for _, k in here:
            part, m = stn.modules[k][0], _module(ship, stn, k)
            hp = f"{round(100 * m.hp / m.max_hp)}%" if m is not None and m.max_hp else ""
            rows.append(Row(0, f"{PARTS[part].name}|{hp}||{ALLOYS[stn.module_alloy(k)].name}", ("module", k, part),
                            f"{PARTS[part].blurb}|[stat] upgrades it." + (" [del] detaches it." if owner else "")))
        if room:
            rows.append(Row(0 if free > 0 else DIM, f"Add a module...|{'' if free > 0 else 'no open slot'}",
                            ("page", "add", sec), f"[enter]: what there is to fit in the|{name.lower()} section, and what it costs."))
    rows.append(Row(HEAD, ""))
    most = sim.book.most_slots(stn)
    if stn.slots < most:
        cr, steel = stn.slot_price()
        rows.append(Row(0, f"Open a slot|{stn.slots}/{most}||{_fmt(cr)}+{steel}st", ("slot",),
                        f"[enter]: one more module slot for|{_fmt(cr)} cr and {steel} steel plates."))
    if owner and not stn.faction:
        rows.append(Row(HEAD, ""))
        rows.append(Row(HEAD, "Frame structure||built of"))
        rows.append(Row(DIM, f"Frame||{ALLOYS[stn.frame_alloy].name}"))
        better = [(a, spec) for a, spec in ALLOYS.items() if a > stn.frame_alloy]
        if better:
            rows.append(Row(HEAD, "Rebuild frame in|Plates|In hold"))
        for a, spec in better:
            n, have = SN.FRAME_REBUILD_PLATES, s.cargo.get(spec.item, 0)
            rows.append(Row(GOOD if have >= n else 0, f"{spec.name}|{n}|{have}", ("rebuild_frame", a),
                            f"[enter]: rebuild in {spec.name.lower()}.|"
                            f"{n} {spec.name.lower()} plates from your hold."))
        rows.append(Row(DIM, f"Control bridge||{ALLOYS[stn.bridge_alloy].name}"))
        better = [(a, spec) for a, spec in ALLOYS.items() if a > stn.bridge_alloy]
        if better:
            rows.append(Row(HEAD, "Rebuild bridge in|Plates|In hold"))
        for a, spec in better:
            n, have = build_plates(PartId.BRIDGE), s.cargo.get(spec.item, 0)
            rows.append(Row(GOOD if have >= n else 0, f"{spec.name}|{n}|{have}", ("rebuild_bridge", a),
                            f"[enter]: rebuild in {spec.name.lower()}.|"
                            f"{n} {spec.name.lower()} plates from your hold."))
    if stn.opened:
        rows += [Row(HEAD, ""), Row(HEAD, "Self-tests")]
        rows.append(Row(0, "Test defenses, AI waves", ("test",),
                        "[enter]: waves of ships attack it.|You watch. All damage is undone after."))
        rows.append(Row(0, "Test defenses, self", ("test_self",),
                        "[enter]: you attack it, in your ship.|All is undone after: ship, hold, base."))
    return rows


def _module(ship, stn, k: int):
    """The k-th module as it stands in the station's hull, None if it is not in one."""
    return ship.hull.module_at(*stn.site(k)) if ship is not None else None


def _module_there(stn, page: tuple) -> bool:
    return page[1] < len(stn.modules) and stn.modules[page[1]][0] == page[2]


def _rows_module(sim, pid, s, stn, k: int) -> list[Row]:
    """A module's page ([stat]), as the ship's parts have one: its condition, its
    upgrades, better alloys, a fabricator's orders, and its numbers."""
    st = sim.players[pid]
    owner = stn.owned_by(st.name)
    part, levels = stn.modules[k][0], stn.modules[k][1]
    alloy, ship = stn.module_alloy(k), sim.ships.get(stn.ship)
    m = _module(ship, stn, k)
    rows = []
    if m is not None and m.max_hp:
        rows.append(Row(DIM, f"Health|{round(100 * m.hp / m.max_hp)}%|{round(m.hp)}/{round(m.max_hp)} HP"))
    rows.append(Row(DIM, f"Section||{SECTION_NAMES[stn.site(k)[0]].lower()}"))
    rows.append(Row(DIM, f"Built of||{ALLOYS[alloy].name}"))
    stats = SN.upgrades_of(part)
    if stats:
        rows.append(Row(HEAD, "Upgrades|Level|Cost"))
    for stat in stats:
        lvl, top = levels.get(stat, 0), AD.top(st, part, stat, base=True)
        cost = "top" if lvl >= top else _fmt(AD.upgrade_price(st, part, stat, lvl + 1))
        rows.append(Row(GOOD if lvl else 0, f"{STATS[stat].name}|{lvl}/{top}|{cost}", ("stat", k, stat),
                        "[+] upgrades it from the pool." + ("|[-] takes a level off (half back)." if owner else "")))
    better = [(a, spec) for a, spec in ALLOYS.items() if a > alloy] if owner and not stn.faction else []
    if better:
        rows.append(Row(HEAD, "Rebuild in|Plates|In hold"))
    for a, spec in better:
        n, have = build_plates(part), s.cargo.get(spec.item, 0)
        rows.append(Row(GOOD if have >= n else 0, f"{spec.name}|{n}|{have}", ("rebuild", k, a),
                        f"[enter]: rebuild in {spec.name.lower()}.|"
                        f"{n} {spec.name.lower()} plates from your hold."))
    if part in GENERATORS and owner and not stn.faction:
        rows.append(Row(HEAD, f"Replace with|{_fmt(stn.refund(k))} cr back|"))
        for p in fits(sim, pid):
            if p in GENERATORS and p != part:
                cr, steel = SN.module_price(p)
                rows.append(Row(0, f"{PARTS[p].name}||{_fmt(cr)}+{steel}st", ("swap", k, p),
                                f"{PARTS[p].blurb}|[enter] swaps it in the same slot."))
    if part == PartId.FABRICATOR:
        rows += [Row(HEAD, "Orders|Have|Set to"), *_rows_fab(stn, stn.fab_index(k), owner, ship, k)]
    tech = ship.design.tech_at(*stn.site(k), ship.hull.gains) if m is not None else PARTS[part].tech.upgraded(levels)
    power = PARTS[part].power
    rows.append(Row(HEAD, "Numbers"))
    return rows + [Row(DIM, f"{label}||{value}"[:P.PANEL_CELL]) for label, value in
                   [("Mass", f"{PARTS[part].mass} t"), ("Power", f"{power:+.1f} PU/s" if power else "none"),
                    *tech.lines(), *HV.now(sim, ship, tech)]]


def fits(sim, pid) -> list[int]:
    """The parts this pilot may fit on a station."""
    return [p for p in SN.STATION_PARTS
            if buildable(p, sim.builds(pid)) and OUTER_PARTS.get(p, 0) <= sim.players[pid].reach]


def _rows_add(sim, pid, stn, sec: int) -> list[Row]:
    """The modules there are to fit in section `sec`."""
    free = stn.slots - len(stn.modules)
    rows = [Row(HEAD, f"Free slots: {free}|pool {_fmt(stn.credits)} cr|{stn.steel} steel")]
    for part in fits(sim, pid):
        cr, steel = SN.module_price(part)
        rows.append(Row(0 if free > 0 else DIM, f"{PARTS[part].name}||{_fmt(cr)}+{steel}st", ("fit", part, sec),
                        f"{PARTS[part].blurb}|[enter] fits it: {_fmt(cr)} cr, {steel} steel."))
    return rows


# ---- the keys ---------------------------------------------------------------------------


def _act(sim, pid: int, ui: UiState, row: Row, key: int, text: str) -> str:
    s = sim.ships.get(pid)
    st = sim.players[pid]
    if ui.panel in (PanelId.CARGO, PanelId.INTEL, PanelId.PDA):
        return ""
    if ui.panel == PanelId.TRANSPORT:
        return _act_transport(sim, pid, s, ui, row, key)
    if ui.panel == PanelId.MISSIONS:
        return _act_missions(sim, pid, ui, row, key) if row.act else ""
    kind = _tabs(sim, s)[ui.tab][0]
    if kind == "buy":
        return _keys_buy(sim, pid, s, st, ui, row, key)
    if kind == "sell":
        return _keys_sell(sim, pid, s, ui, row, key)
    if kind == "vault":
        return _keys_vault(sim, s, st, ui, row, key)
    if kind == "refit" and row.act[:1] == ("blueprint",):
        return sim.redeem_blueprint(pid, row.act[1]) if key == PanelKey.ENTER else ""
    if kind == "refit" and row.act == ("advanced_bases",):
        return SN.buy_advanced(sim, pid) if key == PanelKey.ENTER else ""
    if kind == "refit" and row.act[:1] == ("advanced",):
        return AD.unlock(sim, pid, row.act[1]) if key == PanelKey.ENTER else ""
    if kind in OWN and row.act[:1] in (("take",), ("budget",), ("deal",), ("order",)):
        return _keys_stock(sim, pid, s, st, ui, row, key)
    if kind in OWN:
        return _keys_station(sim, pid, s, st, ui, row, key, text)
    return ""


def _keys_buy(sim, pid, s, st, ui, row, key) -> str:
    if key == PanelKey.DEL:
        ui.cart.clear()
        return "Cart emptied."
    if row.act == ("practice",):
        if key != PanelKey.ENTER:
            return ""
        return sim.trade(pid, PRACTICE_ITEM, -1 if st.practice is not None else 1).text
    if key in (PanelKey.ADD, PanelKey.SUB) and row.act:
        n = ui.cart.get(row.act, 0)
        if key == PanelKey.SUB:
            n -= _step(row.act[1]) if row.act[0] == "item" else 1
            if n > 0:
                ui.cart[row.act] = n
            else:
                ui.cart.pop(row.act, None)
            return ""
        cr, kg = _cart_total(sim, s, ui.cart)
        kind, k = row.act
        price = AD.item_price(st, ITEMS[k]) if kind == "item" else AD.part_price(st, k)
        if cr + price > st.credits:
            return "!Not enough credits for more."
        more = 1
        if kind == "item":
            gas = sum(cn for (ck, ci), cn in ui.cart.items()
                      if ck == "item" and ITEMS[ci].cat == ItemCat.GAS)
            tank = int(GA.room(s) + 1e-6)              # gas goes there first
            room = sim.hold_capacity(s) - cargo_kg(s.cargo) - (kg - min(gas, tank))
            if ITEMS[k].cat == ItemCat.GAS:
                room += max(0, tank - gas)
            more = min(_step(k), room // ITEMS[k].mass_kg, (st.credits - cr) // price)
            if more <= 0:
                return "!No more room in the hold."
        if kind == "mod":
            d = s.design
            for (ck, cp), cn in ui.cart.items():
                for _ in range(cn if ck == "mod" else 0):
                    d = fit_module(d, cp) if d is not None else None
            if d is None or fit_module(d, k) is None:
                return "!No free slot for another."
        ui.cart[row.act] = n + more
        return ""
    if key == PanelKey.ENTER:
        if not ui.cart:
            return "!The cart is empty: [+] adds."
        out = []
        for (kind, k), n in list(ui.cart.items()):
            if kind == "item":
                out.append(sim.trade(pid, k, n).text)
            else:
                for _ in range(n):
                    out.append(sim.trade(pid, MODULE_ITEM | k, 1).text)
        ui.cart.clear()
        return out[-1] if len(out) == 1 else f"Bought {len(out)} lines. Credits {_fmt(st.credits)}."
    return ""


def _keys_sell(sim, pid, s, ui, row, key) -> str:
    if key == PanelKey.DEL:
        ui.sell.clear()
        return "Cart emptied."
    if key in (PanelKey.ADD, PanelKey.SUB) and row.act:
        kind, k = row.act
        have = s.cargo.get(k, 0) if kind == "item" else s.design.count(k)
        n = ui.sell.get(row.act, 0)
        by = _step(k) if kind == "item" else 1
        n = min(have, n + by) if key == PanelKey.ADD else max(0, n - by)
        if n:
            ui.sell[row.act] = n
        else:
            ui.sell.pop(row.act, None)
        return ""
    if key == PanelKey.ENTER:
        if not ui.sell:
            return "!Nothing to sell: [+] adds."
        out = []
        for (kind, k), n in list(ui.sell.items()):
            if kind == "item":
                out.append(sim.trade(pid, k, -n).text)
            else:
                for _ in range(n):
                    out.append(sim.trade(pid, MODULE_ITEM | k, -1).text)
        ui.sell.clear()
        return out[-1] if len(out) == 1 else f"Sold {len(out)} lines."
    return ""


def _keys_vault(sim, s, st, ui, row, key) -> str:
    if key == PanelKey.DEL:
        ui.moves.clear()
        return "Moves cleared."
    if not row.act:
        return ""
    item = row.act[1]
    if key in (PanelKey.ADD, PanelKey.SUB):
        m = ui.moves.get(item, 0) + (_step(item) if key == PanelKey.ADD else -_step(item))
        m = max(-st.vault.get(item, 0), min(s.cargo.get(item, 0), m))
        if m:
            ui.moves[item] = m
        else:
            ui.moves.pop(item, None)
        return ""
    if key != PanelKey.ENTER:
        return ""
    if not ui.moves:
        return "!Nothing to move: [+] / [-] first."
    left, done = dict(ui.moves), 0
    ui.moves.clear()
    # what goes in makes room in the hold and what comes out makes room in the vault: twice round does both
    for into in (True, False, True, False):
        here, there, most = (s.cargo, st.vault, VAULT_KG) if into else (st.vault, s.cargo, sim.hold_capacity(s))
        for it, m in sorted(left.items()):
            if (m > 0) != into:
                continue
            n = min(abs(m), here.get(it, 0), max(0, most - cargo_kg(there)) // ITEMS[it].mass_kg)
            if n > 0:
                here[it] -= n
                if not here[it]:
                    del here[it]
                there[it] = there.get(it, 0) + n
                left[it] = m - n if into else m + n
                done += n
    if done:
        st.record_dirty = True
        sim._cargo_changed(s)
    if any(m > 0 for m in left.values()):
        return f"!Moved {done}: the vault is full."
    if any(m < 0 for m in left.values()):
        return f"!Moved {done}: the hold is full."
    return f"Moved {_plural(done, 'item')}."


def _keys_stock(sim, pid, s, st, ui, row, key) -> str:
    stn = _berth(sim, s)[1]
    if row.act == ("deal",):
        return SN.buy_deal(sim, pid) if key == PanelKey.ENTER and stn.owned_by(st.name) else ""
    if row.act == ("budget",):
        if not stn.owned_by(st.name):
            return "!Only the owner sets the supply."
        cur = stn.budget if ui.budget is None else ui.budget
        if key in (PanelKey.ADD, PanelKey.SUB):
            step = SN.SUPPLY_STEP if key == PanelKey.ADD else -SN.SUPPLY_STEP
            ui.budget = max(0, min(SN.SUPPLY_MAX, cur + step))
            return ""
        if key == PanelKey.ENTER:
            ui.budget = None
            note = stn.set_budget(cur, sim.book.now())
            sim.book.dirty = True
            return note
        return ""
    item = row.act[1]
    if row.act[0] == "order":
        if not stn.owned_by(st.name) or key not in (PanelKey.ADD, PanelKey.SUB, PanelKey.ENTER):
            return ""
        sim.book.dirty = True
        if key == PanelKey.ENTER:
            return stn.next_order(item, sim.book.now())
        step = KEEP_STEP if ITEMS[item].price < 100 else 1
        return stn.set_keep(item, step if key == PanelKey.ADD else -step)
    if key == PanelKey.DEL:
        ui.take.clear()
        return "Moves cleared."
    if key in (PanelKey.ADD, PanelKey.SUB):
        was, step = ui.take.get(item, 0), STEEL_STEP if item == ItemId.STEEL else _step(item)
        k = was + (step if key == PanelKey.SUB else -step)
        if was * k < 0:
            k = 0                                # (back to none first)
        if k > 0 and item == ItemId.STEEL and not stn.owned_by(st.name):
            return "!Only the owner takes steel out."
        k = max(-s.cargo.get(item, 0), min(_held(stn, item), k))
        if k:
            ui.take[item] = k
        else:
            ui.take.pop(item, None)
        return ""
    if key != PanelKey.ENTER:
        return ""
    if not ui.take:
        return "!Nothing to move: [+] / [-] first."
    steel = ui.take.pop(ItemId.STEEL, 0)
    give = {it: -k for it, k in ui.take.items() if k < 0}
    take = {it: k for it, k in ui.take.items() if k > 0}
    ui.take.clear()
    notes = [_move_steel(sim, s, st, stn, steel)] if steel else []
    if give:
        notes.append(SN.give_stock(sim, stn, pid, give))
    if take:
        notes.append(SN.take_stock(sim, stn, pid, take))
    return next((n for n in notes if n.startswith("!")), notes[0] if len(notes) == 1 else "Inventory: all moved.")


def _move_steel(sim, s, st, stn, k: int) -> str:
    """k plates out of the station's steel into the hold (its owner), or -k into it."""
    if k < 0:
        room = max(0, SN.stock_capacity(sim, stn) - stn.kept_kg()) // ITEMS[ItemId.STEEL].mass_kg
        n = min(-k, s.cargo.get(ItemId.STEEL, 0), room)
        if n <= 0:
            return "!The inventory is full."
        _take(sim, s, ItemId.STEEL, n)
        stn.give(steel=n, by=st.name)
        sim.book.dirty = True
        return f"!Put in {n} steel: the inventory is full." if n < -k else f"Put {n} steel plates in."
    room = max(0, sim.hold_capacity(s) - cargo_kg(s.cargo)) // ITEMS[ItemId.STEEL].mass_kg
    n = min(k, stn.steel, room)
    if n <= 0 or not stn.owned_by(st.name):
        return "!No room in the hold."
    stn.steel -= n
    who = st.name.lower()                        # (no longer a gift: their share is less by it)
    stn.gave[who] = max(0, stn.gave.get(who, 0) - n * ITEMS[ItemId.STEEL].price)
    s.cargo[ItemId.STEEL] = s.cargo.get(ItemId.STEEL, 0) + n
    sim._cargo_changed(s)
    sim.book.dirty = True
    return f"!Took {n} steel: the hold is full." if n < k else f"Took {n} steel plates."


def _keys_station(sim, pid, s, st, ui, row, key, text) -> str:
    stn = _berth(sim, s)[1]
    owner = stn.owned_by(st.name)
    act = row.act
    if not act:
        return ""
    try:
        if act == ("give_cr",):
            if key in (PanelKey.ADD, PanelKey.SUB):
                step = GIVE_STEP if key == PanelKey.ADD else -GIVE_STEP
                ui.give_cr = max(0, min(st.credits, ui.give_cr + step))
                return ""
            if key == PanelKey.ENTER and ui.give_cr:
                n = min(ui.give_cr, st.credits)
                st.credits -= n
                st.credits_dirty = True
                stn.give(credits=n, by=st.name)
                ui.give_cr = 0
                return _changed(sim, stn, f"Gave {_fmt(n)} cr to {stn.name}.", refit=False)
            return ""
        if act == ("test",):
            return sim.drills.start(pid, stn) if key == PanelKey.ENTER else ""
        if act == ("test_self",):
            return sim.drills.start(pid, stn, alone=True) if key == PanelKey.ENTER else ""
        if act == ("slot",) and key == PanelKey.ENTER:
            return _changed(sim, stn, stn.buy_slot(sim.book.most_slots(stn)), refit=False)
        if act[0] == "fit" and key == PanelKey.ENTER:
            note = _changed(sim, stn, stn.add_module(act[1], act[2]))
            _leave(ui)
            ui.sel += 1                              # (still on "Add a module": one more is listed above it)
            return note
        if act[0] in ("make", "keep") and key in (PanelKey.ADD, PanelKey.SUB):
            if not owner:
                return "!Only the owner sets that."
            fmain = stn.fabs[act[1]]
            slot_j = act[2] if len(act) > 2 else 0
            slot = fmain if slot_j == 0 else fmain.get("extra", [None, None])[slot_j - 1]
            if slot is None:
                return ""
            step = 1 if key == PanelKey.ADD else -1
            if act[0] == "make":
                goods = [0, *FB.choices(st)]
                at = goods.index(slot["make"]) if slot["make"] in goods else 0
                FB.set_make(stn, slot, int(goods[(at + step) % len(goods)]))
            else:
                k = slot["keep"] // FB.KEEP_STEP * FB.KEEP_STEP + step * FB.KEEP_STEP
                slot["keep"] = max(1, min(FB.KEEP_MAX, k))
            slot["why"] = ""
            return _changed(sim, stn, "", refit=False)
        if act[0] == "rebuild" and key == PanelKey.ENTER:
            if not owner:
                return "!Only the owner rebuilds modules."
            s = sim.ships.get(pid)
            if s is None:
                return "!Not in a ship."
            return _changed(sim, stn, stn.rebuild_module(act[1], act[2], s.cargo))
        if act[0] == "rebuild_frame" and key == PanelKey.ENTER:
            if not owner:
                return "!Only the owner rebuilds the frame."
            s = sim.ships.get(pid)
            if s is None:
                return "!Not in a ship."
            return _changed(sim, stn, stn.rebuild_frame(act[1], s.cargo))
        if act[0] == "rebuild_bridge" and key == PanelKey.ENTER:
            if not owner:
                return "!Only the owner rebuilds the bridge."
            s = sim.ships.get(pid)
            if s is None:
                return "!Not in a ship."
            return _changed(sim, stn, stn.rebuild_bridge(act[1], s.cargo))
        if act[0] == "swap" and key == PanelKey.ENTER:
            if not owner:
                return "!Only the owner replaces modules."
            note = _changed(sim, stn, stn.replace_generator(act[1], act[2]))
            ui.page = ("module", act[1], act[2])     # (still on its page)
            return note
        if act[0] == "module" and key == PanelKey.DEL:
            if not owner:
                return "!Only the owner detaches modules."
            if SN.needs(sim, stn, act[1]):
                return "!It could not stand here without that."
            return _changed(sim, stn, stn.detach(act[1]))
        if act[0] == "stat":
            if key == PanelKey.ADD or key == PanelKey.ENTER:
                return _changed(sim, stn, stn.upgrade(act[1], act[2], st))
            if key == PanelKey.SUB:
                if not owner:
                    return "!Only the owner downgrades."
                if SN.needs(sim, stn, act[1], act[2]):
                    return "!It could not stand here without that."
                return _changed(sim, stn, stn.downgrade(act[1], act[2]))
            if key == PanelKey.DEL:
                return "![del] on the module detaches it." if owner else ""
            return ""
        if act[0] == "member" and key == PanelKey.DEL:
            if not owner:
                return "!Only the owner removes members."
            return _changed(sim, stn, stn.remove_member(act[1]), refit=False)
        if act == ("add_member",) and key == PanelKey.TEXT and owner:
            return _changed(sim, stn, stn.add_member(text), refit=False)
        if act == ("rename",) and key == PanelKey.TEXT and owner:
            note = stn.rename(text)
            ship = sim.ships.get(stn.ship)
            if ship is not None:
                ship.name = stn.name
            sim.chart_changed(stn.sx, stn.sy)
            return _changed(sim, stn, note, refit=False)
    except SN.StationError as e:
        return "!" + str(e)
    return ""


def _changed(sim, stn, note: str, refit: bool = True) -> str:
    sim.book.dirty = True
    if refit:
        SN.refit(sim, stn)
    return note


def _take(sim, s, item: int, n: int) -> None:
    s.cargo[item] = s.cargo.get(item, 0) - n
    if s.cargo[item] <= 0:
        del s.cargo[item]
    sim._cargo_changed(s)


# ---- [y=] in space: found a station, or bring steel to the site --------------------------


def space_panel(sim, s, note: str = "", show: bool = True) -> P.Ui:
    pid = s.id
    st = sim.players[pid]
    ui = _ui(sim, pid)
    ui.panel, ui.tab = PanelId.SPACE, 0
    if (t := sim.treaties.hailed(pid)) is not None:
        return hail_panel(sim, t, st, ui, note, show)
    rows = _rows_space(sim, s, st)
    ui.sel = _selectable(rows, ui.sel, 1)
    info = f"Credits {_fmt(st.credits)}  Steel aboard {s.cargo.get(ItemId.STEEL, 0)}"
    km = int(UiMask.SELECT | UiMask.ENTER | UiMask.SECOND)
    return P.Ui(UiClass.DOCK, UiSub.SPACE, 0, ["Station"], ui.sel, UI_F_SEL, km,
                "Nothing in range", "", info[:52], [0], "", len(rows), 0,
                [P.PanelRow(r.flags, r.cells[:P.PANEL_CELL]) for r in rows[:WINDOW]],
                rows[ui.sel].detail[:104] if rows else "",
                note[:52], "[enter] choose  [clear] back")


def _hail_rows(t, st) -> list[Row]:
    """What the boss says (treaty.py), and what the pilot may do."""
    rows = [Row(HEAD, line) for line in textwrap.wrap(t.pages[t.page], TY.COLUMNS)]
    if t.state == TY.HAIL:
        n = st.points["diplomacy"]
        rows += [Row(HEAD, ""),
                 Row(0 if n else DIM, f"{TY.OFFER} (1 diplomacy point)", ("peace",),
                     f"You have {n}. They are allies for good,|and their leader flies with you."),
                 Row(0, "Not now", ("no",), "They let you go. They may ask again.")]
    elif t.page < len(t.pages) - 1:
        rows += [Row(HEAD, ""), Row(GOOD, "Go on", ("on",))]
    return rows


def hail_panel(sim, t, st, ui, note: str = "", show: bool = True) -> P.Ui:
    rows = _hail_rows(t, st)
    ui.sel = _selectable(rows, ui.sel, 1)
    last = t.state == TY.TALK and t.page == len(t.pages) - 1
    km = int(UiMask.SELECT | UiMask.ENTER)
    return P.Ui(UiClass.DOCK, UiSub.SPACE, 0, ["Hail"], ui.sel, UI_F_SEL, km,
                t.boss.name[:26], "", "", [0], "", len(rows), 0,
                [P.PanelRow(r.flags, r.cells[:P.PANEL_CELL]) for r in rows[:WINDOW]],
                rows[ui.sel].detail[:104], note[:52], "[clear] end" if last else "[enter] choose  [clear] back")


def _hail_op(sim, s, st, ui, t, msg: P.PanelOp | P.UiAck) -> P.Ui:
    rows = _hail_rows(t, st)
    ui.sel = _selectable(rows, min(msg.row, len(rows) - 1), 1 if msg.row >= ui.sel else -1)
    act, note = rows[ui.sel].act, ""
    if msg.key == PanelKey.ENTER and act:
        if act == ("peace",):
            note = sim.treaties.accept(s.id)
        elif act == ("on",):
            sim.treaties.turn(s.id)
        else:
            sim.treaties.decline(s.id)
            km = int(UiMask.SELECT)
            return P.Ui(UiClass.DOCK, UiSub.SPACE, 0, ["Hail"], 0, UI_F_SEL, km,
                        t.boss.name[:26], "", "", [0], "", 1, 0,
                        [P.PanelRow(HEAD, "The channel is closed.")], "", "", "[clear] back")
        ui.sel = 0
    return space_panel(sim, s, note, show=False)


def _rows_space(sim, s, st) -> list[Row]:
    """At most WINDOW rows: two for each station being built or moved, one for each
    finished one, one to found another while there may be more."""
    own = sim.book.owned(st.name)
    sites = sim.book.unfinished(st.name)
    sites.sort(key=lambda x: (x.sx, x.sy) != (s.sx, s.sy))       # (one in this sector first)
    rows = [r for stn in sites for r in _rows_site(sim, s, stn)]
    if len(own) < SN.MAX_OWNED:
        why, kit = site_problem(sim, s), site_kit(sim, s)
        cost = _fmt(SN.founding_cost({} if SN.too_harsh(kit) else kit, len(own)))
        rows.append(Row(TEXT | (DIM if why else 0),
                        f"Found a station here|{cost} cr", ("found",),
                        (f"!{why}" if why else f"[enter], name it, [enter]: {cost} cr.") +
                        (f"|{f'With {SN.kit_text(kit)}'[:39]}" if kit and not SN.too_harsh(kit) else
                         f"|Then {SN.STATION_STEEL} steel plates finish it.")))
    for stn in own:
        if stn in sites:
            continue
        cr, steel = stn.move_price()
        why = move_refused(sim, s, stn)
        rows.append(Row(DIM if why else 0, f"Move {stn.name} here|{_fmt(cr)}+{steel}st", ("move", stn.id),
                        _wrap(f"!{why}") if why else
                        f"From {stn.sx},{stn.sy}, paid from its pool and|steel. Out of action for {SN.MOVE_S // 60} min."))
    return rows


def _rows_site(sim, s, stn) -> list[Row]:
    """One that is being built or moved: the way to it, and what it waits for."""
    ship = sim.ships.get(stn.ship)
    near = ship is not None and sim.near(s, ship.sx, ship.sy) and \
        sim.dist(s, ship) <= SN.STATION_NEAR
    left = max(0, round((stn.done_at - sim.book.now()) / 60))
    rows = []
    if not near and ship is not None:            # (it is on no chart until it is finished)
        from .guide import far
        away = far(sim.dist(s, ship)) + " away" if (s.sx, s.sy) == (ship.sx, ship.sy) else "another sector"
        rows.append(Row(GOOD, f"Fly to {stn.name}|{ship.sx},{ship.sy}", ("goto", stn.id),
                        f"[enter] sets the autopilot to your|site: {away}."))
    if stn.moving:
        rows.append(Row(DIM, f"{stn.name}: moving in|{left} min", (),
                        "Out of action until then: no guns, no|shields, no docking."))
    elif stn.done_at:
        rows.append(Row(DIM, f"{stn.name}: building|{left} min", (),
                        "All the steel is in: it is being finished."))
    else:
        rows.append(Row(0 if near else DIM,
                        f"Deliver steel to {stn.name}|{stn.built}/{SN.STATION_STEEL}", ("deliver", stn.id),
                        ("[enter] unloads the steel aboard." if near else
                         f"!Within {SN.STATION_NEAR / 1000:.0f} km of {stn.name} to deliver.")
                        + f"|{stn.steel_wanted()} more plates to go."))
    return rows


def site_problem(sim, s) -> str:
    """Why a station cannot be founded where s is ('' if it can)."""
    st = sim.players.get(s.id)
    if st is None:
        return "No pilot."
    own = sim.book.owned(st.name)
    if len(own) >= SN.MAX_OWNED:
        return f"You have {SN.MAX_OWNED} stations already."
    if one := _one_here(own, s):
        return f"{one.name} is in this sector."
    kit = site_kit(sim, s)
    if why := place_problem(sim, s) or SN.too_harsh(kit):
        return why
    if st.credits < SN.founding_cost(kit, len(own)):
        return f"It costs {_fmt(SN.founding_cost(kit, len(own)))} cr."
    return ""


def _one_here(own, s):
    """The one of these stations that is in s's sector (a pilot may have one in each)."""
    return next((x for x in own if (x.sx, x.sy) == (s.sx, s.sy)), None)


def move_refused(sim, s, stn) -> str:
    """Why the pilot's station cannot move to where s is ('' if it can)."""
    if one := _one_here([x for x in sim.book.owned(stn.owner) if x is not stn], s):
        return f"{one.name} is in this sector."
    return SN.move_problem(sim, stn) or place_problem(sim, s, stn) or \
        SN.short_of(sim, stn, s.sx, s.sy, station_site(s))


def place_problem(sim, s, but=None) -> str:
    """Why no station can stand where s is, whoever's ('' if one can). `but`: the
    one that is to move there."""
    from . import vec as V
    from .protocol import BodyKind
    if s.warp or s.docked is not None or s.orbit is not None:
        return "Not in warp, orbit or docked."
    site = station_site(s)
    info = sim.galaxy.sector(s.sx, s.sy)
    where = sim.where(s.sx, s.sy)
    for i, b in enumerate(info.bodies):
        d = V.dist(site, where[i])
        if b.kind == BodyKind.STATION and d < SN.STATION_MIN_SEP:
            return f"Too near {b.name or 'a Waypoint'}."
        if d < b.radius * 1.05 and b.kind in (BodyKind.PLANET, BodyKind.STAR,
                                              BodyKind.BLACK_HOLE):
            return "Inside a body."
    for other in sim.book.in_sector(s.sx, s.sy):
        o = sim.ships.get(other.ship)
        if o is not None and other is not but and V.dist(site, o.pos) < SN.STATION_MIN_SEP:
            return f"Too near {other.name}."
    return ""


def site_kit(sim, s) -> dict[int, int]:
    """The modules a station founded where s is comes with."""
    return SN.site_needs(sim, s.sx, s.sy, station_site(s))


def station_site(s) -> tuple:
    from . import vec as V
    return V.add(s.pos, V.mul(s.frame.fwd, SN.STATION_DEPLOY))


def space_op(sim, pid: int, msg: P.PanelOp | P.UiAck) -> P.Ui | None:
    s = sim.ships.get(pid)
    st = sim.players.get(pid)
    if s is None or st is None:
        return None
    if (t := sim.treaties.hailed(pid)) is not None:
        return _hail_op(sim, s, st, _ui(sim, pid), t, msg)
    rows = _rows_space(sim, s, st)
    if not rows:
        return space_panel(sim, s, show=False)
    ui = _ui(sim, pid)
    ui.sel = _selectable(rows, min(msg.row, len(rows) - 1), 1)
    act = rows[ui.sel].act
    stn = sim.book.stations.get(act[1]) if len(act) > 1 else None        # (its row is one of theirs)
    sure, ui.sure = ui.sure, False
    if act[:1] == ("move",) and msg.key == PanelKey.ENTER:
        if why := move_refused(sim, s, stn):
            return space_panel(sim, s, f"!{why}", show=False)
        if sure != act:                          # (of this one, not of another)
            ui.sure = act
            return space_panel(sim, s, f"!Move {stn.name}? Press [enter] again.", show=False)
        SN.move(sim, stn, s.sx, s.sy, station_site(s))
        return space_panel(sim, s, f"{stn.name} is on its way.", show=False)
    if act == ("found",) and msg.key == PanelKey.TEXT:
        why = site_problem(sim, s)
        if why:
            return space_panel(sim, s, "!" + why, show=False)
        name = msg.text.strip()[:SN.NAME_MAX]
        if not name or not P.is_valid_text(name):
            return space_panel(sim, s, "!Name: 1-12 characters.", show=False)
        kit = site_kit(sim, s)
        st.credits -= SN.founding_cost(kit, len(sim.book.owned(st.name)))
        st.credits_dirty = True
        stn = sim.book.found(name, st.name, s.sx, s.sy, station_site(s))
        SN.fit_kit(stn, kit)
        SN.spawn(sim, stn)
        return space_panel(sim, s, f"{name} founded: bring {SN.STATION_STEEL} steel.",
                           show=False)
    if act[:1] == ("goto",) and msg.key == PanelKey.ENTER:
        ship = sim.ships.get(stn.ship)
        if ship is None or s.destroyed:
            return space_panel(sim, s, "!Not now.", show=False)
        sim.seek(s, ship, SN.STATION_RADIUS + SN.SITE_STOP)
        return space_panel(sim, s, "Course set.", show=False)
    if act[:1] == ("deliver",) and msg.key == PanelKey.ENTER:
        ship = sim.ships.get(stn.ship)
        if ship is None or not sim.near(s, ship.sx, ship.sy) or \
                sim.dist(s, ship) > SN.STATION_NEAR:
            return space_panel(sim, s, f"!Fly within {SN.STATION_NEAR / 1000:.0f} km first.",
                               show=False)
        n = sim.book.deliver(stn, s.cargo.get(ItemId.STEEL, 0))
        if not n:
            return space_panel(sim, s, "!No steel plates aboard.", show=False)
        _take(sim, s, ItemId.STEEL, n)
        done = f" It is finished in {SN.STATION_BUILD_S // 60} min." if stn.done_at else ""
        return space_panel(sim, s, f"Delivered {n} plates.{done}", show=False)
    return space_panel(sim, s, show=False)
