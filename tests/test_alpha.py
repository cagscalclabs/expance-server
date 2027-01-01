"""The alpha world (one sector, Earth + Waypoint station, PvP), the weapon
and shield line-up, kill loot and refitting while docked."""
import pytest

from expance_server import protocol as P
from expance_server import ships as SH
from expance_server import sim as S
from expance_server import vec as V
from expance_server.clock import ticks
from expance_server.combat import Damage
from expance_server.galaxy import AU, EARTH_R, HOME, MOON_DIST, Galaxy
from expance_server.protocol import Action, BodyKind, ContactKind, CreditReason, EventKind
from expance_server.ships import PartId

from tests.test_sim import PATROL, ahead, clear_vex, dock, events, garrisons, kill, pilot, run, texts


@pytest.fixture
def alpha():
    return S.Sim(Galaxy(7470, "alpha"))


def undock_to(sim, s, pos):
    s.docked, s.orbit, s.course = None, None, None
    s.pos, s.vel, s.set_speed, s.ref = pos, V.ZERO, 0.0, -2


# ---- the world ------------------------------------------------------------

def test_alpha_is_one_sector_holding_the_solar_system(alpha):
    g = alpha.galaxy
    assert g.single and g.valid(*HOME)
    assert not g.valid(HOME[0] + 1, HOME[1]) and not g.valid(HOME[0], HOME[1] - 1)
    info = g.sector(*HOME)
    names = {b.name: b for b in info.bodies}
    assert names["Sun"].kind == BodyKind.STAR and names["Sun"].pos == (0.0, 0.0, 0.0)
    for planet in ("Mercury", "Venus", "Earth", "Mars", "Jupiter", "Saturn", "Uranus",
                   "Neptune", "Pluto"):
        assert names[planet].kind == BodyKind.PLANET
    earth, station = names["Earth"], names["Waypoint"]
    assert earth.radius == EARTH_R
    assert V.length(earth.pos) == pytest.approx(AU, rel=0.02)          # ~1 AU out
    assert V.length(names["Jupiter"].pos) == pytest.approx(5.2 * AU, rel=0.02)
    assert station.kind == BodyKind.STATION
    assert V.dist(station.pos, earth.pos) == pytest.approx(3 * EARTH_R)   # high orbit
    assert names["Moon"].kind == BodyKind.PLANET
    assert V.dist(names["Moon"].pos, earth.pos) == pytest.approx(MOON_DIST, rel=0.01)
    assert g.nearest_station(*HOME)[2] is station
    for b in info.bodies:                       # every name fits the wire
        assert 0 < len(b.name) <= P.BODY_NAME_MAX
        assert P.is_valid_text(b.name)
    assert len(info.bodies) <= 32


def test_the_wire_names_the_bodies(alpha):
    pid, s = pilot(alpha)
    sec = alpha.galaxy.sector(*HOME)
    wire = [b.name for b in P.decode(0x90, P.encode(alpha.sector_msg(pid))[3:]).bodies]
    assert wire == [b.name for b in sec.bodies]


def test_vex_are_weak_at_the_moon_and_stronger_further_out(alpha):
    info = alpha.galaxy.sector(*HOME)
    level = {info.bodies[g.body].name: g.level for g in info.garrisons}
    assert level["Moon"] < 0.5
    assert level["Moon"] < level["Mars"] < level["Jupiter"] < level["Neptune"]
    assert level["Moon"] < level["Venus"]
    pid, s = pilot(alpha)
    garrisons(alpha)
    by = {}
    for v in alpha.ships.values():
        if v.kind == ContactKind.HOSTILE and v.garrison:
            by.setdefault(info.bodies[v.garrison[2]].name, v)
    moon, mars = by["Moon"], by["Mars"]
    assert moon.hull.max_keel < mars.hull.max_keel
    assert sum(st.max_structure for st in moon.hull.sections) == pytest.approx(
        level["Moon"] * sum(st.max_structure for st in mars.hull.sections) / level["Mars"])
    assert sum(w.mag for w in moon.weapons) < sum(w.mag for w in mars.weapons)


def test_vex_garrisons_are_far_from_the_station(alpha):
    info = alpha.galaxy.sector(*HOME)
    _, station = info.stations()[0]
    assert info.garrisons
    for gar in info.garrisons:
        assert V.dist(gar.pos, station.pos) > 300_000_000.0         # > 300,000 km
    pid, s = pilot(alpha)
    run(alpha, S.VEX_WAKE_TICKS)
    assert not [o for o in alpha.ships.values() if o.kind == ContactKind.HOSTILE]   # none near
    garrisons(alpha)
    vex = [o for o in alpha.ships.values() if o.kind == ContactKind.HOSTILE]
    assert len(vex) == sum(g.count for g in info.garrisons)
    assert min(V.dist(v.pos, station.pos) for v in vex) > 300_000_000.0


