"""Testing a station's defenses (drill.py): the waves, what the pilot is shown, and that
nothing of it lasts or touches anyone else."""
import copy

import pytest

from expance_server import battles as BT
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
    st = sim.book.owned(name)[-1]
    finish(sim, clock, pid, s, st)
    st.slots = 12
    st.modules += [[int(p), {}] for p in parts]
    SN.refit(sim, st)
    st.stock = {int(i): 200 for i in SN.SUPPLY_ITEMS}
    dock_at(sim, pid, s, st)
    return sim, pid, s, st


def begin(sim, pid):
    key(sim, pid, PanelId.STATION, PanelKey.OPEN)
    key(sim, pid, PanelId.STATION, PanelKey.TAB, tab=len(PN._tabs(sim, sim.ships[pid])) - 1)
    sim.drain(pid)
    key(sim, pid, PanelId.STATION, PanelKey.ENTER, row_of(sim, pid, "Test defenses, AI"))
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
    assert any("duel 1 of 5: 1 recruit skiff" in m.text.lower() for m in msgs if isinstance(m, P.Msg))
    # run two duel waves to verify the structure (10 waves total is too slow to exhaustively test)
    for k in range(2):
        w = DR.WAVES[k]
        foes = [sim.ships[i] for i in d.foes]
        assert [f.name for f in foes] == [w.name] * w.n and s.target in d.foes
        fight(sim, pid)
        assert leftovers(sim) == ([], []) and not st.foes
        msgs = sim.drain(pid)
        shown = next(i for i, m in enumerate(msgs) if isinstance(m, P.Ui))
        docked = [i for i, m in enumerate(msgs) if isinstance(m, P.Status) and m.flags & StatusFlags.DOCKED]
        assert docked and docked[0] < shown                      # or the client would put the panel away
        p = msgs[shown]
        assert p.class_ == P.UiClass.DOCK and P.encode(p)
        assert p.rows[0].cells.startswith("Next wave: ") and d.state == DR.REPORT
        hurt = state(sim, st)
        for _ in range(200):
            sim.step()                                           # it waits, as it is, for ENTER
        assert state(sim, st) == hurt
        assert "Here they come" in enter(sim, pid).note
        assert not sim.status_msg(pid).flags & StatusFlags.DOCKED
    assert d.done[0][1].startswith("beaten")
    sim.drills.stop(pid)                                         # end early: restoration is what matters
    assert state(sim, st) == was and sim.players[pid].credits == cr
    assert s.watch == 0 and s.docked is not None and V.dist(V.sub(s.pos, o.pos), pos) < 1.0 and s.frame.fwd == frame
    p = key(sim, pid, PanelId.STATION, PanelKey.OPEN)
    assert "Kestrel" in p.title and pid not in sim.drills.by_pilot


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
    assert d.state == DR.DONE and "fell to the Recruit skiffs" in d.head
    assert st.ship in sim.ships and sim.book.owned("Ann")[-1] is st and state(sim, st) == was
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
    assert p.title == "Defense test"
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
    assert len(DR.WAVES) == 10
    duel_waves = DR.WAVES[:DR.DUEL_COUNT]
    siege_waves = DR.WAVES[DR.DUEL_COUNT:]
    assert all(w.n == 1 for w in duel_waves)                     # every duel is 1v1
    assert [w.n for w in siege_waves] == sorted(w.n for w in siege_waves)   # sieges escalate
    assert any(w.design.mods for w in DR.WAVES) and PN.WINDOW


def test_half_of_what_a_wave_did_to_everything_is_mended_before_the_next():
    sim, pid, s, st = base(PartId.RADIATOR, PartId.SHIELD, PartId.ARMOR, PartId.LASER)
    begin(sim, pid)
    o, d = sim.ships[st.ship], sim.drills.by_pilot[pid]
    h = o.hull
    fresh = [m.hp for m in h.modules]

    def hurt(k):
        for m in h.modules:
            m.hp *= k
        for x in h.sections:
            x.structure, x.armor = x.structure * k, x.armor * k
        h.keel *= k
    hurt(0.6)
    h.modules[1].hp = 0.0                             # one destroyed
    sim.drills.next(d)
    assert h.modules[1].hp == pytest.approx(fresh[1] / 2) and h.modules[1].online
    assert all(m.hp == pytest.approx(0.8 * f) for k, (m, f) in enumerate(zip(h.modules, fresh)) if k != 1)
    assert any(x.max_armor for x in h.sections)
    for x in h.sections:
        assert x.structure == pytest.approx(0.8 * x.max_structure)
        assert x.armor == pytest.approx(0.8 * x.max_armor)
    assert h.keel == pytest.approx(0.8 * h.max_keel)
    hurt(0.5)                                         # half of this wave's: not of the one before
    sim.drills.next(d)
    assert h.keel == pytest.approx(0.6 * h.max_keel)
    assert h.modules[0].hp == pytest.approx(0.6 * fresh[0])


