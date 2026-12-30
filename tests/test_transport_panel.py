"""The transporter's screen (panel 7, protocol 1.37): it opens as the
calculator asks for it, and what it answers fits on the wire."""
import dataclasses
import random

import pytest

from expance_server import protocol as P
from expance_server import ships as SH
from expance_server import transport as TR
from expance_server import vec as V
from expance_server.ships import ItemId
from tests.test_physics import WARDEN, sol
from tests.test_sim import pilot


def fitted():
    """A Warden with a teleporter for one of its other modules, shields down."""
    slots = [list(r) for r in WARDEN.slots]
    sec, k = next((i, j) for i, r in enumerate(slots) for j, p in enumerate(r) if p == SH.PartId.CARGO_HOLD)
    slots[sec][k] = SH.PartId.QTEL
    sim, pid, s = sol(design=dataclasses.replace(WARDEN, slots=tuple(map(tuple, slots))))
    s.docked, s.facets = None, {}
    return sim, pid, s


def ask(sim, pid, sub, key):
    return sim.panel_op(pid, P.UiAck(P.UiClass.TRANSPORT, sub, 0, 0, key))


@pytest.mark.parametrize("sub", [0, 1])
def test_the_transporter_screen_opens_and_goes_on_the_wire(sub):
    sim, pid, s = fitted()
    ui = ask(sim, pid, sub, P.PanelKey.OPEN)
    assert ui.class_ == P.UiClass.TRANSPORT and ui.title == "Transporter"
    assert P.encode(ui)
    for key in (P.PanelKey.SELECT, P.PanelKey.SECOND, P.PanelKey.ALPHA):
        got = ask(sim, pid, sub, key)
        assert got is not None and P.encode(got)


def test_it_stays_shut_with_the_shields_up():
    sim, pid, s = fitted()
    s.facets = {0: 10.0}
    ui = ask(sim, pid, 0, P.PanelKey.OPEN)
    assert ui.class_ == P.UiClass.TRANSPORT and "shields" in ui.note and P.encode(ui)


def test_no_teleporter_is_refused_not_a_crash():
    sim, pid, s = sol()
    s.docked = None
    ui = ask(sim, pid, 0, P.PanelKey.OPEN)
    assert ui.note.startswith("!No quantum teleporter") and P.encode(ui)


# ---- what it does: intrusions and cargo (transport.py)

def two(**levels):
    """Two pilots 5 km apart, far from any Waypoint, shields down; the first has a
    teleporter with these upgrades."""
    slots = [list(r) for r in WARDEN.slots]
    sec, k = next((i, j) for i, r in enumerate(slots) for j, p in enumerate(r) if p == SH.PartId.RADIATOR)
    slots[sec][k] = SH.PartId.QTEL
    sim, a, s = sol(design=dataclasses.replace(WARDEN, slots=tuple(map(tuple, slots))))
    b, t = pilot(sim, WARDEN, "Bee")
    sim.pvp = True
    for o in (s, t):
        o.docked, o.vel, o.cargo = None, V.ZERO, {}
        o.pos, o.shield_cd = (4e12, 0.0, 0.0), 10 ** 9
    t.pos = V.add(s.pos, (5_000.0, 0.0, 0.0))
    s.facets, t.facets = {}, {}
    m, = s.hull.working(SH.PartId.QTEL)
    m.tech = dataclasses.replace(m.tech, **levels)
    s.capacitor = 60.0
    return sim, a, s, b, t


def steps(sim, n):
    for _ in range(n):
        sim.ticks += sim.n
        for pid in list(sim.players):
            TR.tick_intrusion(sim, pid)


def said(sim, pid):
    return [m.text for m in sim.drain(pid) if isinstance(m, P.Msg)]


def test_alpha_on_a_pilot_sends_cargo_and_the_world_goes_on():
    """(It once asked for a trade nobody could accept, and every step failed from then on.)"""
    sim, a, s, b, t = two()
    s.cargo = {ItemId.STEEL: 12, ItemId.FREIGHT: 2}
    ui = ask(sim, a, 0, P.PanelKey.OPEN)
    assert [r.cells.split("|")[0] for r in ui.rows] == ["Bee"]
    ui = ask(sim, a, 0, P.PanelKey.ALPHA)
    assert ui.flags & P.UI_F_BACK and [r.cells.split("|")[0] for r in ui.rows] == [SH.ITEMS[ItemId.STEEL].name]
    assert P.encode(ui)
    ask(sim, a, 0, P.PanelKey.ENTER)
    assert s.cargo[ItemId.STEEL] == 11 and t.cargo == {ItemId.STEEL: 1}
    ask(sim, a, 0, P.PanelKey.SECOND)
    assert s.cargo[ItemId.STEEL] == 1 and t.cargo == {ItemId.STEEL: 11}
    assert sim.players[a].cargo_dirty and sim.players[b].cargo_dirty
    ui = ask(sim, a, 0, P.PanelKey.STAT)
    assert not ui.flags & P.UI_F_BACK and ui.rows[0].cells.startswith("Bee")
    for _ in range(100):
        sim.step()


