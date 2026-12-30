"""Player stations (stations.py) and the PANEL screens (panel.py): founding
and finishing one, docking, modules and their levels, the pool, members,
attacks; the Buy / Sell carts and storage at the Waypoint."""
import json

import pytest

from expance_server import panel as PN
from expance_server import protocol as P
from expance_server import ships as SH
from expance_server import sim as S
from expance_server import stations as SN
from expance_server import tech as T
from expance_server import vec as V
from expance_server import webmap as WM
from expance_server.combat import Damage
from expance_server.galaxy import HOME, LS, Galaxy
from expance_server.protocol import Action, ContactKind, PanelId, PanelKey
from expance_server.ships import ItemId, PartId

PATROL = SH.TEMPLATES[0].design
WARDEN = SH.TEMPLATES[3].design


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def world(clock):
    return S.Sim(Galaxy(7470), stations=SN.StationBook(None, clock))


def pilot(sim, name="Ann", design=PATROL, credits=200_000):
    pid = sim.add_player(name, credits)
    s = sim.launch(pid, design)
    sim.drain(pid)
    return pid, s


def out_in_space(sim, s, x=1000.0):
    """Empty space in the home sector, far from everything, at rest."""
    s.docked, s.berth, s.orbit = None, 0, None
    s.pos = (x * LS, -3000 * LS, 0.0)
    s.frame = V.Frame((1.0, 0.0, 0.0))
    s.vel, s.set_speed = V.ZERO, 0.0
    s.ref = sim.frame_at(s.sx, s.sy, s.pos)


def key(sim, pid, panel, k, row=0, tab=0, text=""):
    return sim.panel_op(pid, P.PanelOp(panel, tab, row, k, text))


def row_of(sim, pid, text):
    """Index of the first row of the open panel whose cells start with text; on a
    station's Base Inv or Base Build, the one of them that has it is turned to."""
    ui, s = sim.players[pid].ui, sim.ships[pid]
    own = [i for i, (k, _) in enumerate(PN._tabs(sim, s)) if k in PN.OWN] if ui.panel == PanelId.STATION else []
    for tab in dict.fromkeys((ui.tab, *(own if ui.tab in own else ()))):
        ui.tab = tab
        for i, r in enumerate(PN._rows(sim, pid)):
            if r.cells.startswith(text):
                return i
    raise StopIteration(text)


def page(sim, pid, text, tab=2):
    """[stat] on the row starting with text."""
    return key(sim, pid, PanelId.STATION, PanelKey.STAT, row_of(sim, pid, text), tab)


def found(sim, pid, s, name="Kestrel"):
    sim.action(pid, Action.DOCK_ORBIT)
    if s.orbit is not None:                      # by a planet: into orbit, out, and again
        at = s.pos
        sim.drain(pid)
        sim.action(pid, Action.DOCK_ORBIT)
        assert s.orbit is None and any("[y=] now" in m.text for m in sim.drain(pid) if isinstance(m, P.Msg))
        s.vel = V.ZERO
        sim.action(pid, Action.DOCK_ORBIT)
        assert V.dist(at, s.pos) < 1.0
    (p,) = [m for m in sim.drain(pid) if isinstance(m, P.Ui)]
    assert p.class_ == P.UiClass.DOCK and p.sub == P.UiSub.SPACE
    p = key(sim, pid, PanelId.SPACE, PanelKey.TEXT, 0, text=name)
    st = sim.book.owned(sim.players[pid].name)[-1]
    assert st is not None, p.note
    return st


def finish(sim, clock, pid, s, st):
    s.cargo[ItemId.STEEL] = SN.STATION_STEEL
    key(sim, pid, PanelId.SPACE, PanelKey.ENTER, 0)
    assert st.built == SN.STATION_STEEL and st.done_at
    clock.t = st.done_at + 1
    for _ in range(S.CK.TICK_RATE):
        sim.step()
    assert st.complete(clock.t) and st.modules


def dock_at(sim, pid, s, st):
    o = sim.ships[st.ship]
    s.pos = V.add(o.pos, (SN.STATION_RADIUS + 100, 0.0, 0.0))
    s.vel, s.set_speed = V.ZERO, 0.0
    sim.action(pid, Action.DOCK_ORBIT)


def open_station(sim, pid, tab=0):
    p = key(sim, pid, PanelId.STATION, PanelKey.OPEN, 0, tab=0xFF)
    if tab:
        p = key(sim, pid, PanelId.STATION, PanelKey.TAB, tab=tab)
    return p


# ---- upgrade levels ---------------------------------------------------------------------

def test_ships_take_three_levels_and_stations_ten():
    assert T.SHIP_MAX_UPGRADE_LEVELS == 3 and T.BASE_MAX_UPGRADE_LEVELS == 10
    assert T.max_level(T.StatId.DAMAGE) == 3
    assert T.max_level(T.StatId.DAMAGE, base=True) == 10
    assert T.max_level(T.StatId.WARP, base=True) == len(T.WARP_STEPS)   # no more than its steps
    # a "less" stat bottoms out at LESS_FLOOR however high it goes
    assert T.boosted(1.0, T.StatId.RATE, 10) == pytest.approx(T.LESS_FLOOR)


def test_the_starbase_frame_has_a_realistic_mass():
    f = SH.FRAMES[SH.FrameId.STARBASE]
    # bigger than the ISS (about 420 t), well short of a carrier (100,000 t)
    assert 1_000 <= f.mass <= 10_000 and not f.player


# ---- founding and finishing ---------------------------------------------------------------

def test_founding_charges_and_puts_a_site_in_space_but_not_on_the_chart(world):
    pid, s = pilot(world)
    out_in_space(world, s)
    c0 = world.players[pid].credits
    st = found(world, pid, s)
    assert world.players[pid].credits == c0 - SN.STATION_COST
    o = world.ships[st.ship]
    assert o.kind == ContactKind.STARBASE and o.radius == SN.STATION_RADIUS
    assert V.dist(o.pos, V.add(s.pos, (SN.STATION_DEPLOY, 0, 0))) < 1.0
    info = world.galaxy.sector(s.sx, s.sy)
    assert len(world.sector_msg(pid).bodies) == len(info.bodies)       # not charted yet
    assert any(c.id == o.id for c in world.contacts_msg(pid).contacts)  # but there in space
    snap = WM.snapshot(world, "galaxy", 0)
    assert not any(b["kind"] == "station" and b["name"] == "Kestrel"
                   for sec in snap["sectors"] for b in sec["bodies"])
    assert not any(x["id"] == o.id for x in snap["ships"])
    # one each
    assert "in this sector" in PN.site_problem(world, s)


def by_the_sun(sim, s, ls):
    info = sim.galaxy.sector(*HOME)
    sun = next(i for i, b in enumerate(info.bodies) if b.kind == P.BodyKind.STAR)
    out_in_space(sim, s)
    s.pos = V.add(sim.body_pos(info, sun), (0.0, ls * LS, 0.0))
    s.ref = -2


@pytest.mark.parametrize("ls,radiators", [(160, 0), (100, 0), (72, 1), (28, 2)])
def test_a_station_near_the_sun_comes_with_its_radiators_and_lasts(world, ls, radiators):
    pid, s = pilot(world)
    by_the_sun(world, s, ls)
    c0 = world.players[pid].credits
    assert PN.site_problem(world, s) == ""
    st = found(world, pid, s)
    cost = SN.STATION_COST + radiators * 600
    assert c0 - world.players[pid].credits == cost
    assert SN.starlight(world, st.sx, st.sy, st.pos) > 0 or ls > 158
    s.pos = V.add(world.ships[st.ship].pos, (SN.STATION_RADIUS + 1000.0, 0.0, 0.0))
    finish(world, world.book.clock, pid, s, st)
    assert [m[0] for m in st.modules] == [SN.FIRST_GENERATOR] + [SH.PartId.RADIATOR] * radiators
    ship = world.ships[st.ship]
    for _ in range(S.CK.ticks(180)):
        SN.step(world, ship)
        ship.hull.step_heat(ship.eff(P.System.COOLING), world.dt)
        world.ticks += world.n
    assert max(x.heat for x in ship.hull.sections) < 5.0 and ship.hull.integrity == 1.0 and not st.trouble
    if radiators:
        assert SN.needs(world, st, 1) and not SN.needs(world, st, 0)
        st.modules.append([int(SH.PartId.RADIATOR), {}])
        assert not SN.needs(world, st, 1)                 # (one to spare)


def test_by_a_brighter_star_it_burns_without_them(world, monkeypatch):
    pid, s = pilot(world)
    by_the_sun(world, s, 28)
    monkeypatch.setattr(S, "HEAT_FLUX_K", 30.0)
    assert "Too hot" in PN.site_problem(world, s)               # more than MAX_KIT can carry
    monkeypatch.setattr(S, "HEAT_FLUX_K", 9.3)
    assert PN.site_problem(world, s) == ""
    st = found(world, pid, s)
    finish(world, world.book.clock, pid, s, st)
    assert len(st.modules) == 4
    ship = world.ships[st.ship]
    for m in ship.hull.by_part[SH.PartId.RADIATOR]:
        m.hp = 0.0
    world.drain(pid)
    s.pos = V.add(s.pos, (5e10, 5e11, 0.0))
    ship.hull.repair_step = lambda *a, **k: None                # (kept shot up)
    texts = []
    for _ in range(S.CK.ticks(1800)):
        world.step()
        texts += [m.text for m in world.drain(pid) if isinstance(m, P.Msg)]
        if not world.book.owned("Ann"):
            break
    assert any("overheating" in x for x in texts)
    assert any("destroyed by the heat" in x for x in texts)


