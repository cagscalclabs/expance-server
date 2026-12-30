"""Protocol 1.5: Vex that roam, look and decide; per-viewer contact kinds;
TARGET lock and intercept; damage-dealt events; station modules; records
that survive a server restart."""
import dataclasses
import asyncio
import math

import pytest

from expance_server import protocol as P
from expance_server import ships as SH
from expance_server import sim as S
from expance_server import stations as SN
from expance_server import vec as V
from expance_server.combat import Damage
from expance_server.galaxy import Galaxy
from expance_server.protocol import Channel, ContactKind, EventKind
from expance_server.ships import PartId

from tests.test_sim import PATROL, ahead, clear_vex, dock, events, pilot, run, texts, undock


@pytest.fixture
def space():
    """A pilot at rest in empty space (galaxy world, no garrisons near)."""
    sim = S.Sim(Galaxy(7470), seed=3)
    clear_vex(sim)
    pid, s = pilot(sim)
    undock(sim, pid, s)
    return sim, pid, s


def kind_of(sim, pid, sid):
    return next((c.kind for c in sim.contacts_msg(pid).contacts if c.id == sid), None)


# ---- Vex behaviour -------------------------------------------------------------

def test_a_vex_roams_around_its_post(space):
    sim, pid, s = space
    v = sim.spawn_vex(s.sx, s.sy, ahead(s, 500_000))          # far from the pilot
    start = v.pos
    run(sim, 600)
    assert v.ai == S.AI_PATROL and v.target == 0
    assert V.dist(v.pos, start) > 5_000                          # it goes places
    assert V.dist(v.pos, v.post[2]) < S.VEX_LEASH * 1.2          # but stays near home


def test_a_vex_comes_to_look_then_decides(space):
    sim, pid, s = space
    hostile = withdrew = 0
    for seed in range(12):
        sim.rng.seed(seed)
        v = sim.spawn_vex(s.sx, s.sy, ahead(s, 30_000))
        assert kind_of(sim, pid, v.id) == ContactKind.NEUTRAL   # not yet an enemy
        msgs, closest = [], 1e9
        for _ in range(1500):
            sim.step()
            msgs += sim.drain(pid)
            closest = min(closest, sim.dist(v, s))
            if pid in v.hostile or v.ai == S.AI_WITHDRAW:
                break
        assert closest < S.VEX_INSPECT_R * 1.6                   # it came over to look
        if pid in v.hostile:
            hostile += 1
            assert kind_of(sim, pid, v.id) == ContactKind.HOSTILE
            assert any(m.channel == Channel.ALERT and "hostile" in m.text
                       for m in msgs if isinstance(m, P.Msg))
        else:
            withdrew += 1
            assert pid in v.wary and v.target == 0
            run(sim, S.VEX_WITHDRAW_TICKS)
            assert pid not in v.hostile and sim.dist(v, s) > S.VEX_INSPECT_R
        del sim.ships[v.id]
        s.last_hit = -10_000
    assert hostile and withdrew                                  # both happen


def test_shooting_a_vex_turns_it_and_its_mates_hostile(space):
    sim, pid, s = space
    v = sim.spawn_vex(s.sx, s.sy, ahead(s, 2_000))
    mate = sim.spawn_vex(s.sx, s.sy, ahead(s, 2_000, right=5_000))
    far = sim.spawn_vex(s.sx, s.sy, ahead(s, 2_000, right=40_000))
    sim.damage(v, sim.rel(v, s), Damage(thermal=5), pid)
    assert pid in v.hostile and pid in mate.hostile and pid not in far.hostile
    msgs = sim.drain(pid)
    assert [m for m in msgs if isinstance(m, P.Msg) and m.channel == Channel.ALERT]
    hit = events(msgs, EventKind.HIT_DEALT)
    assert hit and hit[0].a == v.id                              # damage dealt
    assert not [e for e in events(msgs, EventKind.HIT) if e.a == pid]


def test_hostility_ends_when_the_pilot_leaves(space):
    sim, pid, s = space
    v = sim.spawn_vex(s.sx, s.sy, ahead(s, 3_000))
    v.hostile.add(pid)
    s.pos = ahead(s, S.VEX_FORGET * 2)
    sim.step()
    assert pid not in v.hostile


def test_training_drone_is_hostile_from_the_start():
    sim = S.Sim(Galaxy(7470), training_drones=True)
    pid, s = pilot(sim)
    d = next(o for o in sim.ships.values() if o.training)
    assert pid in d.hostile and kind_of(sim, pid, d.id) == ContactKind.HOSTILE


