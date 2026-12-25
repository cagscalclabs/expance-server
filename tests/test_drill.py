"""Testing a station's defenses (drill.py): the waves, what the pilot is shown, and that
nothing of it lasts or touches anyone else."""
import copy

import pytest

from expance_server import drill as DR
from expance_server import panel as PN
from expance_server import protocol as P
from expance_server import ships as SH
from expance_server import sim as S
from expance_server import stations as SN
from expance_server import vec as V
from expance_server.combat import Damage
from expance_server.galaxy import Galaxy
from expance_server.protocol import Action, ContactKind, PanelId, PanelKey, StatusFlags
from expance_server.ships import ItemId, PartId

from .test_stations import Clock, dock_at, finish, found, key, out_in_space, pilot, row_of

STRONG = (PartId.BEAM_LASER, PartId.BEAM_LASER, PartId.PLASMA_CANNON, PartId.TORPEDO_TUBE, PartId.HEAVY_SHIELD,
          PartId.HEAVY_SHIELD, PartId.FUSION_REACTOR, PartId.FUSION_REACTOR, PartId.DART_RACK)


def base(*parts, name="Ann"):
    clock = Clock()
    sim = S.Sim(Galaxy(7470), stations=SN.StationBook(None, clock), seed=1)
    pid, s = pilot(sim, name)
    out_in_space(sim, s)
    found(sim, pid, s)
    st = sim.book.of_owner(name)
    finish(sim, clock, pid, s, st)
    st.slots = 12
    st.modules += [[int(p), {}] for p in parts]
    SN.refit(sim, st)
    st.stock = {int(i): 200 for i in SN.SUPPLY_ITEMS}
    dock_at(sim, pid, s, st)
    return sim, pid, s, st


def begin(sim, pid):
    key(sim, pid, PanelId.STATION, PanelKey.OPEN)
    key(sim, pid, PanelId.STATION, PanelKey.TAB, tab=2)
    sim.drain(pid)
    key(sim, pid, PanelId.STATION, PanelKey.ENTER, row_of(sim, pid, "Test defenses"))
    return sim.drills.by_pilot.get(pid)


def enter(sim, pid, row=0):
    return key(sim, pid, PanelId.STATION, PanelKey.ENTER, row)


def fight(sim, pid):
    while sim.drills.watching(pid):
        sim.step()


def state(sim, st):
    o = sim.ships[st.ship]
    h = o.hull                               # (it recharges and mends a little in the tick it is put back)
    return copy.deepcopy(([round(x.structure / x.max_structure, 1) for x in h.sections], [round(x.armor) for x in h.sections],
                          [round(m.hp) for m in h.modules], round(h.keel, 2), round(o.shield / 50), round(o.capacitor / 20),
                          [(w.munition, w.mag) for w in o.weapons], st.stock, st.credits, st.steel, st.modules))


def leftovers(sim):
    return [o for o in sim.ships.values() if o.drill], [b for b in (*sim.bolts.values(), *sim.rockets.values())]


def test_a_base_is_tried_wave_by_wave_and_all_is_undone():
    sim, pid, s, st = base(*STRONG)
    o = sim.ships[st.ship]
    o.hull.sections[0].structure *= 0.8                           # (it had been hurt: so it is again after)
    was, cr = state(sim, st), sim.players[pid].credits
    pos, frame = V.sub(s.pos, o.pos), s.frame.fwd
    d = begin(sim, pid)
    msgs = sim.drain(pid)
    assert not next(m for m in msgs if isinstance(m, P.Status)).flags & StatusFlags.DOCKED      # to the view
    assert any("wave 1 of 4: 2 AI skiffs" in m.text for m in msgs if isinstance(m, P.Msg))
    for k, w in enumerate(DR.WAVES):
        foes = [sim.ships[i] for i in d.foes]
        assert [f.name for f in foes] == [w.name] * w.n and s.target in d.foes
        fight(sim, pid)
        assert leftovers(sim) == ([], []) and not st.foes
        msgs = sim.drain(pid)
        shown = next(i for i, m in enumerate(msgs) if isinstance(m, P.Panel))
        docked = [i for i, m in enumerate(msgs) if isinstance(m, P.Status) and m.flags & StatusFlags.DOCKED]
        assert docked and docked[0] < shown                      # or the client would put the panel away
        p = msgs[shown]
        assert p.panel == PanelId.STATION and p.flags & P.PANEL_SHOW and P.encode(p)
        if k + 1 < len(DR.WAVES):
            assert p.rows[0].cells.startswith("Next wave: ") and d.state == DR.REPORT
            hurt = state(sim, st)
            for _ in range(200):
                sim.step()                                       # it waits, as it is, for ENTER
            assert state(sim, st) == hurt
            assert "Here they come" in enter(sim, pid).note
            assert not sim.status_msg(pid).flags & StatusFlags.DOCKED
    assert d.state == DR.DONE and d.done[0][1].startswith("beaten") and len(d.done) == 4
    assert state(sim, st) == was and sim.players[pid].credits == cr
    assert s.watch == 0 and s.docked is not None and V.dist(V.sub(s.pos, o.pos), pos) < 1.0 and s.frame.fwd == frame
    p = enter(sim, pid)                                          # back to the station's own tab
    assert "station" in p.title and pid not in sim.drills.by_pilot