@pytest.mark.parametrize("where,why", [("waypoint", "Too near"), ("sun", "Gravity"),
                                       ("credits", "costs")])
def test_a_site_is_refused_where_it_cannot_stand(world, where, why):
    pid, s = pilot(world, credits=10 if where == "credits" else 200_000)
    if where == "waypoint":
        pass                                     # launched beside it
    elif where == "sun":
        info = world.galaxy.sector(*HOME)
        sun = next(i for i, b in enumerate(info.bodies) if b.kind == P.BodyKind.STAR)
        out_in_space(world, s)
        s.pos = V.add(world.body_pos(info, sun), (info.bodies[sun].radius * 3, 0, 0))
    else:
        out_in_space(world, s)
    assert why in PN.site_problem(world, s)
    p = key(world, pid, PanelId.SPACE, PanelKey.OPEN)
    p = key(world, pid, PanelId.SPACE, PanelKey.TEXT, 0, text="Nope")
    assert p.note.startswith("!") and not world.book.owned("Ann")


def test_steel_finishes_it_after_the_build_time(world, clock):
    pid, s = pilot(world)
    out_in_space(world, s)
    st = found(world, pid, s)
    s.cargo[ItemId.STEEL] = 100
    p = key(world, pid, PanelId.SPACE, PanelKey.ENTER, 0)
    assert st.built == 100 and not st.done_at and ItemId.STEEL not in s.cargo
    s.cargo[ItemId.STEEL] = SN.STATION_STEEL                 # more than it still wants
    key(world, pid, PanelId.SPACE, PanelKey.ENTER, 0)
    assert st.built == SN.STATION_STEEL
    assert s.cargo[ItemId.STEEL] == 100                      # the rest stays aboard
    assert st.done_at == clock.t + SN.STATION_BUILD_S
    world.drain(pid)
    clock.t = st.done_at + 1
    for _ in range(S.CK.TICK_RATE):
        world.step()
    assert [m[:2] for m in st.modules] == [[SN.FIRST_GENERATOR, {}]]   # it comes with a generator
    msgs = world.drain(pid)
    sec = [m for m in msgs if isinstance(m, P.Sector)][-1]
    b = sec.bodies[-1]
    assert b.kind == P.BodyKind.STATION and b.name == "Kestrel"
    snap = WM.snapshot(world, "galaxy", 0)
    assert any(x["name"] == "Kestrel" and x["owner"] == "Ann"
               for sec in snap["sectors"] for x in sec["bodies"])


def test_a_course_to_a_station_flies_to_it(world, clock):
    pid, s = pilot(world, design=WARDEN)
    out_in_space(world, s)
    st = found(world, pid, s)
    finish(world, clock, pid, s, st)
    idx = len(world.galaxy.sector(s.sx, s.sy).bodies)
    s.pos = V.add(s.pos, (-200_000.0, 0, 0))
    assert world.set_course(pid, s.sx, s.sy, idx)
    assert s.course.ship == st.ship
    for _ in range(S.ticks(120)):
        world.step()
        if s.course is None:
            break
    assert s.course is None
    assert world.dist(s, world.ships[st.ship]) < SN.STATION_RADIUS + SN.STATION_DOCK


# ---- docking and members ---------------------------------------------------------------

def test_owner_and_members_dock_and_others_are_refused(world, clock):
    pid, s = pilot(world)
    out_in_space(world, s)
    st = found(world, pid, s)
    dock_at(world, pid, s, st)                                # its owner: the screen to deliver steel at
    assert s.docked is None and any(isinstance(m, P.Ui) for m in world.drain(pid))
    finish(world, clock, pid, s, st)
    dock_at(world, pid, s, st)
    assert s.docked == len(world.galaxy.sector(s.sx, s.sy).bodies) and s.berth == st.id
    bob, sb = pilot(world, "Bob")
    out_in_space(world, sb)
    dock_at(world, bob, sb, st)
    assert sb.docked is None
    assert any("members only" in m.text for m in world.drain(bob) if isinstance(m, P.Msg))
    # Ann names Bob a member (the Base Inv tab)
    p = open_station(world, pid, 2)
    assert p.tabs == ["Vault", "Refit", "Base Inv", "Base Build"]
    r = row_of(world, pid, "Add a member")
    p = key(world, pid, PanelId.STATION, PanelKey.TEXT, r, 2, "Bob")
    assert st.member("bob"), p.note
    dock_at(world, bob, sb, st)
    assert sb.docked == s.docked


def test_a_docked_ship_saves_and_comes_back_to_its_berth(world, clock):
    pid, s = pilot(world)
    out_in_space(world, s)
    st = found(world, pid, s)
    finish(world, clock, pid, s, st)
    dock_at(world, pid, s, st)
    saved = world.ship_state(pid)
    assert saved["berth"] == st.id
    world.remove_player(pid)
    pid2 = world.add_player("Ann", 1000)
    s2 = world.launch(pid2, PATROL, saved)
    assert s2.docked == s.docked and s2.berth == st.id


# ---- Base Inv and Base Build: pool, slots, modules, levels --------------------------------------

def test_the_pool_pays_for_slots_modules_and_ten_levels(world, clock):
    pid, s = pilot(world, credits=900_000)
    out_in_space(world, s)
    st = found(world, pid, s)
    finish(world, clock, pid, s, st)
    dock_at(world, pid, s, st)
    open_station(world, pid, 2)
    c0 = world.players[pid].credits
    r = row_of(world, pid, "Give credits")
    for _ in range(50):
        key(world, pid, PanelId.STATION, PanelKey.ADD, r, 2)
    assert st.credits == 0                                     # nothing until [enter]
    key(world, pid, PanelId.STATION, PanelKey.SUB, r, 2)
    key(world, pid, PanelId.STATION, PanelKey.ENTER, r, 2)
    assert st.credits == 49_000 and world.players[pid].credits == c0 - 49_000
    s.cargo[ItemId.STEEL] = 60
    r = row_of(world, pid, "Steel plate")
    for _ in range(6):
        key(world, pid, PanelId.STATION, PanelKey.ADD, r, 2)
    key(world, pid, PanelId.STATION, PanelKey.ENTER, r, 2)
    assert st.steel == 60 and ItemId.STEEL not in s.cargo
    # a laser: credits and steel from the station, not the pilot
    c1 = world.players[pid].credits
    key(world, pid, PanelId.STATION, PanelKey.ENTER, row_of(world, pid, "Add a module"), 2)
    r = row_of(world, pid, "Pulse laser")
    p = key(world, pid, PanelId.STATION, PanelKey.ENTER, r, 2)
    assert [m[0] for m in st.modules] == [PartId.FISSION, PartId.LASER], p.note
    cr, steel = SN.module_price(PartId.LASER)
    assert st.credits == 49_000 - cr and st.steel == 60 - steel
    assert world.players[pid].credits == c1
    ship = world.ships[st.ship]
    assert any(w.part == PartId.LASER for w in ship.weapons)
    # its damage, to level 10 and no further
    st.credits = 10_000_000
    page(world, pid, "Pulse laser")
    r = row_of(world, pid, "Damage")
    for _ in range(12):
        p = key(world, pid, PanelId.STATION, PanelKey.ADD, r, 2)
    assert st.modules[1][1][T.StatId.DAMAGE] == T.BASE_MAX_UPGRADE_LEVELS
    assert "top level" in p.note
    laser = next(w for w in ship.weapons if w.part == PartId.LASER)
    assert laser.tech.damage == pytest.approx(SH.PARTS[PartId.LASER].tech.damage * 2.0)
    # a slot
    n = st.slots
    st.steel = 1000
    key(world, pid, PanelId.STATION, PanelKey.STAT, 0, 2)
    key(world, pid, PanelId.STATION, PanelKey.ENTER, row_of(world, pid, "Open a slot"), 2)
    assert st.slots == n + 1


def test_owner_rebuilds_modules_in_better_alloys(world, clock):
    pid, s = pilot(world)
    out_in_space(world, s)
    st = found(world, pid, s)
    finish(world, clock, pid, s, st)
    st.credits, st.steel = 1_000_000, 1_000
    st.modules.append([PartId.LASER, {}, SH.Alloy.STEEL])
    SN.refit(world, st)
    dock_at(world, pid, s, st)
    open_station(world, pid, 2)

    def rebuild_row(sim, rpid, mod_k, alloy):
        rows = PN._rows(sim, rpid)
        return next(i for i, row in enumerate(rows) if row.act == ("rebuild", mod_k, alloy))

    page(world, pid, "Pulse laser")
    # no titanium plates yet: row is dim (not green)
    r = rebuild_row(world, pid, 1, SH.Alloy.TITANIUM)
    assert PN._rows(world, pid)[r].flags == 0
    # give the pilot some titanium and rebuild the laser in it
    n = SH.build_plates(PartId.LASER)
    s.cargo[SH.ItemId.TITANIUM] = n
    p = key(world, pid, PanelId.STATION, PanelKey.ENTER, r, 2)
    assert st.modules[1][2] == SH.Alloy.TITANIUM
    assert s.cargo.get(SH.ItemId.TITANIUM, 0) == 0
    assert "titanium" in p.note
    # hull got more HP (design alloy applied through refit)
    ship = world.ships[st.ship]
    m = ship.hull.module_at(*SN.SITES[1])
    base_hp = SH.PARTS[PartId.LASER].hp
    assert m is not None and m.max_hp > base_hp
    # members don't see rebuild rows at all — only the owner does
    st.members.append("Bob")
    bob, sb = pilot(world, "Bob")
    out_in_space(world, sb)
    dock_at(world, bob, sb, st)
    open_station(world, bob, 1)
    page(world, bob, "Pulse laser", 1)
    bob_rows = PN._rows(world, bob)
    assert not any(isinstance(row.act, tuple) and len(row.act) > 0 and row.act[0] == "rebuild" for row in bob_rows)
    assert st.modules[1][2] == SH.Alloy.TITANIUM


