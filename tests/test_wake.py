"""Between the sectors and inside them: difficulty by place, what sensors know
(sensors.py), bodies adrift at the borders, and the Ghosts (wake.py)."""
import math

import pytest

from expance_server import galaxy as G
from expance_server import protocol as P
from expance_server import sensors as SE
from expance_server import ships as SH
from expance_server import sim as S
from expance_server import tech as T
from expance_server import vec as V
from expance_server import void as VD
from expance_server import wake as WK
from expance_server.clock import ticks
from expance_server.galaxy import HOME, LS, MAX_RINGS, SECTOR_HALF, VOID, Galaxy, void_sector
from expance_server.protocol import BodyKind, Channel, Controls, System
from expance_server.ships import ItemId, PartId as Pt
from expance_server.store import PilotStore

SEED = 7470
WARDEN = SH.TEMPLATES[3].design
EAST = (HOME[0] + 1, HOME[1])
STRAYS = {n for n, _ in G.STRAY_KINDS}


def armed(part=Pt.BEAM_LASER, level=3):
    """A Warden with `part` aft where its radiator was."""
    slots = [list(r) for r in WARDEN.slots]
    slots[1][2] = part
    d = SH.Design(WARDEN.frame, tuple(map(tuple, slots)))
    for stat in SH.PARTS[part].tech.upgrades:
        d = d.with_level(1, 2, int(stat), level) if level else d
    return d


@pytest.fixture
def sim():
    return S.Sim(Galaxy(SEED, "alpha", rings=3), seed=3)


def pilot(sim, design=WARDEN, at=(-SECTOR_HALF + 200 * LS, 3e11, 0.0), sector=EAST, name="ann"):
    pid = sim.add_player(name, credits=100_000)
    s = sim.launch(pid, design)
    s.sx, s.sy = sector
    s.docked, s.pos, s.ref, s.vel, s.frame = None, at, -2, V.ZERO, V.Frame((1.0, 0.0, 0.0))
    sim.drain(pid)
    return s


def at_warp(sim, design=WARDEN, **kw):
    s = pilot(sim, design, **kw)
    assert sim._engage_warp(s)
    s.warp_set = 2.0
    return s


def said(sim, pid):
    return [m.text for m in sim.drain(pid) if isinstance(m, P.Msg)]


# ---- difficulty by place

def test_each_ring_and_the_way_in_are_a_step_up():
    edge, mid = (SECTOR_HALF, 0.0, 0.0), (5000 * LS, 0.0, 0.0)
    assert G.danger(*HOME, mid) == (1.0, 1.0)                 # home keeps its own order
    last = (1.0, 1.0)
    for r in range(1, MAX_RINGS + 1):
        at = [G.danger(HOME[0] + r, HOME[1], p) for p in (edge, mid, V.ZERO)]
        assert at[0] < at[1] < at[2] and at[0][1] < at[1][1] < at[2][1]
        assert at[0][0] > last[0] and at[0][1] > last[1]
        last = at[0]
    assert G.danger(HOME[0], HOME[1] - 2, mid)[0] >= 2 * G.danger(*HOME, mid)[0]


def test_what_hunts_in_a_void_is_as_strong_as_its_place(sim):
    def first(ring, r):
        a = pilot(sim, at=(r, 0.0, 0.0), sector=void_sector(SEED, ring), name=f"p{ring}{r}")
        key, v = (a.sx, a.sy), VD.Void()
        sim.voids._send(key, v, [a])
        shade = sim.ships[next(iter(v.ids))]
        v.wave = len(VD.WAVES)
        sim.voids._send(key, v, [a])
        boss = next(sim.ships[i] for i in v.ids if sim.ships[i].boss is not None)
        for i in v.ids:
            sim.discard(i)
        return shade, boss
    out, inner, far = first(1, 0.9 * SECTOR_HALF), first(1, 1000 * LS), first(3, 1000 * LS)
    for k in (0, 1):
        assert out[k].level < inner[k].level < far[k].level
        assert out[k].might < inner[k].might < far[k].might
    assert out[1].boss.bounty < far[1].boss.bounty
    # might is what its shots do
    a, b = pilot(sim, name="x"), pilot(sim, name="y")
    for s, by in ((a, out[0]), (b, far[0])):
        s.facets = {}
        sim.ships[by.id] = by
        by.might = 1.0 if s is a else 2.0
        sim.damage(s, (1.0, 0.0, 0.0), S.Damage(kinetic=20.0), by.id)
    lost = [sum(x.max_armor + x.max_structure - x.armor - x.structure for x in s.hull.sections)
            for s in (a, b)]
    assert lost[1] > 1.5 * lost[0] > 0


