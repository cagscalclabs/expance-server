"""Practice drones (booked at a station, damage undone afterwards), fight
summaries (pilot MESSAGE + server log line), incoming-round alerts and the
firing-solution crosshair."""

import logging

import pytest

from expance_server import protocol as P
from expance_server import ships as SH
from expance_server import sim as S
from expance_server import vec as V
from expance_server.combat import Damage
from expance_server.fights import FIGHT_QUIET, Fight
from expance_server.galaxy import Galaxy
from expance_server.protocol import Channel, Color, Controls

from tests.test_sim import PATROL, ahead, clear_vex, dock, kill, pilot, run, texts, undock

LANCER = SH.TEMPLATES[1].design            # pulse laser + rocket pod


@pytest.fixture
def world():
    return S.Sim(Galaxy(7470))


def booked(world, design=PATROL):
    clear_vex(world)
    pid, s = pilot(world, design)
    dock(world, s)
    m = world.trade(pid, SH.PRACTICE_ITEM, 1)
    assert "booked" in m.text and len(m.text) <= 40
    return pid, s


def launched(world, design=PATROL):
    pid, s = booked(world, design)
    undock(world, pid, s)
    world.step()
    st = world.players[pid]
    assert st.practice is not None and st.practice.state == "active"
    return pid, s, world.ships[st.practice.drone]


def hurt(s, amount=0.5):
    for sec in s.hull.sections:
        sec.structure *= amount
    s.shield = 0.0


# ---- practice drones ---------------------------------------------------------

def test_practice_drone_is_free_on_the_supplies_list_and_can_be_cancelled(world):
    pid, s = booked(world)
    m = world.market_msg(pid)
    row = next(r for r in m.items if r.item == SH.PRACTICE_ITEM)
    assert (row.price, row.have, row.max_buy) == (0, 1, 0)
    assert "already" in world.trade(pid, SH.PRACTICE_ITEM, 1).text
    assert "cancelled" in world.trade(pid, SH.PRACTICE_ITEM, -1).text
    assert world.players[pid].practice is None
    row = next(r for r in world.market_msg(pid).items if r.item == SH.PRACTICE_ITEM)
    assert (row.have, row.max_buy) == (0, 1)


def test_the_drone_waits_until_the_pilot_is_clear_of_the_station(world):
    pid, s = booked(world)
    run(world, 5)
    assert world.players[pid].practice.state == "armed"      # still docked
    assert not any(o.practice for o in world.ships.values())
    undock(world, pid, s)
    world.step()
    st = world.players[pid]
    d = world.ships[st.practice.drone]
    assert d.practice and d.owner == pid and pid in d.hostile
    assert s.target == d.id                                  # locked for the pilot
    assert 2_000 < world.dist(s, d) < 5_000
    assert any("Practice drone launched" in t for t in texts(world.drain(pid)))


def test_winning_restores_the_ship_and_removes_the_drone(world):
    pid, s, d = launched(world, LANCER)
    hull0 = [x.structure for x in s.hull.sections]
    mags0 = [w.mag for w in s.weapons]
    cargo0 = dict(s.cargo)
    c0 = world.players[pid].credits
    hurt(s)
    for w in s.weapons:
        w.mag = 0
    s.cargo.clear()
    kill(world, d, pid, s)
    assert d.id not in world.ships
    assert world.players[pid].practice is None
    assert [x.structure for x in s.hull.sections] == hull0
    assert [w.mag for w in s.weapons] == mags0 and s.cargo == cargo0
    t = texts(world.drain(pid))
    assert any("Practice won" in x and "restored" in x for x in t)
    assert world.players[pid].credits == c0                    # no bounty, no salvage


def test_losing_to_the_drone_restores_instead_of_destroying(world):
    pid, s, d = launched(world)
    hull0 = s.hull.integrity
    s.hull.keel = 0.5
    for sec in s.hull.sections:
        sec.armor, sec.structure = 0, 0.1
    s.shield = 0.0
    world.damage(s, world.rel(s, d), Damage(kinetic=500), d.id)
    assert not s.destroyed and s.destroyed_ticks == 0
    assert s.hull.integrity == hull0
    assert d.id not in world.ships and world.players[pid].practice is None
    assert any("Practice lost" in x for x in texts(world.drain(pid)))


def test_another_ship_killing_you_in_practice_is_real(world):
    pid, s, d = launched(world)
    other = world.spawn_vex(s.sx, s.sy, ahead(s, 800))
    s.hull.keel = 0.5
    for sec in s.hull.sections:
        sec.armor, sec.structure = 0, 0.1
    s.shield = 0.0
    world.damage(s, world.rel(s, other), Damage(kinetic=500), other.id)
    assert s.destroyed
    assert world.players[pid].practice is None and d.id not in world.ships


def test_docking_or_flying_off_ends_practice(world):
    pid, s, d = launched(world)
    hurt(s)
    s.pos = V.add(d.pos, (S.PRACTICE_LEASH + 5_000, 0.0, 0.0))
    world.step()
    assert world.players[pid].practice is None and d.id not in world.ships
    assert s.hull.integrity > 0.9                            # restored
    assert any("left the drone" in x for x in texts(world.drain(pid)))


def test_a_quiet_practice_is_recalled(world):
    pid, s, d = launched(world)
    d.hostile.discard(pid)                                   # it will not attack
    d.pos = ahead(s, 20_000)
    run(world, S.PRACTICE_QUIET + 2)
    assert world.players[pid].practice is None
    assert any("recalled" in x for x in texts(world.drain(pid)))


# ---- fight summaries -----------------------------------------------------------