# ---- contacts -------------------------------------------------------------------

def test_players_are_players_until_they_shoot():
    sim = S.Sim(Galaxy(7470, "alpha"))
    clear_vex(sim)
    a, sa = pilot(sim, name="A")
    b, sb = pilot(sim, name="B")
    for s in (sa, sb):
        s.docked = None
    sb.pos = ahead(sa, 3_000)
    sa.pos = V.add(sa.pos, (1e9, 0, 0))                    # out of the station's safe zone
    sb.pos = V.add(sb.pos, (1e9, 0, 0))
    assert kind_of(sim, a, b) == ContactKind.PLAYER
    sim.damage(sa, sim.rel(sa, sb), Damage(kinetic=3), b)
    assert kind_of(sim, a, b) == ContactKind.FOE and sim.disposition(sa, sb) == ContactKind.HOSTILE
    assert kind_of(sim, b, a) == ContactKind.PLAYER          # only the victim minds
    sim.ticks += S.FOE_MEMORY + 1
    assert kind_of(sim, a, b) == ContactKind.FOE and sim.disposition(sa, sb) == ContactKind.PLAYER
    sim.ticks += S.GRUDGE
    assert kind_of(sim, a, b) == ContactKind.PLAYER


def test_a_member_of_my_starbase_is_an_ally_to_me():
    sim = S.Sim(Galaxy(7470, "alpha"))
    clear_vex(sim)
    a, sa = pilot(sim, name="A")
    b, sb = pilot(sim, name="B")
    for s in (sa, sb):
        s.docked = None
    sb.pos = ahead(sa, 3_000)
    st = SN.Station(id=1, owner="A", name="Base", sx=sa.sx, sy=sa.sy, pos=sa.pos)
    sim.book.stations[st.id] = st
    assert kind_of(sim, a, b) == ContactKind.PLAYER
    st.members.append("b")
    assert kind_of(sim, a, b) == ContactKind.FRIEND
    assert kind_of(sim, b, a) == ContactKind.PLAYER          # (B has not chosen A)
    sim.players[a].attacked_by[b] = sim.ticks
    assert kind_of(sim, a, b) == ContactKind.FOE


def test_a_spar_makes_nobody_a_foe():
    sim = S.Sim(Galaxy(7470, "alpha"))
    clear_vex(sim)
    a, sa = pilot(sim, name="A")
    b, sb = pilot(sim, name="B")
    for s in (sa, sb):
        s.docked = None
    sb.pos = ahead(sa, 3_000)
    sa.spar, sb.spar = b, a
    sim.damage(sa, sim.rel(sa, sb), Damage(kinetic=3), b)
    assert not sim.players[a].attacked_by and kind_of(sim, a, b) == ContactKind.PLAYER


def test_ships_show_far_beyond_radar(space):
    sim, pid, s = space
    v = sim.spawn_vex(s.sx, s.sy, ahead(s, 400_000))       # 400 km
    c = next(c for c in sim.contacts_msg(pid).contacts if c.id == v.id)
    assert c.range_m == pytest.approx(400_000, abs=2)
    assert max(abs(c.rx), abs(c.ry), abs(c.rz)) == 63       # pinned to the radar rim


# ---- TARGET: lock and intercept ----------------------------------------------

def test_lock_a_far_contact(space):
    sim, pid, s = space
    v = sim.spawn_vex(s.sx, s.sy, ahead(s, 400_000))
    assert sim.set_target(pid, v.id)
    run(sim, 5)
    assert s.target == v.id and s.course is None
    assert sim.status_msg(pid).target_id == v.id
    assert sim.set_target(pid, 0) and s.target == 0
    assert not sim.set_target(pid, 9999)
    assert "Lock failed" in texts(sim.drain(pid))[-1]


def test_lock_refused_beyond_sensors(space):
    sim, pid, s = space
    v = sim.spawn_vex(s.sx, s.sy, ahead(s, sim.detect_range(s) * 1.5))
    assert not sim.set_target(pid, v.id) and s.target == 0


def test_intercept_catches_a_moving_ship(space):
    sim, pid, s = space
    v = sim.spawn_vex(s.sx, s.sy, ahead(s, 300_000, right=50_000))
    v.wary[pid] = 10 ** 9                  # it ignores the pilot: just roams
    assert sim.set_target(pid, v.id, intercept=True)
    assert s.course is not None and s.course.ship == v.id
    msgs = []
    for _ in range(6000):
        sim.step()
        msgs += sim.drain(pid)
        if s.course is None:
            break
    assert s.course is None
    assert any("Intercept:" in t and "in range" in t for t in texts(msgs))
    assert sim.dist(s, v) < S.INTERCEPT_STOP * 2
    assert s.target == v.id