def test_garrisons_of_the_old_galaxy_follow_the_rule():
    g = Galaxy(SEED)
    for x in range(HOME[0] - 6, HOME[0] + 7):
        for y in range(HOME[1] - 6, HOME[1] + 7):
            for p in g.sector(x, y).garrisons:
                assert (p.level, p.might) == G.danger(x, y, p.pos)


# ---- what sensors know

def test_a_sector_is_unknown_until_entered(sim):
    s = pilot(sim, sector=HOME, at=(SECTOR_HALF - 5 * LS, 3e11, 0.0))
    st = sim.players[s.id]
    assert st.charted == {HOME}

    def scanned():
        s.scan_cd = 0
        sim.request_scan(s.id)
        return {(e.sx, e.sy) for m in sim.drain(s.id) if isinstance(m, P.LongScan) for e in m.entries}
    assert scanned() == {HOME}
    assert not sim.set_course(s.id, *EAST, 0)
    assert "not charted" in said(sim, s.id)[-1]
    assert sim.set_course(s.id, *EAST, 0xFF)                  # there and look
    sim._cancel_course(s)
    sim._engage_warp(s)
    while (s.sx, s.sy) == HOME:
        sim.step()
    assert st.charted == {HOME, EAST} and st.record_dirty
    assert scanned() == {HOME, EAST}
    s.sx = HOME[0] + 3                                        # known ones show from afar
    assert {HOME, EAST} < scanned()


def test_charts_are_saved(tmp_path):
    store = PilotStore(tmp_path / "p.json")
    store.put("ann", charted={HOME, EAST})
    assert PilotStore(tmp_path / "p.json").charted("ann") == {HOME, EAST}
    store.data["ann"]["charted"] = [[1, 2], [True, 3], "x", [5], [999, 1], None]
    assert store.charted("ann") == {(1, 2)}


def test_sensors_warn_of_hostiles_beyond_the_ship(sim):
    def told(design, sector):
        s = pilot(sim, design, sector=sector)
        SE.enter(sim, s)
        return SE.OUTMATCHED_TEXT in said(sim, s.id)
    void, quiet = void_sector(SEED, 1), next(c for c in G.ring_cells(1) if c != void_sector(SEED, 1))
    assert told(WARDEN, void) and not told(WARDEN, quiet) and not told(WARDEN, HOME)
    sim.voids.at[void] = VD.Void(quiet=sim.ticks + ticks(60))
    assert not told(WARDEN, void)                             # beaten: nothing there now
    levels = [SE.tech_level(d) for d in (SH.TEMPLATES[0].design, WARDEN, armed(), SH.VEX_CORONA_DESIGN)]
    assert levels == sorted(levels)
    assert len(SE.OUTMATCHED_TEXT) <= 80


# ---- adrift at the borders

def test_strays_lie_by_the_borders_and_are_rare():
    g = Galaxy(SEED, "alpha", rings=MAX_RINGS)
    kinds, borders = {}, 2 * 19 * 18
    for x in range(HOME[0] - MAX_RINGS, HOME[0] + MAX_RINGS + 1):
        for y in range(HOME[1] - MAX_RINGS, HOME[1] + MAX_RINGS + 1):
            info = g.sector(x, y)
            assert len(info.bodies) <= P.MAX_BODIES
            for i, b in enumerate(info.bodies):
                if b.name not in STRAYS:
                    continue
                kinds[b.name] = kinds.get(b.name, 0) + 1
                off = SECTOR_HALF - max(abs(b.pos[0]), abs(b.pos[1]))
                assert info.wells[i] < off <= G.BORDER        # its pull stops short of the border
                assert len(b.name) <= P.BODY_NAME_MAX
                step = (int(math.copysign(1, b.pos[0])), 0) if abs(b.pos[0]) > abs(b.pos[1]) \
                    else (0, int(math.copysign(1, b.pos[1])))
                assert g.valid(x + step[0], y + step[1])
    assert set(kinds) == STRAYS and kinds["Black hole"] == min(kinds.values())
    assert 0.12 < sum(kinds.values()) / borders < 0.28
    assert not any(b.name in STRAYS for b in Galaxy(SEED, "alpha").sector(*HOME).bodies)


