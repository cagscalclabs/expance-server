"""Alloys and the ship's workshop (protocol 1.10, SYSTEMS / SYSTEMS_OP; the hull frame 1.12)."""
import pytest

from expance_server import protocol as P
from expance_server import ships as SH
from expance_server import workshop as WS
from expance_server.combat import Damage, Hull
from expance_server.fights import Fight
from expance_server.galaxy import Galaxy
from expance_server import sim as S
from expance_server.ships import Alloy, ItemId, PartId

from tests.test_sim import PATROL, clear_vex, dock, pilot, run, texts, undock

TICKS_PER_S = round(1 / WS.TICK)


@pytest.fixture
def world():
    w = S.Sim(Galaxy(7470))
    clear_vex(w)
    return w


def far(world):
    """A pilot in open space, far from any station."""
    pid, s = pilot(world)
    undock(world, pid, s)
    world.step()
    assert not WS.near_station(world, s)
    world.drain(pid)
    return pid, s


def slot_of(design, part):
    return next((int(sec), i) for sec, i, p in design.parts() if p.id == part)


# ---- alloys -------------------------------------------------------------------

def test_alloys_rank_by_strength_and_are_items():
    st, ti, du = (SH.ALLOYS[a] for a in (Alloy.STEEL, Alloy.TITANIUM, Alloy.DURASTEEL))
    assert st.strength < ti.strength < du.strength
    assert ti.density < st.density <= du.density
    assert ti.thermal < st.thermal < du.thermal                # titanium: best vs lasers
    assert du.kinetic < ti.kinetic < st.kinetic                # durasteel: best vs slugs
    assert du.explosive < ti.explosive < st.explosive
    for a in (st, ti, du):
        assert SH.ITEMS[a.item].mass_kg > 0
    assert SH.ITEMS[ItemId.STEEL].stocked and SH.ITEMS[ItemId.TITANIUM].stocked
    assert not SH.ITEMS[ItemId.DURASTEEL].stocked


def test_alloy_sets_mass_armor_and_module_hp():
    sec, i = slot_of(PATROL, PartId.ARMOR)
    ls, li = slot_of(PATROL, PartId.LASER)
    ti = PATROL.with_alloy(sec, i, Alloy.TITANIUM).with_alloy(ls, li, Alloy.DURASTEEL)
    a, b = SH.derive(PATROL), SH.derive(ti)
    assert b.armor[sec] > a.armor[sec]
    assert b.mass < a.mass                                     # titanium plate is lighter
    m = Hull(ti).module_at(ls, li)
    assert m.alloy == Alloy.DURASTEEL
    assert m.max_hp == pytest.approx(SH.PARTS[PartId.LASER].hp * 1.6)
    assert SH.Design.from_json(ti.to_json()) == ti
    assert PATROL.with_alloy(sec, i, Alloy.STEEL).alloys is None   # all steel: no table


@pytest.mark.parametrize("kind,dmg", [("thermal", Damage(thermal=30)),
                                      ("kinetic", Damage(kinetic=10)),
                                      ("explosive", Damage(explosive=10))])
def test_modules_inherit_their_alloys_resistance(kind, dmg):
    ls, li = slot_of(PATROL, PartId.LASER)
    lost = {}
    for alloy in SH.ALLOYS:
        d = PATROL.with_alloy(ls, li, alloy)
        h = Hull(d)
        for x in h.sections:
            x.armor = 0.0
        for m in h.in_section(ls):
            if m.slot != li:
                m.hp = 0.0                                     # the laser takes the brunt
        m = h.module_at(ls, li)
        h.apply(ls, dmg)
        assert not h.sections[ls].breached and m.online
        lost[alloy] = m.max_hp - m.hp
    assert lost[Alloy.STEEL] > 0
    for alloy, spec in SH.ALLOYS.items():
        assert lost[alloy] == pytest.approx(lost[Alloy.STEEL] * getattr(spec, kind), rel=0.01)


def test_refit_keeps_the_alloy_of_parts_that_stay():
    ls, li = slot_of(PATROL, PartId.LASER)
    sec, i = slot_of(PATROL, PartId.ARMOR)
    old = PATROL.with_alloy(ls, li, Alloy.TITANIUM).with_alloy(sec, i, Alloy.DURASTEEL)
    slots = [list(r) for r in PATROL.slots]
    slots[sec][i] = PartId.RADIATOR                            # armor swapped out
    new = SH.carry_alloys(old, SH.Design(PATROL.frame, tuple(tuple(r) for r in slots)))
    assert new.alloy(ls, li) == Alloy.TITANIUM and new.alloy(sec, i) == Alloy.STEEL
    assert SH.carry_alloys(None, PATROL).alloys is None