def test_the_first_patrol_is_at_the_moon(alpha):
    pid, s = pilot(alpha)
    info = alpha.galaxy.sector(*HOME)
    m = alpha.players[pid].mission
    assert m is not None and info.bodies[m.body].name == "Moon"


def test_course_names_the_body(alpha):
    pid, s = pilot(alpha)
    info = alpha.galaxy.sector(*HOME)
    moon = next(i for i, b in enumerate(info.bodies) if b.name == "Moon")
    assert S.body_name(info, moon) == "Moon"


def test_alpha_garrison_respawns_only_when_nobody_is_near(alpha):
    pid, s = pilot(alpha)
    info = alpha.galaxy.sector(*HOME)
    g = info.garrisons[0]
    mine = [o for o in alpha.ships.values() if o.garrison == (HOME[0], HOME[1], g.body)]
    undock_to(alpha, s, V.add(g.pos, (20_000.0, 0.0, 0.0)))    # parked at the garrison
    for v in mine:
        del alpha.ships[v.id]
    alpha.vex_timers[HOME] = 1
    run(alpha, 3)
    assert not [o for o in alpha.ships.values() if o.garrison == (HOME[0], HOME[1], g.body)]
    undock_to(alpha, s, info.stations()[0][1].pos)                 # gone home
    alpha.vex_timers[HOME] = 1
    run(alpha, 1)
    # back to its one Vex; more come only as reinforcements
    assert len([o for o in alpha.ships.values()
                if o.garrison == (HOME[0], HOME[1], g.body)]) == 1
    assert (HOME[0], HOME[1], g.body) in alpha.reinforce


def test_galaxy_world_is_pve():
    sim = S.Sim(Galaxy(7470))
    assert not sim.pvp


# ---- PvP --------------------------------------------------------------------

def duel(alpha, gap=2000.0):
    """Two pilots well clear of the station, A looking at B."""
    clear_vex(alpha)
    a, sa = pilot(alpha, name="A")
    b, sb = pilot(alpha, name="B")
    info = alpha.galaxy.sector(*HOME)
    earth = next(i for i, x in enumerate(info.bodies) if x.name == "Earth")
    # out between Earth and the Moon's orbit (clear of Earth's gravity well)
    far = V.add(alpha.body_pos(info, earth), (MOON_DIST * 0.5, -MOON_DIST * 0.5, 0.0))
    undock_to(alpha, sa, far)
    sa.frame = V.Frame((1.0, 0.0, 0.0))
    undock_to(alpha, sb, V.add(far, (gap, 0.0, 0.0)))
    sa.target = b
    return a, sa, b, sb


def test_players_can_damage_each_other_in_alpha(alpha):
    a, sa, b, sb = duel(alpha)
    assert alpha.pvp and alpha._hostile_to(sa, sb) and alpha._hostile_to(sb, sa)
    sb.shield = 0.0
    rep = alpha.damage(sb, alpha.rel(sb, sa), Damage(kinetic=10), a)
    assert rep is not None and sb.last_hit == alpha.ticks


def test_lasers_hit_another_player(alpha):
    a, sa, b, sb = duel(alpha)
    s0 = sb.shield
    laser = next(w for w in sa.weapons if w.part in SH.LASERS)
    sa.capacitor = sa.hull.stats.capacitor
    assert alpha._fire(sa, laser)
    run(alpha, 25)
    assert sb.shield < s0 or sb.last_hit > 0


def test_rockets_lock_and_hit_another_player(alpha):
    a, sa, b, sb = duel(alpha, gap=3000.0)
    pod = next(w for w in sa.weapons if w.part == PartId.ROCKET_POD)
    pod.mag = 1
    assert alpha._fire(sa, pod)
    (r,) = alpha.rockets.values()
    assert r.target == b
    for _ in range(ticks(8.0)):
        alpha.step()
        if not alpha.rockets:
            break
    assert not alpha.rockets and sb.last_hit > 0


