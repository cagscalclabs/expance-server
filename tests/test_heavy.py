"""The heavy ships (Heavy Cruiser, Heavy Corvette) and what their blueprints build:
Advanced shields and the Advanced emitter."""
import dataclasses

import pytest

from expance_server import advanced as AD
from expance_server import defaults as D
from expance_server import panel as PN
from expance_server import protocol as P
from expance_server import ships as SH
from expance_server import sim as S
from expance_server import tech as T
from expance_server import view as VW
from expance_server import workshop as WS
from expance_server.combat import Hull
from expance_server.galaxy import WAYPOINT, Galaxy, ring_plan
from expance_server.ships import FrameId, PartId as Pt, StatId
from expance_server.store import SharedBook

from tests.test_sim import dock, pilot, run, texts

CRUISER, BATTLESHIP = FrameId.HEAVY_CRUISER, FrameId.HEAVY_CORVETTE
ROWS = ((Pt.LASER, Pt.ROCKET_POD, Pt.SHIELD), (Pt.FUSION_DRIVE, Pt.FUSION_DRIVE, 0),
        (Pt.HEAVY_SHIELD, 0, 0), (Pt.ARMOR, 0, 0), (Pt.BRIDGE, Pt.RCS, 0),
        (Pt.FUSION_REACTOR, Pt.FUSION_REACTOR, 0))


def design(frame=CRUISER, **at):
    """ROWS on a frame, with parts put at e.g. port1=part."""
    rows = [list(r) for r in ROWS]
    for k, part in at.items():
        rows[SH.Section[k[:-1].upper()]][int(k[-1])] = part
    return SH.Design(frame, tuple(map(tuple, rows)))


@pytest.fixture
def world():
    return S.Sim(Galaxy(1))


# ---- the frames
def test_the_frames_are_as_asked():
    for f in (SH.FRAMES[CRUISER], SH.FRAMES[BATTLESHIP]):
        assert f.slots == (3,) * 6 and f.room == 5 and f.ring == 4 and f.player
        assert len(f.name) <= 16 and f.model in D.SHIP_MODELS and f.model in VW.MODELS
    assert SH.FRAMES[CRUISER].blueprint == Pt.ADVANCED_SHIELDS
    assert SH.FRAMES[BATTLESHIP].blueprint == Pt.ADVANCED_EMITTER
    assert all(f.room == 4 and not f.ring and not f.blueprint for i, f in SH.FRAMES.items()
               if i not in (CRUISER, BATTLESHIP))


def test_heavy_masses_are_realistic():
    m = {i: f.mass for i, f in SH.FRAMES.items()}
    assert m[FrameId.CORVETTE] < m[CRUISER] < 1.4 * m[FrameId.CORVETTE] < 2.25 * m[FrameId.CORVETTE] < m[BATTLESHIP]
    p = {i: x.mass for i, x in SH.PARTS.items()}
    assert p[Pt.SHIELD] < p[Pt.ADVANCED_SHIELDS] < p[Pt.HEAVY_SHIELD]
    assert p[Pt.ADVANCED_EMITTER] == p[Pt.BEAM_LASER]


def test_the_cruiser_is_fast_and_efficient_and_the_corvette_a_battleship(world):
    c, b = SH.derive(design(CRUISER)), SH.derive(design(BATTLESHIP))
    assert c.accel > 1.5 * b.accel and c.turn > b.turn
    assert c.sublight == pytest.approx(1.15 * b.sublight) and c.warp == pytest.approx(1.15 * b.warp)
    assert c.draw == pytest.approx(0.8 * b.draw)
    fc, fb = SH.FRAMES[CRUISER], SH.FRAMES[BATTLESHIP]
    assert fb.structure > 1.5 * fc.structure and fb.keel > 1.5 * fc.keel and fb.base_armor > fc.base_armor
    ships = [world._make_ship(900 + k, S.PLAYER, "t", 128, 128, (0.0, 0.0, 0.0), design(f))
             for k, f in enumerate((CRUISER, BATTLESHIP))]
    for s, st in zip(ships, (c, b)):
        assert world.warp_rating(s) == pytest.approx(st.warp)
        assert world.sublight_rating(s) == pytest.approx(st.sublight)
        s.facets = {}
        world._step_power(s)
    for k in range(S.NSYS):                         # in flight as on paper, but for life support
        want = 1.0 if k == S.System.LIFE else 0.8
        assert ships[0].req[k] == pytest.approx(want * ships[1].req[k])


def test_the_chase_view_shows_a_heavy_ship_as_big_as_a_corvette():
    f = VW.V.Frame((1.0, 0.0, 0.0))
    near, corvette, heavy = (VW.Camera.for_ship((0.0, 0.0, 0.0), f, True, r) for r in (0.0, 20.0, 30.0))
    assert near.eye == corvette.eye
    assert 30.0 / heavy.back == pytest.approx(20.0 / corvette.back)