def test_a_weak_base_falls_and_is_not_lost(monkeypatch):
    sim, pid, s, st = base()
    was = state(sim, st)
    d = begin(sim, pid)
    sim.ships[st.ship].hull.keel = 1.0
    monkeypatch.setattr(sim.endgame, "station_gone", lambda *a: pytest.fail("no"))
    i = min(d.foes)
    for _ in range(40):
        sim.damage(sim.ships[st.ship], (1.0, 0.0, 0.0), Damage(kinetic=5000.0), i)
    sim.step()
    assert d.state == DR.DONE and "fell to the AI skiffs" in d.head
    assert st.ship in sim.ships and sim.book.of_owner("Ann") is st and state(sim, st) == was
    assert leftovers(sim)[0] == []


def test_the_view_goes_round_the_station_and_shows_its_state():
    sim, pid, s, st = base(*STRONG)
    begin(sim, pid)
    o = sim.ships[st.ship]
    a = sim.status_msg(pid)
    assert len(a.weapons) == min(P.MAX_WEAPONS, len(o.weapons)) and a.flags & StatusFlags.THIRD_PERSON
    o.hull.sections[0].structure = 0.0
    assert sim.status_msg(pid).sections[0] != a.sections[0]
    sim.step()
    assert s.pos == o.pos and sim.view_msg(pid).prims
    fwd = s.frame.fwd
    sim.set_input(pid, 1, P.Controls.YAW_RIGHT | P.Controls.FIRE)
    for _ in range(S.ticks(1)):
        sim.step()
    assert V.dot(fwd, s.frame.fwd) < 0.9 and not any(b.owner == pid for b in sim.bolts.values())
    for act in (Action.SPEED_UP, Action.WARP, Action.ENGAGE, Action.CLOAK, Action.FIRE_AT_WILL, Action.INTERPOSE):
        sim.action(pid, act)
        assert s.docked is not None and not s.warp and s.watch
    assert not sim.set_course(pid, s.sx, s.sy, 0) and s.docked is not None
    sim.drain(pid)
    sim.action(pid, Action.DOCK_ORBIT)                           # [y=]
    assert not s.watch and leftovers(sim) == ([], []) and sim.status_msg(pid).flags & StatusFlags.DOCKED
    assert any("Test over" in m.text for m in sim.drain(pid) if isinstance(m, P.Msg))


def test_nobody_else_is_hurt_paid_or_told():
    sim, pid, s, st = base(*STRONG)
    bob, b = pilot(sim, "Bob")
    out_in_space(sim, b)
    d = begin(sim, pid)
    o = sim.ships[st.ship]
    v = sim.ships[min(d.foes)]
    b.pos = V.add(v.pos, (800.0, 0.0, 0.0))
    sim.drain(bob)
    hull, mine = v.hull.integrity, b.hull.integrity
    big = Damage(kinetic=500.0)
    assert sim.damage(v, (1.0, 0.0, 0.0), big, bob) is None and v.hull.integrity == hull
    assert sim.damage(b, (1.0, 0.0, 0.0), big, v.id) is None and b.hull.integrity == mine
    assert not sim.engaged(bob)                                  # it is no fight of his
    assert sim.damage(v, (1.0, 0.0, 0.0), big, o.id) is not None
    fight(sim, pid)
    assert sim.players[bob].combat["kills"] == 0 and sim.players[pid].combat["kills"] == 0
    assert not any("attack" in m.text for m in sim.drain(bob) if isinstance(m, P.Msg))