# ---- attacking it oneself

def go(sim, pid):
    key(sim, pid, PanelId.STATION, PanelKey.OPEN)
    key(sim, pid, PanelId.STATION, PanelKey.TAB, tab=2)
    sim.drain(pid)
    key(sim, pid, PanelId.STATION, PanelKey.ENTER, row_of(sim, pid, "Test defenses, self"))
    return sim.drills.by_pilot.get(pid)


def ship(sim, pid):
    s, p = sim.ships[pid], sim.players[pid]
    return copy.deepcopy(([round(x.structure, 1) for x in s.hull.sections], [round(x.armor, 1) for x in s.hull.sections],
                          [round(m.hp, 1) for m in s.hull.modules], round(s.hull.keel, 2),
                          [(w.munition, w.mag) for w in s.weapons], dict(s.cargo), s.gas, p.credits, set(p.blueprints),
                          s.docked, s.berth, s.spar, s.destroyed))


def ready(*parts):
    sim, pid, s, st = base(*parts)
    s.cargo[ItemId.ROCKET] = 5
    sim.players[pid].blueprints = {int(PartId.CLOAK)}
    s.hull.sections[2].structure *= 0.9                          # (not as new: so it is again after)
    return sim, pid, s, st, sim.ships[st.ship]


def same(sim, pid, st, was):
    now = ship(sim, pid)                     # (docked again, its hull is mended a little every tick)
    assert now[0] == pytest.approx(was[0][0], abs=1.1) and now[1:] == was[0][1:]
    return state(sim, st) == was[1] and not sim.ships[pid].warp \
        and not leftovers(sim)[1] and pid not in st.foes


def test_both_tests_are_on_the_station_tab():
    sim, pid, s, st = base()
    open_ = [r.cells for r in PN._rows_station(sim, pid, s, PN._ui(sim, pid))]
    i = open_.index("Test defenses, AI waves")
    assert open_[i + 1] == "Test defenses, self"


def test_a_pilot_attacks_their_own_base_and_loses_nothing():
    sim, pid, s, st, o = ready(*STRONG)
    was = ship(sim, pid), state(sim, st)
    pos, fwd = V.sub(s.pos, o.pos), s.frame.fwd
    d = go(sim, pid)
    msgs = sim.drain(pid)
    assert not next(m for m in msgs if isinstance(m, P.Status)).flags & StatusFlags.DOCKED
    assert all(len(m.text) <= 96 for m in msgs if isinstance(m, P.Msg))
    assert s.docked is None and s.target == o.id and sim._hostile_to(s, o)
    assert sim.dist(s, o) == pytest.approx(DR.START_R, rel=0.01)
    assert sim.damage(o, (1.0, 0.0, 0.0), Damage(kinetic=9000.0), pid) is not None and state(sim, st) != was[1]
    assert not any("under attack" in m.text for m in sim.drain(pid) if isinstance(m, P.Msg))
    s.cargo.clear()                                              # whatever becomes of the hold
    s.pos = V.add(o.pos, (1200.0, 0.0, 0.0))
    for _ in range(S.ticks(110)):                                # it shoots them down by itself
        sim.step()
        if d.state == DR.DONE:
            break
    assert d.lost and d.head.startswith("It brought you down in")
    assert same(sim, pid, st, was)
    assert V.dist(V.sub(s.pos, o.pos), pos) < 1.0 and s.frame.fwd == fwd
    assert sim.players[pid].combat["deaths"] == 0
    msgs = sim.drain(pid)
    assert any(isinstance(m, P.Status) and m.flags & StatusFlags.DOCKED for m in msgs)
    p = next(m for m in msgs if isinstance(m, P.Ui))
    assert p.title == "Defense test" and P.encode(p)
    for r in range(p.total):
        q = key(sim, pid, PanelId.STATION, PanelKey.SELECT, r)
        assert P.encode(q) and all(len(x) <= 39 for x in q.detail.split("|"))
    assert "station" in enter(sim, pid).title and not sim.drills.by_pilot
    sim.step()
    assert same(sim, pid, st, was)


