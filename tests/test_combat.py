"""Section damage model: heat, armor, blast splash, modules, keel."""
import random

import pytest

from expance_server import combat as C
from expance_server import ships as SH
from expance_server.combat import Damage, Hull, section_hit
from expance_server.ships import PartId as P, Section

PATROL = SH.TEMPLATES[0].design
LANCER = SH.TEMPLATES[1].design


def hull(d=PATROL):
    return Hull(d, random.Random(1))


@pytest.mark.parametrize("vec,sec", [
    ((1, 0, 0), Section.FORE), ((-1, 0.2, 0), Section.AFT),
    ((0.5, 0.6, 0), Section.STARBOARD), ((0.5, -0.6, 0), Section.PORT),
    ((0.1, 0, 1), Section.DORSAL), ((0, 0.1, -1), Section.VENTRAL),
])
def test_section_hit(vec, sec):
    assert section_hit(vec) == sec


def test_sides_weighted_up():
    # equal fore/side components: the flat side presents more silhouette
    assert section_hit((1, 1, 0)) == Section.STARBOARD


def test_laser_on_armor_is_mostly_heat():
    h = hull()
    fore = h.sections[Section.FORE]
    s0, a0 = fore.structure, fore.armor
    h.apply(Section.FORE, Damage(thermal=20))
    assert fore.structure == s0                      # armored: no burn-through
    assert 0 < fore.heat < 20                        # armor reflected some
    assert fore.armor == pytest.approx(a0 - 20 * C.THERMAL_ABLATION)


def test_laser_burns_through_bare_section():
    h = hull()
    sec = h.sections[Section.PORT]
    sec.armor = 0
    s0 = sec.structure
    h.apply(Section.PORT, Damage(thermal=20))
    assert sec.structure == pytest.approx(s0 - 20 * C.BURN_THROUGH)
    assert sec.heat == pytest.approx(20)


def test_overheat_disables_modules_and_burns():
    h = hull()
    fore = h.sections[Section.FORE]
    fore.heat = 160
    assert fore.overheated
    assert h.capability(P.LASER) == 0                # fore laser offline while hot
    s0 = fore.structure
    h.step_heat()
    assert fore.structure < s0


def test_radiators_and_dissipation_cool():
    hot = hull(LANCER)                               # two radiators
    cold = hull(SH.Design(PATROL.frame, tuple(
        tuple(0 if p == P.RADIATOR else p for p in r) for r in PATROL.slots)))
    for h in (hot, cold):
        h.sections[Section.FORE].heat = 90
        for _ in range(20):
            h.step_heat()
    assert hot.sections[Section.FORE].heat < cold.sections[Section.FORE].heat


def test_conduction_spreads_to_neighbours_not_opposite():
    h = Hull(SH.VEX_DESIGN)
    for m in h.modules:
        if m.part == P.RADIATOR:
            m.hp = 0                                  # isolate conduction
    h.sections[Section.FORE].heat = 90
    h.step_heat()
    assert h.sections[Section.PORT].heat > 0
    assert h.sections[Section.AFT].heat == 0


def test_explosive_splashes_adjacent():
    h = hull()
    before = [s.structure + s.armor for s in h.sections]
    rep = h.apply(Section.PORT, Damage(explosive=32))
    after = [s.structure + s.armor for s in h.sections]
    assert rep.flags & C.DK_EXPLOSIVE
    for s in SH.adjacent(Section.PORT):
        assert after[s] < before[s]
    assert after[Section.STARBOARD] == before[Section.STARBOARD]
    assert h.sections[Section.PORT].heat > 0


def test_kinetic_mostly_ignores_armor():
    h = hull()
    fore = h.sections[Section.FORE]
    s0 = fore.structure
    h.apply(Section.FORE, Damage(kinetic=10))
    assert s0 - fore.structure == pytest.approx(10 * (1 - C.KINETIC_ARMOR_STOP))


def test_structure_damage_hurts_modules_in_that_section_only():
    h = hull()
    h.sections[Section.FORE].armor = 0
    h.apply(Section.FORE, Damage(kinetic=20))
    hurt = {m.section for m in h.modules if m.hp < m.max_hp}
    assert hurt == {Section.FORE}


def test_breach_takes_modules_and_overflows_into_keel():
    h = hull()
    fore = h.sections[Section.FORE]
    fore.armor = 0
    rep = h.apply(Section.FORE, Damage(kinetic=200))
    assert fore.breached
    assert all(not m.online for m in h.in_section(Section.FORE))
    assert any(m.part == P.LASER for m in rep.lost) and rep.flags & C.DK_MODULE_LOST
    assert h.keel < h.max_keel


def test_bridge_loss_kills():
    h = hull()
    h.sections[Section.DORSAL].armor = 0
    rep = h.apply(Section.DORSAL, Damage(kinetic=500))
    assert rep.destroyed and h.dead and h.integrity == 0