def test_refit_in_the_sim_carries_alloys(world):
    pid, s = pilot(world)
    dock(world, s)
    ls, li = slot_of(PATROL, PartId.LASER)
    s.design = s.design.with_alloy(ls, li, Alloy.TITANIUM)
    new = world.refit(pid, PATROL)
    assert new.design.alloy(ls, li) == Alloy.TITANIUM
    assert new.hull.module_at(ls, li).alloy == Alloy.TITANIUM


# ---- repair -------------------------------------------------------------------

def test_repair_needs_plates_of_the_parts_alloy(world):
    pid, s = far(world)
    ls, li = slot_of(PATROL, PartId.LASER)
    s.hull.module_at(ls, li).hp = 5.0
    m = world.systems(pid, WS.OP_REPAIR, ls, li)
    assert "steel plates" in m.text and world.players[pid].job is None
    s.cargo[ItemId.TITANIUM] = 5
    assert world.players[pid].job is None
    m = world.systems(pid, WS.OP_REPAIR, ls, li)
    assert world.players[pid].job is None                      # titanium does not mend steel
    s.cargo[ItemId.STEEL] = 1
    m = world.systems(pid, WS.OP_REPAIR, ls, li)
    assert m.text.startswith("Repairing") and m.job == WS.REPAIR


def test_repair_is_one_point_per_five_seconds_and_spends_plates(world):
    pid, s = far(world)
    ls, li = slot_of(PATROL, PartId.LASER)
    mod = s.hull.module_at(ls, li)
    mod.hp = mod.max_hp - 3.0
    s.cargo[ItemId.STEEL] = 4
    world.systems(pid, WS.OP_REPAIR, ls, li)
    run(world, 5 * TICKS_PER_S)
    assert mod.hp == pytest.approx(mod.max_hp - 2.0, abs=0.05)
    assert s.cargo[ItemId.STEEL] == 3                          # one plate covers several points
    run(world, 11 * TICKS_PER_S)
    assert mod.hp == mod.max_hp and world.players[pid].job is None
    assert any("Repaired" in t for t in texts(world.drain(pid)))


def test_repair_stops_when_the_plates_run_out(world):
    pid, s = far(world)
    ls, li = slot_of(PATROL, PartId.LASER)
    mod = s.hull.module_at(ls, li)
    mod.hp = 0.0
    s.cargo[ItemId.STEEL] = 1
    world.systems(pid, WS.OP_REPAIR, ls, li)
    run(world, 60 * TICKS_PER_S)
    assert 0 < mod.hp < mod.max_hp and ItemId.STEEL not in s.cargo
    assert world.players[pid].job is None
    assert any("out of steel" in t for t in texts(world.drain(pid)))


def test_armor_row_repairs_its_sections_armor(world):
    pid, s = far(world)
    sec, i = slot_of(PATROL, PartId.ARMOR)
    x = s.hull.sections[sec]
    x.armor = x.max_armor - 2.0
    s.cargo[ItemId.STEEL] = 2
    world.systems(pid, WS.OP_REPAIR, sec, i)
    run(world, 10 * TICKS_PER_S)
    assert x.armor == pytest.approx(x.max_armor)


def test_hull_row_repairs_structure_and_keel_fast(world):
    pid, s = far(world)
    h = s.hull
    h.keel -= 5.0
    h.sections[2].structure -= 15.0
    s.cargo[ItemId.STEEL] = 5
    m = world.systems(pid, WS.OP_REPAIR, WS.HULL, 0)
    assert m.hull < 100
    run(world, 21 * TICKS_PER_S)
    assert h.keel == h.max_keel and h.sections[2].structure == h.sections[2].max_structure
    assert s.cargo[ItemId.STEEL] == 3                          # 20 points: 2 plates
    assert world.systems(pid).hull == 100


def test_docked_the_station_repairs_instead(world):
    pid, s = pilot(world)
    dock(world, s)
    ls, li = slot_of(PATROL, PartId.LASER)
    s.hull.module_at(ls, li).hp = 1.0
    s.cargo[ItemId.STEEL] = 3
    m = world.systems(pid, WS.OP_REPAIR, ls, li)
    assert "station" in m.text and world.players[pid].job is None
    assert m.flags & WS.F_DOCKED and m.flags & WS.F_STATION


# ---- rebuild ------------------------------------------------------------------