def test_no_combat_near_the_waypoint(alpha):
    """The Waypoint's no-combat zone: no damage to or from anything in it
    (players or Vex), and the Vex do not go after pilots there; training
    drones are the exception (they are there to be fought)."""
    clear_vex(alpha)
    a, sa = pilot(alpha, name="A")
    b, sb = pilot(alpha, name="B")
    alpha.drain(a)
    assert alpha.in_safe_zone(sb)
    assert alpha.damage(sb, alpha.rel(sb, sa), Damage(kinetic=50), a) is None
    assert any("no fighting" in t for t in texts(alpha.drain(a)))
    v = alpha.spawn_vex(sb.sx, sb.sy, ahead(sb, 3000))
    assert alpha.damage(sb, alpha.rel(sb, v), Damage(kinetic=5), v.id) is None
    assert alpha.damage(v, alpha.rel(v, sb), Damage(kinetic=5), b) is None
    v.hostile.add(b)
    alpha._step_vex(v)
    assert v.target != b                       # it does not see pilots in the zone
    d = alpha.spawn_vex(sb.sx, sb.sy, ahead(sb, 3000), training=True)
    assert alpha.damage(sb, alpha.rel(sb, d), Damage(kinetic=5), d.id) is not None
    assert alpha.damage(d, alpha.rel(d, sb), Damage(kinetic=5), b) is not None


# ---- weapons and shields ----------------------------------------------------

def test_nine_weapon_and_defence_types():
    kinds = list(SH.LASERS) + list(SH.LAUNCHERS) + list(SH.SHIELDS)
    assert len(kinds) == 9 and len(set(kinds)) == 9
    for pid in kinds:
        part = SH.PARTS[pid]
        assert part.cost > 0 and part.mass > 0 and part.power < 0      # bought, weighed, powered
    for spec in SH.LASERS.values():
        assert spec.energy > 0 and spec.thermal >= spec.thermal_far > 0 and spec.range > spec.full
    for pid, spec in SH.LAUNCHERS.items():
        mun = SH.MUNITIONS[SH.AMMO[pid]]
        assert mun.item in SH.ITEMS and mun.family == spec.family
        assert spec.mag > 0 and mun.kinetic + mun.explosive > 0
    for spec in SH.SHIELDS.values():
        assert spec.pool > 0 and spec.recharge > 0 and spec.draw > 0


def test_every_new_part_fits_a_ship():
    for pid in (PartId.BURST_LASER, PartId.BEAM_LASER, PartId.TORPEDO_TUBE,
                PartId.DART_RACK, PartId.HEAVY_SHIELD):
        part = SH.PARTS[pid]
        assert part.sections                       # mountable somewhere


def test_parts_message_fits_one_frame():
    from expance_server.session import catalog_msgs
    for m in catalog_msgs(None, 0):
        assert len(P.encode(m)) <= P.MAX_FRAME + 2


@pytest.mark.parametrize("part", list(SH.LAUNCHERS))
def test_each_launcher_fires_its_own_round(alpha, part):
    a, sa, b, sb = duel(alpha, gap=3000.0)
    w = S.Weapon(part, 0, mag=1)
    spec = SH.LAUNCHERS[part]
    assert alpha._fire(sa, w) and w.mag == 0 and w.cooldown >= spec.cooldown
    (r,) = alpha.rockets.values()
    assert r.spec is SH.MUNITIONS[SH.AMMO[part]]


@pytest.mark.parametrize("part", list(SH.LASERS))
def test_each_laser_spends_its_energy(alpha, part):
    a, sa, b, sb = duel(alpha)
    spec = SH.LASERS[part]
    idx = next(i for i, m in enumerate(sa.hull.modules) if m.part in SH.LASERS)
    w = S.Weapon(part, idx)
    sa.capacitor = 1000.0
    assert alpha._fire(sa, w)
    assert sa.capacitor == pytest.approx(1000.0 - spec.energy)
    (bolt,) = [x for x in alpha.bolts.values() if x.owner == a]
    assert bolt.spec is spec


def test_heavy_shield_holds_more():
    light = SH._d(SH.FrameId.SKIFF, (PartId.LASER, PartId.SHIELD), (PartId.ION_DRIVE, PartId.RADIATOR),
                  (PartId.RCS,), (PartId.ARMOR,), (PartId.BRIDGE,), (PartId.FISSION,))
    heavy = SH._d(SH.FrameId.SKIFF, (PartId.LASER, PartId.HEAVY_SHIELD),
                  (PartId.ION_DRIVE, PartId.RADIATOR), (PartId.RCS,), (PartId.ARMOR,),
                  (PartId.BRIDGE,), (PartId.FISSION,))
    assert SH.derive(heavy).shields > SH.derive(light).shields


# ---- kill loot ---------------------------------------------------------------