def test_the_base_can_be_brought_down_and_is_still_there(monkeypatch):
    sim, pid, s, st, o = ready()
    was = ship(sim, pid), state(sim, st)
    monkeypatch.setattr(sim.endgame, "station_gone", lambda *a: pytest.fail("no"))
    d = go(sim, pid)
    o.hull.keel = 1.0
    for _ in range(40):
        sim.damage(o, (1.0, 0.0, 0.0), Damage(kinetic=5000.0), pid)
    sim.step()
    assert d.state == DR.DONE and d.head.startswith("You brought it down in")
    assert st.ship in sim.ships and same(sim, pid, st, was) and sim.players[pid].combat["kills"] == 0


@pytest.mark.parametrize("how", ["y=", "far", "warp", "quiet", "crash", "dock", "save", "sign off", "refit", "real"])
def test_however_the_attack_ends_all_is_as_it_was(how):
    sim, pid, s, st, o = ready(*STRONG)
    bob, b = pilot(sim, "Bob")
    out_in_space(sim, b)
    was = ship(sim, pid), state(sim, st)
    d = go(sim, pid)
    s.hull.sections[0].structure = 3.0
    o.hull.sections[1].structure = 3.0
    s.cargo.clear()
    if how == "y=":
        sim.action(pid, Action.DOCK_ORBIT)
        assert d.head.startswith("You broke off after")
    elif how == "far":
        s.pos = V.add(o.pos, (DR.LEASH + 500.0, 0.0, 0.0))
        sim.step()
    elif how == "warp":
        s.warp = True
        sim.step()
    elif how == "quiet":
        d.last = sim.ticks - DR.QUIET_TICKS - 1
        sim.step()
    elif how == "crash":
        sim._crash(s, 0)
        sim.step()
        assert d.lost
    elif how == "dock":
        sim._dock(s, 0)                                          # (at whatever is close)
    elif how == "save":
        saved = sim.ship_state(pid, leaving=False)               # what a crash would bring back
        assert saved["sections"][0][0] > 3.0 and sim.spars.cargo(pid)[ItemId.ROCKET] == 5
        assert sim.drills.flying(pid) is d
        saved = sim.ship_state(pid)
        assert saved["docked"] is not None and saved["berth"] == st.id
    elif how == "sign off":
        hull = was[1]
        sim.remove_player(pid)
        assert state(sim, st) == hull and not sim.drills.by_pilot
        return
    elif how == "refit":
        SN.refit(sim, st)
    else:
        b.pos = V.add(o.pos, (2000.0, 0.0, 0.0))
        assert sim.damage(o, (1.0, 0.0, 0.0), Damage(kinetic=30.0), bob) is not None
        assert bob in st.foes and ship(sim, pid) == was[0] and not sim.drills.by_pilot
        return
    assert same(sim, pid, st, was)


def test_nobody_else_has_a_part_in_it():
    sim, pid, s, st, o = ready(*STRONG)
    bob, b = pilot(sim, "Bob")
    out_in_space(sim, b)
    v = sim.spawn_vex(o.sx, o.sy, V.add(o.pos, (3000.0, 0.0, 0.0)))
    go(sim, pid)
    big, side = Damage(kinetic=500.0), (1.0, 0.0, 0.0)
    for x, by in ((s, bob), (s, v.id), (v, pid), (b, pid)):
        assert sim.damage(x, side, big, by) is None
    assert sim.damage(s, side, Damage(kinetic=1.0), o.id) is not None
    # someone else's dogfight is no matter
    sim.spars.live.append(__import__("expance_server.spar", fromlist=["Spar"]).Spar(bob, 9999, sim.ticks))
    assert sim.damage(o, side, Damage(kinetic=1.0), pid) is not None
    sim.spars.live.clear()
    # and in a dogfight's way: no trading, no workshop
    assert s.spar == o.id and "already" in sim.drills.start(bob, st)