@pytest.mark.parametrize("volatile", [True, False])
def test_cargo_hold_with_ammo_cooks_off(volatile):
    h = hull()
    h.volatile = volatile                    # the sim sets this while the hold has rockets
    stb = h.sections[Section.STARBOARD]
    hold = next(m for m in h.modules if m.part == P.CARGO_HOLD)
    hold.hp = 0.1
    stb.armor = 0
    s0 = stb.structure
    h.apply(Section.STARBOARD, Damage(kinetic=1))
    assert not hold.online
    assert (s0 - stb.structure > 1 + C.HOLD_BLAST * 0.5) == volatile


def test_integrity_tracks_structure_and_repair():
    h = hull()
    assert h.integrity == 1.0
    h.sections[Section.AFT].armor = 0
    h.apply(Section.AFT, Damage(kinetic=20))
    assert 0 < h.integrity < 1
    h.repair_all()
    assert h.integrity == 1.0 and all(m.online for m in h.modules)


def test_rocket_vs_laser_time_to_kill_band():
    """Balance guard: a Patrol dies to roughly 6-12 rockets in one section,
    and a single rocket never kills a fresh ship."""
    from expance_server.sim import ROCKET_DAMAGE
    h = hull()
    h.apply(Section.PORT, ROCKET_DAMAGE)
    assert not h.dead
    n = 1
    while not h.dead and n < 30:
        h.apply(Section.PORT, ROCKET_DAMAGE)
        n += 1
    assert 4 <= n <= 14


def _core(section=Section.VENTRAL):
    rows = [list(r) for r in SH.TEMPLATES[3].design.slots]
    rows[section][0] = int(P.ANTIMATTER_CORE)
    return Hull(SH.Design(SH.TEMPLATES[3].design.frame, tuple(map(tuple, rows))), random.Random(1))


def test_an_antimatter_core_explodes_into_its_neighbours_once():
    h = _core()
    core = h.by_part[P.ANTIMATTER_CORE][0]
    rep = C.HitReport(int(Section.VENTRAL), 0)
    h._hurt_module(core, core.hp - 1.0, rep)
    assert not rep.structure                                       # (damaged, it holds)
    h._hurt_module(core, 5.0, rep)
    assert core in rep.lost and h.sections[Section.VENTRAL].structure < 0.3 * h.frame.structure
    for s in SH.adjacent(Section.VENTRAL):
        assert h.sections[s].structure < h.frame.structure or h.sections[s].armor < h.sections[s].max_armor
    assert h.sections[Section.DORSAL].structure == h.frame.structure   # not through to the other side
    was = [x.structure for x in h.sections]
    h._hurt_module(core, 5.0, rep)
    assert [x.structure for x in h.sections] == was


def test_a_merciful_shot_spares_the_bridge_from_the_core_too():
    h = _core(Section.DORSAL)
    if not any(m.part == P.BRIDGE for m in h.modules):
        rows = [list(r) for r in h.design.slots]
        rows[Section.DORSAL] = [int(P.ANTIMATTER_CORE), int(P.BRIDGE)]
        h = Hull(SH.Design(h.design.frame, tuple(map(tuple, rows))), random.Random(1))
    bridge, core = h.by_part[P.BRIDGE][0], h.by_part[P.ANTIMATTER_CORE][0]
    h.sections[Section.DORSAL].structure = h.sections[Section.DORSAL].max_structure = 500.0
    h._hurt_module(core, core.hp, C.HitReport(int(Section.DORSAL), 0), spare=True)
    assert not core.alive and bridge.hp == bridge.max_hp


# ---- which side a round hits: the one it came from, however fast the ship flies
SIDES = {"right": (3, (0.0, 1.0, 0.0)), "left": (2, (0.0, -1.0, 0.0)), "front": (0, (1.0, 0.0, 0.0)),
         "behind": (1, (-1.0, 0.0, 0.0)), "above": (4, (0.0, 0.0, 1.0))}


@pytest.mark.parametrize("item", ["ROCKET", "TORPEDO", "DART"])
@pytest.mark.parametrize("speed", [0.0, 200.0, 600.0])
@pytest.mark.parametrize("side", list(SIDES))
def test_a_round_hits_the_side_it_came_from(item, speed, side):
    from expance_server import ships as SH
    from expance_server import sim as S
    from expance_server import vec as V
    from expance_server.combat import section_hit
    from expance_server.protocol import ContactKind
    from tests.test_shields import all_round, ship
    section, way = SIDES[side]
    sim, pid, s, _ = ship(all_round())
    mun = SH.MUNITIONS[SH.ItemId[item]]
    struck = []
    sim.damage = lambda t, frm, *a, **k: struck.append(section_hit(s.frame.to_body(V.norm(frm)))) if t is s else None
    s.vel = V.mul(s.frame.fwd, speed)
    out = s.frame.to_world(way)
    # flying with the ship, as a round fired from alongside does, and closing
    r = S.Rocket(sim._alloc_id(), 0, ContactKind.HOSTILE, s.sx, s.sy, V.add(s.pos, V.mul(out, 600.0)),
                 V.sub(s.vel, V.mul(out, mun.max_speed)), s.vel, s.id, spec=mun)
    sim.rockets[r.id] = r
    for _ in range(int(6 / sim.dt)):
        s.pos = V.add(s.pos, V.mul(s.vel, sim.dt))       # (ships move before rounds do)
        sim._step_rockets()
        if struck:
            break
    assert struck == [section]