def test_a_stray_can_be_flown_to_and_a_stray_hole_is_not_the_sectors_star(sim):
    big = S.Sim(Galaxy(SEED, "alpha", rings=MAX_RINGS), seed=1)
    cells = [c for r in range(1, MAX_RINGS + 1) for c in G.ring_cells(r)]
    seen = set()
    for c in cells:
        for i, b in enumerate(big.galaxy.sector(*c).bodies):
            if b.name in STRAYS - seen:
                seen.add(b.name)
                off = 1.02 if b.kind != BodyKind.BLACK_HOLE else 60.0
                away = b.radius + 40_000.0 if b.kind != BodyKind.BLACK_HOLE else 300 * LS
                s = pilot(big, at=V.add(b.pos, (away * off / off, 0.0, 0.0)), sector=c, name=b.name)
                assert big.set_course(s.id, *c, i) and big.view_msg(s.id).prims
                for _ in range(ticks(5)):
                    big.step()
                assert not s.destroyed
                if b.kind == BodyKind.BLACK_HOLE and not any(
                        x.pos == V.ZERO for x in big.galaxy.sector(*c).bodies):
                    big.set_course(s.id, *c, 0xFF)
                    assert s.course.stop == S.AP_STOP_POINT
    assert seen == STRAYS


# ---- Ghosts

def test_one_may_come_when_a_ship_crosses_at_warp(sim, monkeypatch):
    s = at_warp(sim)
    monkeypatch.setattr(WK, "CHANCE", 1.0)
    for _ in range(ticks(40)):
        sim.step()
        if s.id in sim.wakes.chases:
            break
    g = sim.wakes.chases[s.id].ghost
    assert g.name == WK.GHOST and g.warp and g.wake == s.id
    assert any("in your wake" in t for t in said(sim, s.id))
    # one roll a crossing; none deep in a sector, at sublight, or by the edge of the map
    for at, sector, warp in (((0.0, 3e11, 0.0), EAST, True),
                             ((-SECTOR_HALF + 200 * LS, 3e11, 0.0), EAST, False),
                             ((SECTOR_HALF - 200 * LS, 3e11, 0.0), (HOME[0] + 3, HOME[1]), True)):
        o = pilot(sim, at=at, sector=sector, name=f"o{at}{warp}")
        o.warp = warp
        for _ in range(60):
            sim.ticks += ticks(1)
            sim.wakes.step()
        assert o.id not in sim.wakes.chases and o.id not in sim.wakes.crossing
    monkeypatch.setattr(WK, "CHANCE", 0.0)
    o = at_warp(sim, name="unlucky")
    sim.wakes.step()
    monkeypatch.setattr(WK, "CHANCE", 1.0)
    for _ in range(60):
        sim.ticks += ticks(1)
        sim.wakes.step()
    assert o.id not in sim.wakes.chases


def test_it_stays_astern_however_the_ship_turns_and_across_the_border(sim):
    s = at_warp(sim)
    s.frame = V.Frame((-1.0, 0.0, 0.0))
    g = sim.wakes.haunt(s, 1)
    s.hull.repair_all()
    for k in range(ticks(70)):
        s.controls = int(Controls.YAW_LEFT) if k > ticks(55) else 0
        s.hull.repair_all()
        s.facets = {}
        sim.step()
        assert s.warp and g.id in sim.ships
        off = s.frame.to_body(sim.rel(s, g))
        assert off[0] < 0 and math.hypot(off[1], off[2]) < 0.75 * -off[0]
        assert V.dot(g.frame.fwd, V.norm(sim.rel(g, s))) > 0.999
        if k > ticks(15):
            assert sim.dist(s, g) < 3500
    assert (s.sx, s.sy) == HOME                               # (over the border together)
    assert sim.players[s.id].combat["hit_by"] > 0


def test_only_what_bears_aft_answers_it(sim):
    def shots(design, weapon):
        s = at_warp(sim, design, name=f"p{weapon}")
        s.weapon_sel = weapon
        g = sim.wakes.haunt(s, 1)
        assert s.target == g.id
        start = g.hull.integrity
        for _ in range(ticks(20)):
            s.hull.repair_all()
            s.capacitor = s.hull.stats.capacitor
            s.controls = int(Controls.FIRE)
            sim.step()
            if g.hull.dead:
                break
        n = sim.players[s.id].combat["shots"]
        s.controls = 0
        done = start - g.hull.integrity
        sim.wakes._forget(s.id)
        return n, done
    d = armed(level=0)
    aft = next(i for i, w in enumerate(sim._make_ship(9999, S.PLAYER, "t", *EAST, V.ZERO, d).weapons)
               if w.section == 1)
    n, hurt = shots(d, aft)
    assert n > 3 and hurt > 0.02
    n, hurt = shots(WARDEN, 0)
    assert n == 0 and hurt == 0
    # and alone at warp nothing fires at all
    s = at_warp(sim, d, name="alone")
    s.weapon_sel, s.controls = aft, int(Controls.FIRE)
    for _ in range(20):
        sim.step()
    assert not sim.players[s.id].combat["shots"] and not sim.bolts