def test_members_upgrade_but_only_the_owner_takes_away(world, clock):
    pid, s = pilot(world)
    out_in_space(world, s)
    st = found(world, pid, s)
    finish(world, clock, pid, s, st)
    st.members.append("Bob")
    st.credits, st.steel = 1_000_000, 1_000
    st.modules.append([PartId.LASER, {}])
    SN.refit(world, st)
    bob, sb = pilot(world, "Bob")
    out_in_space(world, sb)
    dock_at(world, bob, sb, st)
    open_station(world, bob, 1)                                # (no vault here: it is not his)
    page(world, bob, "Pulse laser", 1)
    r = row_of(world, bob, "Damage")
    key(world, bob, PanelId.STATION, PanelKey.ADD, r, 1)
    assert st.modules[1][1] == {T.StatId.DAMAGE: 1}
    p = key(world, bob, PanelId.STATION, PanelKey.SUB, r, 1)
    assert st.modules[1][1] == {T.StatId.DAMAGE: 1} and "owner" in p.note
    p = key(world, bob, PanelId.STATION, PanelKey.STAT, r, 1)
    p = key(world, bob, PanelId.STATION, PanelKey.DEL, row_of(world, bob, "Pulse laser"), 1)
    assert len(st.modules) == 2 and "owner" in p.note
    assert not any(r.act in (("add_member",), ("rename",)) for r in PN._rows(world, bob))
    # the owner can
    dock_at(world, pid, s, st)
    open_station(world, pid, 2)
    page(world, pid, "Pulse laser")
    key(world, pid, PanelId.STATION, PanelKey.SUB, row_of(world, pid, "Damage"), 2)
    assert st.modules[1][1] == {}
    key(world, pid, PanelId.STATION, PanelKey.STAT, 0, 2)
    key(world, pid, PanelId.STATION, PanelKey.DEL, row_of(world, pid, "Pulse laser"), 2)
    assert [m[0] for m in st.modules] == [PartId.FISSION]
    # the last generator stays
    p = key(world, pid, PanelId.STATION, PanelKey.DEL, row_of(world, pid, "Fission"), 2)
    assert st.modules and "generator" in p.note


# ---- attacks ---------------------------------------------------------------------------

def test_others_may_attack_it_and_it_shoots_back(world, clock):
    pid, s = pilot(world)
    out_in_space(world, s)
    st = found(world, pid, s)
    finish(world, clock, pid, s, st)
    st.modules.append([PartId.LASER, {}])
    SN.refit(world, st)
    o = world.ships[st.ship]
    # the owner's fire does nothing; the Vex leave it alone
    assert world.damage(o, (1.0, 0, 0), Damage(kinetic=50), pid) is None
    v = world.spawn_vex(o.sx, o.sy, V.add(o.pos, (2000.0, 0, 0)))
    assert not world._hostile_to(v, o) and not world._hostile_to(o, v)
    del world.ships[v.id]
    bob, sb = pilot(world, "Bob", WARDEN)
    out_in_space(world, sb)
    sb.pos = V.add(o.pos, (2000.0, 0, 0))
    assert world._hostile_to(sb, o) and not world._hostile_to(o, sb)
    world.drain(pid)
    assert world.damage(o, (1.0, 0, 0), Damage(kinetic=20), bob) is not None
    assert world._hostile_to(o, sb)
    assert any("under attack by Bob" in m.text for m in world.drain(pid) if isinstance(m, P.Msg))
    assert world.disposition(sb, o) == ContactKind.HOSTILE
    h0 = sb.hull.integrity
    for _ in range(S.ticks(5)):
        world.step()
    assert o.target == bob and (sb.hull.integrity < h0 or sb.shield < world.shield_max(sb))


def test_a_destroyed_station_is_gone_with_what_was_in_it(world, clock):
    pid, s = pilot(world)
    out_in_space(world, s)
    st = found(world, pid, s)
    finish(world, clock, pid, s, st)
    dock_at(world, pid, s, st)
    world.players[pid].vault = {ItemId.TORPEDO: 2}
    bob, sb = pilot(world, "Bob")
    out_in_space(world, sb, 1000.1)          # (from the Waypoint's zone it could not)
    o = world.ships[st.ship]
    o.hull.keel = 0.5
    for x in o.hull.sections:
        x.armor, x.structure = 0, 0.1
    world.drain(pid)
    world.damage(o, (1.0, 0, 0), Damage(kinetic=500), bob)
    assert st.ship not in world.ships and st.id not in world.book.stations
    assert s.docked is None and s.berth == 0
    assert world.players[pid].vault == {ItemId.TORPEDO: 2}      # (that is not in it)
    msgs = world.drain(pid)
    assert any("destroyed by Bob" in m.text for m in msgs if isinstance(m, P.Msg))
    sec = [m for m in msgs if isinstance(m, P.Sector)][-1]
    assert len(sec.bodies) == len(world.galaxy.sector(s.sx, s.sy).bodies)


# ---- the file ----------------------------------------------------------------------------

def test_stations_are_saved_and_come_back(tmp_path, clock):
    path = tmp_path / "stations.json"
    world = S.Sim(Galaxy(7470), stations=SN.StationBook(path, clock))
    pid, s = pilot(world)
    out_in_space(world, s)
    st = found(world, pid, s)
    finish(world, clock, pid, s, st)
    st.members.append("Bob")
    st.credits = 1234
    st.modules.append([PartId.LASER, {T.StatId.DAMAGE: 4}])
    SN.refit(world, st)
    o = world.ships[st.ship]
    o.hull.keel *= 0.5
    SN.save_hulls(world)
    world.book.save()
    raw = json.loads(path.read_text())
    assert raw["stations"][0]["owner"] == "Ann"
    again = S.Sim(Galaxy(7470), stations=SN.StationBook(path, clock))
    (st2,) = again.book.stations.values()
    assert (st2.name, st2.credits, st2.members) == ("Kestrel", 1234, ["Bob"])
    assert st2.modules[1][:2] == [PartId.LASER, {T.StatId.DAMAGE: 4}]
    o2 = again.ships[st2.ship]
    assert o2.kind == ContactKind.STARBASE
    assert o2.hull.keel == pytest.approx(o2.hull.max_keel * 0.5, rel=1e-3)
    assert V.dist(o2.pos, o.pos) < 1.0


def test_a_bad_station_file_is_survived(tmp_path):
    path = tmp_path / "stations.json"
    path.write_text(json.dumps({"next": 5, "stations": [
        {"id": 1, "name": "X", "owner": "A", "sector": [128, 128], "pos": [0, 0, 0],
         "modules": [[999, {}], [PartId.LASER, {"1": 99}]], "slots": 400},
        {"id": "two"}, "junk"]}))
    book = SN.StationBook(path)
    (st,) = book.stations.values()
    assert [m[:2] for m in st.modules] == [[PartId.LASER, {}]] and st.slots == SN.STATION_MAX_SLOTS + SN.ADVANCED_SLOTS
    assert book.next_id == 5


# ---- Buy / Sell / Vault at the Waypoint ------------------------------------------------

def waypoint(world, credits=10_000):
    pid, s = pilot(world, credits=credits)
    info, idx, station = world.galaxy.nearest_station(s.sx, s.sy)
    s.pos = V.add(station.pos, (station.radius + 100, 0, 0))
    s.vel, s.set_speed = V.ZERO, 0.0
    world.action(pid, Action.DOCK_ORBIT)
    world.step()
    assert s.docked == idx
    return pid, s


def test_the_waypoint_tabs_and_its_unaligned(world):
    pid, s = waypoint(world)
    p = open_station(world, pid)
    assert p.tabs == ["Buy", "Sell", "Vault", "Refit"] and p.corner.startswith("Cart")
    p = key(world, pid, PanelId.STATION, PanelKey.TAB, tab=3)
    assert p.corner == "Unaligned"
    p = key(world, pid, PanelId.STATION, PanelKey.ENTER, 0, 3)
    assert p.flags & P.PANEL_REFIT


def test_the_buy_cart_charges_nothing_until_enter(world):
    pid, s = waypoint(world)
    st = world.players[pid]
    open_station(world, pid)
    r = row_of(world, pid, "Torpedo")
    c0 = st.credits
    for _ in range(5):
        key(world, pid, PanelId.STATION, PanelKey.ADD, r)
    key(world, pid, PanelId.STATION, PanelKey.SUB, r)          # changed my mind: 4
    assert st.credits == c0 and not s.cargo.get(ItemId.TORPEDO)
    p = key(world, pid, PanelId.STATION, PanelKey.ENTER, r)
    price = SH.ITEMS[ItemId.TORPEDO].price
    assert s.cargo[ItemId.TORPEDO] == 4 and st.credits == c0 - 4 * price, p.note
    # the cart cannot hold more than the credits pay for
    st.credits = price
    key(world, pid, PanelId.STATION, PanelKey.ADD, r)
    p = key(world, pid, PanelId.STATION, PanelKey.ADD, r)
    assert "credits" in p.note
    key(world, pid, PanelId.STATION, PanelKey.DEL, r)
    p = key(world, pid, PanelId.STATION, PanelKey.ENTER, r)
    assert "empty" in p.note and st.credits == price


