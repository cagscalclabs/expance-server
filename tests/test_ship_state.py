"""A pilot's ship between sessions: saved when they leave (and every
minute), put back where and as it was when they launch the same design."""
import json

import pytest

from expance_server import ships as SH
from expance_server import sim as S
from expance_server import vec as V
from expance_server import workshop as WS
from expance_server.clock import ticks
from expance_server.galaxy import LS, Galaxy
from expance_server.ships import Alloy, ItemId, PartId
from expance_server.store import PilotStore

from tests.test_sim import PATROL, LANCER, clear_vex, dock, pilot, run, undock


@pytest.fixture
def world():
    w = S.Sim(Galaxy(7470))
    clear_vex(w)
    return w


def hurt(s):
    s.hull.sections[0].structure *= 0.4
    s.hull.sections[2].armor = 0.0
    s.hull.keel *= 0.7
    s.hull.modules[0].hp = 1.0
    s.capacitor = 2.0


def relaunch(world, pid, design, state):
    """Leave and come back: a new player id, the same pilot record."""
    name = world.players[pid].name
    world.remove_player(pid)
    pid2 = world.add_player(name)
    state = json.loads(json.dumps(state))          # as stored on disk
    return pid2, world.launch(pid2, design, state)


def test_a_damaged_ship_comes_back_where_and_as_it_was(world):
    pid, s = pilot(world)
    undock(world, pid, s)
    s.pos = (1234.5 * LS, -77.0 * LS, 300.0)
    s.frame = V.Frame((0.0, 1.0, 0.0))
    hurt(s)
    pod = next(w for w in s.weapons if w.part == PartId.ROCKET_POD)
    pod.mag = 1
    keep = ([x.structure for x in s.hull.sections], [x.armor for x in s.hull.sections],
            s.hull.keel, s.hull.modules[0].hp)
    state = world.ship_state(pid)
    pid2, s2 = relaunch(world, pid, PATROL, state)
    assert (s2.sx, s2.sy) == (s.sx, s.sy) and V.dist(s2.pos, s.pos) < 1e-3
    assert V.dist(s2.frame.fwd, (0.0, 1.0, 0.0)) < 1e-6
    got = ([x.structure for x in s2.hull.sections], [x.armor for x in s2.hull.sections],
           s2.hull.keel, s2.hull.modules[0].hp)
    assert got[0] == pytest.approx(keep[0]) and got[1] == pytest.approx(keep[1])
    assert got[2:] == pytest.approx(keep[2:])
    assert next(w for w in s2.weapons if w.part == PartId.ROCKET_POD).mag == 1
    assert s2.capacitor == pytest.approx(2.0) and s2.vel == V.ZERO and s2.docked is None
    assert any("left off" in m.text for m in world.drain(pid2) if hasattr(m, "text"))


def test_a_save_from_the_old_map_starts_fresh(world):
    """Version 1 saves hold positions on the Earth-centred alpha map, which
    the solar system replaced: those ships go back to the station."""
    pid, s = pilot(world)
    undock(world, pid, s)
    s.pos = (1234.5 * LS, -77.0 * LS, 300.0)
    state = dict(world.ship_state(pid), v=1)
    pid2, s2 = relaunch(world, pid, PATROL, state)
    assert V.dist(s2.pos, s.pos) > 1.0


def test_a_docked_ship_comes_back_docked(world):
    pid, s = pilot(world)
    idx = dock(world, s)
    _, s2 = relaunch(world, pid, PATROL, world.ship_state(pid))
    assert s2.docked == idx


def test_another_design_or_a_wreck_starts_fresh_at_home(world):
    pid, s = pilot(world)
    undock(world, pid, s)
    hurt(s)
    state = world.ship_state(pid)
    _, s2 = relaunch(world, pid, LANCER, state)          # a different ship
    assert s2.hull.integrity == 1.0 and V.dist(s2.pos, s.pos) > 1000
    pid3, s3 = pilot(world, name="B")
    s3.hull.keel = 0.0
    s3.hull.dead = True
    assert world.ship_state(pid3) is None                 # destroyed: nothing kept


