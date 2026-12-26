"""Weapons and tech as records (protocol 1.13): mount arcs, follow on the
selected mount, fire at will, power failure, weapon families and munitions,
module upgrades, hardpoints, the workshop queue and PART."""
import json

import pytest

from expance_server import actions as A
from expance_server import advanced as AD
from expance_server import protocol as P
from expance_server import ships as SH
from expance_server import sim as S
from expance_server import tech as T
from expance_server import vec as V
from expance_server import workshop as WS
from expance_server.galaxy import Galaxy
from expance_server.protocol import Action, Channel, StatusFlags2
from expance_server.ships import FrameId, ItemCat, ItemId, PartId, Section
from expance_server.tech import Family, StatId

from tests.test_sim import PATROL, ahead, clear_vex, dock, pilot, run, texts, undock

TICKS_PER_S = round(1 / WS.TICK)
P_ = PartId
# a Patrol with its laser on the port flank and the pod still fore
PORT_GUN = SH._d(FrameId.SKIFF, (P_.ARMOR, P_.ROCKET_POD), (P_.FUSION_DRIVE, P_.RADIATOR),
                 (P_.LASER, P_.RCS), (P_.CARGO_HOLD, P_.ARMOR), (P_.BRIDGE,), (P_.FISSION,))


@pytest.fixture
def world():
    w = S.Sim(Galaxy(7470))
    clear_vex(w)
    return w


def quiet_vex(world, s, pos):
    """A Vex that sits still where it is put (no AI)."""
    v = world.spawn_vex(s.sx, s.sy, pos)
    v.vel = V.ZERO
    v.ai_cd = 10 ** 9
    return v


def weapon(s, part):
    return next(w for w in s.weapons if w.part == part)


# ---- the registry -------------------------------------------------------------------

def test_every_part_has_a_tech_record_and_weapons_a_family():
    for pid, part in SH.PARTS.items():
        assert isinstance(part.tech, T.Tech)
        for stat in part.tech.BOOST:
            assert stat in T.STATS
    for pid in SH.EMITTERS:
        e = SH.PARTS[pid].tech
        assert isinstance(e, T.Emitter) and e.energy_weapon and 0 < e.arc <= 45
        assert e.family in (Family.LASER, Family.PLASMA, Family.DISRUPTOR, Family.SOLAR, Family.ELECTRIC) and callable(e.fire)
        assert callable(e.hit)
    for pid in SH.LAUNCHERS:
        ln = SH.PARTS[pid].tech
        assert isinstance(ln, T.Launcher) and not ln.energy_weapon and ln.mag > 0
        mun = SH.MUNITIONS[SH.AMMO[pid]]
        assert mun.family == ln.family and callable(mun.hit)
    for item, mun in SH.MUNITIONS.items():
        assert SH.ITEMS[item].cat == ItemCat.AMMUNITION
        assert item in SH.munitions_for(mun.family)


def test_new_items_and_parts_have_realistic_masses():
    """Item mass rule (SHIPS.md): new rounds, kits and weapons weigh what
    their real counterparts would."""
    I = SH.ITEMS
    assert I[ItemId.SALVO_ROCKET].mass_kg == 30           # no seeker: half a homing round (60)
    assert I[ItemId.HEAVY_TORPEDO].mass_kg == 1200        # ~ a heavyweight torpedo (Mk 48: 1.6 t)
    assert I[ItemId.HARDPOINT_KIT].mass_kg == 1200        # a structural bay segment
    assert SH.PARTS[P_.PLASMA_CANNON].mass == 12 and SH.PARTS[P_.DISRUPTOR].mass == 9
    assert SH.HARDPOINT_T == 1.2


def test_upgrades_boost_the_stat_they_name():
    e = SH.PARTS[P_.LASER].tech
    up = e.upgraded({StatId.DAMAGE: 2, StatId.RATE: 1, StatId.BANK: 3})
    assert up.damage == pytest.approx(e.damage * 1.2)
    assert up.damage_far == pytest.approx(e.damage_far * 1.2)
    assert up.cooldown == pytest.approx(e.cooldown * 0.9)
    assert up.bank == e.bank + 3
    ln = SH.PARTS[P_.ROCKET_POD].tech.upgraded({StatId.MAGAZINE: 1})
    assert ln.mag == SH.PARTS[P_.ROCKET_POD].tech.mag + 1
    assert T.upgrade_cost(1000, 2) == 700 and T.upgrade_cost(10, 1) == 50