def test_intercept_lost_contact(space):
    sim, pid, s = space
    v = sim.spawn_vex(s.sx, s.sy, ahead(s, 200_000))
    sim.set_target(pid, v.id, intercept=True)
    del sim.ships[v.id]
    sim.step()
    assert s.course is None and any("contact lost" in t for t in texts(sim.drain(pid)))


def test_intercept_refused_while_docked():
    sim = S.Sim(Galaxy(7470))
    clear_vex(sim)
    pid, s = pilot(sim)
    dock(sim, s)
    v = sim.spawn_vex(s.sx, s.sy, ahead(s, 20_000))
    assert not sim.set_target(pid, v.id, intercept=True)
    assert s.course is None


# ---- TARGET: follow mode (1.8) -------------------------------------------------

def crossing_vex(sim, s, d=3_000.0, speed=150.0):
    """A Vex ahead flying straight across the pilot's nose, ignoring them."""
    v = sim.spawn_vex(s.sx, s.sy, ahead(s, d))
    across = s.frame.right

    def fly(o):
        o.vel = V.mul(across, speed)
        o.pos = V.add(o.pos, V.mul(o.vel, S.TICK))
    sim._step_vex = fly
    return v


def test_follow_keeps_after_the_target_within_the_turn_rate(space):
    sim, pid, s = space
    v = crossing_vex(sim, s)
    assert sim.set_target(pid, v.id, follow=True)
    assert s.course is not None and s.course.follow
    assert "Engaged" in texts(sim.drain(pid))[-1]
    rate = math.radians(sim._turn_rate(s)) * S.TICK
    for _ in range(900):                       # 90 s
        fwd = s.frame.fwd
        sim.step()
        assert V.angle_between(fwd, s.frame.fwd) <= rate * 1.001
    assert s.course is not None                # never "arrives"
    rel = sim.rel(s, v)
    assert abs(V.length(rel) - sim.follow_dist(s)) < 300
    assert math.degrees(V.angle_between(s.frame.fwd, rel)) < 5   # nose on it
    assert sim.manual_turn(s) > 0.0            # held steering is still the pilot's


def test_follow_distance_suits_the_selected_weapon(space):
    """Follow keeps inside the weapon's full-damage range, so bolts land
    before the target can jink: the pulse laser closer than the beam."""
    sim, pid, s = space
    pulse = SH.EMITTERS[PartId.LASER]
    s.weapon_sel = next(i for i, w in enumerate(s.weapons) if w.part == PartId.LASER)
    assert sim.follow_dist(s) == pytest.approx(pulse.full * S.FOLLOW_FULL_SHARE)
    assert S.FOLLOW_DIST_MIN <= sim.follow_dist(s) < S.FOLLOW_DIST
    s.weapon_sel = next(i for i, w in enumerate(s.weapons) if not w.tech.energy_weapon)
    assert sim.follow_dist(s) == S.FOLLOW_DIST_LAUNCHER
    v = crossing_vex(sim, s, d=3000.0, speed=60.0)
    s.weapon_sel = next(i for i, w in enumerate(s.weapons) if w.part == PartId.LASER)
    assert sim.set_target(pid, v.id, follow=True)
    run(sim, 600)
    assert abs(V.length(sim.rel(s, v)) - sim.follow_dist(s)) < 300


def test_engage_locks_the_next_contact_and_toggles(space):
    sim, pid, s = space
    a = crossing_vex(sim, s, d=3000.0, speed=40.0)
    b = sim.spawn_vex(s.sx, s.sy, ahead(s, 5000, right=2000))
    b.awake = False
    sim.action(pid, P.Action.ENGAGE)                   # nearest first
    assert s.target == a.id and s.course is not None and s.course.follow
    assert s.course.ship == a.id and "Engaged" in texts(sim.drain(pid))[-1]
    assert sim.status_msg(pid).flags2 & P.StatusFlags2.ENGAGED
    sim.step()
    assert s.course is not None and s.course.follow       # not "lock lost"
    sim.action(pid, P.Action.ENGAGE)                   # again: lets go, keeps the lock
    assert s.course is None and s.target == a.id
    assert "Disengaged" in texts(sim.drain(pid))[-1]
    assert not sim.status_msg(pid).flags2 & P.StatusFlags2.ENGAGED
    sim.action(pid, P.Action.ENGAGE)                   # and once more: the next contact
    assert s.target == b.id and s.course.ship == b.id