@pytest.mark.parametrize("bad", [
    {}, {"v": 99}, {"v": 1, "design": "x"}, "junk",
    {"sector": [999, 999]}, {"pos": [float("nan"), 0, 0]}, {"pos": [1e30, 0, 0]},
    {"sections": [[1, 1]]}, {"keel": -5}, {"keel": "x"}, {"modules": [[0, 0, "x"]]},
    {"fwd": [0, 0, 0]}, {"shield": True}, {"vel": "junk"}, {"fall": [float("nan"), 0, 0]},
    {"vel": [1e30, 0, 0]}, {"set_speed": -5}, {"combat_mode": 99}, {"levels": ["bad"]},
    {"warp_set": float("nan")}, {"third_person": "yes"},
])
def test_a_bad_record_is_ignored_or_clamped(world, bad):
    pid, s = pilot(world)
    undock(world, pid, s)
    state = world.ship_state(pid)
    state = {**state, **bad} if isinstance(bad, dict) and bad else bad
    _, s2 = relaunch(world, pid, PATROL, state)
    assert all(0 <= x.structure <= x.max_structure for x in s2.hull.sections)
    assert all(abs(c) <= S.SECTOR_HALF for c in s2.pos)
    assert world.galaxy.valid(s2.sx, s2.sy) and s2.hull.keel > 0


def test_a_saved_magazine_never_grows(world):
    pid, s = pilot(world)
    state = world.ship_state(pid)
    state["mags"] = [99] * len(state["mags"])
    _, s2 = relaunch(world, pid, PATROL, state)
    fresh = world._make_ship(999, S.PLAYER, "x", s2.sx, s2.sy, s2.pos, PATROL)
    assert [w.mag for w in s2.weapons] == [w.mag for w in fresh.weapons]


# ---- the workshop while the pilot is signed off

def order(world, pid, s, part=PartId.LASER, stat=None):
    """Order an upgrade of the first `part` (docked). Returns the job."""
    sec, i = next((int(a), b) for a, b, p in s.design.parts() if p.id == part)
    if stat is None:
        stat = next(iter(SH.PARTS[part].tech.upgrades))
    n = len(world.players[pid].jobs)
    world.players[pid].credits = max(world.players[pid].credits, 50_000)
    world.systems(pid, WS.OP_UPGRADE, sec, i, stat)
    assert len(world.players[pid].jobs) == n + 1
    return world.players[pid].jobs[-1]


def away(world, seconds):
    t = world.book.now() + seconds
    world.book.clock = lambda: t


def texts(world, pid):
    return [m.text for m in world.drain(pid) if hasattr(m, "text")]


def test_a_docked_workshop_goes_on_while_signed_off(world):
    pid, s = pilot(world)
    dock(world, s)
    a = order(world, pid, s)
    b = order(world, pid, s, PartId.ROCKET_POD)
    state = world.ship_state(pid)
    assert len(world.players[pid].jobs) == 2                  # leaving stops nothing
    away(world, a.need / WS.STATION_SPEEDUP + 1.0)            # the first, and 1 s of the second
    credits = world.players[pid].credits
    pid2, s2 = relaunch(world, pid, PATROL, state)
    st = world.players[pid2]
    assert s2.design.levels(a.section, a.slot) == {a.alloy: 1} and st.design_dirty
    assert s2.design.levels(b.section, b.slot) == {}
    assert len(st.jobs) == 1 and st.jobs[0].done == pytest.approx(WS.STATION_SPEEDUP, abs=0.01)
    assert st.credits != credits + a.paid                     # paid for, not given back
    said = texts(world, pid2)
    assert any("while you were away" in x for x in said) and any("to level 1" in x for x in said)


def test_the_time_away_is_the_time_it_would_have_taken(world):
    """Signed off just short of a job's end, it is not done; and what is left
    then finishes in flight time."""
    pid, s = pilot(world)
    dock(world, s)
    a = order(world, pid, s)
    state = world.ship_state(pid)
    away(world, a.need / WS.STATION_SPEEDUP - 0.5)
    pid2, s2 = relaunch(world, pid, PATROL, state)
    assert s2.design.mods is None
    run(world, ticks(1.0))
    assert s2.design.levels(a.section, a.slot) == {a.alloy: 1}