def test_engine_max_warp_upgrade_adds_a_quarter_a_half_then_one():
    fusion = SH.PARTS[P_.FUSION_DRIVE].tech
    assert StatId.WARP in fusion.upgrades and T.max_level(StatId.WARP) == 3
    got = [fusion.upgraded({StatId.WARP: n}).warp for n in (1, 2, 3)]
    assert got == pytest.approx([2.35, 2.70, 3.05])
    assert fusion.upgraded({StatId.WARP: 2, StatId.THRUST: 1}).thrust == \
        pytest.approx(fusion.thrust * 1.1)
    # an engine with no warp has none to raise
    ion = SH.PARTS[P_.ION_DRIVE].tech
    assert StatId.WARP not in ion.upgrades and StatId.THRUST in ion.upgrades
    assert ion.upgraded({StatId.WARP: 3}).warp == 0.0
    assert [ln for ln in fusion.upgraded({StatId.WARP: 1}).lines() if ln[0] == "Warp"] == \
        [("Warp", "2.35")]


def test_warp_engines_stack_best_plus_a_share_of_the_rest():
    assert T.stack_warp([2.0, 2.0]) == pytest.approx(3.2)
    assert T.stack_warp([2.0, 6.0]) == pytest.approx(6.0 + T.WARP_STACK * 2.0)
    assert T.stack_warp([2.0, 0.0]) == 2.0 and T.stack_warp([]) == 0.0
    warden = next(t.design for t in SH.TEMPLATES if t.name == "Corvette Warden")
    assert SH.validate(warden).warp == pytest.approx(3.2)


def test_a_warp_upgrade_is_part_of_the_design():
    import dataclasses
    aft = list(PATROL.slots[Section.AFT])
    i = aft.index(P_.FUSION_DRIVE)
    d = dataclasses.replace(PATROL, mods=((int(Section.AFT), i, int(StatId.WARP), 2),))
    assert SH.validate(d).warp == pytest.approx(2.70)
    assert SH.Design.from_json(d.to_json()).level(Section.AFT, i, StatId.WARP) == 2
    # a saved warp level on an ion drive is dropped on load
    ion = SH._d(FrameId.SKIFF, (0, 0), (P_.ION_DRIVE, 0), (0, 0), (0, 0), (P_.BRIDGE,),
                (P_.FISSION,))
    bad = dataclasses.replace(ion, mods=((int(Section.AFT), 0, int(StatId.WARP), 1),))
    assert SH.Design.from_json(bad.to_json()).level(Section.AFT, 0, StatId.WARP) == 0


def test_live_warp_rating_stacks_working_engines(world):
    warden = next(t.design for t in SH.TEMPLATES if t.name == "Corvette Warden")
    pid, s = pilot(world, warden)
    assert world.warp_rating(s) == pytest.approx(3.2)
    m = s.hull.working(P_.FUSION_DRIVE)[1]
    m.hp = 0
    assert world.warp_rating(s) == pytest.approx(2.0)


# ---- arcs and follow ----------------------------------------------------------------

def test_a_weapon_engages_only_within_its_mounts_arc(world):
    pid, s = pilot(world, PORT_GUN)
    undock(world, pid, s)
    laser, pod = weapon(s, P_.LASER), weapon(s, P_.ROCKET_POD)
    assert laser.section == Section.PORT and pod.section == Section.FORE
    left = quiet_vex(world, s, ahead(s, 0, right=-1500))
    front = quiet_vex(world, s, ahead(s, 1500))
    assert A.can_engage(world, s, laser, left) and not A.can_engage(world, s, laser, front)
    assert A.can_engage(world, s, pod, front) and not A.can_engage(world, s, pod, left)
    s.target = left.id
    assert world._fire(s, laser)
    (b,) = world.bolts.values()
    assert b.target == left.id
    assert V.dot(b.dir, V.mul(s.frame.right, -1.0)) > 0.99      # out of the port flank


def test_follow_keeps_the_target_in_the_selected_mounts_arc(world):
    pid, s = pilot(world, PORT_GUN)
    undock(world, pid, s)
    v = quiet_vex(world, s, ahead(s, 2500))
    s.weapon_sel = s.weapons.index(weapon(s, P_.LASER))
    assert world.follow_mount(s)[0] == Section.PORT
    assert world.set_target(pid, v.id, follow=True)
    run(world, 120)
    laser = weapon(s, P_.LASER)
    assert A.in_arc(world, s, laser.section, laser.tech.arc, v)
    assert not A.in_arc(world, s, Section.FORE, 10.0, v)        # its side, not its nose