def test_follow_needs_sensors_above_half(space):
    sim, pid, s = space
    v = crossing_vex(sim, s)
    s.levels[P.System.SENSORS] = S.LEVEL_MAX // 2
    assert not sim.set_target(pid, v.id, follow=True)
    assert s.course is None and s.target == v.id      # the lock still holds
    assert "sensors below 50" in texts(sim.drain(pid))[-1]
    s.levels[P.System.SENSORS] = S.LEVEL_MAX
    assert sim.set_target(pid, v.id, follow=True)
    run(sim, 3)
    s.levels[P.System.SENSORS] = S.LEVEL_MAX // 2     # power pulled mid-follow
    sim.step()
    assert s.course is None and "sensors below 50" in texts(sim.drain(pid))[-1]


@pytest.mark.parametrize("how", ["lock", "clear"])
def test_follow_ends_on_another_lock(space, how):
    sim, pid, s = space
    v = crossing_vex(sim, s)
    other = sim.spawn_vex(s.sx, s.sy, ahead(s, 4_000, right=-2_000))
    sim.set_target(pid, v.id, follow=True)
    run(sim, 5)
    sim.drain(pid)
    if how == "lock":
        sim.set_target(pid, other.id)
    else:
        sim.set_target(pid, 0)
    assert s.course is None
    assert any("Disengaged" in t for t in texts(sim.drain(pid)))


def test_steering_overrides_but_keeps_the_engagement(space):
    sim, pid, s = space
    v = crossing_vex(sim, s)
    sim.set_target(pid, v.id, follow=True)
    run(sim, 5)
    fwd = s.frame.fwd
    sim.set_input(pid, 1, P.Controls.YAW_LEFT)
    run(sim, 10)
    assert s.course is not None and s.course.follow and s.target == v.id
    # it turned the pilot's way (left), not toward the Vex crossing right
    assert V.dot(V.sub(s.frame.fwd, fwd), s.frame.right) < 0
    sim.set_input(pid, 2, 0)
    run(sim, 300)
    assert math.degrees(V.angle_between(s.frame.fwd, sim.rel(s, v))) < 10   # back on it


def test_speed_keys_take_the_throttle_but_keep_the_engagement(space):
    sim, pid, s = space
    v = crossing_vex(sim, s, speed=0.0)
    sim.set_target(pid, v.id, follow=True)
    run(sim, 5)
    sim.action(pid, P.Action.ALL_STOP)
    assert s.course is not None and s.course.follow and s.course.manual
    run(sim, 200)
    assert s.speed < 1.0 and s.target == v.id
    sim.action(pid, P.Action.SPEED_UP)
    assert s.course.follow and s.set_speed > 0
    run(sim, 50)
    assert s.speed > 1.0


def _armed(sim, s, d=1500.0, right=0.0):
    """A still Vex at d, `right` off the nose; the pilot engaged on it."""
    v = sim.spawn_vex(s.sx, s.sy, ahead(s, d, right=right))
    v.hostile.add(s.id)
    sim._step_vex = lambda _v: None
    return v


def test_atk_z80_turns_the_selected_weapon_to_bear(space):
    sim, pid, s = space
    v = _armed(sim, s, right=1500.0)
    sim.action(pid, P.Action.MODE_ATK_Z80)
    assert sim.set_target(pid, v.id, follow=True)
    run(sim, 200)
    laser = s.weapons[s.weapon_sel]
    assert S.A.can_engage(sim, s, laser, v)


def test_atk_ez80_selects_what_bears_and_leaves_the_steering(space):
    sim, pid, s = space
    v = _armed(sim, s, d=1500.0, right=4000.0)            # well off the nose: nothing bears
    sim.action(pid, P.Action.MODE_ATK_EZ80)
    assert sim.set_target(pid, v.id, follow=True)
    fwd = s.frame.fwd
    run(sim, 20)
    assert V.angle_between(fwd, s.frame.fwd) < 1e-6       # no autopilot turn
    st = sim.status_msg(pid)
    assert st.weapon_sel == 0xFF and (st.flags2 & P.StatusFlags2.MODE) >> P.MODE_SHIFT == 1
    assert not sim.firing_solution(s)
    v.pos = ahead(s, 1500.0)                               # dead ahead now
    sim.step()
    bear = sim.bearing(s, v)
    assert bear
    best = max(bear, key=sim.weapon_strength)
    assert sim.status_msg(pid).weapon_sel == s.weapons.index(best)
    # the trigger fires everything that bears
    for w in s.weapons:
        w.cooldown = 0
    sim.set_input(pid, 1, P.Controls.FIRE)
    sim.step()
    fired = {b.owner for b in sim.bolts.values()} | {r.owner for r in sim.rockets.values()}
    assert pid in fired
    assert all(w.cooldown > 0 or w.mag == 0 for w in bear)