def test_rebuild_takes_plates_and_time_and_is_saved(world):
    pid, s = far(world)
    st = world.players[pid]
    ls, li = slot_of(PATROL, PartId.LASER)
    n = SH.build_plates(PartId.LASER)
    s.cargo[ItemId.TITANIUM] = n
    assert "already" in world.systems(pid, WS.OP_BUILD, ls, li, Alloy.STEEL).text.lower()
    m = world.systems(pid, WS.OP_BUILD, ls, li, Alloy.TITANIUM)
    assert m.job == WS.BUILD and ItemId.TITANIUM not in s.cargo
    need = SH.PARTS[PartId.LASER].mass * WS.BUILD_S_PER_TONNE
    assert m.job_left == round(need)
    st.design_dirty = False
    run(world, round(need * TICKS_PER_S) - 2)
    assert s.design.alloy(ls, li) == Alloy.STEEL               # not yet
    run(world, 3)
    assert s.design.alloy(ls, li) == Alloy.TITANIUM and st.job is None and st.design_dirty
    mod = s.hull.module_at(ls, li)
    assert mod.alloy == Alloy.TITANIUM and mod.hp == mod.max_hp
    row = next(r for r in world.systems(pid).rows if (r.section, r.slot) == (ls, li))
    assert row.alloy == Alloy.TITANIUM and row.health == 100


def test_rebuild_is_faster_near_a_station(world):
    pid, s = pilot(world)
    dock(world, s)
    ls, li = slot_of(PATROL, PartId.LASER)
    s.cargo[ItemId.TITANIUM] = SH.build_plates(PartId.LASER)
    m = world.systems(pid, WS.OP_BUILD, ls, li, Alloy.TITANIUM)
    need = SH.PARTS[PartId.LASER].mass * WS.BUILD_S_PER_TONNE / WS.STATION_SPEEDUP
    assert m.job_left == round(need)
    run(world, round(need * TICKS_PER_S) + 1)
    assert s.design.alloy(ls, li) == Alloy.TITANIUM


def test_stopping_a_rebuild_refunds_its_plates(world):
    pid, s = far(world)
    ls, li = slot_of(PATROL, PartId.LASER)
    n = SH.build_plates(PartId.LASER)
    s.cargo[ItemId.TITANIUM] = n - 1
    assert f"Needs {n}" in world.systems(pid, WS.OP_BUILD, ls, li, Alloy.TITANIUM).text
    s.cargo[ItemId.TITANIUM] = n
    world.systems(pid, WS.OP_BUILD, ls, li, Alloy.TITANIUM)
    run(world, 10)
    m = world.systems(pid, WS.OP_STOP)
    assert m.text.startswith("Stopped") and m.job == 0
    assert s.cargo[ItemId.TITANIUM] == n and s.design.alloy(ls, li) == Alloy.STEEL


def test_jobs_pause_in_a_fight_and_orders_are_refused(world):
    pid, s = far(world)
    st = world.players[pid]
    ls, li = slot_of(PATROL, PartId.LASER)
    mod = s.hull.module_at(ls, li)
    mod.hp = 1.0
    s.cargo[ItemId.STEEL] = 3
    world.systems(pid, WS.OP_REPAIR, ls, li)
    st.fight = Fight(world.tick, world.tick, "test")
    hp = mod.hp
    for _ in range(3 * TICKS_PER_S):
        st.fight.last = world.tick
        world.step()
    assert mod.hp == hp and st.job is not None
    assert any("paused" in t for t in texts(world.drain(pid)))
    m = world.systems(pid, WS.OP_REPAIR, ls, li)
    assert m.flags & WS.F_FIGHT and "fight" in m.text
    st.fight = None
    run(world, 5 * TICKS_PER_S)
    assert mod.hp > hp


def test_systems_lists_every_part_and_the_plates(world):
    pid, s = far(world)
    s.cargo[ItemId.STEEL], s.cargo[ItemId.TITANIUM] = 7, 2
    m = world.systems(pid)
    assert m.plates == (7, 2, 0, 0, 0, 0) and m.hull == 100 and m.job == 0
    assert len(m.rows) == sum(1 for _ in PATROL.parts())
    assert all(r.alloy == Alloy.STEEL and r.health == 100 for r in m.rows)
    frame = P.encode(m)
    assert P.decode_frame(frame) == m and len(frame) <= P.MAX_FRAME


def test_bad_orders_are_harmless(world):
    pid, s = far(world)
    for op, sec, slot, alloy in [(1, 9, 9, 0), (2, 0, 200, 1), (2, 0, 0, 77), (9, 0, 0, 0),
                                 (2, WS.HULL, 0, 2), (1, 255, 255, 255)]:
        m = world.systems(pid, op, sec, slot, alloy)
        assert isinstance(m, P.Systems) and m.text
    assert world.players[pid].job is None


# ---- the hull frame -----------------------------------------------------------

def test_the_hull_frames_alloy_sets_structure_keel_and_mass():
    f = SH.FRAMES[PATROL.frame]
    steel, ti = Hull(PATROL), Hull(PATROL.with_hull_alloy(Alloy.TITANIUM))
    assert steel.sections[0].max_structure == f.structure and steel.max_keel == f.keel
    assert ti.sections[0].max_structure == pytest.approx(f.structure * 1.3)
    assert ti.max_keel == pytest.approx(f.keel * 1.3)
    assert SH.derive(PATROL.with_hull_alloy(Alloy.TITANIUM)).mass < SH.derive(PATROL).mass