# ---- fire at will ---------------------------------------------------------------------

def test_fire_at_will_empties_every_weapon_bearing_on_the_target(world):
    pid, s = pilot(world)
    undock(world, pid, s)
    v = quiet_vex(world, s, ahead(s, 1500))
    v.hull.keel = 10 ** 6                                      # it must outlast the volley
    s.target = v.id
    s.capacitor = s.hull.stats.capacitor
    c0 = s.capacitor
    pod, laser = weapon(s, P_.ROCKET_POD), weapon(s, P_.LASER)
    mag = pod.mag
    world.action(pid, Action.FIRE_AT_WILL)
    assert pod.salvo == mag and laser.salvo == laser.tech.bank
    assert s.capacitor == pytest.approx(c0 - S.FIRE_AT_WILL_PU)
    assert world.status_msg(pid).flags2 & StatusFlags2.SALVO
    run(world, 2 * A.SALVO_TICKS * max(mag, laser.tech.bank) + 5)
    assert pod.mag == 0 or pod.reload > 0
    assert pod.salvo == 0 and laser.salvo == 0
    assert len(world.rockets) >= mag


def tube_ship(level):
    slots = [[0] * n for n in SH.FRAMES[FrameId.CORVETTE].slots]
    slots[0][:2] = P_.BRIDGE, P_.TORPEDO_TUBE
    slots[1][:2] = P_.FISSION, P_.FUSION_DRIVE
    slots[5][0] = P_.CARGO_HOLD
    return SH.Design(FrameId.CORVETTE, tuple(map(tuple, slots))).with_level(0, 1, StatId.MAGAZINE, level)


def test_a_torpedo_tube_launches_all_it_holds_at_will(world):
    pid, s = pilot(world, tube_ship(1))
    undock(world, pid, s)
    v = quiet_vex(world, s, ahead(s, 4000))
    s.target = v.id
    w = weapon(s, P_.TORPEDO_TUBE)
    assert w.mag == w.tech.mag == 2
    s.cargo.pop(w.munition, None)
    s.capacitor = s.hull.stats.capacitor
    world.action(pid, Action.FIRE_AT_WILL)
    run(world, round(3 * A.SALVO_TICKS) + 1)
    assert w.mag == 0 and len(world.rockets) == 2


def test_a_torpedo_tubes_magazine_goes_to_two_and_one_more_a_rank(world):
    pid, s = pilot(world, tube_ship(0))
    st = world.players[pid]
    for rank, n in ((0, 1), (1, 2), (2, 3)):
        st.advanced = {"combat": rank} if rank else {}
        for base in (False, True):
            assert AD.top(st, P_.TORPEDO_TUBE, StatId.MAGAZINE, base) == n
        page = WS.part_msg(world, pid, WS.OP_PART, 0, 1, 0)
        assert next(u.max_level for u in page.upgrades if u.stat == StatId.MAGAZINE) == n
        P.encode(page)
    assert dict(page.lines)["Magazine"] == "1 round"
    assert AD.top(st, P_.ROCKET_POD, StatId.MAGAZINE) == 7     # the others as ever


def test_bigger_torpedo_magazines_are_paid_back(world):
    old = tube_ship(3)
    pid, s = pilot(world, old)                                 # (launched: trimmed)
    st, cost = world.players[pid], lambda *n: sum(T.upgrade_cost(SH.PARTS[P_.TORPEDO_TUBE].cost, k) for k in n)
    assert s.design.level(0, 1, StatId.MAGAZINE) == 1 and weapon(s, P_.TORPEDO_TUBE).tech.mag == 2
    assert st.design_dirty and st.credits_dirty
    # saved elsewhere, damaged: it comes back there, and with its spare rounds
    world.action(pid, Action.FIRE_AT_WILL)
    kept = (SH.Kept(P_.TORPEDO_TUBE, 0, ((int(StatId.MAGAZINE), 7), (int(StatId.RELOAD), 2))),)
    saved = json.loads(json.dumps(world.ship_state(pid)))
    saved["design"], saved["mags"] = json.loads(json.dumps(old.to_json())), [4] * len(s.weapons)
    saved["keel"] = s.hull.max_keel * 0.5
    world.remove_player(pid)
    pid = world.add_player("Old", 1000, kept=kept, advanced={"combat": 1})
    s = world.launch(pid, old, saved)
    st = world.players[pid]
    assert s.hull.keel == pytest.approx(s.hull.max_keel * 0.5)
    assert s.design.level(0, 1, StatId.MAGAZINE) == 2
    assert dict(st.kept[0].levels) == {StatId.MAGAZINE: 2, StatId.RELOAD: 2}
    assert st.credits == 1000 + cost(3) + cost(3, 4, 5, 6, 7)
    w = weapon(s, P_.TORPEDO_TUBE)
    assert w.mag == 3 and s.cargo[w.munition] == 1
    assert world._trim_magazines(s, st) == 0                   # once