def test_defense_turns_the_strongest_shield_to_the_enemy(world_two_shields):
    sim, pid, s = world_two_shields
    v = _armed(sim, s, d=2000.0)                          # ahead
    fmax = s.facet_max()
    s.facets = {Section: 0.0 for Section in fmax}
    s.facets[SH.Section.AFT] = fmax[SH.Section.AFT]        # only the aft facet is up
    s.shield_cd = 10_000                                  # (no recharge meanwhile)
    sim.action(pid, P.Action.MODE_DEFENSE)
    assert sim.set_target(pid, v.id, follow=True)
    run(sim, 400)
    aft = S.A.mount_axis(s.frame, SH.Section.AFT)
    assert math.degrees(V.angle_between(aft, sim.rel(s, v))) < 10


@pytest.fixture
def world_two_shields():
    sim = S.Sim(Galaxy(7470), seed=3)
    clear_vex(sim)
    d = SH._d(SH.FrameId.SKIFF, (PartId.LASER, PartId.SHIELD), (PartId.ION_DRIVE, PartId.SHIELD),
              (PartId.RCS, PartId.ARMOR), (PartId.ARMOR, PartId.ARMOR), (PartId.BRIDGE,),
              (PartId.FISSION,))
    pid, s = pilot(sim, d)
    undock(sim, pid, s)
    return sim, pid, s


def test_follow_ends_when_the_lock_drops(space):
    sim, pid, s = space
    v = crossing_vex(sim, s)
    sim.set_target(pid, v.id, follow=True)
    del sim.ships[v.id]
    sim.step()
    assert s.course is None and any("contact lost" in t for t in texts(sim.drain(pid)))


def test_follow_wins_over_intercept_and_drops_warp(space):
    sim, pid, s = space
    v = crossing_vex(sim, s, d=50_000)
    s.warp = True
    assert sim.set_target(pid, v.id, intercept=True, follow=True)
    assert s.course.follow and not s.warp
    for _ in range(100):
        sim.step()
        assert not s.warp                           # sublight only


# ---- station modules: the light shield -----------------------------------------

def light_row(m):
    return next(r for r in m.items if r.item == SH.MODULE_ITEM | PartId.LIGHT_SHIELD)


def test_light_shield_is_weak_and_cheap():
    light = SH.SHIELDS[PartId.LIGHT_SHIELD]
    std = SH.SHIELDS[PartId.SHIELD]
    assert light.pool < std.pool / 2 and light.recharge < std.recharge
    assert SH.PARTS[PartId.LIGHT_SHIELD].cost < SH.PARTS[PartId.SHIELD].cost / 2
    assert 0 < SH.PARTS[PartId.LIGHT_SHIELD].mass < SH.PARTS[PartId.SHIELD].mass


def test_buy_a_light_shield_at_the_station():
    sim = S.Sim(Galaxy(7470))
    clear_vex(sim)
    roomy = SH._d(SH.FrameId.SKIFF, (PartId.LASER, 0), (PartId.ION_DRIVE, PartId.RADIATOR),
                  (PartId.RCS, 0), (PartId.ARMOR, 0), (PartId.BRIDGE,), (PartId.FISSION,))
    pid, s = pilot(sim, roomy)
    st = sim.players[pid]
    assert "Dock" in sim.trade(pid, SH.MODULE_ITEM | PartId.LIGHT_SHIELD, 1).text
    dock(sim, s)
    row = light_row(sim.trade(pid, 0, 0))
    assert (row.have, row.max_buy, row.price) == (0, 1, 700) and row.mass_kg == 4000
    c0 = st.credits
    m = sim.trade(pid, SH.MODULE_ITEM | PartId.LIGHT_SHIELD, 5)    # one per trade
    assert m.text.startswith("Fitted a light shield")
    s = sim.ships[pid]                                             # refitted in place
    assert s.design.count(PartId.LIGHT_SHIELD) == 1 and s.docked is not None
    assert st.credits == c0 - 700 and st.design_dirty
    assert sim.shield_max(s) == SH.SHIELDS[PartId.LIGHT_SHIELD].pool
    assert light_row(m).have == 1
    m = sim.trade(pid, SH.MODULE_ITEM | PartId.LIGHT_SHIELD, -1)
    assert m.text.startswith("Removed") and st.credits == c0 - 700 + 350
    assert sim.ships[pid].design.count(PartId.LIGHT_SHIELD) == 0