@pytest.mark.parametrize("kind,dmg", [("thermal", Damage(thermal=200)),
                                      ("kinetic", Damage(kinetic=200))])
def test_the_hull_frames_alloy_resists_structure_damage(kind, dmg):
    """Same hit, stripped section: the durasteel frame loses kinetic x0.65 of
    what steel loses, thermal x1.05 (each relative to its own strength)."""
    lost = {}
    for a in (Alloy.STEEL, Alloy.DURASTEEL):
        h = Hull(PATROL.with_hull_alloy(a))
        sec = h.sections[SH.Section.FORE]
        sec.armor = 0.0
        before = sec.structure + h.keel
        h.apply(SH.Section.FORE, dmg.scaled(0.05))
        lost[a] = before - sec.structure - h.keel
    assert lost[Alloy.DURASTEEL] == pytest.approx(
        lost[Alloy.STEEL] * SH.resist(Alloy.DURASTEEL, kind))


def test_a_refit_keeps_the_frames_alloy_only_on_the_same_frame():
    d = PATROL.with_hull_alloy(Alloy.TITANIUM)
    same = SH.Design(d.frame, d.slots)
    assert SH.carry_alloys(d, same).hull_alloy == Alloy.TITANIUM
    other = SH.TEMPLATES[3].design
    assert other.frame != d.frame
    assert SH.carry_alloys(d, SH.Design(other.frame, other.slots)).hull_alloy == Alloy.STEEL
    assert SH.Design.from_json(d.to_json()) == d
    assert "hull_alloy" not in PATROL.to_json()                       # steel: as before
    assert SH.Design.from_json({**d.to_json(), "hull_alloy": 9}).hull_alloy == Alloy.STEEL


def test_the_hull_frame_is_rebuilt_whole_and_saved(world):
    pid, s = far(world)
    st = world.players[pid]
    n = SH.hull_plates(PATROL.frame)
    m = world.systems(pid)
    assert (m.hull_alloy, m.hull_plates) == (Alloy.STEEL, n)
    need = SH.FRAMES[PATROL.frame].mass * WS.BUILD_S_PER_TONNE
    assert m.hull_build_s == round(need)
    s.cargo[ItemId.TITANIUM] = n - 1
    assert f"Needs {n}" in world.systems(pid, WS.OP_BUILD, WS.HULL, 0, Alloy.TITANIUM).text
    s.cargo[ItemId.TITANIUM] = n
    m = world.systems(pid, WS.OP_BUILD, WS.HULL, 0, Alloy.TITANIUM)
    assert m.job == WS.BUILD and m.job_section == WS.HULL and ItemId.TITANIUM not in s.cargo
    s.hull.sections[0].structure = 5.0
    st.design_dirty = False
    run(world, round(need * TICKS_PER_S) + 1)
    assert s.design.hull_alloy == Alloy.TITANIUM and st.job is None and st.design_dirty
    assert s.hull.sections[0].structure == s.hull.sections[0].max_structure \
        == pytest.approx(SH.FRAMES[PATROL.frame].structure * 1.3)
    assert world.systems(pid).hull_alloy == Alloy.TITANIUM
    assert "already" in world.systems(pid, WS.OP_BUILD, WS.HULL, 0, Alloy.TITANIUM).text.lower()


def test_stopping_a_frame_rebuild_refunds_its_plates(world):
    pid, s = far(world)
    n = SH.hull_plates(PATROL.frame)
    s.cargo[ItemId.TITANIUM] = n
    world.systems(pid, WS.OP_BUILD, WS.HULL, 0, Alloy.TITANIUM)
    run(world, 10)
    assert world.systems(pid, WS.OP_STOP).job == 0
    assert s.cargo[ItemId.TITANIUM] == n and s.design.hull_alloy == Alloy.STEEL


def test_hull_repairs_are_paid_in_the_frames_alloy(world):
    pid, s = far(world)
    s.design = s.design.with_hull_alloy(Alloy.TITANIUM)
    s.hull.rebuild_hull(s.design)
    s.hull.sections[0].structure -= 10
    s.cargo[ItemId.STEEL] = 5
    assert "titanium" in world.systems(pid, WS.OP_REPAIR, WS.HULL, 0).text.lower()
    s.cargo[ItemId.TITANIUM] = 1
    world.systems(pid, WS.OP_REPAIR, WS.HULL, 0)
    run(world, 10 * TICKS_PER_S + 1)
    assert s.hull.sections[0].structure == s.hull.sections[0].max_structure   # 13 pts/plate
    assert ItemId.TITANIUM not in s.cargo and s.cargo[ItemId.STEEL] == 5