def test_fire_at_will_needs_a_hostile_lock_and_a_weapon_bearing(world):
    pid, s = pilot(world)
    undock(world, pid, s)
    world.action(pid, Action.FIRE_AT_WILL)
    assert any("lock a hostile" in t for t in texts(world.drain(pid)))
    behind = quiet_vex(world, s, ahead(s, -2000))
    s.target = behind.id
    c0 = s.capacitor
    world.action(pid, Action.FIRE_AT_WILL)
    assert any("no weapon bears" in t for t in texts(world.drain(pid)))
    assert s.capacitor == c0 and all(w.salvo == 0 for w in s.weapons)


def test_a_power_failure_ends_a_volley_and_blocks_fire(world):
    pid, s = pilot(world)
    undock(world, pid, s)
    v = quiet_vex(world, s, ahead(s, 1500))
    s.target = v.id
    world.action(pid, Action.FIRE_AT_WILL)
    assert any(w.salvo for w in s.weapons)
    s.capacitor = 0.0
    s.warp_set = 2.0
    s.warp = True                                  # far more than the reactor gives
    world.step()
    assert s.blackout and all(w.salvo == 0 for w in s.weapons)
    for w in s.weapons:
        w.cooldown = 0
    assert not any(world._weapon_ready(s, w) for w in s.weapons)
    assert any(isinstance(m, P.Msg) and m.channel == Channel.ALERT for m in world.drain(pid))


# ---- families and munitions -------------------------------------------------------------

def test_a_launcher_loads_only_its_own_family(world):
    pid, s = pilot(world)
    dock(world, s)
    sec, slot = weapon(s, P_.ROCKET_POD).section, weapon(s, P_.ROCKET_POD).slot
    m = world.systems(pid, WS.OP_LOAD, sec, slot, ItemId.TORPEDO)
    assert isinstance(m, P.PartInfo) and "cannot fire" in m.text
    lsec, lslot = weapon(s, P_.LASER).section, weapon(s, P_.LASER).slot
    assert "Not a launcher" in world.systems(pid, WS.OP_LOAD, lsec, lslot, ItemId.ROCKET).text
    assert {x.item for x in m.munitions} == {ItemId.ROCKET, ItemId.SALVO_ROCKET}
    s.cargo[ItemId.SALVO_ROCKET] = 8
    pod = weapon(s, P_.ROCKET_POD)
    before = s.cargo.get(ItemId.ROCKET, 0) + pod.mag
    m = world.systems(pid, WS.OP_LOAD, sec, slot, ItemId.SALVO_ROCKET)
    assert m.munition == ItemId.SALVO_ROCKET and m.text.startswith("Loading")
    assert s.cargo.get(ItemId.ROCKET, 0) == before                 # old rounds back in the hold
    run(world, 200)
    assert pod.mag > 0 and pod.ammo == ItemId.SALVO_ROCKET
    # saved with the ship
    state = json.loads(json.dumps(world.ship_state(pid, leaving=False)))
    assert ItemId.SALVO_ROCKET in state["munitions"]


def test_a_salvo_rocket_flies_unguided(world):
    pid, s = pilot(world)
    undock(world, pid, s)
    v = quiet_vex(world, s, ahead(s, 1500, right=400))
    s.target = v.id
    r = world._launch_rocket(s, SH.MUNITIONS[ItemId.SALVO_ROCKET])
    d0 = V.norm(r.vel)
    run(world, 10)
    assert not r.spec.guided and V.dot(V.norm(r.vel), d0) > 0.999


@pytest.mark.parametrize("part,family", [(P_.PLASMA_CANNON, Family.PLASMA),
                                         (P_.DISRUPTOR, Family.DISRUPTOR)])