def test_the_sell_cart_sells_on_enter(world):
    pid, s = waypoint(world)
    st = world.players[pid]
    s.cargo[ItemId.STEEL] = 10
    open_station(world, pid, 1)
    r = row_of(world, pid, "Steel plate")
    for _ in range(3):
        key(world, pid, PanelId.STATION, PanelKey.ADD, r, 1)
    c0 = st.credits
    assert s.cargo[ItemId.STEEL] == 10
    key(world, pid, PanelId.STATION, PanelKey.ENTER, r, 1)
    assert s.cargo[ItemId.STEEL] == 7
    assert st.credits == c0 + 3 * int(SH.ITEMS[ItemId.STEEL].price * SH.SELL_RATE)


def test_the_vault_survives_the_ship(world):
    pid, s = waypoint(world)
    st = world.players[pid]
    s.cargo[ItemId.TORPEDO] = 3
    open_station(world, pid, 2)
    r = row_of(world, pid, "Torpedo")
    for _ in range(5):                                        # no more than there are
        key(world, pid, PanelId.STATION, PanelKey.ADD, r, 2)
    key(world, pid, PanelId.STATION, PanelKey.ENTER, r, 2)
    assert st.vault == {ItemId.TORPEDO: 3} and ItemId.TORPEDO not in s.cargo
    assert st.record_dirty
    world._destroy(s, 0)
    assert st.vault == {ItemId.TORPEDO: 3}
    s.destroyed_ticks = 1
    world.step()                                 # a new ship at the Waypoint
    assert not s.destroyed and not s.cargo.get(ItemId.TORPEDO)
    info, idx, station = world.galaxy.nearest_station(s.sx, s.sy)
    s.pos = V.add(world.body_pos(info, idx), (station.radius + 100, 0, 0))
    s.vel, s.set_speed = V.ZERO, 0.0
    world.action(pid, Action.DOCK_ORBIT)
    world.step()
    open_station(world, pid, 2)
    r = row_of(world, pid, "Torpedo")
    key(world, pid, PanelId.STATION, PanelKey.SUB, r, 2)
    key(world, pid, PanelId.STATION, PanelKey.SUB, r, 2)
    key(world, pid, PanelId.STATION, PanelKey.ENTER, r, 2)
    assert s.cargo[ItemId.TORPEDO] == 2 and st.vault == {ItemId.TORPEDO: 1}


def test_a_full_station_tab_fits_one_frame(world, clock):
    pid, s = pilot(world, credits=900_000)
    out_in_space(world, s)
    st = found(world, pid, s)
    finish(world, clock, pid, s, st)
    st.slots = SN.STATION_MAX_SLOTS
    st.modules = [[PartId.FISSION, {}]] + [[PartId.BEAM_LASER, {T.StatId.DAMAGE: 3}]] * 11
    st.members = [f"PILOT{k:02d}" for k in range(SN.MAX_MEMBERS)]
    SN.refit(world, st)
    dock_at(world, pid, s, st)
    p = open_station(world, pid, 2)
    rows = PN._rows(world, pid)
    for i in range(0, len(rows), 5):
        p = key(world, pid, PanelId.STATION, PanelKey.SELECT, i, 2)
        frame = P.encode(p)
        assert len(frame) <= P.MAX_FRAME
        assert P.decode_frame(frame) == p
        assert p.first <= p.sel < p.first + len(p.rows)


def test_every_panel_line_fits_the_calculator(world, clock):
    """Detail and key lines are drawn at the left on a 320 px screen
    (about 40 characters of its font): none may run past 38."""
    def check(p):
        for line in p.detail.split("|") + p.keys.split("|"):
            assert len(line) <= 38, line
        assert len(p.note) <= 40, p.note
    pid, s = waypoint(world, 100_000)
    s.cargo[ItemId.TORPEDO] = 2
    for tab in range(4):
        open_station(world, pid, tab)
        for i in range(len(PN._rows(world, pid))):
            check(key(world, pid, PanelId.STATION, PanelKey.SELECT, i, tab))
    bo, sb = pilot(world, "Bo", credits=900_000)
    out_in_space(world, sb)
    check(PN.space_panel(world, sb))
    st = found(world, bo, sb)
    check(PN.space_panel(world, sb))
    finish(world, clock, bo, sb, st)
    st.modules += [[PartId.SHIELD, {}], [PartId.LASER, {}]]
    st.members = ["ALICE"]
    SN.refit(world, st)
    dock_at(world, bo, sb, st)
    st.budget, st.restock_at = 2500, clock.t + 5000
    st.stock = {i: 3 for i in SN.SUPPLY_ITEMS}
    sb.cargo[ItemId.DART] = 1
    st.stock[ItemId.TITANIUM] = 2
    st.orders = {ItemId.DART: (SN.SELL, 0), ItemId.TORPEDO: (SN.HOLD, 0), ItemId.HEAVY_TORPEDO: (SN.BUY, 9999)}
    st.modules += [[p, {}] for p in SN.STATION_PARTS if p not in (PartId.SHIELD, PartId.LASER)][:9]
    st.fabs = [SN.FB.blank() for m in st.modules if m[0] == PartId.FABRICATOR]
    SN.refit(world, st)

    def every_row(who, tab):
        for i in range(len(PN._rows(world, who))):
            check(key(world, who, PanelId.STATION, PanelKey.SELECT, i, tab))
    for who, ship in ((bo, sb), (pid, s)):                  # the owner, and a member
        if who == pid:
            st.members = ["Ann"]
            out_in_space(world, s)
            dock_at(world, pid, s, st)
        for tab in range(len(PN._tabs(world, ship))):
            open_station(world, who, tab)
            every_row(who, tab)
        for i, r in enumerate(PN._rows(world, who)):
            assert len(r.cells) <= P.PANEL_CELL
            if r.act[:1] in (("module",), ("page",)):
                assert key(world, who, PanelId.STATION, PanelKey.STAT, i, tab).flags & P.UI_F_BACK
                every_row(who, tab)
                assert all(len(x.cells) <= P.PANEL_CELL for x in PN._rows(world, who))
                p = key(world, who, PanelId.STATION, PanelKey.STAT, 0, tab)
                assert not p.flags & P.UI_F_BACK and p.sel == i       # back where it was
    open_station(world, bo, 2)
    check(key(world, bo, PanelId.STATION, PanelKey.SUB, row_of(world, bo, "Torpedo"), 2))
    check(key(world, bo, PanelId.STATION, PanelKey.ENTER, row_of(world, bo, "Torpedo"), 2))
    check(key(world, bo, PanelId.CARGO, PanelKey.OPEN))


# ---- the station's stock, its spoils, and telling its people ----------------------------

def owned_station(world, clock, credits=0):
    """Ann's finished station with Ann docked at it, its pool `credits`."""
    pid, s = pilot(world)
    out_in_space(world, s)
    st = found(world, pid, s)
    finish(world, clock, pid, s, st)
    st.credits = credits
    dock_at(world, pid, s, st)
    world.step()
    assert s.berth == st.id
    return pid, s, st


def test_the_daily_supply_buys_rounds_from_the_pool_once_a_day(world, clock):
    pid, s, st = owned_station(world, clock, credits=10_000)
    open_station(world, pid, 2)
    page(world, pid, "Supply orders")
    i = row_of(world, pid, "Daily supply")
    for _ in range(4):
        key(world, pid, PanelId.STATION, PanelKey.ADD, i)
    assert st.budget == 0                             # nothing until [enter]
    p = key(world, pid, PanelId.STATION, PanelKey.ENTER, i)
    assert st.budget == 2000 and "2,000 cr a day" in p.note
    world.drain(pid)
    for _ in range(S.CK.TICK_RATE):
        world.step()
    spent = 10_000 - st.credits
    assert 2000 - min(SH.ITEMS[i].price for i in SN.SUPPLY_ITEMS) < spent <= 2000
    share = 2000 // len(SN.SUPPLY_ITEMS)              # an even share each ...
    assert {i for i in SN.SUPPLY_ITEMS if SH.ITEMS[i].price <= share} <= set(st.stock)
    assert ItemId.HEAVY_TORPEDO not in st.stock       # ... too little for a heavy torpedo
    assert sum(SH.ITEMS[i].price * n for i, n in st.stock.items()) == spent
    assert any("rounds in from" in m.text for m in world.drain(pid) if isinstance(m, P.Msg))
    assert st.restock_at == pytest.approx(clock.t + SN.SUPPLY_DAY_S)
    for _ in range(S.CK.TICK_RATE * 2):               # not again the same day
        world.step()
    assert 10_000 - st.credits == spent
    clock.t = st.restock_at + 1
    for _ in range(S.CK.TICK_RATE):
        world.step()
    assert 10_000 - st.credits > spent
    # the pool runs dry: the run buys what it can and says so after
    st.credits = 0
    clock.t = st.restock_at + 1
    world.drain(pid)
    for _ in range(S.CK.TICK_RATE):
        world.step()
    assert any("pool is empty" in m.text for m in world.drain(pid) if isinstance(m, P.Msg))