def test_away_from_a_dock_the_work_waits(world):
    pid, s = pilot(world)
    undock(world, pid, s)
    world.step()
    sec, i = next((int(a), b) for a, b, p in s.design.parts() if p.id == PartId.LASER)
    s.cargo[ItemId.TITANIUM] = SH.build_plates(PartId.LASER)
    world.systems(pid, WS.OP_BUILD, sec, i, Alloy.TITANIUM)
    run(world, ticks(1.0))
    done = world.players[pid].job.done
    state = world.ship_state(pid)
    assert ItemId.TITANIUM not in s.cargo                     # the plates stay in the job
    away(world, 1e6)
    pid2, s2 = relaunch(world, pid, PATROL, state)
    job = world.players[pid2].job
    assert job.kind == WS.BUILD and job.done == pytest.approx(done)
    assert s2.design.alloy(sec, i) == Alloy.STEEL


def test_another_ship_gives_back_what_the_jobs_took(world):
    pid, s = pilot(world)
    dock(world, s)
    a = order(world, pid, s)
    s.cargo[ItemId.TITANIUM] = SH.build_plates(PartId.LASER)
    world.systems(pid, WS.OP_BUILD, a.section, a.slot, Alloy.TITANIUM)
    state = json.loads(json.dumps(world.ship_state(pid)))
    world.remove_player(pid)
    away(world, 1e6)
    pid2 = world.add_player("B", 1000)
    s2 = world.launch(pid2, PATROL.with_alloy(0, 0, Alloy.TITANIUM), state)
    st = world.players[pid2]
    assert st.jobs == [] and st.credits == 1000 + a.paid
    assert s2.cargo[ItemId.TITANIUM] == SH.build_plates(PartId.LASER)
    assert "work" not in world.ship_state(pid2)               # once


def test_a_hardpoint_gives_back_the_plates_it_took(world):
    """...of the alloy the hull was then, not the one it is now."""
    pid, s = pilot(world)
    dock(world, s)
    s.cargo[ItemId.HARDPOINT_KIT] = 1
    n = s.cargo[ItemId.STEEL] = SH.slot_plates(s.design.frame)
    assert world.systems(pid, WS.OP_HARDPOINT, 4).slot_jobs == 1
    assert ItemId.STEEL not in s.cargo
    s.design = s.design.with_hull_alloy(Alloy.DURASTEEL)
    world.systems(pid, WS.OP_STOP_SLOT)
    assert s.cargo[ItemId.STEEL] == n and ItemId.DURASTEEL not in s.cargo


def test_a_clock_set_back_takes_nothing_away(world):
    pid, s = pilot(world)
    dock(world, s)
    order(world, pid, s)
    run(world, ticks(1.0))
    done = world.players[pid].job.done
    state = world.ship_state(pid)
    away(world, -5000)
    pid2, _ = relaunch(world, pid, PATROL, state)
    assert world.players[pid2].job.done == pytest.approx(done)


GOOD = {"kind": WS.UPGRADE, "section": 0, "slot": 0, "alloy": 1, "level": 1, "paid": 100,
        "plates": 0, "metal": 0, "need": 10.0, "done": 1.0}


@pytest.mark.parametrize("work", [
    "junk", 7, {}, {"jobs": "x"}, {"at": "x", "jobs": [3, None]},
    {"at": float("nan"), "jobs": []}, {"at": 0, "jobs": [{**GOOD, "kind": 9}]},
    {"at": 0, "jobs": [{**GOOD, "section": 200}]}, {"at": 0, "jobs": [{**GOOD, "alloy": 99}]},
    {"at": 0, "jobs": [{**GOOD, "level": 50}]}, {"at": 0, "jobs": [{**GOOD, "need": float("nan")}]},
    {"at": 0, "jobs": [{**GOOD, "paid": -5}]}, {"at": 0, "jobs": [{**GOOD, "slot": True}]},
])
def test_bad_saved_work_is_left_out(world, work):
    pid, s = pilot(world)
    dock(world, s)
    state = {**world.ship_state(pid), "work": work}
    pid2, s2 = relaunch(world, pid, PATROL, state)
    assert world.players[pid2].jobs == [] and s2.design == PATROL and s2.docked is not None
    pid3, _ = relaunch(world, pid2, LANCER, state)
    assert world.players[pid3].jobs == []