def test_the_pilots_own_weapons_reach_it_and_its_reach_them():
    sim, pid, s, st, o = ready(*STRONG)
    was = ship(sim, pid), state(sim, st)
    d = go(sim, pid)
    assert sim.set_target(pid, o.id, follow=True)                # the autopilot flies the attack
    dealt = taken = 0
    for _ in range(S.ticks(1)):
        sim.step()
    assert o.target == 0 and not sim.bolts                       # it waits to be hit, as with anyone
    sim.set_input(pid, 1, P.Controls.FIRE)
    for k in range(S.ticks(90)):
        if k % S.ticks(5) == 0:
            sim.action(pid, Action.FIRE_AT_WILL)
        sim.step()
        assert sim.view_msg(pid) is not None
        if d.state == DR.DONE:
            break
        dealt = max(dealt, sim.shield_max(o) - o.shield + (1.0 - o.hull.integrity))
        taken = max(taken, 1.0 - s.hull.integrity)
    assert dealt > 0 and (taken > 0 or d.lost)
    sim.action(pid, Action.DOCK_ORBIT)
    assert d.state == DR.DONE and same(sim, pid, st, was)


# ---- not filmed (battles.py)
def recorded(sim, rec, while_):
    """Step while `while_()`, recording; how many battles it opened."""
    opened = set()
    while while_():
        sim.step()
        rec.observe(sim)
        opened |= {b.id for b in rec.battles}
    return len(opened)


def test_the_waves_are_not_filmed(tmp_path):
    # (this base looses a round at a ship that is gone in the same tick: it was a "battle")
    sim, pid, s, st = base(PartId.PLASMA_CANNON, PartId.PLASMA_CANNON, PartId.TORPEDO_TUBE, PartId.DART_RACK,
                           PartId.HEAVY_SHIELD, PartId.FUSION_REACTOR, PartId.FUSION_REACTOR)
    done = []
    rec = BT.Recorder(tmp_path, done.append)
    begin(sim, pid)
    for _ in range(6):
        assert recorded(sim, rec, lambda: sim.drills.watching(pid)) == 0
        enter(sim, pid)
    assert not done and not rec.offers and not list(tmp_path.iterdir())


def test_attacking_your_own_base_is_not_filmed_but_a_real_attack_is(tmp_path):
    sim, pid, s, st = base(*STRONG)
    o = sim.ships[st.ship]
    done = []
    rec = BT.Recorder(tmp_path, done.append)
    key(sim, pid, PanelId.STATION, PanelKey.OPEN)
    key(sim, pid, PanelId.STATION, PanelKey.TAB, tab=len(PN._tabs(sim, s)) - 1)
    key(sim, pid, PanelId.STATION, PanelKey.ENTER, row_of(sim, pid, "Test defenses, self"))
    assert sim.drills.testing(pid) and sim.drills.testing(o.id)
    s.pos = V.add(o.pos, V.mul(V.norm(V.sub(s.pos, o.pos)), 2500.0))
    end = sim.ticks + S.ticks(8)

    def shooting():
        s.target = o.id
        s.frame = V.Frame(V.norm(V.sub(o.pos, s.pos)))
        if sim.ticks % 4 == 0:
            sim._fire_laser(s)
        return sim.ticks < end and sim.drills.flying(pid)         # (it may bring them down first)
    before = sim.ticks
    assert recorded(sim, rec, shooting) == 0
    assert sim.drills.by_pilot[pid].last > before                 # (it did come to blows)
    sim.drills.stop(pid)
    assert not sim.drills.testing(pid) and not sim.drills.testing(o.id)
    # a real attacker on the same base: recorded, and kept without being asked
    v = sim.spawn_vex(o.sx, o.sy, V.add(o.pos, (3000.0, 0.0, 500.0)))
    v.raid = st.id
    end = sim.ticks + S.ticks(6)

    def raid():
        v.target = o.id
        v.frame = V.Frame(V.norm(V.sub(o.pos, v.pos)))
        if sim.ticks % 4 == 0 and v.id in sim.ships:
            sim._fire_laser(v)
        return sim.ticks < end
    assert not rec.take_notices() and rec.keep(pid, sim.ticks).startswith("No battle")      # (nor asked about)
    assert recorded(sim, rec, raid) == 1
    rec.battles[0].players[pid] = "Ann"                           # (she was out there too)
    sim.discard(v.id)
    recorded(sim, rec, lambda: rec.battles)
    assert len(done) == 1 and done[0].is_file()
    assert rec.take_notices() == [(pid, rec.answer)]              # told, not asked: it is queued already
    assert rec.keep(pid, sim.ticks) == "That battle is being filmed already." and len(done) == 1
    recorded(sim, rec, lambda: rec.offers)
    assert done[0].is_file()