def test_a_real_attack_ends_it_first(monkeypatch):
    sim, pid, s, st = base(*STRONG)
    bob, b = pilot(sim, "Bob")
    out_in_space(sim, b)
    d = begin(sim, pid)
    o = sim.ships[st.ship]
    b.pos = V.add(o.pos, (2000.0, 0.0, 0.0))
    o.hull.sections[1].structure = 1.0                           # what the test did ...
    for f in list(d.foes):
        sim._launch_rocket(sim.ships[f])
    sim.drain(pid)
    assert sim.damage(o, (1.0, 0.0, 0.0), Damage(kinetic=30.0), bob) is not None
    assert o.hull.sections[1].structure > 1.0                    # ... is undone, and his hit counts
    assert bob in st.foes and pid not in sim.drills.by_pilot and leftovers(sim)[0] == []
    assert any("real attack" in m.text for m in sim.drain(pid) if isinstance(m, P.Msg))
    assert not begin(sim, pid)                                   # and none begins while he is about


def test_a_real_bolt_may_end_it_in_mid_step():
    sim, pid, s, st = base(*STRONG)
    bob, b = pilot(sim, "Bob")
    out_in_space(sim, b)
    begin(sim, pid)
    o = sim.ships[st.ship]
    for _ in range(S.ticks(9)):
        sim.step()                                               # (shots in the air)
    b.pos = V.add(o.pos, (500.0, 0.0, 0.0))
    b.frame, b.target = V.Frame((-1.0, 0.0, 0.0)), o.id
    sim._fire_laser(b)
    first = sim.bolts.pop(max(sim.bolts))
    sim.bolts = {first.id: first, **sim.bolts}
    for _ in range(S.ticks(1)):
        sim.step()
    assert pid not in sim.drills.by_pilot and st.ship in sim.ships


@pytest.mark.parametrize("how", ["leave", "undock", "refit", "sign off"])
def test_whatever_interrupts_it_puts_the_base_back(how):
    sim, pid, s, st = base(*STRONG)
    o = sim.ships[st.ship]
    was = SN.hull_state(o.hull)
    begin(sim, pid)
    for _ in range(S.ticks(12)):
        sim.step()
    o.hull.sections[2].structure = 5.0
    SN.save_hulls(sim)
    assert st.hull == was                                        # what a crash would bring back
    if how == "leave":
        assert sim.ship_state(pid)["docked"] is not None
    elif how == "undock":
        s.docked, s.berth = None, 0
        sim.step()
    elif how == "refit":
        SN.refit(sim, st)
    else:
        sim.remove_player(pid)
    assert SN.hull_state(o.hull) == was and leftovers(sim) == ([], []) and not sim.drills.by_pilot


def test_clear_between_waves_ends_it_and_the_panel_comes_back_if_missed():
    sim, pid, s, st = base(*STRONG)
    begin(sim, pid)
    fight(sim, pid)
    p = key(sim, pid, PanelId.STATION, PanelKey.OPEN)            # (it was on the chart when the wave ended)
    assert p.title == "Defense test" and not p.flags & P.PANEL_SHOW
    for r in range(p.total):
        q = key(sim, pid, PanelId.STATION, PanelKey.SELECT, r)
        assert P.encode(q) and all(len(x) <= 39 for x in q.detail.split("|"))
        assert all(len(x.cells) <= P.PANEL_CELL for x in q.rows)
    assert key(sim, pid, PanelId.STATION, PanelKey.CLOSE) is None
    assert pid not in sim.drills.by_pilot and not s.watch
    assert "Kestrel" in key(sim, pid, PanelId.STATION, PanelKey.OPEN).title


def test_a_member_may_test_it_but_only_one_at_a_time():
    sim, pid, s, st = base(*STRONG)
    bob, b = pilot(sim, "Bob")
    st.members.append("Bob")
    dock_at(sim, bob, b, st)
    assert begin(sim, bob) is not None and begin(sim, pid) is None
    assert not any(o.kind == ContactKind.HOSTILE and o.drill and o.cargo.get(ItemId.STEEL) for o in sim.ships.values())


def test_the_attackers_could_be_built_and_get_better():
    for w in DR.WAVES:
        SH.validate(w.design)
    assert len(DR.WAVES) == 4 and [w.n for w in DR.WAVES] == sorted(w.n for w in DR.WAVES)
    assert DR.WAVES[2].design.mods and DR.WAVES[3].design.mods and PN.WINDOW