def test_plasma_and_disruptor_hit_their_own_way(world, part, family):
    e = SH.EMITTERS[part]
    assert e.family == family and SH.PARTS[part].sections & (1 << Section.FORE)
    d = SH._d(FrameId.SKIFF, (part, P_.ARMOR), (P_.FUSION_DRIVE, P_.RADIATOR),
              (P_.ARMOR, P_.RCS), (P_.CARGO_HOLD, P_.ARMOR), (P_.BRIDGE,), (P_.FUSION_REACTOR,))
    SH.validate(d)
    pid, s = pilot(world, d)
    undock(world, pid, s)
    v = quiet_vex(world, s, ahead(s, 800))
    s.target = v.id
    s.capacitor = s.hull.stats.capacitor
    heat0 = sum(x.heat for x in v.hull.sections)
    w = weapon(s, part)
    assert world._fire(s, w)
    run(world, 20)
    if family == Family.PLASMA:
        assert sum(x.heat for x in v.hull.sections) > heat0
    else:
        assert any(m.hp < m.max_hp for m in v.hull.in_section(Section.AFT)) or \
            any(m.hp < m.max_hp for m in v.hull.modules)


# ---- upgrades ---------------------------------------------------------------------------

def test_part_stats_and_an_upgrade_while_docked(world):
    pid, s = pilot(world)
    st = world.players[pid]
    laser = weapon(s, P_.LASER)
    sec, slot = laser.section, laser.slot
    undock(world, pid, s)
    m = world.systems(pid, WS.OP_PART, sec, slot)
    assert m.part == P_.LASER and m.max_hp > 0 and len(m.resist) == 3
    assert any(lbl == "Mass" for lbl, _ in m.lines)
    assert {u.stat for u in m.upgrades} == {StatId.DAMAGE, StatId.RATE, StatId.EFFICIENCY,
                                            StatId.BANK}
    assert "Dock" in world.systems(pid, WS.OP_UPGRADE, sec, slot, StatId.DAMAGE).text
    assert "cannot be upgraded" in world.systems(pid, WS.OP_UPGRADE, sec, slot,
                                                 StatId.POOL).text
    assert "cannot be upgraded" in world.systems(pid, WS.OP_UPGRADE, sec, slot,
                                                 StatId.WARP).text
    eng = s.hull.working(P_.FUSION_DRIVE)[0]
    assert {u.stat for u in world.systems(pid, WS.OP_PART, eng.section, eng.slot).upgrades} \
        == {StatId.THRUST, StatId.WARP}
    dock(world, s)
    c0 = st.credits
    cost = T.upgrade_cost(SH.PARTS[P_.LASER].cost, 1)
    m = world.systems(pid, WS.OP_UPGRADE, sec, slot, StatId.DAMAGE)
    assert m.text.startswith("Upgrading") and st.credits == c0 - cost
    up = next(u for u in m.upgrades if u.stat == StatId.DAMAGE)
    assert up.level == 1 and up.cost == T.upgrade_cost(SH.PARTS[P_.LASER].cost, 2)
    secs = T.upgrade_seconds(SH.PARTS[P_.LASER].mass, 1) / WS.STATION_SPEEDUP
    world.drain(pid)
    run(world, int(secs * TICKS_PER_S) + 2)
    assert any("Upgraded" in t for t in texts(world.drain(pid)))
    assert s.design.level(sec, slot, StatId.DAMAGE) == 1
    assert weapon(s, P_.LASER).tech.damage == pytest.approx(SH.EMITTERS[P_.LASER].damage * 1.1)
    # it is part of the design: saved, and kept through a refit that keeps the part
    assert SH.Design.from_json(s.design.to_json()) == s.design
    assert SH.carry_alloys(s.design, PATROL).level(sec, slot, StatId.DAMAGE) == 1


def test_a_stopped_upgrade_is_refunded(world):
    pid, s = pilot(world)
    st = world.players[pid]
    laser = weapon(s, P_.LASER)
    dock(world, s)
    c0 = st.credits
    world.systems(pid, WS.OP_UPGRADE, laser.section, laser.slot, StatId.RATE)
    assert st.credits < c0
    world.systems(pid, WS.OP_STOP)
    assert st.credits == c0 and not st.jobs


# ---- hardpoints ----------------------------------------------------------------------------