def test_diplomacy_points_make_the_daily_supply_cheaper(tmp_path, clock):
    path = tmp_path / "stations.json"
    world = S.Sim(Galaxy(7470), stations=SN.StationBook(path, clock))
    pid, s, st = owned_station(world, clock, credits=50_000)
    me = world.players[pid]
    open_station(world, pid, 2)
    page(world, pid, "Supply orders")
    i = row_of(world, pid, "Supply discount")
    assert key(world, pid, PanelId.STATION, PanelKey.ENTER, i).note.startswith("!Needs 1")
    me.points["diplomacy"] = 5
    for k in (1, 2, 3):
        p = key(world, pid, PanelId.STATION, PanelKey.ENTER, i)
        assert len(p.note) <= 52 and all(len(x) <= 38 for x in p.detail.split("|"))
        assert f"{15 * k}% off" in p.note and me.points["diplomacy"] == 5 - k
    assert key(world, pid, PanelId.STATION, PanelKey.ENTER, i).note.startswith("!")
    assert me.points["diplomacy"] == 2 and me.record_dirty
    st.set_budget(5000, clock.t)
    world.drain(pid)
    for _ in range(S.CK.TICK_RATE):
        world.step()
    spent = 50_000 - st.credits
    assert spent <= 5000 and spent == sum(SN.supply_price(i, 3) * n for i, n in st.stock.items())
    assert sum(SH.ITEMS[i].price * n for i, n in st.stock.items()) > 1.7 * spent
    assert any("(45% off)" in m.text for m in world.drain(pid) if isinstance(m, P.Msg))
    # never so cheap that rounds are bought to be sold
    assert all(SN.supply_price(i, SN.SUPPLY_DEALS) > int(SH.ITEMS[i].price * SH.SELL_RATE) for i in SN.SUPPLY_ITEMS)
    # kept at once, whatever becomes of the station, and with a new callsign
    again = SN.StationBook(path, clock)
    assert again.deals_of("ANN") == 3
    again.rename("Ann", "Zoe")
    assert again.deals_of("zoe") == 3 and again.deals_of("Ann") == 0


def test_the_stock_is_free_to_its_owner_and_sold_to_members(world, clock):
    pid, s, st = owned_station(world, clock)
    st.members = ["Bob"]
    st.stock, st.paid = {ItemId.TORPEDO: 6}, {ItemId.TORPEDO: 300}
    open_station(world, pid, 2)
    i = row_of(world, pid, "Torpedo")
    key(world, pid, PanelId.STATION, PanelKey.SUB, i)
    key(world, pid, PanelId.STATION, PanelKey.SUB, i)
    cr = world.players[pid].credits
    p = key(world, pid, PanelId.STATION, PanelKey.ENTER, i)
    assert "free" in p.note and s.cargo[ItemId.TORPEDO] == 2 and st.stock[ItemId.TORPEDO] == 4
    assert world.players[pid].credits == cr
    bob, sb = pilot(world, "Bob")
    out_in_space(world, sb)
    dock_at(world, bob, sb, st)
    world.step()
    open_station(world, bob, 1)
    page(world, bob, "Supply orders", 1)
    i = row_of(world, bob, "Daily supply")
    p = key(world, bob, PanelId.STATION, PanelKey.ADD, i)
    assert p.note.startswith("!Only the owner")
    key(world, bob, PanelId.STATION, PanelKey.STAT, 0)
    i = row_of(world, bob, "Torpedo")
    for _ in range(3):
        key(world, bob, PanelId.STATION, PanelKey.SUB, i)
    cr = world.players[bob].credits
    p = key(world, bob, PanelId.STATION, PanelKey.ENTER, i)
    each = 330                                        # what it cost, and a tenth
    assert sb.cargo[ItemId.TORPEDO] == 3 and world.players[bob].credits == cr - 3 * each
    assert st.credits == 3 * each and st.stock[ItemId.TORPEDO] == 1


def test_one_vault_at_every_waypoint_and_base_of_ones_own(world, clock):
    cy, sc = waypoint(world)
    pid, s, st = owned_station(world, clock)
    me = world.players[pid]
    st.members = ["Bob"]
    s.cargo.clear()
    s.cargo[ItemId.TORPEDO] = 2
    me.vault = {ItemId.DART: 5, ItemId.STEEL: 150}
    p = open_station(world, pid, 0)
    assert p.tabs[0] == "Vault" and p.corner == f"{5 * 15 + 150 * 98:,}/50,000 kg"
    press = lambda k, text, n=1: [key(world, pid, PanelId.STATION, k, row_of(world, pid, text)) for _ in range(n)][-1]
    press(PanelKey.ADD, "Torpedo", 2)
    press(PanelKey.SUB, "Dart", 5)
    p = press(PanelKey.ENTER, "Dart")
    assert p.note == "Moved 7 items." and me.vault == {ItemId.STEEL: 150, ItemId.TORPEDO: 2} and s.cargo == {ItemId.DART: 5}
    # full: no more goes in than there is room for
    me.vault = {ItemId.STEEL: 510, ItemId.DART: 1}    # 49,995 kg
    press(PanelKey.ADD, "Dart", 5)
    assert press(PanelKey.ENTER, "Dart").note == "!Moved 0: the vault is full."
    # more in it than it holds (from before it was one vault): it only comes out
    me.vault = {ItemId.STEEL: 600}
    press(PanelKey.SUB, "Steel", 3)
    press(PanelKey.ENTER, "Steel")
    assert me.vault == {ItemId.STEEL: 597} and s.cargo[ItemId.STEEL] == 3
    # a member has none there
    bob, sb = pilot(world, "Bob")
    out_in_space(world, sb)
    dock_at(world, bob, sb, st)
    assert open_station(world, bob, 0).tabs == ["Refit", "Base Inv", "Base Build"]
    # and at a Waypoint it is the same one
    world.players[cy].vault = {ItemId.DART: 9}
    open_station(world, cy, 2)
    assert any(r.cells == "Dart|0|9|" for r in PN._rows(world, cy))


def test_plates_kept_at_a_base_take_room(world, clock):
    pid, s, st = owned_station(world, clock)
    room = SN.stock_capacity(world, st)
    st.stock, st.steel = {}, room // 98 - 2
    s.cargo.clear()
    s.cargo.update({ItemId.STEEL: 10, ItemId.TORPEDO: 1})
    open_station(world, pid, 2)
    press = lambda k, text: key(world, pid, PanelId.STATION, k, row_of(world, pid, text), 2)
    press(PanelKey.ADD, "Steel plate")
    assert press(PanelKey.ENTER, "Steel plate").note == "!Put in 2 steel: the inventory is full."
    assert st.steel == room // 98 and s.cargo[ItemId.STEEL] == 8
    press(PanelKey.ADD, "Steel plate")
    assert press(PanelKey.ENTER, "Steel plate").note == "!The inventory is full." and s.cargo[ItemId.STEEL] == 8
    press(PanelKey.ADD, "Torpedo")
    assert press(PanelKey.ENTER, "Torpedo").note == "!The inventory is full." and not st.stock
    st.budget, st.credits = 10_000, 10_000               # nor does the daily supply find room
    st.restock(room, 0.0)
    assert room - 98 < st.kept_kg() <= room
    st.steel -= 50                                       # built into something: there is room again
    st.credits, had = 10_000, st.kept_kg()
    assert st.restock(room, 0.0)[0] and had + 1000 < st.kept_kg() <= room
    st.steel = 5000                                      # from before plates counted: kept, and it comes out
    st.stock = {}
    press(PanelKey.SUB, "Steel plate")
    press(PanelKey.ENTER, "Steel plate")
    assert st.steel < 5000


def test_the_stations_two_tabs_keep_what_belongs_together(world, clock):
    pid, s, st = owned_station(world, clock)
    s.cargo[ItemId.STEEL] = 10
    open_station(world, pid, 2)
    names = [r.cells.split("|")[0] for r in PN._rows(world, pid)]
    at = lambda text: next(i for i, n in enumerate(names) if n.startswith(text))     # noqa: E731
    assert at("Inventory") < at("Steel plate") < at("Give credits") == at("In use") - 1
    assert at("Supply orders") == at("In use") + 1 < at("Members") and "Self-tests" not in names
    open_station(world, pid, 3)
    names = [r.cells.split("|")[0] for r in PN._rows(world, pid)]
    assert names[0] == "Build in the shipyard" and "Inventory" not in names
    assert at("Modules") < at("Fore") < at("Aft") < at("Port") < at("Frame structure") < at("Self-tests")
    assert names[-3:] == ["Self-tests", "Test defenses, AI waves", "Test defenses, self"]


def test_a_bare_base_stocks_more_than_a_vault(world, clock):
    pid, s, st = owned_station(world, clock)
    holds = SN.stock_capacity(world, st) - SN.STOCK_BASE_KG
    assert SN.STOCK_BASE_KG == 75_000 > PN.VAULT_KG and holds >= 0


def test_what_was_stored_at_each_station_is_in_the_vault(tmp_path):
    from expance_server.store import PilotStore
    path = tmp_path / "designs.json"
    store = PilotStore(path)
    store.data["ann"] = {"stored": {"w:1,2,3": {"3": 4, "1": 1}, "p:7": {"3": 2, "x": 1}, "bad": 5}}
    assert store.vault("Ann") == {3: 6, 1: 1}
    store.put("Ann", vault={3: 5})
    assert store.vault("Ann") == {3: 5} and "stored" not in store.data["ann"]
    assert PilotStore(path).vault("Ann") == {3: 5}


def test_the_steel_is_in_the_inventory_and_only_the_owner_takes_it(world, clock):
    pid, s, st = owned_station(world, clock)
    st.members, st.steel, st.stock = ["Bob"], 30, {}
    s.cargo.clear()
    open_station(world, pid, 2)
    press = lambda who, k, tab: key(world, who, PanelId.STATION, k, row_of(world, who, "Steel plate"), tab)
    press(pid, PanelKey.SUB, 2)
    press(pid, PanelKey.SUB, 2)
    assert press(pid, PanelKey.ENTER, 2).note == "Took 20 steel plates."
    assert st.steel == 10 and s.cargo == {ItemId.STEEL: 20}
    bob, sb = pilot(world, "Bob")
    out_in_space(world, sb)
    dock_at(world, bob, sb, st)
    sb.cargo.clear()
    sb.cargo[ItemId.STEEL] = 7
    open_station(world, bob, 1)
    assert press(bob, PanelKey.SUB, 1).note.startswith("!Only the owner")
    press(bob, PanelKey.ADD, 1)                       # fewer than a step aboard: all of them
    press(bob, PanelKey.ENTER, 1)
    assert st.steel == 17 and not sb.cargo and st.gave["bob"] == 7 * SH.ITEMS[ItemId.STEEL].price