def test_no_free_slot_points_to_refit():
    sim = S.Sim(Galaxy(7470))
    clear_vex(sim)
    full = SH._d(SH.FrameId.SKIFF, (PartId.LASER, PartId.ARMOR),
                 (PartId.ION_DRIVE, PartId.RADIATOR), (PartId.RCS, PartId.ARMOR),
                 (PartId.ARMOR, PartId.ARMOR), (PartId.BRIDGE,), (PartId.FISSION,))
    pid, s = pilot(sim, full)
    dock(sim, s)
    assert light_row(sim.trade(pid, 0, 0)).max_buy == 0
    m = sim.trade(pid, SH.MODULE_ITEM | PartId.LIGHT_SHIELD, 1)
    assert "refit" in m.text and sim.ships[pid].design == full


# ---- records survive a restart ------------------------------------------------

def test_records_survive_a_server_restart(tmp_path):
    from tests.test_session import WARDEN as W, Client, run as run_server

    async def first(server, port):
        c = await Client.connect(port)
        await c.play("Kai", W)
        sim = server.sim
        pid = next(iter(sim.players))
        sim.players[pid].credits += 1234
        sim.players[pid].credits_dirty = True
        await asyncio.sleep(0.3)                       # a tick or two: saved

    async def second(server, port):
        c = await Client.connect(port)
        w, _, frames, templates = await c.join("Kai")
        assert w.flags & P.WelcomeFlags.HAS_DESIGN
        assert templates.current == W

    run_server(first, data_dir=str(tmp_path))
    saved = __import__("json").loads((tmp_path / "designs.json").read_text())["kai"]
    run_server(second, data_dir=str(tmp_path))
    assert saved["credits"] >= 1234


# ---- the trigger holds fire on mounts with nothing in their arc
def test_only_the_mounts_with_a_target_fire():
    from expance_server.ships import PartId as Pt
    from expance_server.ships import Section
    rows = [list(r) for r in SH.TEMPLATES[3].design.slots]
    rows[Section.FORE][:2] = [Pt.DISRUPTOR] * 2
    rows[Section.STARBOARD][0] = Pt.DISRUPTOR
    d = dataclasses.replace(SH.TEMPLATES[3].design, slots=tuple(map(tuple, rows)))
    sim = S.Sim(Galaxy(11, "alpha"), seed=4)
    pid = sim.add_player("A")
    s = sim.launch(pid, d)
    s.docked, s.pos = None, V.add(s.pos, (4e6, 2e6, 3e6))
    s.ref = sim.frame_at(s.sx, s.sy, s.pos)
    s.weapon_sel = next(i for i, w in enumerate(s.weapons) if w.part == Pt.DISRUPTOR)
    said = lambda: [m.text for m in sim.drain(pid) if isinstance(m, P.Msg)   # noqa: E731
                    and "Holding fire" in m.text]

    def trigger():
        sim.bolts.clear()
        said()
        for w in s.weapons:
            w.cooldown = 0
        s.capacitor = 100.0
        s.controls = P.Controls.FIRE
        sim._step_player(s)
        return sorted(int(b.section) for b in sim.bolts.values())
    assert trigger() == [] and s.capacitor == s.hull.stats.capacitor    # nothing about: no shot, no charge
    assert len(said()) == 1                                # (then not again for a while)
    v = sim.spawn_vex(s.sx, s.sy, V.add(s.pos, V.mul(s.frame.fwd, 1500.0)))
    s.target = v.id
    assert trigger() == [Section.FORE] * 2
    v.pos = V.add(s.pos, V.mul(s.frame.right, 1500.0))
    assert trigger() == [Section.STARBOARD]
    s.target = 0                                           # dead ahead of a mount, unlocked: assist
    assert trigger() == [Section.STARBOARD]
    v.pos = V.add(s.pos, V.mul(s.frame.fwd, -1500.0))
    s.target = v.id
    assert trigger() == []
    sim.ticks += S.NO_TARGET_GAP
    s.controls = P.Controls.FIRE
    sim._step_player(s)
    assert len(said()) == 1