def test_sending_takes_power_and_less_with_efficiency():
    kg, spent = SH.ITEMS[ItemId.STEEL].mass_kg, []
    for level in range(4):
        sim, a, s, b, t = two(efficiency_level=level)
        s.cargo = {ItemId.STEEL: 20}
        n, why = TR.beam_cargo(sim, a, b, ItemId.STEEL, 20)
        assert n == 20 and not why
        spent.append(60.0 - s.capacitor)
        assert spent[-1] == pytest.approx(max(1.0, 20 * kg / (500, 750, 1000, 1500)[level]))
    assert spent == sorted(spent, reverse=True) and spent[-1] < spent[0]


def test_nothing_is_sent_that_cannot_arrive():
    sim, a, s, b, t = two()
    s.cargo = {ItemId.STEEL: 5, ItemId.FREIGHT: 1}
    assert TR.beam_cargo(sim, a, b, ItemId.FREIGHT, 1)[0] == 0
    s.capacitor = 0.0
    assert TR.beam_cargo(sim, a, b, ItemId.STEEL, 1) == (0, "Not enough power.")
    s.capacitor = 60.0
    t.facets = {0: 5.0}
    assert TR.beam_cargo(sim, a, b, ItemId.STEEL, 1)[0] == 0
    t.facets, t.sx = {}, t.sx + 5                       # the same place, in a sector far away
    assert TR.beam_cargo(sim, a, b, ItemId.STEEL, 1) == (0, "Target out of range.")
    t.sx -= 5
    t.cargo = {ItemId.STEEL: sim.hold_capacity(t) // SH.ITEMS[ItemId.STEEL].mass_kg}
    assert TR.beam_cargo(sim, a, b, ItemId.STEEL, 1) == (0, "Their hold has no room for it.")
    assert s.cargo == {ItemId.STEEL: 5, ItemId.FREIGHT: 1}


@pytest.mark.parametrize("level", [0, 3])
def test_an_intrusion_takes_power_and_ends_with_its_uses(level):
    sim, a, s, b, t = two(intrusion_level=level)
    s.capacitor = 1000.0
    assert TR.begin_intrusion(sim, a, b) == ""
    steps(sim, TR.INTRUSION_TICK * (level + 1))
    assert s.active_intrusion is None
    assert 1000.0 - s.capacitor == pytest.approx((level + 1) * 2.0 * 5.0 * (level + 1), rel=0.02)
    got = said(sim, a)
    assert sum(x.startswith("Intrusion: ") for x in got) == level + 1 and got[-1] == "Intrusion ended: all uses spent."


def test_an_intrusion_without_power_ends():
    sim, a, s, b, t = two()
    s.capacitor = 5.0
    assert TR.begin_intrusion(sim, a, b) == "Not enough power for the beam."
    s.capacitor = 60.0
    assert TR.begin_intrusion(sim, a, b) == ""
    s.capacitor = 0.0
    steps(sim, 1)
    assert s.active_intrusion is None and s.capacitor == 0.0


def test_scramble_hides_the_beam_and_a_trace_is_an_attack():
    traced = []
    for level in (0, 3):
        sim, a, s, b, t = two(scramble_level=level)
        tech, n = TR._teleporter(s), 0
        random.seed(5)
        for _ in range(400):
            sim.players[b].cloak_backtrace_stacks.clear()
            n += TR._backtrace_check(sim, s, t, sim.players[b], tech.scramble_bonus)
        traced.append(n)
    assert traced[1] < traced[0] - 80
    sim, a, s, b, t = two()
    sim.players[b].cloak_backtrace_stacks["pilot"] = 3
    TR._backtrace_check, was = (lambda *x: True), TR._backtrace_check
    try:
        TR.begin_intrusion(sim, a, b)
        steps(sim, TR.INTRUSION_TICK)
    finally:
        TR._backtrace_check = was
    assert sim.standing(t, s) == P.ContactKind.FOE


def test_it_cannot_do_what_a_shot_could_not():
    sim, a, s, b, t = two()
    sim.pvp = False
    assert TR.begin_intrusion(sim, a, b) == "Not against this ship."
    sim.pvp = True
    sim.fair.blocked = lambda x, y: (x, y) == (a, b)
    assert TR.begin_intrusion(sim, a, b) == "Not against this ship."


def test_one_that_fails_does_not_stop_the_world():
    sim, a, s, b, t = two()
    s.active_intrusion = {"mode": "trade_pending", "target": b}
    sim.step()
    assert s.active_intrusion is None
    sim.step()