def test_a_page_closes_when_its_module_is_taken_off(world, clock):
    pid, s, st = owned_station(world, clock, credits=100_000)
    st.modules.append([PartId.LASER, {}])
    SN.refit(world, st)
    open_station(world, pid, 2)
    p = page(world, pid, "Pulse laser")
    assert p.title == "Pulse laser" and p.flags & P.UI_F_BACK
    st.detach(1)
    p = key(world, pid, PanelId.STATION, PanelKey.ADD, p.sel, 2)
    assert not p.flags & P.UI_F_BACK and [m[0] for m in st.modules] == [PartId.FISSION]


def test_the_stock_survives_a_restart(tmp_path, clock):
    path = tmp_path / "stations.json"
    world = S.Sim(Galaxy(7470), stations=SN.StationBook(path, clock))
    pid, s, st = owned_station(world, clock)
    st.budget, st.restock_at, st.stock = 1500, clock.t + 99, {ItemId.DART: 40}
    world.book.notify("Bob", "news")
    world.book.save()
    again = SN.StationBook(path, clock)
    (st2,) = again.stations.values()
    assert (st2.budget, st2.restock_at, st2.stock) == (1500, clock.t + 99, {ItemId.DART: 40})
    assert again.take_notices("BOB") == ["news"]


def test_the_starbase_takes_a_siege(world, clock):
    f = SH.FRAMES[SH.FrameId.STARBASE]
    corvette = SH.FRAMES[SH.FrameId.CORVETTE]
    assert f.structure >= 40 * corvette.structure and f.keel >= 100 * corvette.keel
    pid, s, st = owned_station(world, clock)
    o = world.ships[st.ship]
    for m in o.hull.modules:
        if m.part == PartId.BRIDGE:
            m.hp = 0.0                 # the hub gone: still standing (only the keel counts)
    world.damage(o, (1.0, 0, 0), Damage(kinetic=50), 0)
    assert not o.hull.dead and st.ship in world.ships


def test_a_fallen_station_drops_its_spoils_to_who_fought_there(world, clock):
    pid, s, st = owned_station(world, clock, credits=9_000)
    st.stock = {ItemId.TORPEDO: 8}
    st.steel = 40
    o = world.ships[st.ship]
    # Ann undocks and stands by it to defend; Bob and Cid attack
    s.docked, s.berth = None, 0
    s.pos = V.add(o.pos, (0.0, 5000.0, 0.0))
    bob, sb = pilot(world, "Bob")
    cid, sc = pilot(world, "Cid")
    for k, x in ((bob, sb), (cid, sc)):
        out_in_space(world, x, 1000.1)
        x.pos = V.add(o.pos, (2000.0, 0.0, 0.0))
    world.damage(o, (1.0, 0, 0), Damage(kinetic=20), cid)
    world.damage(sc, (1.0, 0, 0), Damage(kinetic=1), pid)       # Ann fires back at Cid
    assert pid in st.defenders
    cr0 = {p: world.players[p].credits for p in (pid, bob, cid)}
    o.hull.keel = 0.5
    for x in o.hull.sections:
        x.armor, x.structure = 0, 0.1
    world.damage(o, (1.0, 0, 0), Damage(kinetic=500), bob)
    assert st.ship not in world.ships
    gained = {p: world.players[p].credits - cr0[p] for p in (pid, bob, cid)}
    assert sum(gained.values()) == 4_500 and all(g >= 1_500 for g in gained.values())
    torps = sum(x.cargo.get(ItemId.TORPEDO, 0) for x in (s, sb, sc))
    steel = sum(x.cargo.get(ItemId.STEEL, 0) for x in (s, sb, sc))
    assert (torps, steel) == (4, 20)
    assert any("Spoils of Kestrel" in m.text for m in world.drain(bob) if isinstance(m, P.Msg))


def test_a_station_killed_by_nobody_drops_nothing(world, clock):
    pid, s, st = owned_station(world, clock, credits=9_000)
    s.docked, s.berth = None, 0
    s.pos = V.add(world.ships[st.ship].pos, (0.0, 50_000.0, 0.0))   # Ann far off
    o = world.ships[st.ship]
    o.hull.keel = 0.5
    for x in o.hull.sections:
        x.armor, x.structure = 0, 0.1
    cr = world.players[pid].credits
    world.damage(o, (1.0, 0, 0), Damage(kinetic=500), 0)
    assert st.ship not in world.ships and world.players[pid].credits == cr


def test_its_people_hear_of_an_attack_now_or_when_they_next_launch(world, clock):
    pid, s, st = owned_station(world, clock)
    st.members = ["Dee"]                      # not on now
    bob, sb = pilot(world, "Bob")
    out_in_space(world, sb, 1000.1)
    o = world.ships[st.ship]
    sb.pos = V.add(o.pos, (2000.0, 0.0, 0.0))
    world.drain(pid)
    world.damage(o, (1.0, 0, 0), Damage(kinetic=20), bob)
    assert any("under attack by Bob" in m.text for m in world.drain(pid)
               if isinstance(m, P.Msg) and m.channel == P.Channel.ALERT)
    (note,) = world.book.notices["dee"]
    assert "attacked by Bob" in note
    # the hull falling past 75 %: an alarm now, the same line kept for Dee
    for x in o.hull.sections:
        x.structure = x.max_structure * 0.3
    world.step()
    assert any("hull" in m.text for m in world.drain(pid) if isinstance(m, P.Msg))
    (note,) = world.book.notices["dee"]
    assert "hull down to" in note
    world.step()                             # announced once
    assert not any("hull" in m.text for m in world.drain(pid) if isinstance(m, P.Msg))
    dee = world.add_player("Dee", 10_000)
    world.launch(dee, PATROL)
    assert any("Kestrel was attacked" in m.text for m in world.drain(dee)
               if isinstance(m, P.Msg) and m.channel == P.Channel.ALERT)
    assert "dee" not in world.book.notices


def test_menu_texts_fit_the_calculators_screen(world, clock):
    """8 px a character, from x 4: 39 to a line."""
    def fits(p):
        for text in (p.info, *p.detail.split("|"), *p.keys.split("|")):
            assert len(text) <= 39, text
        assert len(p.title) + len(p.corner) <= 38, (p.title, p.corner)
    pid, s = pilot(world, design=WARDEN, credits=12_345_678)
    st = world.players[pid]
    st.blueprints = {PartId.CORONA_DRIVE, PartId.SOLAR_PULSE}
    s.cargo.update({i.id: 1 for i in SH.ITEMS.values()})

    def walk(tabs):
        open_station(world, pid)
        for tab in range(tabs):
            p = key(world, pid, PanelId.STATION, PanelKey.TAB, tab=tab)
            for row in range(p.total):
                fits(key(world, pid, PanelId.STATION, PanelKey.SELECT, row, tab=tab))
    world._dock(s, next(iter(world.galaxy.sector(s.sx, s.sy).stations()))[0])
    walk(4)
    out_in_space(world, s)
    stn = found(world, pid, s, "Kestrelhaven")
    finish(world, clock, pid, s, stn)
    dock_at(world, pid, s, stn)
    stn.credits, stn.members = 1_500_000, ["Bartholomew1"]
    walk(4)
    world.players[pid].reach = 9                         # with Buy: five tabs
    walk(5)
    assert sum(8 * len(t) + 12 for t in open_station(world, pid).tabs) + 4 <= 320 + 12


# ---- its weapons, and finding the site again ------------------------------------------------

def armed(world, clock, *parts, stock=None):
    """A finished station with these parts and Bob 3 km off, whom it takes for an enemy."""
    pid, s = pilot(world)
    out_in_space(world, s)
    st = found(world, pid, s)
    finish(world, clock, pid, s, st)
    st.modules += [[int(p), {}] for p in parts]
    st.stock.update(stock or {})
    SN.refit(world, st)
    o = world.ships[st.ship]
    foe, t = pilot(world, "Bob")
    out_in_space(world, t)
    t.pos = V.add(o.pos, (0.0, 3000.0, 0.0))
    s.pos = V.add(o.pos, (0.0, 1500.0, 0.0))                 # the owner, right in the line of fire
    s.ref = t.ref = o.ref
    st.foes[foe] = world.ticks
    return st, o, s, t


@pytest.mark.parametrize("part,item", [(PartId.ROCKET_POD, ItemId.ROCKET), (PartId.DART_RACK, ItemId.DART),
                                       (PartId.TORPEDO_TUBE, ItemId.HEAVY_TORPEDO)])
def test_a_stations_launchers_fire_from_its_stock_at_its_enemies_only(world, clock, part, item):
    st, o, s, t = armed(world, clock, part, stock={int(item): 3})
    w = o.weapons[0]
    w.mag = 0
    hits = []
    real = world.damage
    world.damage = lambda target, *a, **k: (hits.append((target.id, a[2])), real(target, *a, **k))[1]
    for _ in range(S.CK.ticks(70)):
        st.foes[t.id] = world.ticks
        world.step()
        if not st.stock and not world.rockets:
            break
    assert w.munition == item and not st.stock
    assert (t.id, o.id) in hits and s.id not in [h[0] for h in hits]
    assert not o.hull.volatile