def test_no_ship_outruns_the_status_byte():
    d = SH.Design(CRUISER, tuple(tuple(r) + (0, 0) for r in ROWS), extra=(2,) * 6)
    fastest = 0.0
    for part in SH.ENGINES:
        e = dataclasses.replace(d, slots=(d.slots[0], (part,) * 5, *d.slots[2:]),
                                mods=tuple((1, i, int(StatId.WARP), 3) for i in range(5))
                                if SH.PARTS[part].tech.warp else None)
        fastest = max(fastest, SH.validate(e).warp)
    assert fastest <= T.WARP_TOP == 25.5


def test_sections_grow_to_five_and_other_ships_to_four():
    d = design()
    for _ in range(2):
        d = d.with_extra_slot(0)
        SH.validate(d)
    with pytest.raises(SH.DesignError, match="slot count"):
        SH.validate(d.with_extra_slot(0))
    warden = SH.TEMPLATES[3].design                 # 3 fore
    SH.validate(warden.with_extra_slot(0))
    with pytest.raises(SH.DesignError, match="slot count"):
        SH.validate(warden.with_extra_slot(0).with_extra_slot(0))


def full_ship():
    d = dataclasses.replace(design(), slots=tuple(
        tuple(p or Pt.RADIATOR for p in r) + (Pt.RADIATOR,) * 2 for r in ROWS), extra=(2,) * 6)
    SH.validate(d)
    return d


def test_the_workshop_stops_at_the_frames_room(world):
    pid, s = pilot(world, design())
    dock(world, s)
    assert WS.systems_msg(world, pid).slot_mask == 0b111111
    s.cargo.update({SH.ItemId.HARDPOINT_KIT: 3, SH.ItemId.STEEL: 500})
    for _ in range(2):
        assert "hardpoint" in WS.start(world, s, world.players[pid], WS.OP_HARDPOINT, 0, 0, 0)
    assert "no room" in WS.start(world, s, world.players[pid], WS.OP_HARDPOINT, 0, 0, 0)


def test_a_full_ship_fits_the_wire(world):
    pid, s = pilot(world, full_ship())
    dock(world, s)
    msg = WS.systems_msg(world, pid)
    assert msg.slot_mask == 0 and len(msg.rows) == 30
    raw = P.encode(msg)
    assert len(raw) <= P.MAX_FRAME
    P.encode(world.status_msg(pid))
    w = P.WireDesign(CRUISER, tuple(tuple(map(int, r)) for r in s.design.slots))
    assert max(map(len, w.slots)) == P.MAX_SLOTS == SH.MAX_SLOTS == 5


def test_a_full_ships_design_survives_saving():
    d = full_ship().with_level(0, 4, StatId.COOLING, 2)
    assert SH.Design.from_json(d.to_json()) == d


# ---- where they are sold
def test_only_a_waypoint_in_ring_4_or_further_sells_them():
    skiff, heavy = SH.TEMPLATES[0].design, design()
    for ring, ok in ((-1, False), (0, False), (3, False), (4, True), (9, True)):
        assert (SH.sold_elsewhere(skiff, heavy, ring) == "") is ok
        assert (SH.sold_elsewhere(None, heavy, ring) == "") is ok
    assert SH.sold_elsewhere(heavy, heavy, -1) == ""          # it is theirs: refit it anywhere
    assert SH.sold_elsewhere(design(BATTLESHIP), heavy, 0)    # the other one is not
    assert SH.sold_elsewhere(heavy, skiff, -1) == ""
    assert all(len(SH.sold_elsewhere(skiff, design(f), 0)) <= 39 for f in (CRUISER, BATTLESHIP))


def test_there_are_waypoints_out_there():
    for ring in range(4, 10):
        assert WAYPOINT in ring_plan(7470, ring).values()


def test_getting_to_ring_4_says_so(world):
    pid, s = pilot(world)
    AD.reached(world, pid, 128 + 3, 128)
    assert not any("Heavy" in t for t in texts(world.drain(pid)))
    AD.reached(world, pid, 128 + 4, 128)
    assert any("Heavy Cruiser and the Heavy Corvette" in t for t in texts(world.drain(pid)))


