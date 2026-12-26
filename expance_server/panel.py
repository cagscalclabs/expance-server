"""PANEL screens (1.21): list screens the server lays out and the client
draws, sending back the keys pressed (PANEL_OP). One renderer on the
calculator covers every station screen, so new ones cost it nothing.

Panels and their tabs ([left]/[right] on the calculator):

* STATION ([y=] docked). At a Waypoint: Buy | Sell | Store | Refit. At a
  player station (only its owner and members dock): Store | Refit |
  Station, and Buy before that once there is something to buy there
  (ships.OUTER_ITEMS, for who has docked far enough out).
  - Buy and Sell are carts: +/- put things in and take them out, nothing
    changes hands until [enter] (so a torpedo too many costs nothing).
  - Store moves items between the hold and the station's storage
    (+ into storage, - back aboard; [enter] does it). Stored items are
    the pilot's at that station and are not lost with the ship (a player
    station's storage goes with the station). At a player station it
    also shows the station's stock of rounds and its daily supply budget
    (the owner sets it); - marks rounds to take aboard (free for the
    owner, Station.price_for members), [enter] takes them; under it the
    owner's list of what the supply run buys, and up to how many, and sells.
  - Refit opens the shipyard (PANEL_REFIT), and hands in the blueprints
    aboard: at a Waypoint for every pilot, at the pilot's own station for
    them alone (Sim.redeem_blueprint).
  - Station: the pool (give credits and steel), slots, modules and their
    upgrade levels, what its fabricators make (fabricator.py), members, the
    name (stations.py has the rules).
* CARGO (Systems [left]/[right]): Systems | Cargo; the hold,
  the blueprints aboard and the pilot's points.
* MISSIONS (sensors [left]/[right]): Sector | Tactical | Missions; the patrol,
  the planet mission under way, and in orbit what the planet offers (else which
  planets have work). [enter] sets a course or takes a job, [del] twice gives
  the mission up (errands.py).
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

import textwrap
from dataclasses import dataclass, field

from . import advanced as AD
from . import errands as ER
from . import fabricator as FB
from . import gas as GA
from . import intel as IN
from . import protocol as P
from . import stations as SN
from . import treaty as TY
from .protocol import PanelId, PanelKey, UiClass, UiSub, UiKey, UiMask, UI_F_SEL, UI_F_REFIT
from .ships import (ALLOYS, BASE_PARTS, BLUEPRINT_PAY, ITEMS, MODULE_ITEM, OUTER_ITEMS, PARTS, PERSONAL, PartId,
                    PRACTICE_ITEM, STATION_MODULES, ItemCat, ItemId, build_plates, buildable,
                    cargo_kg, fit_module)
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
    (UiClass.SENSORS, UiSub.SCAN):  PanelId.INTEL,
}

_KEYMASK = {
    UiClass.DOCK:    int(UiMask.SELECT | UiMask.TAB | UiMask.ADD | UiMask.SUB |
                        UiMask.ENTER | UiMask.DEL | UiMask.SECOND | UiMask.TYPE),
    UiClass.CARGO:   int(UiMask.SELECT | UiMask.TAB | UiMask.ENTER | UiMask.DEL | UiMask.SECOND),
    UiClass.SENSORS: int(UiMask.SELECT | UiMask.SECOND),
}


def _dock_sub(sim, s) -> int:
    b = _berth(sim, s)
    if b is None or b[0] == "w":
        return UiSub.WAYPOINT
    return UiSub.STATION


def _ui_class_sub(sim, s, ui) -> tuple[int, int]:
    if ui.panel == PanelId.INTEL:     return UiClass.SENSORS, UiSub.SCAN
    if ui.panel == PanelId.MISSIONS:  return UiClass.CARGO,   UiSub.MISSIONS
    if ui.panel == PanelId.CARGO:     return UiClass.CARGO,   UiSub.HOLD
    if ui.panel == PanelId.SPACE:     return UiClass.DOCK,    UiSub.SPACE
    return UiClass.DOCK, _dock_sub(sim, s)


def _panel_id_from(msg) -> int:
    """Normalize PanelOp or UiAck to a PanelId for internal routing."""
    if isinstance(msg, P.UiAck):
        return _UI_TO_PANEL.get((msg.class_, msg.sub), PanelId.NONE)
    return msg.panel
POINT_HELP = {"diplomacy": "Share blueprints, help the attacked.|Hostiles may spare you. Attacks cost 1.",
              "combat": "Win a fight against pilots; the Vex|Corona's end, once, to all who hit it.",
              "stealth": "Destroy the Umbra in void space.|A cloak level costs one."}
SCAN_FLAGS = {"head": P.PANEL_ROW_HEAD, "ok": 0, "warn": P.PANEL_ROW_WARN, "lost": P.PANEL_ROW_DIM}
WINDOW = 10                  # rows sent at a time (what the calculator shows)
GIVE_STEP = 1_000            # cr a press when giving credits to a station
STEEL_STEP = 10              # plates a press when giving steel
KEEP_STEP = 5                # rounds a press on the supply list (one, of those of 100 cr and more)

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
    moves: dict = field(default_factory=dict)     # Store: item -> n (+ into storage)
    take: dict = field(default_factory=dict)      # Store: stock item -> n to take aboard
    budget: int | None = None                     # Store: the daily budget being set
    give_cr: int = 0
    give_steel: int = 0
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


def store_key(sim, s) -> str | None:
    b = _berth(sim, s)
    if b is None:
        return None
    if b[0] == "w":
        return f"w:{b[1].sx},{b[1].sy},{b[2]}"
    return SN.store_key(b[1])


def _tabs(sim, s) -> list[tuple[str, str]]:
    b = _berth(sim, s)
    if b is None:
        return []
    if b[0] == "w":
        return [("buy", "Buy"), ("sell", "Sell"), ("store", "Store"), ("refit", "Refit")]
    st = sim.players.get(s.id)
    buy = [("buy", "Buy")] if any(AD.sold(st, ITEMS[i]) for i in OUTER_ITEMS) else []
    return [("store", "Store"), ("refit", "Refit"), *buy, ("station", "Station")]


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
    key = msg.key
    panel_id = _panel_id_from(msg)
    if panel_id == PanelId.STATION and (test := sim.drills.reporting(pid)) is not None:
        if key == PanelKey.CLOSE:
            sim.drills.stop(pid)
        else:
            ui.panel = PanelId.STATION
            if (shown := sim.drills.op(test, msg)) is not None:
                return shown
            ui.tab, ui.sel = len(_tabs(sim, s)) - 1, 0
            return build(sim, pid)
    if key == PanelKey.CLOSE:
        ui.panel = PanelId.NONE
        sim.treaties.closed(pid)
        return None
    if key == PanelKey.OPEN and panel_id == PanelId.INTEL:
        return sim.intel.press(pid)
    if key == PanelKey.OPEN:
        if panel_id not in (PanelId.STATION, PanelId.CARGO, PanelId.SPACE, PanelId.MISSIONS):
            return None
        if ui.panel != panel_id:
            ui.sel = 0
        ui.panel = panel_id
        ui.sure = False
        if panel_id == PanelId.CARGO:
            ui.tab = 1
        elif panel_id == PanelId.MISSIONS:
            ui.tab = 2
        elif panel_id == PanelId.STATION and (ui.tab >= len(_tabs(sim, s)) or msg.tab == 0xFF):
            ui.tab = 0
        if panel_id == PanelId.SPACE:
            return space_panel(sim, s, show=False)
        return build(sim, pid)
    if s.spar and key in (PanelKey.ENTER, PanelKey.DEL, PanelKey.TEXT):
        note = "!Not during a dogfight."
        return space_panel(sim, s, note, show=False) if ui.panel == PanelId.SPACE else build(sim, pid, note)
    if panel_id != ui.panel:
        return build(sim, pid, "!That screen is closed.") if ui.panel else None
    if ui.panel == PanelId.SPACE:
        return space_op(sim, pid, msg)
    if key != PanelKey.DEL:
        ui.sure = False
    if key == PanelKey.TAB:
        n = 3 if ui.panel == PanelId.MISSIONS else len(_tabs(sim, s)) if ui.panel == PanelId.STATION else \
            2 if ui.panel == PanelId.CARGO else 1
        if 0 <= msg.tab < n:
            ui.tab, ui.sel = msg.tab, 0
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
    if row.act == ("refit",) and key == PanelKey.ENTER:
        sub = _dock_sub(sim, s)
        return P.Ui(UiClass.DOCK, sub, ui.tab, [], 0, UI_F_REFIT, 0, "Refit")
    note = _act(sim, pid, ui, row, key, msg.text)
    return build(sim, pid, note or "")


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
        tabs = ["Sector", "Tactical", "Missions"]
        title, cols, heads = "Missions", [92, 0], "Mission|How hard|Pay"
        keys = "[enter] take / course  [del] give up|[<][>] tabs  [graph] or [clear] back"
    elif ui.panel == PanelId.INTEL:
        tabs, cols, heads = [], [72, 0], "Module|State|Built of"
        keys = "[math] or [clear] back"
    elif ui.panel == PanelId.CARGO:
        tabs = ["Systems", "Cargo"]
        title, cols, heads = "Cargo hold", [104, 0], "Item|Qty|kg"
        keys = "[<][>] tabs|[clear] Systems  [window] close"
    else:
        tabs = [t for _, t in _tabs(sim, s)]
        kind = _tabs(sim, s)[ui.tab][0]
        title, cols, heads, keys = _layout(sim, s, kind)
        if kind == "refit":
            keys = "[enter] choose  [<][>] tabs"
    if ui.panel == PanelId.INTEL:
        title, corner, info = sim.intel.header(pid)
    else:
        corner, info = _header(sim, pid, ui)
    total = len(rows)
    first = max(0, min(ui.sel - WINDOW // 2, total - WINDOW))
    window = rows[first:first + WINDOW]
    detail = rows[ui.sel].detail if rows else ""
    class_, sub = _ui_class_sub(sim, s, ui)
    km = _KEYMASK.get(class_, int(UiMask.SELECT | UiMask.ENTER))
    ui_flags = UI_F_SEL
    if flags & P.PANEL_REFIT:
        ui_flags |= UI_F_REFIT
    return P.Ui(class_, sub, ui.tab, tabs, min(255, ui.sel), ui_flags, km, title[:26],
                corner[:18], info[:52], cols, heads,
                min(255, total), min(255, first),
                [P.PanelRow(r.flags, r.cells[:P.PANEL_CELL]) for r in window],
                detail[:104], note[:52], keys[:120])


def _layout(sim, s, kind: str) -> tuple[str, list[int], str, str]:
    b = _berth(sim, s)
    name = sim.galaxy.sector(s.sx, s.sy).bodies[b[2]].name or "Waypoint" if b[0] == "w" \
        else b[1].name
    if kind == "buy":
        return (f"{name}: buy", [96, 118, 140], "Item|Price|Have|Cart",
                "[+][-] cart  [enter] buy|[del] empty cart  [<][>] tabs")
    if kind == "sell":
        return (f"{name}: sell", [96, 118, 140], "Item|Pays|Have|Sell",
                "[+][-] cart  [enter] sell|[del] empty cart  [<][>] tabs")
    if kind == "store":
        return (f"{name}: store", [84, 108, 0], "Item|Ship|Stored|Move",
                "[+] to storage  [-] aboard|[enter] move  [del] clear  [<][>] tabs")
    if kind == "station":
        return (f"{name}: station", [92, 0], "|Level|Cost",
                "[+][-] amount / level  [enter] do it|[del] detach / remove  [<][>] tabs")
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
        elif kind == "station" or _berth(sim, s)[0] == "p":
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
    if ui.panel == PanelId.INTEL:
        return [Row(SCAN_FLAGS[k], cells, (), more) for k, cells, more in IN.rows(sim.intel.read(pid))]
    if ui.panel != PanelId.STATION or _berth(sim, s) is None:
        return []
    tabs = _tabs(sim, s)
    ui.tab = min(ui.tab, len(tabs) - 1)
    kind = tabs[ui.tab][0]
    return {"buy": _rows_buy, "sell": _rows_sell, "store": _rows_store,
            "refit": _rows_refit, "station": _rows_station}[kind](sim, pid, s, ui)


GAS_STEP = 10                  # kg a press adds or takes


def _step(item: int) -> int:
    return GAS_STEP if ITEMS[item].cat == ItemCat.GAS else 1


def _item_detail(it) -> str:
    if it.cat == ItemCat.GAS:
        return f"A fusion reactor runs {GA.KINDS[it.id].minutes:.0f} min on 1 kg.|10 kg a press; the tank fills first."
    if it.id == ItemId.ELECTRUM:
        return "10 kg each. Four and 2 titanium plates|make an electrum plate (fabricator)."
    if it.id == ItemId.FREIGHT:
        return f"{it.mass_kg} kg each. A planet mission's:|not yours to sell."
    what = "explosive" if it.explosive else "not explosive"
    return f"{it.mass_kg} kg each, {what}.|Sells back at half price."


SURE = "!Give it up? Press [del] again."


def _wrap(text: str) -> str:
    """For `detail`: two lines, as wide as the screen."""
    return "|".join(textwrap.wrap(text, 39)[:2])


def _rows_missions(sim, pid: int, s) -> list[Row]:
    from .sim import body_name, patrol_pay
    st = sim.players[pid]
    er = sim.errands
    rows = [Row(HEAD, "Patrol, from the Waypoint")]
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
        rows.append(Row(GOOD, f"{ER.KINDS[e.kind].title}|{left}|{e.pay:,} cr", ("errand",), _wrap(er.says(e))))
        rows.append(Row(DIM, er.progress(e, pid)[:P.PANEL_CELL], ("errand",), _wrap(er.says(e))))
    i = er.orbiting(s)
    if i is not None:
        info = sim.galaxy.sector(s.sx, s.sy)
        rows.append(Row(HEAD, f"{body_name(info, i)} has today"))
        jobs = er.open_offers(st, s.sx, s.sy, i)
        rows += [Row(0, f"{ER.KINDS[o.kind].title}|{er.rating(o)}|{o.pay:,} cr", ("take", o), _wrap(er.says(o, s)))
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
        rows += [Row(0, PARTS[k].name, (), "Yours alone: unlock it at a Waypoint or|"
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
        if not AD.sold(st, it) or base and it.id not in OUTER_ITEMS:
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


def _rows_store(sim, pid, s, ui) -> list[Row]:
    st = sim.players[pid]
    stored = st.stored.get(store_key(sim, s), {})
    rows = []
    for it in ORDERED_ITEMS:
        have, kept = s.cargo.get(it.id, 0), stored.get(it.id, 0)
        if have <= 0 and kept <= 0 or it.id == ItemId.FREIGHT:
            continue
        m = ui.moves.get(it.id, 0)
        move = f"+{m}" if m > 0 else str(m) if m < 0 else ""
        rows.append(Row(GOOD if m else 0, f"{it.name}|{have}|{kept}|{move}", ("store", it.id),
                        f"{it.mass_kg} kg each. Stored items stay|here if the ship is lost."))
    if not rows:
        rows.append(Row(DIM, "Nothing aboard or in storage."))
    b = _berth(sim, s)
    if b[0] == "p":
        rows += _rows_stock(sim, st, s, ui, b[1])
    return rows


def _rows_stock(sim, st, s, ui, stn) -> list[Row]:
    """The station's stock (rounds, and what fabricators use and make) and its
    daily supply run."""
    owner = stn.owned_by(st.name)
    rows = [Row(HEAD, "Station stock")]
    budget = stn.budget if ui.budget is None else ui.budget
    pend = ui.budget is not None and ui.budget != stn.budget
    if owner:
        rows.append(Row(GOOD if pend else 0, f"Daily supply|{_fmt(budget)}|cr/day|"
                        f"{'set' if pend else ''}", ("budget",),
                        f"[+][-] {_fmt(SN.SUPPLY_STEP)} cr, [enter] sets it.|"
                        "The pool buys rounds once a day."))
    else:
        rows.append(Row(DIM, f"Daily supply|{_fmt(stn.budget)}|cr/day|", ("budget",),
                        "The owner sets what the pool spends|on rounds each day."))
    if owner:
        k, have_pt = sim.book.deals_of(st.name), st.points["diplomacy"] > 0
        top = k >= SN.SUPPLY_DEALS
        rows.append(Row(DIM if top or not have_pt else GOOD,
                        f"Supply discount|{SN.SUPPLY_OFF * k:.0%}|{k}/{SN.SUPPLY_DEALS}|", ("deal",),
                        ("As low as prices go," if top else
                         f"[enter]: 1 diplomacy point, {SN.SUPPLY_OFF:.0%} off" if have_pt else
                         f"1 diplomacy point takes {SN.SUPPLY_OFF:.0%} off")
                        + "|for good, at every station you own."))
    if (stn.budget or stn.selling()) and stn.restock_at:
        h = max(0.0, stn.restock_at - sim.book.now()) / 3600
        rows.append(Row(DIM, f"Next run in {h:.0f} h" if h >= 1 else "Next run within the hour"))
    have = SN.stock_kg(stn.stock)
    rows.append(Row(DIM, f"Stock {_fmt(have)}/{_fmt(SN.stock_capacity(sim, stn))} kg"))
    feed = {i for r in FB.RECIPES.values() for i in r.needs if i != ItemId.STEEL and s.cargo.get(i)} \
        if stn.fabs else set()
    for it in sorted({i for i, n in stn.stock.items() if n > 0} | feed):
        n = stn.stock.get(it, 0)
        k = ui.take.get(it, 0)
        price = stn.price_for(st.name, it)
        cost = "Free for you, the owner." if not price else \
            f"{_fmt(price)} cr each (Waypoint: {_fmt(ITEMS[it].price)})."
        rows.append(Row(GOOD if k else 0, f"{ITEMS[it].name}|{s.cargo.get(it, 0)}|{n}|"
                        f"{f'{-k:+}' if k else ''}", ("take", it),
                        f"[-] take aboard, [+] put in; [enter].|{cost}"))
    if owner:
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
    else:
        rows.append(Row(DIM, f"Your pool share|{stn.share(st.name):.0%}", ("share",),
                        "Of all ever given to it. The more you|give, the less you pay for its stock."))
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
        name = PARTS[k].name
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


def _rows_fab(stn, i: int, owner: bool) -> list[Row]:
    """What a fabricator is set to make, and how it is getting on."""
    f = stn.fabs[i]
    item = f["make"]
    takes = " + ".join(f"{n} {ITEMS[k].name.lower().removesuffix(' plate')}" for k, n in FB.RECIPES[item].needs.items()) \
        if item else ""
    n = FB.RECIPES[item].makes if item else 0
    how = f"Takes {takes}{f' for {n}' if n > 1 else ''}." if item else "It works from the steel in the stores."
    return [Row(GOOD if item else 0, f"  Makes||{ITEMS[item].name if item else 'nothing'}", ("make", i),
                ("[+][-] what it makes.|" if owner else "The owner sets it.|") + how),
            Row(0, f"  Keep in stock|{stn.stock.get(item, 0) if item else ''}|{f['keep']}", ("keep", i),
                f"[+][-] {FB.KEEP_STEP}: it stops when the stock|has that many. (Store tab: the stock.)"),
            Row(DIM, f"  {FB.says(f)}", ("fab", i), "The stock and the stores feed it; what|it makes goes into the stock.")]


def _rows_station(sim, pid, s, ui) -> list[Row]:
    st = sim.players[pid]
    stn = _berth(sim, s)[1]
    owner = stn.owned_by(st.name)
    rows = [Row(HEAD, f"{stn.name}: {stn.owner}'s")]
    if stn.opened:
        rows.append(Row(0, "Test defenses, AI waves", ("test",),
                        "[enter]: waves of ships attack it.|You watch. All damage is undone after."))
        rows.append(Row(0, "Test defenses, self", ("test_self",),
                        "[enter]: you attack it, in your ship.|All is undone after: ship, hold, base."))
    rows.append(Row(GOOD if ui.give_cr else 0, f"Give credits|{_fmt(stn.credits)}|"
                    f"{_fmt(ui.give_cr) if ui.give_cr else ''}", ("give_cr",),
                    f"[+][-] {_fmt(GIVE_STEP)} cr, [enter] gives.|"
                    "The pool pays for slots and modules."))
    rows.append(Row(GOOD if ui.give_steel else 0, f"Give steel|{stn.steel}|"
                    f"{ui.give_steel or ''}", ("give_steel",),
                    f"[+][-] {STEEL_STEP} plates, [enter] gives.|"
                    "Slots and modules take it from stores."))
    most = sim.book.most_slots(stn)
    if stn.slots < most:
        cr, steel = stn.slot_price()
        rows.append(Row(0, f"Open a slot|{stn.slots}/{most}|"
                        f"{_fmt(cr)}+{steel}st", ("slot",),
                        f"[enter]: one more module slot for|{_fmt(cr)} cr and {steel} steel plates."))
    rows.append(Row(HEAD, f"Modules {len(stn.modules)}/{stn.slots}"))
    ship = sim.ships.get(stn.ship)
    s = sim.ships.get(pid)
    for k, entry in enumerate(stn.modules):
        part, levels = entry[0], entry[1]
        alloy = stn.module_alloy(k)
        pt = PARTS[part]
        m = ship.hull.module_at(*SN.SITES[k]) if ship is not None and k < len(SN.SITES) else None
        hp = f"{round(100 * m.hp / m.max_hp)}%" if m is not None and m.max_hp else ""
        rows.append(Row(0, f"{pt.name}|{hp}|{ALLOYS[alloy].name}", ("module", k),
                        f"{pt.blurb}|" + ("[del] detaches it." if owner else "Upgrade its stats below.")))
        for stat in SN.upgrades_of(part):
            lvl = levels.get(stat, 0)
            top = AD.top(st, part, stat, base=True)
            cost = "top" if lvl >= top else _fmt(AD.upgrade_price(st, part, stat, lvl + 1))
            rows.append(Row(GOOD if lvl else 0, f"  {STATS[stat].name}|{lvl}/{top}|{cost}",
                            ("stat", k, stat),
                            "[+] upgrades it from the pool." + ("|[-] takes a level off (half back)."
                                                               if owner else "")))
        if owner and not stn.faction:
            for a, spec in ALLOYS.items():
                if a <= alloy:
                    continue
                n = build_plates(part)
                have = s.cargo.get(spec.item, 0) if s is not None else 0
                rows.append(Row(GOOD if have >= n else 0,
                                f"  Rebuild {spec.name.lower()}|{n} pl.|in hold: {have}",
                                ("rebuild", k, a),
                                f"[enter]: rebuild in {spec.name.lower()}.|"
                                f"{n} {spec.name.lower()} plates from your hold."))
        if part == PartId.FABRICATOR:
            rows += _rows_fab(stn, stn.fab_index(k), owner)
    if len(stn.modules) < stn.slots:
        rows.append(Row(HEAD, f"Fit a module|combat x{sim.book.powers(stn)[0]:g}"))
        for part in SN.STATION_PARTS:
            if not buildable(part, sim.builds(pid)):
                continue
            cr, steel = SN.module_price(part)
            pt = PARTS[part]
            rows.append(Row(0, f"{pt.name}||{_fmt(cr)}+{steel}st", ("fit", part),
                            f"{pt.blurb}|[enter] fits it: {_fmt(cr)} cr, {steel} steel."))
    rows.append(Row(HEAD, f"Members {len(stn.members)}/{SN.MAX_MEMBERS}"))
    for k, name in enumerate(stn.members):
        rows.append(Row(0, name, ("member", k), "[del] removes them." if owner else ""))
    if owner:
        rows.append(Row(TEXT, "Add a member...", ("add_member",),
                        "[enter], type their callsign, [enter].|Members dock, refit, "
                        "give and upgrade."))
        rows.append(Row(TEXT, "Rename the station...", ("rename",),
                        "[enter], type a name (at most 12),|then [enter]."))
    return rows


# ---- the keys ---------------------------------------------------------------------------


def _act(sim, pid: int, ui: UiState, row: Row, key: int, text: str) -> str:
    s = sim.ships.get(pid)
    st = sim.players[pid]
    if ui.panel in (PanelId.CARGO, PanelId.INTEL):
        return ""
    if ui.panel == PanelId.MISSIONS:
        return _act_missions(sim, pid, ui, row, key) if row.act else ""
    kind = _tabs(sim, s)[ui.tab][0]
    if kind == "buy":
        return _keys_buy(sim, pid, s, st, ui, row, key)
    if kind == "sell":
        return _keys_sell(sim, pid, s, ui, row, key)
    if kind == "store":
        return _keys_store(sim, pid, s, st, ui, row, key)
    if kind == "refit" and row.act[:1] == ("blueprint",):
        return sim.redeem_blueprint(pid, row.act[1]) if key == PanelKey.ENTER else ""
    if kind == "refit" and row.act == ("advanced_bases",):
        return SN.buy_advanced(sim, pid) if key == PanelKey.ENTER else ""
    if kind == "refit" and row.act[:1] == ("advanced",):
        return AD.unlock(sim, pid, row.act[1]) if key == PanelKey.ENTER else ""
    if kind == "station":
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


def _keys_store(sim, pid, s, st, ui, row, key) -> str:
    if key == PanelKey.DEL:
        ui.moves.clear()
        ui.take.clear()
        ui.budget = None
        return "Moves cleared."
    if row.act and row.act[0] in ("budget", "take", "deal", "order"):
        return _keys_stock(sim, pid, s, st, ui, row, key)
    if not row.act or row.act[0] != "store":
        return ""
    item = row.act[1]
    skey = store_key(sim, s)
    stored = st.stored.get(skey, {})
    if key in (PanelKey.ADD, PanelKey.SUB):
        m = ui.moves.get(item, 0) + (_step(item) if key == PanelKey.ADD else -_step(item))
        m = max(-stored.get(item, 0), min(s.cargo.get(item, 0), m))
        if m:
            ui.moves[item] = m
        else:
            ui.moves.pop(item, None)
        return ""
    if key != PanelKey.ENTER:
        return ""
    if not ui.moves:
        return "!Nothing to move: [+] / [-] first."
    room = sim.hold_capacity(s) - cargo_kg(s.cargo)
    done, short = 0, False
    # into storage first: that frees room in the hold for what comes aboard
    for it, m in sorted(ui.moves.items(), key=lambda kv: -kv[1]):
        if m > 0:
            n = min(m, s.cargo.get(it, 0))
            s.cargo[it] = s.cargo.get(it, 0) - n
            if not s.cargo[it]:
                del s.cargo[it]
            stored[it] = stored.get(it, 0) + n
            room += n * ITEMS[it].mass_kg
        else:
            n = min(-m, stored.get(it, 0), max(0, room) // ITEMS[it].mass_kg)
            short = short or n < -m
            stored[it] = stored.get(it, 0) - n
            if not stored[it]:
                del stored[it]
            s.cargo[it] = s.cargo.get(it, 0) + n
            room -= n * ITEMS[it].mass_kg
        done += n
    if stored:
        st.stored[skey] = stored
    else:
        st.stored.pop(skey, None)
    ui.moves.clear()
    st.record_dirty = True
    sim._cargo_changed(s)
    return "!The hold is full: some stayed in storage." if short else \
        f"Moved {_plural(done, 'item')}."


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
    if key in (PanelKey.ADD, PanelKey.SUB):
        k = ui.take.get(item, 0) + (1 if key == PanelKey.SUB else -1)
        k = max(-s.cargo.get(item, 0) if stn.fabs or stn.stock.get(item) else 0,
                min(stn.stock.get(item, 0), k))
        if k:
            ui.take[item] = k
        else:
            ui.take.pop(item, None)
        return ""
    if key != PanelKey.ENTER:
        return ""
    if not ui.take:
        return "!Nothing to take: [-] first."
    give = {it: -k for it, k in ui.take.items() if k < 0}
    take = {it: k for it, k in ui.take.items() if k > 0}
    ui.take.clear()
    note = SN.give_stock(sim, stn, pid, give) if give else ""
    return SN.take_stock(sim, stn, pid, take) if take and not note.startswith("!") else note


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
        if act == ("give_steel",):
            have = s.cargo.get(ItemId.STEEL, 0)
            if key in (PanelKey.ADD, PanelKey.SUB):
                step = STEEL_STEP if key == PanelKey.ADD else -STEEL_STEP
                ui.give_steel = max(0, min(have, ui.give_steel + step))
                if key == PanelKey.ADD and ui.give_steel < STEEL_STEP and have:
                    ui.give_steel = have          # fewer than a step aboard: all of them
                return ""
            if key == PanelKey.ENTER and ui.give_steel:
                n = min(ui.give_steel, have)
                _take(sim, s, ItemId.STEEL, n)
                stn.give(steel=n, by=st.name)
                ui.give_steel = 0
                return _changed(sim, stn, f"Gave {n} steel plates.", refit=False)
            return ""
        if act == ("test",):
            return sim.drills.start(pid, stn) if key == PanelKey.ENTER else ""
        if act == ("test_self",):
            return sim.drills.start(pid, stn, alone=True) if key == PanelKey.ENTER else ""
        if act == ("slot",) and key == PanelKey.ENTER:
            return _changed(sim, stn, stn.buy_slot(sim.book.most_slots(stn)), refit=False)
        if act[0] == "fit" and key == PanelKey.ENTER:
            return _changed(sim, stn, stn.add_module(act[1]))
        if act[0] in ("make", "keep") and key in (PanelKey.ADD, PanelKey.SUB):
            if not owner:
                return "!Only the owner sets that."
            f, step = stn.fabs[act[1]], 1 if key == PanelKey.ADD else -1
            if act[0] == "make":
                goods = [0, *FB.choices(st)]
                at = goods.index(f["make"]) if f["make"] in goods else 0
                FB.set_make(stn, f, int(goods[(at + step) % len(goods)]))
            else:
                k = f["keep"] // FB.KEEP_STEP * FB.KEEP_STEP + step * FB.KEEP_STEP
                f["keep"] = max(1, min(FB.KEEP_MAX, k))
            f["why"] = ""
            return _changed(sim, stn, "", refit=False)
        if act[0] == "rebuild" and key == PanelKey.ENTER:
            if not owner:
                return "!Only the owner rebuilds modules."
            s = sim.ships.get(pid)
            if s is None:
                return "!Not in a ship."
            return _changed(sim, stn, stn.rebuild_module(act[1], act[2], s.cargo))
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
                        f"From {stn.sx},{stn.sy}, paid from its pool and|stores. Out of action for {SN.MOVE_S // 60} min."))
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