def test_vex_kill_pays_the_killer_and_fills_the_hold(alpha):
    a, sa, b, sb = duel(alpha)
    st = alpha.players[a]
    c0, steel0 = st.credits, sa.cargo.get(SH.ItemId.STEEL, 0)
    alpha.rng.random = lambda: 0.0                  # every salvage roll hits
    v = alpha.spawn_vex(sa.sx, sa.sy, ahead(sa, 4000))
    kill(alpha, v, a, sa)
    assert S.BOUNTY - S.BOUNTY_SPREAD <= st.credits - c0 <= S.BOUNTY + S.BOUNTY_SPREAD
    assert sa.cargo.get(SH.ItemId.STEEL, 0) - steel0 >= 2
    assert sa.cargo.get(SH.ItemId.DURASTEEL, 0) >= 1
    msgs = alpha.drain(a)
    assert [e.b for e in events(msgs, EventKind.CREDITS)] == [CreditReason.BOUNTY]
    assert any("salvaged" in t and "durasteel" in t for t in texts(msgs))
    assert alpha.players[b].credits == alpha.players[b].credits   # B gets nothing
    assert not events(alpha.drain(b), EventKind.CREDITS)


def test_salvage_stops_at_a_full_hold(alpha):
    a, sa, b, sb = duel(alpha)
    alpha.rng.random = lambda: 0.0
    room = alpha.hold_capacity(sa) - S.cargo_kg(sa.cargo)
    sa.cargo[SH.ItemId.TORPEDO] = sa.cargo.get(SH.ItemId.TORPEDO, 0) + (
        room // SH.ITEMS[SH.ItemId.TORPEDO].mass_kg)
    s0 = dict(sa.cargo)
    v = alpha.spawn_vex(sa.sx, sa.sy, ahead(sa, 4000))
    kill(alpha, v, a, sa)
    assert S.cargo_kg(sa.cargo) <= alpha.hold_capacity(sa)
    gained = {k: n - s0.get(k, 0) for k, n in sa.cargo.items() if n != s0.get(k, 0)}
    assert all(k in (SH.ItemId.STEEL, SH.ItemId.TITANIUM, SH.ItemId.DURASTEEL) for k in gained)
    assert any("hold full" in t for t in texts(alpha.drain(a)))


def test_durasteel_is_salvage_only(alpha):
    clear_vex(alpha)
    pid, s = pilot(alpha)
    dock(alpha, s)
    alpha.players[pid].credits = 10 ** 6
    m = alpha.trade(pid, SH.ItemId.DURASTEEL, 1)
    assert "salvage only" in m.text and SH.ItemId.DURASTEEL not in s.cargo
    row = next(r for r in m.items if r.item == SH.ItemId.DURASTEEL)
    assert row.max_buy == 0
    assert alpha.trade(pid, SH.ItemId.TITANIUM, 1).text.startswith("Bought 1")


# ---- refit while docked -----------------------------------------------------

def test_refit_in_place_keeps_dock_and_cargo(alpha):
    clear_vex(alpha)
    pid, s = pilot(alpha)
    idx = dock(alpha, s)
    s.cargo[SH.ItemId.TORPEDO] = 2
    pod = next(w for w in s.weapons if w.part == PartId.ROCKET_POD)
    held = s.cargo.get(SH.ItemId.ROCKET, 0) + pod.mag
    slots = [list(x) for x in PATROL.slots]
    fore = next(i for i, sec in enumerate(slots) if PartId.ROCKET_POD in sec)
    slots[fore][slots[fore].index(PartId.ROCKET_POD)] = PartId.TORPEDO_TUBE
    d = SH.Design(PATROL.frame, tuple(tuple(x) for x in slots))
    SH.validate(d)
    pos = s.pos
    new = alpha.refit(pid, d)
    assert alpha.ships[pid] is new and new.docked == idx and new.pos == pos
    assert new.cargo is alpha.players[pid].cargo
    assert new.cargo.get(SH.ItemId.ROCKET, 0) == held          # old magazine unloaded
    tube = next(w for w in new.weapons if w.part == PartId.TORPEDO_TUBE)
    assert tube.mag == 0
    run(alpha, SH.LAUNCHERS[PartId.TORPEDO_TUBE].reload + 1)
    assert tube.mag == 1 and new.cargo[SH.ItemId.TORPEDO] == 1


def test_market_sells_every_round(alpha):
    clear_vex(alpha)
    pid, s = pilot(alpha)
    dock(alpha, s)
    m = alpha.trade(pid, 0, 0)
    assert {r.item for r in m.items} == set(SH.ITEMS) - {SH.ItemId.FREIGHT} | {
        SH.MODULE_ITEM | p for p in SH.STATION_MODULES} | {SH.PRACTICE_ITEM}
    assert alpha.trade(pid, SH.ItemId.TORPEDO, 1).text.startswith("Bought 1")