def test_locking_it_at_warp_keeps_the_ship_at_warp(sim):
    s = at_warp(sim)
    g = sim.wakes.haunt(s, 1)
    for how in ({"follow": True}, {"intercept": True}):
        s.target = 0
        assert sim.set_target(s.id, g.id, **how)
        assert s.target == g.id and s.warp and s.course is None
    assert "right behind you" in said(sim, s.id)[-1]


def test_nobody_else_is_in_the_field(sim):
    s, o = at_warp(sim, armed()), at_warp(sim, name="bob")
    o.pos = V.add(s.pos, (-1500.0, 0.0, 0.0))
    g = sim.wakes.haunt(s, 1)
    assert WK.linked(s, g) and WK.linked(g, s) and not WK.linked(s, o) and not WK.linked(g, o)
    assert WK.silent(sim, o) and not WK.silent(sim, s)
    assert WK.field_of(sim, s) == WK.field_of(sim, g) == s.id and WK.field_of(sim, o) == 0


def test_a_round_from_an_aft_launcher_finds_it(sim):
    s = at_warp(sim, armed(Pt.ROCKET_POD, 0))
    g = sim.wakes.haunt(s, 1)
    g.offset = (-1800.0, 0.0, 0.0)
    s.target = g.id
    sim.step()
    w = next(w for w in s.weapons if w.section == 1)
    assert sim._fire(s, w)
    r = next(iter(sim.rockets.values()))
    assert r.wake == s.id and r.target == g.id and V.length(r.vel) < 1e4
    before = g.hull.integrity
    for _ in range(ticks(10)):
        sim.step()
        assert all(sim.dist(s, x) < 5000 for x in sim.rockets.values())
        assert sim.view_msg(s.id).prims
    assert g.hull.integrity < before


def test_dropping_out_loses_it_for_a_while(sim):
    s = at_warp(sim)
    g = sim.wakes.haunt(s, 1)
    g.hull.sections[0].structure *= 0.5
    sim.step()
    sim._drop_warp(s, P.WarpDrop.PILOT)
    sim.step()
    assert g.id not in sim.ships and "shot past" in said(sim, s.id)[-1]
    assert not s.target
    assert sim._engage_warp(s)                                # on again too soon
    for _ in range(ticks(10)):
        sim.step()
    assert sim.ships.get(g.id) is g and g.wake == s.id and g.hull.integrity < 1.0
    sim._drop_warp(s, P.WarpDrop.PILOT)
    for _ in range(3):
        sim.step()
    sim.ticks += WK.BACK_TICKS
    for _ in range(ticks(2)):
        sim.step()
    assert s.id not in sim.wakes.chases


def test_shot_out_of_warp_it_comes_out_too(sim):
    s = at_warp(sim)
    g = sim.wakes.haunt(s, 1)
    for m in s.hull.modules:
        if m.part == Pt.FUSION_DRIVE:
            m.hp = 0.0
    for _ in range(3):
        sim.step()
    assert not s.warp and not g.warp and g.wake == 0 and sim.ships[g.id] is g
    assert "came out of warp with you" in said(sim, s.id)[-1]
    for _ in range(ticks(20)):
        s.hull.sections[0].structure = s.hull.sections[0].max_structure
        sim.step()
    assert g.target == s.id and g.speed < 1e6                 # an ordinary fight from here
    sim._destroy(g, s.id)
    for _ in range(ticks(2)):
        sim.step()
    assert s.id not in sim.wakes.chases


def test_a_fast_ship_or_a_crippled_ghost_ends_the_chase(sim):
    s = at_warp(sim)
    g = sim.wakes.haunt(s, 1)
    g.warp_top = 1.5
    sim.step()
    assert s.id not in sim.wakes.chases and g.id not in sim.ships and s.warp
    assert "too fast" in said(sim, s.id)[-1]
    g = sim.wakes.haunt(s, 1)
    for m in g.hull.modules:
        if m.part == Pt.WARP_DRIVE:
            m.hp = 0.0
    sim.step()
    assert s.id not in sim.wakes.chases and "drops out" in said(sim, s.id)[-1]