def test_a_module_change_does_not_fill_the_launchers(world, clock):
    st, o, s, t = armed(world, clock, PartId.ROCKET_POD, PartId.DART_RACK)
    for w in o.weapons:
        w.mag = 1
    st.modules.append([int(PartId.ARMOR), {}])
    SN.refit(world, st)
    assert [w.mag for w in o.weapons] == [1, 1]


def test_its_weapons_are_stronger_than_a_ships(world, clock):
    st, o, s, t = armed(world, clock, PartId.LASER)
    assert o.might == SN.STATION_MIGHT > 1.0
    got = []
    t.hull.apply = lambda sec, dmg, *how, real=t.hull.apply: (got.append(dmg.total), real(sec, dmg, *how))[1]
    t.shield = 0.0
    world.damage(t, (1.0, 0.0, 0.0), Damage(thermal=10.0), o.id)
    assert got == [pytest.approx(10.0 * SN.STATION_MIGHT)]


def test_a_station_fits_any_ship_weapon_and_blueprint_ones_for_who_has_them(world, clock):
    st, o, s, t = armed(world, clock)
    assert set(SH.WEAPON_PARTS) <= set(SN.STATION_PARTS)
    dock_at(world, s.id, s, st)
    kinds = lambda: {r.act[1] for r in PN._rows_station(world, s.id, s, world.players[s.id].ui)    # noqa: E731
                     if r.act[:1] == ("fit",)}
    open_station(world, s.id, 2)
    assert not kinds()                                       # (behind a row of its own)
    key(world, s.id, PanelId.STATION, PanelKey.ENTER, row_of(world, s.id, "Add a module"), 2)
    assert set(SH.WEAPON_PARTS) - kinds() == {PartId.SOLAR_PULSE, PartId.ARC_CANNON}
    world.players[s.id].unlocked.add(PartId.SOLAR_PULSE)
    assert PartId.SOLAR_PULSE in kinds()


def test_the_owner_finds_an_unfinished_site_again(world, clock):
    pid, s = pilot(world)
    out_in_space(world, s)
    st = found(world, pid, s)
    o = world.ships[st.ship]
    s.pos = V.add(o.pos, (0.0, 3e10, 0.0))                   # far beyond any sensor
    s.ref = world.frame_at(s.sx, s.sy, s.pos)
    world.step()
    for _ in range(S.CK.ticks(1)):
        world.step()
    assert [a.ship for _, a in world.aims[pid]][-1] == o.id
    assert any(abs(V.length(r) - world.dist(s, o)) < 1e6 for _, r, _ in world.guide.marks(s))
    p = key(world, pid, PanelId.SPACE, PanelKey.OPEN)
    assert p.rows[0].cells.startswith("Fly to Kestrel")
    key(world, pid, PanelId.SPACE, PanelKey.ENTER, 0)
    assert s.course is not None and s.course.ship == o.id
    for _ in range(S.CK.ticks(1500)):
        world.step()
        if s.course is None:
            break
    assert world.dist(s, o) < SN.STATION_NEAR
    assert any("deliver steel" in m.text for m in world.drain(pid) if isinstance(m, P.Msg))
    world.action(pid, Action.DOCK_ORBIT)                     # and there [y=] does
    (p,) = [m for m in world.drain(pid) if isinstance(m, P.Ui)]
    assert p.class_ == P.UiClass.DOCK and p.sub == P.UiSub.SPACE and p.rows[0].cells.startswith("Deliver steel")
    other, _ = pilot(world, "Bob")                           # nobody else is told
    for _ in range(S.CK.ticks(2)):
        world.step()
    assert all(a.ship != o.id for _, a in world.aims[other])
    s.cargo[ItemId.STEEL] = SN.STATION_STEEL                 # finished: it is on the chart instead
    key(world, pid, PanelId.SPACE, PanelKey.ENTER, 0)
    clock.t = st.done_at + 1
    for _ in range(S.CK.ticks(2)):
        world.step()
    assert all(a.ship != o.id for _, a in world.aims[pid])


@pytest.mark.parametrize("by", ["Earth", "Sun"])
def test_a_site_survives_a_restart_where_it_was(tmp_path, clock, by):
    """Its steel, its clock, and its place by a planet that has moved on meanwhile."""
    from expance_server.galaxy import ALPHA_EPOCH_UNIX
    path, down = tmp_path / "stations.json", 3600

    def start(at):
        w = S.Sim(Galaxy(7470, "alpha", at), stations=SN.StationBook(path, clock))
        info = w.galaxy.sector(*HOME)
        i = next(i for i, b in enumerate(info.bodies) if b.name == by)
        return w, lambda: w.body_pos(info, i)
    w, body = start(ALPHA_EPOCH_UNIX)
    pid, s = pilot(w)
    out_in_space(w, s)
    s.pos = V.add(body(), (0.0, 4e7 if by == "Earth" else 72 * LS, 0.0))
    s.ref = w.frame_at(s.sx, s.sy, s.pos)
    st = found(w, pid, s)
    s.cargo[ItemId.STEEL] = 100
    key(w, pid, PanelId.SPACE, PanelKey.ENTER, 0)
    for _ in range(S.CK.ticks(2)):
        w.step()
    was = V.sub(w.ships[st.ship].pos, body())
    SN.save_hulls(w)
    w.book.save()
    w, body = start(ALPHA_EPOCH_UNIX + down)
    st = w.book.owned("Ann")[-1]
    assert st.built == 100 and not st.done_at
    assert V.dist(V.sub(w.ships[st.ship].pos, body()), was) < 5e4       # (the 2 s the first world ran)
    st.built = SN.STATION_STEEL                                # finishing goes on while it is down
    st.done_at = clock.t + SN.STATION_BUILD_S
    w.book.save(force=True)
    clock.t += SN.STATION_BUILD_S + 1
    w, _ = start(ALPHA_EPOCH_UNIX + 2 * down)
    for _ in range(S.CK.ticks(2)):
        w.step()
    assert w.book.owned("Ann")[-1].opened


# ---- harsh places (site_needs) ----------------------------------------------------------------

def solar(clock, rings=0):
    from expance_server.galaxy import ALPHA_EPOCH_UNIX
    sim = S.Sim(Galaxy(7470, "alpha", ALPHA_EPOCH_UNIX, rings), stations=SN.StationBook(None, clock), seed=5)
    return sim


def place(sim, s, where):
    """The pilot's ship where a station founded ahead of it stands at `where`."""
    from expance_server.galaxy import VOID
    out_in_space(sim, s)
    info = sim.galaxy.sector(*HOME)
    if where == "void":
        s.sx, s.sy = next((x, y) for x in range(HOME[0] - 1, HOME[0] + 2) for y in range(HOME[1] - 1, HOME[1] + 2)
                          if sim.galaxy.valid(x, y) and sim.galaxy.sector(x, y).env == VOID)
        s.pos = (3e11, 1e11, 0.0)
    else:
        name, k = where
        i = next(i for i, b in enumerate(info.bodies) if b.name == name)
        s.pos = V.add(sim.body_pos(info, i), (-SN.STATION_DEPLOY, 0.0, k * info.bodies[i].radius))
    s.ref = sim.frame_at(s.sx, s.sy, s.pos)


HARSH = [(("Earth", 1.06), {PartId.FUSION_DRIVE: 4}), (("Jupiter", 2.0), {PartId.FUSION_DRIVE: 3}),
         (("Main belt", 0.0), {PartId.ARMOR: 3}), (("L4 cloud", 0.0), {PartId.ARMOR: 1}),
         ("void", {PartId.SENSOR: 2}), (("Sun", 10.0), {PartId.RADIATOR: 3, PartId.FUSION_DRIVE: 1})]


@pytest.mark.parametrize("where,needs", HARSH)
def test_a_station_in_a_harsh_place_comes_with_what_it_takes_and_lasts(clock, where, needs):
    sim = solar(clock, 1 if where == "void" else 0)
    pid, s = pilot(sim, credits=300_000)
    place(sim, s, where)
    assert PN.site_problem(sim, s) == "" and PN.site_kit(sim, s) == needs
    row = PN._rows_space(sim, s, sim.players[pid])[0]
    assert SN.kit_text(needs) in row.detail
    st = found(sim, pid, s)
    cost = SN.founding_cost(needs)
    assert 300_000 - sim.players[pid].credits == cost > SN.STATION_COST
    st = SN.Station.from_json(json.loads(json.dumps(st.to_json())))       # (what is saved has it too)
    assert st.kit == sim.book.owned("Ann")[-1].kit
    st = sim.book.owned("Ann")[-1]
    finish(sim, clock, pid, s, st)
    n = sum(needs.values())
    assert sorted(m[0] for m in st.modules[1:]) == sorted(p for p, k in needs.items() for _ in range(k))
    assert st.slots == max(SN.STATION_SLOTS, n + 1)
    o = sim.ships[st.ship]
    at = V.dist(o.pos, sim.where(o.sx, o.sy)[o.ref]) if o.ref >= 0 else 0.0
    out_in_space(sim, s)                                       # (its owner leaves it to itself)
    low = 1.0
    for _ in range(S.CK.ticks(300)):
        sim.step()
        low = min(low, o.hull.integrity)
    assert low > 0.97 and not o.blackout and not st.trouble
    assert o.ref < 0 or abs(V.dist(o.pos, sim.where(o.sx, o.sy)[o.ref]) - at) < 1000.0
    for k in range(1, n + 1):
        assert SN.needs(sim, st, k)
    st.slots = 12
    st.modules.append([int(next(iter(needs))), {}])
    assert not SN.needs(sim, st, n + 1)                        # one to spare