def test_a_hardpoint_kit_adds_a_slot(world):
    pid, s = pilot(world)
    dock(world, s)
    st = world.players[pid]
    n = SH.slot_plates(s.design.frame)
    assert "kit" in world.systems(pid, WS.OP_HARDPOINT, Section.PORT).text
    s.cargo[ItemId.HARDPOINT_KIT] = 1
    s.cargo[ItemId.STEEL] = n
    m = world.systems(pid, WS.OP_HARDPOINT, Section.PORT)
    assert m.text.startswith("Fitting") and (m.slot_jobs, m.slot_section) == (1, Section.PORT)
    assert m.slot_left == 60 and not m.job                # (the shipyard shows it, not Systems)
    assert not s.cargo.get(ItemId.HARDPOINT_KIT) and not s.cargo.get(ItemId.STEEL)
    mass0 = s.hull.stats.mass
    run(world, int(WS.HARDPOINT_S / WS.STATION_SPEEDUP * TICKS_PER_S) + 2)
    assert not st.jobs and len(s.design.slots[Section.PORT]) == 3
    assert s.design.extra_at(Section.PORT) == 1
    assert s.hull.stats.mass == pytest.approx(mass0 + SH.HARDPOINT_T, abs=1)
    m = world.systems(pid)
    assert m.slot_mask & (1 << Section.PORT) and m.kits == 0 and m.slot_plates == n
    # the new slot takes a part on a refit, and the refit keeps the hardpoint
    row = s.design.slots[Section.PORT][:2] + (P_.ARMOR,)
    d = SH.Design(s.design.frame, s.design.slots[:2] + (row,) + s.design.slots[3:])
    SH.validate(SH.carry_alloys(s.design, d))
    s2 = world.refit(pid, d)
    assert s2.design.slots[Section.PORT][2] == P_.ARMOR and s2.design.extra_at(Section.PORT) == 1
    # a design without the hardpoint's row length is refused
    with pytest.raises(SH.DesignError):
        SH.validate(SH.Design(d.frame, d.slots, extra=(0,) * 6))


def test_a_stopped_hardpoint_gives_kit_and_plates_back(world):
    pid, s = pilot(world)
    dock(world, s)
    n = SH.slot_plates(s.design.frame)
    s.cargo[ItemId.HARDPOINT_KIT] = 1
    s.cargo[ItemId.STEEL] = n
    world.systems(pid, WS.OP_HARDPOINT, Section.STARBOARD)
    assert world.systems(pid, WS.OP_STOP).text == "No job under way."     # (not Systems' to stop)
    world.systems(pid, WS.OP_STOP_SLOT)
    assert s.cargo[ItemId.HARDPOINT_KIT] == 1 and s.cargo[ItemId.STEEL] == n


def test_hardpoint_kits_are_sold_as_upgrades(world):
    pid, s = pilot(world)
    dock(world, s)
    m = world.trade(pid, ItemId.HARDPOINT_KIT, 0)
    row = next(r for r in m.items if r.item == ItemId.HARDPOINT_KIT)
    assert row.cat == ItemCat.UPGRADES and row.mass_kg == 1200


# ---- the queue ----------------------------------------------------------------------------

def test_jobs_queue_and_run_one_at_a_time(world):
    pid, s = pilot(world)
    undock(world, pid, s)
    world.step()
    world.drain(pid)
    st = world.players[pid]
    laser, pod = weapon(s, P_.LASER), weapon(s, P_.ROCKET_POD)
    for w in (laser, pod):
        s.hull.module_at(w.section, w.slot).hp -= 2
    s.cargo[ItemId.STEEL] = 4
    a = world.systems(pid, WS.OP_REPAIR, laser.section, laser.slot)
    b = world.systems(pid, WS.OP_REPAIR, pod.section, pod.slot)
    assert a.queued == 0 and b.queued == 1 and b.text.startswith("Queued")
    assert "Already" in world.systems(pid, WS.OP_REPAIR, pod.section, pod.slot).text
    run(world, int(2 * WS.REPAIR_S_PER_POINT * TICKS_PER_S) + 5)
    assert len(st.jobs) == 1 and st.job.section == pod.section
    msgs = texts(world.drain(pid))
    assert any(t.startswith("Repaired") for t in msgs) and any("now on" in t for t in msgs)


def test_a_repair_plate_once_paid_stays_paid(world):
    """Switching jobs used to lose the plate a repair had taken."""
    pid, s = pilot(world)
    undock(world, pid, s)
    world.step()
    laser, pod = weapon(s, P_.LASER), weapon(s, P_.ROCKET_POD)
    for w in (laser, pod):
        s.hull.module_at(w.section, w.slot).hp -= 3
    s.cargo[ItemId.STEEL] = 1
    world.systems(pid, WS.OP_REPAIR, laser.section, laser.slot)
    run(world, 3)                                   # the plate goes in
    assert not s.cargo.get(ItemId.STEEL)
    world.systems(pid, WS.OP_STOP)
    m = world.systems(pid, WS.OP_REPAIR, laser.section, laser.slot)
    assert m.text.startswith("Repairing")           # no plates, but the credit is there
    hp = s.hull.module_at(laser.section, laser.slot)
    run(world, int(3 * WS.REPAIR_S_PER_POINT * TICKS_PER_S) + 2)
    assert hp.hp == pytest.approx(hp.max_hp)