def test_a_periodic_save_in_practice_keeps_the_ship_from_before_it(world):
    pid, s = pilot(world)
    dock(world, s)
    world.trade(pid, SH.PRACTICE_ITEM, 1)
    undock(world, pid, s)
    run(world, 30)
    st = world.players[pid]
    assert st.practice is not None and st.practice.snapshot is not None
    hull0 = [x.structure for x in st.practice.snapshot[0].sections]
    hurt(s)
    state = world.ship_state(pid, leaving=False)
    assert [a for a, _ in state["sections"]] == pytest.approx(hull0)
    assert st.practice is not None                            # still sparring


def test_store_keeps_the_ship(tmp_path):
    p = PilotStore(tmp_path / "pilots.json")
    p.put("Kai", PATROL, 100)
    p.put_ship("Kai", {"v": 1, "x": 2})
    q = PilotStore(tmp_path / "pilots.json")
    assert q.ship("kai") == {"v": 1, "x": 2} and q.get("Kai") == PATROL
    q.put_ship("Kai", None)
    assert PilotStore(tmp_path / "pilots.json").ship("Kai") is None


def test_momentum_is_kept_across_sign_off_and_on(world):
    pid, s = pilot(world)
    undock(world, pid, s)
    s.set_speed = 0.1 * S.C
    run(world, ticks(2))
    assert V.length(s.vel) > 1e6
    s.fall = (-120.0, 45.0, 0.0)
    s.vel = V.add(s.vel, s.fall)
    keep_vel, keep_fall, keep_set = s.vel, s.fall, s.set_speed
    state = world.ship_state(pid)
    _, s2 = relaunch(world, pid, PATROL, state)
    assert s2.vel == pytest.approx(keep_vel)
    assert s2.fall == pytest.approx(keep_fall)
    assert s2.set_speed == pytest.approx(keep_set)


def test_user_controls_and_settings_are_kept_across_sign_off_and_on(world):
    from expance_server.tech import StatId
    from tests.test_sim import WARDEN
    import dataclasses
    # Build a valid Corvette with upgraded Targeting sensor (multi-target), 2 shield sections, warp, and cloak
    design = dataclasses.replace(WARDEN, slots=(
        (PartId.LASER, PartId.ROCKET_POD, PartId.CLOAK),
        (PartId.FUSION_DRIVE, PartId.WARP_DRIVE, PartId.RADIATOR),
        (PartId.SHIELD, PartId.SENSOR),
        (PartId.SHIELD, PartId.SENSOR),
        (PartId.BRIDGE, PartId.RCS),
        (PartId.FUSION_REACTOR, PartId.CAPACITOR),
    )).with_level(2, 1, StatId.TARGETING, 1)
    pid, s = pilot(world, design=design)
    undock(world, pid, s)
    s.combat_mode = S.ATK_EZ80
    s.multi = True
    s.shield_face = True
    s.point_defense = True
    s.third_person = False
    s.weapon_sel = 1
    s.warp_set = 1.5
    s.levels = [10, 8, 6, 9, 5, 7, 10]
    s.cloak_on = True
    s.cloaked = True
    state = world.ship_state(pid)

    pid2, s2 = relaunch(world, pid, design, state)
    assert s2.combat_mode == S.ATK_EZ80
    assert s2.multi is True
    assert s2.shield_face is True
    assert s2.point_defense is True
    assert s2.third_person is False
    assert s2.weapon_sel == 1
    assert s2.warp_set == pytest.approx(1.5)
    assert s2.levels == [10, 8, 6, 9, 5, 7, 10]
    assert s2.cloak_on is True and s2.cloaked is True

    # Switching to a different ship design still preserves applicable pilot preferences
    _, s3 = relaunch(world, pid2, PATROL, state)
    assert s3.combat_mode == S.ATK_EZ80
    assert s3.third_person is False
    assert s3.levels == [10, 8, 6, 9, 5, 7, 10]
    assert s3.multi is False               # PATROL only has 1 sensor -> safely gated off