@pytest.mark.parametrize("where,why", [(("Jupiter", 1.1), "Gravity"), (("Sun", 4.0), "Gravity"),
                                       (("Earth", 1.0), "Inside")])
def test_some_places_are_too_harsh_for_any(clock, where, why):
    sim = solar(clock)
    pid, s = pilot(sim, credits=9_000_000)
    place(sim, s, where)
    assert why in PN.site_problem(sim, s)
    PN._rows_space(sim, s, sim.players[pid])


def test_without_its_drives_it_sinks_until_they_are_mended(clock):
    sim = solar(clock)
    pid, s = pilot(sim, credits=300_000)
    place(sim, s, ("Earth", 1.06))
    st = found(sim, pid, s)
    finish(sim, clock, pid, s, st)
    o = sim.ships[st.ship]
    dock_at(sim, pid, s, st)
    sim.drain(pid)
    mend = o.hull.repair_step
    o.hull.repair_step = lambda *a, **k: None                   # (under fire)
    for m in o.hull.by_part[PartId.FUSION_DRIVE]:
        m.hp = 0.0
    for _ in range(S.CK.ticks(60)):
        sim.step()
    assert 0.5 < o.hull.integrity < 0.95 and "pull" in st.trouble
    assert sum("sinking" in m.text for m in sim.drain(pid) if isinstance(m, P.Msg)) == 1
    o.hull.repair_step = mend
    for _ in range(S.CK.ticks(120)):
        sim.step()
    assert o.hull.integrity == 1.0 and not st.trouble
    o.hull.repair_step = lambda *a, **k: None
    for m in o.hull.by_part[PartId.FUSION_DRIVE]:
        m.hp = 0.0
    for _ in range(S.CK.ticks(1800)):
        sim.step()
        if not sim.book.owned("Ann"):
            break
    assert any("destroyed by gravity" in m.text for m in sim.drain(pid) if isinstance(m, P.Msg))


def test_in_the_void_its_guns_need_sensors(clock):
    sim = solar(clock, 1)
    pid, s = pilot(sim, credits=300_000)
    place(sim, s, "void")
    st = found(sim, pid, s)
    finish(sim, clock, pid, s, st)
    o = sim.ships[st.ship]

    def seeing(n):
        for k, m in enumerate(o.hull.by_part[PartId.SENSOR]):
            m.hp = m.max_hp if k < n else 0.0
        got = 0
        for _ in range(8):
            sim.ticks += S.CK.TICK_RATE
            got += not SN._blind(sim, o)
        return got
    assert [seeing(n) for n in (0, 1, 2)] == [0, 4, 8]


def test_a_stations_drives_do_not_upgrade(world):
    st = SN.Station(1, "K", "Ann", *HOME, (0.0, 0.0, 0.0), credits=99_999, steel=999)
    st.add_module(PartId.FUSION_DRIVE)
    with pytest.raises(SN.StationError):
        st.upgrade(0, T.StatId.THRUST)


# ---- several stations ---------------------------------------------------------------------------

def at_sector(sim, s, sx, sy):
    s.sx, s.sy = sx, sy
    sim.activate_around(sx, sy)
    out_in_space(sim, s)


def space_rows(sim, pid):
    return PN._rows_space(sim, sim.ships[pid], sim.players[pid])


def test_a_pilot_has_up_to_five_stations_one_in_a_sector(world, clock):
    from expance_server.guide import Color
    pid, s = pilot(world, credits=10 ** 7)
    out_in_space(world, s)
    x, y = s.sx, s.sy
    one = found(world, pid, s, "One")
    s.pos = V.add(s.pos, (0.0, 0.0, 4 * SN.STATION_MIN_SEP))
    assert PN.site_problem(world, s) == "One is in this sector."
    for k, name in enumerate(("Two", "Three", "Four", "Five"), 1):
        at_sector(world, s, x + k, y)
        i = next(i for i, r in enumerate(space_rows(world, pid)) if r.act == ("found",))
        price = 50_000 + 25_000 * k
        assert space_rows(world, pid)[i].cells.endswith(f"|{price:,} cr")
        world.players[pid].credits = price - 1
        assert PN.site_problem(world, s) == f"It costs {price:,} cr."
        world.players[pid].credits = price
        p = key(world, pid, PanelId.SPACE, PanelKey.TEXT, i, text=name)
        assert "founded" in p.note and world.players[pid].credits == 0, p.note
        rows = space_rows(world, pid)
        assert len(rows) <= PN.WINDOW and rows[0].cells.startswith(f"Deliver steel to {name}")   # the one here first
    own = world.book.owned("Ann")
    assert [st.name for st in own] == ["One", "Two", "Three", "Four", "Five"] and own[0] is one
    at_sector(world, s, x + 5, y)
    assert "5 stations" in PN.site_problem(world, s)
    assert not any(r.act == ("found",) for r in space_rows(world, pid))
    for r in space_rows(world, pid):
        assert len(r.cells) <= P.PANEL_CELL and all(len(d) <= 42 for d in r.detail.split("|"))
    # steel goes to the one that is near, whichever row is first
    at_sector(world, s, x + 2, y)
    s.pos, s.cargo[ItemId.STEEL] = V.add(world.ships[own[2].ship].pos, (0.0, 3000.0, 0.0)), 40
    i = next(i for i, r in enumerate(space_rows(world, pid)) if r.act == ("deliver", own[2].id))
    key(world, pid, PanelId.SPACE, PanelKey.ENTER, i)
    assert [st.built for st in own] == [0, 0, 40, 0, 0]
    # and all of them are marked, the one in this sector first
    world.guide.step()
    sites = [a for c, a in world.aims[pid] if c == Color.GREEN]
    assert len(sites) == 5 and "Three" in sites[0].text


def test_each_of_several_stations_moves_by_itself(world, clock):
    pid, s = pilot(world, credits=10 ** 7)
    out_in_space(world, s)
    x, y = s.sx, s.sy
    own = []
    for k in range(3):
        at_sector(world, s, x + k, y)
        st = world.book.found(f"S{k}", "Ann", s.sx, s.sy, PN.station_site(s))
        SN.fit_kit(st, {})
        SN.spawn(world, st)
        st.built, st.done_at, st.credits, st.steel = SN.STATION_STEEL, clock.t, 10 ** 6, 5000
        own.append(st)
    clock.t += 1
    SN.tick(world)
    assert world.book.finished_of("Ann") == 3
    world.ticks += 20_000
    s.pos = V.add(s.pos, (0.0, 0.0, 4 * SN.STATION_MIN_SEP))         # in the third one's sector
    assert PN.move_refused(world, s, own[0]) == "S2 is in this sector."
    assert PN.move_refused(world, s, own[2]) == ""
    at_sector(world, s, x + 4, y)
    key(world, pid, PanelId.SPACE, PanelKey.OPEN)

    def press(st):
        i = next(i for i, r in enumerate(space_rows(world, pid)) if r.act == ("move", st.id))
        return key(world, pid, PanelId.SPACE, PanelKey.ENTER, i)
    assert "S0" in press(own[0]).note
    assert "S1" in press(own[1]).note and not any(st.moving for st in own)      # another's row: asked again
    press(own[1])
    assert [st.moving for st in own] == [False, True, False] and (own[1].sx, own[1].sy) == (x + 4, y)


def test_the_only_generator_is_replaced_in_its_slot_on_a_full_station(world, clock):
    pid, s, st = owned_station(world, clock, credits=1_049)
    st.modules[0][1] = {}
    st.modules += [[int(PartId.ARMOR), {}, 0] for _ in range(st.slots - 1)]
    st.steel = 60

    def swap(name):
        open_station(world, pid, 2)
        page(world, pid, "Fission")
        return key(world, pid, PanelId.STATION, PanelKey.ENTER, row_of(world, pid, name), 2)
    assert swap("Fusion reactor").note == "!The pool needs 1 more cr."
    assert st.modules[0][0] == PartId.FISSION and st.steel == 60
    st.credits = 1_050                                       # 1,500 less 450 for the old one
    st.steel = 49
    assert "1 more steel" in swap("Fusion reactor").note and st.credits == 1_050
    st.steel = 60
    p = swap("Fusion reactor")
    assert not p.note.startswith("!") and len(p.note) <= 60, p.note
    assert st.modules[0][0] == PartId.FUSION_REACTOR and len(st.modules) == st.slots
    assert (st.credits, st.steel) == (0, 10)
    cells = [r.cells for r in PN._rows(world, pid)]          # still on its page, now the new one's
    assert any(c.startswith("Fission reactor") for c in cells) and max(map(len, cells)) <= P.PANEL_CELL
    world.step()
    assert world.ships[st.ship].gen == pytest.approx(20.0)


def test_only_generators_are_replaced_and_only_by_the_owner(world, clock):
    pid, s, st = owned_station(world, clock, credits=50_000)
    st.steel = 500
    st.modules.append([int(PartId.ARMOR), {}, 0])
    for k, part in ((1, PartId.FISSION), (0, PartId.LASER), (0, PartId.FISSION)):
        with pytest.raises(SN.StationError):
            st.replace_generator(k, part)
    assert (st.credits, st.steel) == (50_000, 500)
    open_station(world, pid, 2)
    page(world, pid, "Fission")
    assert any(r.act[:1] == ("swap",) for r in PN._rows(world, pid))
    st.owner = "somebody"
    assert not any(r.act[:1] == ("swap",) for r in PN._rows_module(world, pid, s, st, 0))