def test_a_job_waiting_for_a_dock_lets_a_repair_go_first(world):
    pid, s = pilot(world)
    st = world.players[pid]
    laser, pod = weapon(s, P_.LASER), weapon(s, P_.ROCKET_POD)
    dock(world, s)
    world.systems(pid, WS.OP_UPGRADE, laser.section, laser.slot, StatId.DAMAGE)
    undock(world, pid, s)
    s.hull.module_at(pod.section, pod.slot).hp -= 1
    s.cargo[ItemId.STEEL] = 1
    world.systems(pid, WS.OP_REPAIR, pod.section, pod.slot)
    world.step()
    assert st.job.kind == WS.REPAIR
    run(world, int(WS.REPAIR_S_PER_POINT * TICKS_PER_S) + 2)
    assert len(st.jobs) == 1 and st.job.kind == WS.UPGRADE


def test_the_autopilot_warps_only_as_fast_as_the_generators_carry(world):
    """Under the old brownout an autopilot leg at warp 2 just slowed down;
    with power failures it must not run the ship dry."""
    pid, s = pilot(world)
    undock(world, pid, s)
    s.warp_set = 2.0
    world.step()
    n = world.sustainable_warp(s)
    assert 1.0 <= n < 2.0                       # a Patrol carries about warp 1.4
    world.set_course(pid, s.sx + 1, s.sy, 0xFF)
    for _ in range(600):
        world.step()
        assert not s.blackout
    assert s.warp and s.ap_warp <= n + 1e-9


# ---- round speed ------------------------------------------------------------------------

def test_round_speed_makes_a_launchers_rounds_faster_and_as_nimble(world):
    from expance_server import actions as A
    tube = SH.PARTS[P_.TORPEDO_TUBE].tech
    base = SH.MUNITIONS[SH.ItemId.TORPEDO]
    assert StatId.SPEED in tube.upgrades and T.max_level(StatId.SPEED) == 3
    up = base.faster(tube.upgraded({StatId.SPEED: 3}).speed)
    assert up.max_speed == pytest.approx(1.45 * base.max_speed)
    assert up.accel == pytest.approx(1.45 * base.accel)
    assert up.max_speed / up.turn == pytest.approx(base.max_speed / base.turn)   # its circle
    assert (up.explosive, up.lock_range, up.ttl) == (base.explosive, base.lock_range, base.ttl)
    assert base.faster(1.0) is base
    # what the ship fires is that round
    pid, s = pilot(world)
    pod = next(w for w in s.weapons if w.part == P_.ROCKET_POD)
    s.design = s.design.with_level(pod.section, pod.slot, StatId.SPEED, 2)
    s.hull.refresh(s.design)
    world.rearm(s)
    s.docked = None
    assert pod.tech.fire(world, s, pod)
    r = next(iter(world.rockets.values()))
    assert r.spec.max_speed == pytest.approx(1.3 * SH.MUNITIONS[pod.munition].max_speed)
    assert A.round_of(pod) is r.spec
    m = world.systems(pid, WS.OP_PART, pod.section, pod.slot)
    assert ("Speed", "780 m/s") in m.lines and len(m.lines) <= 12
    assert any(u.name == "Round speed" and u.level == 2 for u in m.upgrades)


def test_a_boss_has_no_faster_rounds():
    for d in (SH.VEX_CHAMPION_DESIGN, SH.VEX_CORONA_DESIGN):
        assert d.mods and all(stat != StatId.SPEED for _, _, stat, _ in d.mods)


# ---- efficiency and range ---------------------------------------------------------------