# ---- the blueprints
@pytest.mark.parametrize("frame,part", [(CRUISER, Pt.ADVANCED_SHIELDS), (BATTLESHIP, Pt.ADVANCED_EMITTER)])
def test_the_blueprint_is_the_buyers_alone_even_at_a_waypoint(world, frame, part):
    pid, s = pilot(world)
    other, _ = pilot(world, name="B")
    p = world.players[pid]
    dock(world, s)
    assert world._blueprint_place(s) == "share"
    world.frame_bought(pid, frame)
    assert max(map(len, texts(world.drain(pid)))) <= 96          # what the calculator keeps of a line
    assert p.blueprints == {part} and not SH.buildable(part, world.builds(pid))
    ui = PN.UiState(P.PanelId.STATION)
    row = next(r for r in PN._rows_refit(world, pid, s, ui) if r.act == ("blueprint", part))
    assert "share:" not in row.cells and "unlock" in row.cells
    assert all(len(x) <= 39 for r in PN._rows_refit(world, pid, s, ui) + PN._rows_cargo(world, s)
               for x in r.detail.split("|"))
    credits, points = p.credits, dict(p.points)
    note = world.redeem_blueprint(pid, part)
    assert "in your shipyard" in note
    assert SH.buildable(part, world.builds(pid)) and not SH.buildable(part, world.builds(other))
    assert part not in world.shared.parts and not p.blueprints
    assert (p.credits, p.points) == (credits, points)          # no pay for it
    world.frame_bought(pid, frame)                             # a second one brings nothing new
    assert not p.blueprints


def test_a_shared_book_never_holds_one(tmp_path):
    f = tmp_path / "shared.json"
    book = SharedBook(f)
    book.share(Pt.ADVANCED_SHIELDS, "X")
    book.share(Pt.CLOAK, "X")
    assert set(SharedBook(f).parts) == {Pt.CLOAK}


def test_docking_says_what_can_be_done_with_them(world):
    pid, s = pilot(world)
    p = world.players[pid]
    dock(world, s)
    for aboard, share, own in (({Pt.ADVANCED_SHIELDS}, False, True), ({Pt.CLOAK}, True, False),
                               ({Pt.CLOAK, Pt.ADVANCED_SHIELDS}, True, True)):
        p.blueprints = set(aboard)
        world.drain(pid)
        world._tell_blueprints(s)
        said = " ".join(texts(world.drain(pid)))
        assert ("every pilot" in said, "for yourself" in said) == (share, own)


# ---- the two parts
def test_advanced_shields_are_a_free_level_on_every_shield_stat():
    d = design(port1=Pt.ADVANCED_SHIELDS)
    for sec, slot in ((0, 2), (2, 0)):
        base = SH.PARTS[d.slots[sec][slot]].tech
        for lvl in (0, 1, 2):
            t = d.with_level(2, 1, StatId.GAIN, lvl).tech_at(sec, slot)
            assert t == base.upgraded({StatId.POOL: lvl + 1, StatId.RECHARGE: lvl + 1})
    assert d.tech_at(0, 0) == SH.PARTS[Pt.LASER].tech               # no gun gets it
    assert SH.derive(d).shields == pytest.approx(140 * 1.15)


def test_an_advanced_emitter_is_a_free_level_on_every_energy_weapon_stat():
    d = design(port1=Pt.ADVANCED_EMITTER, port2=Pt.PLASMA_CANNON).with_level(2, 1, StatId.GAIN, 2)
    for sec, slot in ((0, 0), (2, 2)):
        base = SH.PARTS[d.slots[sec][slot]].tech
        assert d.tech_at(sec, slot) == base.upgraded({k: 3 for k in base.upgrades})
    assert d.tech_at(0, 1) == SH.PARTS[Pt.ROCKET_POD].tech          # not a launcher
    assert d.tech_at(0, 2) == SH.PARTS[Pt.SHIELD].tech


def test_the_free_levels_go_past_the_top_and_leave_the_paid_ones_alone():
    d = design(port1=Pt.ADVANCED_EMITTER).with_level(0, 0, StatId.DAMAGE, 3).with_level(2, 1, StatId.GAIN, 2)
    assert d.tech_at(0, 0).damage == pytest.approx(20.0 * 1.6)
    assert d.level(0, 0, StatId.DAMAGE) == 3
    assert T.max_level(StatId.GAIN) == 2 and T.level_limit(SH.PARTS[Pt.ADVANCED_EMITTER].tech, StatId.GAIN) == 2


def test_two_of_a_kind_do_not_add_up():
    d = design(port1=Pt.ADVANCED_SHIELDS, port2=Pt.ADVANCED_SHIELDS).with_level(2, 2, StatId.GAIN, 1)
    assert d.gains() == {T.SHIELD_PARTS: 2}