def test_a_fight_ends_after_ten_quiet_seconds_with_a_summary_and_a_log_line(world, caplog):
    clear_vex(world)
    pid, s = pilot(world, LANCER)
    undock(world, pid, s)
    v = world.spawn_vex(s.sx, s.sy, ahead(s, 900))
    v.hostile.clear()
    s.target = v.id
    s.controls = Controls.FIRE
    run(world, 12)
    s.controls = 0
    f = world.players[pid].fight
    assert f is not None and sum(f.shots.values()) > 0
    v.pos = ahead(s, 50_000)                                 # off, but still after them
    v.vel = V.ZERO
    v.hostile.add(pid)
    world._step_vex = lambda *a: None
    run(world, 3 * FIGHT_QUIET)
    assert world.players[pid].fight is not None              # however long nobody fires
    v.pos = ahead(s, world.detect_range(s) + 5000)           # out of sensor range
    with caplog.at_level(logging.INFO, logger="expance.sim"):
        run(world, FIGHT_QUIET + 15)
    assert world.players[pid].fight is None
    summary = [x for x in texts(world.drain(pid)) if x.startswith("Fight over")]
    assert summary and "shots" in summary[0] and "dealt" in summary[0]
    line = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("fight "))
    assert "pilot='A'" in line and "practice=0" in line and "outcome=quiet" in line
    assert "Pulse_laser:" in line and "design=" in line


def test_fight_counts_hits_by_weapon_and_damage_both_ways():
    f = Fight(0, 0, "Skiff:Pulse laser")
    f.shot("Pulse laser", 1)
    f.shot("Pulse laser", 2)
    f.hit("Pulse laser", 20.0, "Vex", 3)
    f.took(12.0, "Vex", 4)
    f.kills = 1
    assert f.summary(10).startswith("Fight over, 1s: 2 shots, 1 hits (50%), dealt 20, took 12")
    assert "1 kill" in f.summary(10)
    assert "weapons=Pulse_laser:2/1" in f.log_line("A", "won", 10)
    assert "foes=Vex:1" in f.log_line("A", "won", 10)


def test_being_shot_starts_a_fight_too(world):
    clear_vex(world)
    pid, s = pilot(world)
    undock(world, pid, s)
    v = world.spawn_vex(s.sx, s.sy, ahead(s, 800))
    world.damage(s, world.rel(s, v), Damage(thermal=10), v.id, "Pulse laser")
    f = world.players[pid].fight
    assert f is not None and f.hits_taken == 1 and f.taken == 10 and "Vex" in f.foes


def test_practice_fights_are_marked_practice(world):
    pid, s, d = launched(world)
    world.damage(d, world.rel(d, s), Damage(thermal=5), pid, "Pulse laser")
    assert world.players[pid].fight.practice


# ---- incoming alerts ---------------------------------------------------------------

def test_a_round_homing_on_you_sets_off_one_alert(world):
    clear_vex(world)
    pid, s = pilot(world)
    undock(world, pid, s)
    world.drain(pid)
    v = world.spawn_vex(s.sx, s.sy, ahead(s, 3_000))
    v.frame = V.Frame(V.sub(s.pos, v.pos))
    v.target = pid
    world._launch_rocket(v, SH.MUNITIONS[SH.AMMO[SH.PartId.ROCKET_POD]])
    world._step_incoming()
    alerts = [m for m in world.drain(pid) if isinstance(m, P.Msg) and m.channel == Channel.ALERT]
    assert len(alerts) == 1 and alerts[0].text.startswith("Incoming homing rocket")
    world._step_incoming()
    assert not [m for m in world.drain(pid) if isinstance(m, P.Msg)]   # once per round


# ---- firing solution ---------------------------------------------------------------

def test_crosshair_turns_red_with_a_firing_solution(world):
    clear_vex(world)
    pid, s = pilot(world)
    undock(world, pid, s)
    v = world.spawn_vex(s.sx, s.sy, ahead(s, 1_500))
    s.target = v.id
    assert world.firing_solution(s)
    cross = [p for p in world.view_msg(pid).prims if p.op == P.Op.CROSS]
    assert cross and cross[0].args[0] == Color.RED
    v.pos = ahead(s, -1_500)                                 # behind: no shot
    assert not world.firing_solution(s)
    cross = [p for p in world.view_msg(pid).prims if p.op == P.Op.CROSS]
    assert not cross or cross[0].args[0] == Color.GREEN


# ---- combat report ------------------------------------------------------------------

def test_combat_report_reads_the_fight_lines(tmp_path, capsys):
    import importlib.util
    import pathlib
    spec = importlib.util.spec_from_file_location(
        "combat_report", pathlib.Path(__file__).parent.parent / "tools" / "combat_report.py")
    cr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cr)
    f = Fight(0, 420, "Skiff:Pulse laser+Rocket pod")
    for _ in range(10):
        f.shot("Pulse laser", 1)
    f.hit("Pulse laser", 20.0, "Vex", 2)
    f.hit("Rocket pod", 40.0, "Vex", 3)
    f.shot("Rocket pod", 3)
    f.took(15.0, "Vex", 4)
    log = tmp_path / "server.log"
    log.write_text("2026-12-21 12:00:00,000 INFO expance.sim: "
                   + f.log_line("Ace Pilot", "won", 10) + "\nunrelated line\n")
    rows = [cr.parse(x) for x in log.read_text().splitlines()]
    row = next(r for r in rows if r)
    assert row["pilot"] == "Ace Pilot" and row["outcome"] == "won"
    assert dict(cr.pairs(row["weapons"])) == {"Pulse_laser": "10/1", "Rocket_pod": "1/1"}
    cr.report([row], "real fights")
    out = capsys.readouterr().out
    assert "Pulse laser" in out and "10%" in out and "outcomes: won 1" in out