def test_efficiency_also_gives_a_gun_range(world):
    from expance_server import actions as A
    for gun in SH.EMITTERS.values():
        for n in (1, 2, 3):
            up = gun.upgraded({StatId.EFFICIENCY: n})
            assert up.range == pytest.approx(gun.range * (1 + 0.25 * n))
            assert up.full == pytest.approx(gun.full * (1 + 0.25 * n))
            assert up.energy == pytest.approx(gun.energy * (1 - 0.1 * n))
            assert (up.damage, up.damage_far) == (gun.damage, gun.damage_far)
        assert gun.upgraded({StatId.DAMAGE: 3}).range == gun.range
        assert gun.upgraded({StatId.EFFICIENCY: 10}).range == pytest.approx(1.75 * gun.range)
    # in flight: it engages, and hits, what was out of reach
    pid, s = pilot(world)
    clear_vex(world)
    s.docked, s.pos, s.vel, s.set_speed = None, (1000 * S.LS, -3000 * S.LS, 0.0), V.ZERO, 0.0
    s.frame = V.Frame((1.0, 0.0, 0.0))
    gun = next(w for w in s.weapons if w.part == P_.LASER and w.section == 0)
    v = world.spawn_vex(s.sx, s.sy, V.add(s.pos, (gun.tech.range * 1.5, 0.0, 0.0)))
    s.target = v.id
    assert not A.can_engage(world, s, gun, v)
    s.design = s.design.with_level(gun.section, gun.slot, StatId.EFFICIENCY, 3)
    s.hull.refresh(s.design)
    world.rearm(s)
    assert A.can_engage(world, s, gun, v)
    assert gun.tech.fire(world, s, gun)
    before = v.last_hit
    for _ in range(5 * TICKS_PER_S):
        world._step_bolts()
        world.ticks += 1
        if v.last_hit != before:
            break
    assert v.last_hit != before


def test_a_boss_keeps_its_guns_range():
    sim = S.Sim(Galaxy(7470, "alpha"))
    for boss in S.BOSSES:
        v = sim.spawn_boss(boss, *S.HOME, (0.0, 0.0, 0.0))
        guns = [w for w in v.weapons if w.part in SH.EMITTERS]
        assert guns and all((w.tech.range, w.tech.full) ==
                            (SH.EMITTERS[w.part].range, SH.EMITTERS[w.part].full) for w in guns)
        assert any(w.tech.energy < SH.EMITTERS[w.part].energy for w in guns)    # still upgraded


def test_systems_and_the_shipyard_each_see_their_own_work(world):
    pid, s = pilot(world)
    dock(world, s)
    n = SH.slot_plates(s.design.frame)
    s.cargo.update({ItemId.HARDPOINT_KIT: 2, ItemId.STEEL: 2 * n, ItemId.TITANIUM: 200})
    sec, slot, p = next(iter(s.design.parts()))
    world.systems(pid, WS.OP_HARDPOINT, Section.PORT)
    world.systems(pid, WS.OP_BUILD, int(sec), slot, 1)
    m = world.systems(pid, WS.OP_HARDPOINT, Section.STARBOARD)
    build = round(p.mass * WS.BUILD_S_PER_TONNE / WS.STATION_SPEEDUP)
    assert (m.job, m.job_section, m.queued, m.job_left) == (WS.BUILD, sec, 0, 60 + build)
    assert (m.slot_jobs, m.slot_section, m.slot_left) == (2, Section.PORT, 60)
    m = world.systems(pid, WS.OP_STOP_SLOT)                 # the first; the other waits for the build
    assert (m.slot_jobs, m.slot_section, m.slot_left) == (1, Section.STARBOARD, 60 + build)
    m = world.systems(pid, WS.OP_STOP)
    assert not m.job and (m.slot_jobs, m.slot_left) == (1, 60)


def test_a_refit_leaves_the_slot_being_added(world):
    pid, s = pilot(world)
    dock(world, s)
    s.cargo.update({ItemId.HARDPOINT_KIT: 1, ItemId.STEEL: SH.slot_plates(s.design.frame)})
    world.systems(pid, WS.OP_HARDPOINT, Section.PORT)
    s = world.refit(pid, s.design)
    assert world.systems(pid).slot_jobs == 1 and not s.cargo.get(ItemId.HARDPOINT_KIT)
    other = next(t.design for t in SH.TEMPLATES if t.design.frame != s.design.frame)
    s = world.refit(pid, other)                             # another frame: what it took is back
    assert not world.systems(pid).slot_jobs and s.cargo[ItemId.HARDPOINT_KIT] == 1


def test_part_numbers_fit_beside_the_upgrades():
    """The client's Part screen: 14 characters from the value to the upgrades."""
    for p in SH.PARTS.values():
        levels = {st: T.max_level(st) for st in p.tech.upgrades}
        for t in (p.tech, p.tech.upgraded(levels)):
            assert all(len(v) <= 14 and len(k) <= 10 or not p.tech.upgrades for k, v in t.lines()), p.name
    for m in SH.MUNITIONS.values():
        assert all(len(v) <= 14 and len(k) <= 10 for k, v in m.lines()), m