def driven(part, n):
    """A Warden with n of a warp drive, each upgraded as far as it goes."""
    d = SH.Design(WARDEN.frame, WARDEN.slots[:1] + ((part,) * n + (0,) * (3 - n),) + WARDEN.slots[2:])
    for slot in range(n):
        d = d.with_level(1, slot, int(T.StatId.WARP), T.max_level(T.StatId.WARP))
    return d


def test_it_keeps_up_with_drives_fit_for_the_trip(sim):
    assert WK.TOP_WARP[0] == 12.0 and WK.TOP_WARP[1] > 0
    fast = driven(Pt.SLIPSTREAM, 1)                           # one of each; and as many stock ones as fit
    for d in (fast, driven(Pt.CORONA_DRIVE, 1), driven(Pt.ADVANCED_DRIVE, 1), driven(Pt.WARP_DRIVE, 3)):
        assert SH.derive(d).warp < WK.TOP_WARP[0]
    s = at_warp(sim, fast, at=(-0.5 * SECTOR_HALF, 3e11, 0.0))
    s.warp_set = 8.0
    g = sim.wakes.haunt(s, 1)
    assert g.warp_top == 12.0
    for _ in range(ticks(15)):
        s.hull.repair_all()
        s.capacitor = s.hull.stats.capacitor
        sim.step()
    assert s.warp and sim._warp_effective(s) > 7.5 and g.wake == s.id and sim.dist(s, g) < 3500
    sim.wakes._forget(s.id)
    assert sim.wakes.haunt(s, 3).warp_top > 12.0


@pytest.mark.parametrize("warp", [2.0, 8.7, 11.7])
def test_no_ship_is_too_fast_to_meet_one(sim, monkeypatch, warp):
    """At warp 11.7 the space between sectors goes by between two looks."""
    rolls, start, apart = [], *{2.0: (30, 0), 8.7: (900, 100), 11.7: (900, 700)}[warp]
    monkeypatch.setattr(WK, "CHANCE", 1.0)
    monkeypatch.setattr(sim.wakes, "haunt", lambda s, ring: rolls.append(ring))
    for k in range(5):                                        # (wherever in the second it crosses)
        s = pilot(sim, driven(Pt.SLIPSTREAM, 1), name=f"p{k}", sector=EAST,
                  at=(SECTOR_HALF - (start + apart * k) * LS, 3e11, 0.0))
        s.warp, s.warp_set = True, warp
        for _ in range(ticks(12)):
            s.hull.repair_all()
            s.capacitor, s.ratio = s.hull.stats.capacitor, 1.0
            sim.step()
        assert s.warp and rolls == [2]                        # once, and in the outer one's strength
        rolls.clear()
        sim.remove_player(s.id)


def test_leaving_warp_in_time_shakes_off_one_on_its_way(sim, monkeypatch):
    monkeypatch.setattr(WK, "CHANCE", 1.0)
    s = at_warp(sim)
    sim.wakes.step()
    assert s.id in sim.wakes.coming
    s.warp = False
    for _ in range(20):
        sim.ticks += ticks(1)
        sim.wakes.step()
    assert not sim.wakes.coming and not sim.wakes.crossing and s.id not in sim.wakes.chases


def test_the_ship_or_the_pilot_gone(sim):
    s = at_warp(sim)
    g = sim.wakes.haunt(s, 1)
    sim._destroy(s, g.id)
    for _ in range(ticks(2)):
        sim.step()
    assert not sim.wakes.chases and g.id not in sim.ships
    o = at_warp(sim, name="bob")
    g = sim.wakes.haunt(o, 1)
    sim.remove_player(o.id)
    for _ in range(ticks(2)):
        sim.step()
    assert not sim.wakes.chases and g.id not in sim.ships


def test_ghosts_grow_with_the_ring(sim):
    s = at_warp(sim)
    levels = []
    for ring in (1, 2, 3):
        g = sim.wakes.haunt(s, ring)
        levels.append((g.level, g.might, g.warp_top))
        sim.wakes._forget(s.id)
    assert levels == sorted(levels) and len(set(levels)) == 3
    assert SH.derive(SH.GHOST_DESIGN).warp >= 1.0