def test_it_works_only_while_it_is_online():
    h = Hull(design(port1=Pt.ADVANCED_SHIELDS))
    amp, shield = h.module_at(2, 1), h.module_at(2, 0)
    assert shield.tech.pool == pytest.approx(115) and not h.amplify()
    amp.hp = 0
    assert h.amplify() and shield.tech.pool == 100 and not h.amplify()
    h.refresh(h.design)                                    # an upgrade elsewhere brings nothing back
    assert shield.tech.pool == 100
    amp.hp = 1
    assert h.amplify() and shield.tech.pool == pytest.approx(115)


def test_a_lost_emitter_weakens_the_guns_in_flight(world):
    pid, s = pilot(world, design(BATTLESHIP, port1=Pt.ADVANCED_EMITTER))
    gun = next(w for w in s.weapons if w.part == Pt.LASER)
    assert gun.tech.damage == pytest.approx(22) and gun.tech.bank == 4
    s.hull.module_at(2, 1).hp = 0
    s.docked = None
    run(world, 1)
    assert gun.tech.damage == 20 and gun.tech.bank == 3


def test_it_draws_power_with_what_it_feeds(world):
    ships = [world._make_ship(900 + k, S.PLAYER, "t", 128, 128, (0.0, 0.0, 0.0), d)
             for k, d in enumerate((design(BATTLESHIP), design(BATTLESHIP, port1=Pt.ADVANCED_EMITTER)))]
    for s in ships:
        world._step_power(s)
    got = ships[1].req[S.System.WEAPONS] - ships[0].req[S.System.WEAPONS]
    assert got == pytest.approx(3.0 * ships[1].levels[S.System.WEAPONS] / S.LEVEL_MAX)


def test_the_part_page_shows_the_free_levels(world):
    pid, s = pilot(world, design(port1=Pt.ADVANCED_EMITTER))
    msg = WS.part_msg(world, pid, WS.OP_PART, 0, 0, 0)
    assert ("Boost", "+1 level") in msg.lines and len(msg.lines) <= P.MAX_PART_LINES
    assert all(u.level == 0 for u in msg.upgrades)
    amp = WS.part_msg(world, pid, WS.OP_PART, 2, 1, 0)
    assert [(u.name, u.level, u.max_level) for u in amp.upgrades] == [("Boost", 0, 2)]
    P.encode(amp)


def test_a_station_can_fit_them():
    from expance_server.stations import STATION_PARTS
    assert SH.PERSONAL <= set(STATION_PARTS)              # (who may fit them: test_starbase_strength)


# ---- the whole purchase, over the wire
def test_buying_one_at_a_waypoint_out_there():
    from tests.test_session import Client
    from tests.test_session import run as serve

    async def main(server, port):
        c = await Client.connect(port)
        await c.join("Kai")
        wire = P.WireDesign(int(CRUISER), tuple(tuple(map(int, r)) for r in ROWS))

        async def order(mode):
            c.send(P.DesignMsg(mode, wire))
            return (await c.until(lambda m: isinstance(m, P.DesignResult)))[0]
        sim = server.sim
        pid, me = next((i, p) for i, p in sim.players.items() if p.name == "Kai")
        me.credits = 200_000
        r = await order(1)                                      # no ship yet: not here
        assert not r.ok and "ring 4+" in r.text and r.charge > 30_000
        await c.launch()
        s = sim.ships[pid]
        home = sim.galaxy.nearest_station(s.sx, s.sy)[1]
        s.docked = home
        r = await order(1)
        assert not r.ok and "ring 4+" in r.text and me.credits > 180_000
        far = next((x, y) for x in range(132, 150) for y in range(124, 132) if sim.galaxy.sector(x, y).stations())
        s.sx, s.sy = far
        s.docked = sim.galaxy.sector(*far).stations()[0][0]
        before = me.credits
        r = await order(1)
        assert r.ok and r.charge > 30_000 and r.credits == before - r.charge
        assert sim.ships[pid].design.frame == CRUISER and me.blueprints == {Pt.ADVANCED_SHIELDS}
        r = await order(1)                                      # the same again: nothing to pay
        assert r.ok and r.charge == 0
        assert "in your shipyard" in sim.redeem_blueprint(pid, Pt.ADVANCED_SHIELDS)
        m, _ = await c.until(lambda m: isinstance(m, P.Parts) and any(p.id == Pt.ADVANCED_SHIELDS for p in m.parts))
        assert m.total <= 40                                    # client MAX_PARTS
        rows = [list(r) for r in ROWS]
        rows[2][1] = int(Pt.ADVANCED_SHIELDS)
        wire = P.WireDesign(int(CRUISER), tuple(tuple(map(int, r)) for r in rows))
        sim.ships[pid].sx, sim.ships[pid].sy = 128, 128         # theirs: refitted at home too
        sim.ships[pid].docked = home
        r = await order(1)
        assert r.ok and r.shields == round(140 * 1.15)
    serve(main)
