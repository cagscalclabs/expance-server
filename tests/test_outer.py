"""Beyond the solar system: how the map grows (growth.py), void space and its
hunters (void.py), the cloak (cloak.py) and temporal charges (temporal.py)."""
import json
import math

import pytest

from expance_server import actions as A
from expance_server import cloak as CL
from expance_server import protocol as P
from expance_server import ships as SH
from expance_server import sim as S
from expance_server import tech as T
from expance_server import temporal as TM
from expance_server import vec as V
from expance_server import void as VD
from expance_server import webmap as WM
from expance_server import workshop as WS
from expance_server.clock import ticks
from expance_server.galaxy import HOME, MAX_RINGS, VOID, Galaxy, ring_cells, void_sector
from expance_server.growth import DAY, World, parse_schedule
from expance_server.protocol import Action, BodyKind, Channel
from expance_server.ships import ItemId, PartId as Pt

SEED = 7470
WARDEN = SH.TEMPLATES[3].design


def with_part(d, part, stat=None, level=0, sec=None):
    """d with `part` where its armor (or cargo hold) was, upgraded."""
    for s, row in enumerate(d.slots):
        for i, p in enumerate(row):
            if p in (Pt.ARMOR, Pt.CARGO_HOLD) and sec in (None, s):
                slots = [list(r) for r in d.slots]
                slots[s][i] = part
                d = SH.Design(d.frame, tuple(map(tuple, slots)), d.alloys, d.hull_alloy, d.extra, d.mods)
                return d.with_level(s, i, stat, level) if level else d
    raise AssertionError("no room")


CLOAKED = with_part(WARDEN, Pt.CLOAK)


@pytest.fixture
def sim():
    return S.Sim(Galaxy(SEED, "alpha", rings=1), seed=3)


def pilot(sim, name, design=WARDEN, at=(0.0, 0.0, 0.0), sector=None):
    pid = sim.add_player(name, credits=100_000)
    s = sim.launch(pid, design)
    s.sx, s.sy = sector or void_sector(SEED, 1)
    s.docked, s.pos, s.ref, s.vel = None, V.add((3.0e11, 3.0e11, 0.0), at), -2, V.ZERO
    sim.drain(pid)
    return s


def run(sim, seconds):
    for _ in range(int(seconds * P.TICK_RATE)):
        sim.step()


def texts(sim, s):
    return [m.text for m in sim.drain(s.id) if isinstance(m, P.Msg)]


# ---- the map grows

def test_the_map_grows_by_rings():
    one, three = Galaxy(SEED, "alpha"), Galaxy(SEED, "alpha", rings=1)
    assert not one.valid(HOME[0] + 1, HOME[1])
    assert three.valid(HOME[0] + 1, HOME[1] - 1) and not three.valid(HOME[0] + 2, HOME[1])
    n = len(one.sector(*HOME).bodies)                        # (its borders may have strays now)
    assert three.sector(*HOME).bodies[:n] == one.sector(*HOME).bodies


@pytest.mark.parametrize("seed", [SEED, 1, 0xFFFFFFFF])
def test_what_a_ring_holds(seed):
    g = Galaxy(SEED, "alpha", rings=MAX_RINGS, seeds=(seed,) * MAX_RINGS)
    bare = other = 0
    for r in range(1, MAX_RINGS + 1):
        cells = ring_cells(r)
        assert len(set(cells)) == 8 * r
        assert all(max(abs(x - HOME[0]), abs(y - HOME[1])) == r for x, y in cells)
        infos = [g.sector(*c) for c in cells]
        assert [(i.sx, i.sy) for i in infos if i.env == VOID] == [void_sector(seed, r)]
        assert all(not i.garrisons for i in infos if i.env)      # (Vex are in ordinary systems only)
        void = g.sector(*void_sector(seed, r))
        assert not void.stations() and not void.count(BodyKind.STAR) and len(void.bodies) >= 3
        # a Waypoint in every four sectors in a row, and nowhere else
        assert all(sum(len(i.stations()) for i in infos[k:k + 4]) == 1 for k in range(0, 8 * r, 4))
        rest = [i for i in infos if i.env != VOID and not i.stations()]
        bare, other = bare + sum(not i.bodies for i in rest), other + len(rest)
        for c in cells:
            assert g.nearest_station(*c)
    assert 0.16 < bare / other < 0.4


def test_each_ring_is_dealt_its_own_hand():
    a = Galaxy(SEED, "alpha", rings=2, seeds=(1, 2))
    b = Galaxy(SEED, "alpha", rings=2, seeds=(1, 3))
    assert all(a.sector(*c) == b.sector(*c) for c in ring_cells(1))
    assert any(a.sector(*c) != b.sector(*c) for c in ring_cells(2))


def test_rings_open_as_the_map_ages_only_at_a_start(tmp_path):
    path, now = str(tmp_path / "world.json"), [1000.0]

    def start(day, schedule=(7.0, 30.0)):
        now[0] = 1000.0 + day * DAY
        return World(path, schedule, clock=lambda: now[0])
    assert start(0).rings == 0 and start(6.9).rings == 0
    w = start(7)
    assert w.rings == 1 and w.opened and w.due_at() == 1000.0 + 30 * DAY
    first = w.seeds
    w = start(29)
    assert w.rings == 1 and not w.opened
    assert w.ask() and w.rings == 1                          # an admin's: early
    w = start(29.1, ())
    assert w.rings == 2 and w.seeds[:1] == first and len(w.seeds) == 2
    assert start(31).rings == 2                              # so not again when it was due
    assert start(59).rings == 2
    assert [start(60).age_at(r) for r in range(1, 10)] == [7, 30, 60, 90, 120, 150, 180, 210, 240]
    assert start(61).rings == 3
    w = start(151)                                           # after a long time off: all that are due
    assert w.rings == 6 and len(set(w.seeds)) == 6
    assert start(239).rings == MAX_RINGS - 1
    assert start(240).rings == MAX_RINGS and start(9001).due_at() is None
    assert json.loads((tmp_path / "world.json").read_text())["born"] == 1000.0


def test_the_growth_setting():
    assert parse_schedule("7, 30") == (7.0, 30.0) and parse_schedule("off") == ()
    for bad in ("x", "0", "-3", "30,7", "7,7", "nan"):
        with pytest.raises(ValueError):
            parse_schedule(bad)


def test_an_empty_sector_is_flown_scanned_and_drawn_like_any_other(sim):
    sim = S.Sim(Galaxy(SEED, "alpha", rings=3), seed=3)
    where = next(c for r in (1, 2, 3) for c in ring_cells(r) if not sim.galaxy.sector(*c).bodies)
    a = pilot(sim, "ann", sector=where)
    b = pilot(sim, "bob", at=(2000.0, 0.0, 0.0), sector=where)
    assert not sim.sector_msg(a.id).bodies
    P.decode(*next(iter(P.FrameDecoder().feed(P.encode(sim.sector_msg(a.id))))))
    sim._view_msg(a.id, 1)
    WM.snapshot(sim, "alpha", 0.0)
    sim.request_scan(a.id)
    sim.set_course(a.id, *where, 0xFF)
    a.target = b.id
    run(sim, 20)
    assert not a.destroyed and V.length(a.vel) > 0
    sim._destroy(a, b.id)
    run(sim, 5)                                              # back at the nearest Waypoint
    assert sim.galaxy.sector(sim.ships[a.id].sx, sim.ships[a.id].sy).stations()


def test_pilots_hear_that_the_map_has_grown(tmp_path):
    from tests.test_session import Client
    from tests.test_session import run as serve
    (tmp_path / "world.json").write_text(json.dumps({"rings": 0, "born": 0, "asked": 1}))

    async def t(server, port):
        c = await Client.connect(port)
        await c.join("Kai")
        d = SH.TEMPLATES[0].design
        c.send(P.DesignMsg(1, P.WireDesign(int(d.frame), d.slots)))
        await c.until(lambda m: isinstance(m, P.Msg) and "grown to 3 x 3 sectors" in m.text)
    serve(t, data_dir=str(tmp_path), world="alpha")


# ---- the cloak

def test_a_cloaked_ship_is_nowhere_to_be_seen(sim):
    a = pilot(sim, "ann", CLOAKED)
    b = pilot(sim, "bob", at=(2000.0, 0.0, 0.0))
    assert a.id in {c.id for c in sim.contacts_msg(b.id).contacts}
    b.target = a.id
    sim.action(a.id, Action.CLOAK)
    assert a.cloaked and sim.status_msg(a.id).flags2 & P.StatusFlags2.CLOAKED
    run(sim, 1)
    assert b.target == 0 and "Lock lost" in " ".join(texts(sim, b))
    assert a.id not in {c.id for c in sim.contacts_msg(b.id).contacts}
    assert not sim.set_target(b.id, a.id)
    sim._cycle_target(b)
    assert b.target == 0
    b.frame = V.Frame(V.sub(a.pos, b.pos))
    assert not any(A.can_engage(sim, b, w, a) for w in b.weapons)
    assert all(s["name"] != "ann" for s in WM.snapshot(sim, "alpha", 0.0)["ships"])
    sim.action(a.id, Action.CLOAK)
    assert not a.cloaked and a.id in {c.id for c in sim.contacts_msg(b.id).contacts}


def test_the_view_never_shows_it_even_to_sensors_that_have_it(sim, monkeypatch):
    a = pilot(sim, "ann", CLOAKED, at=(500.0, 0.0, 0.0))
    b = pilot(sim, "bob")
    drawn = []
    real = S.VW.draw_model
    monkeypatch.setattr(S.VW, "draw_model",
                        lambda *k, **kw: (drawn.append(kw.get("obj")), real(*k, **kw))[1])
    b.frame = V.Frame((1.0, 0.0, 0.0))
    sim._view_msg(b.id, 1)
    assert ("ship", a.id) in drawn
    drawn.clear()
    sim.action(a.id, Action.CLOAK)
    b.scans[a.id] = (sim.ticks + 1000, True)
    sim._view_msg(b.id, 2)
    assert ("ship", a.id) not in drawn
    assert a.id in {c.id for c in sim.contacts_msg(b.id).contacts}      # found: locked and shot at
    assert sim.set_target(b.id, a.id)


def test_firing_drops_it_and_it_comes_back(sim):
    a = pilot(sim, "ann", CLOAKED)
    b = pilot(sim, "bob", at=(1500.0, 0.0, 0.0))
    a.frame = V.Frame((1.0, 0.0, 0.0))
    sim.action(a.id, Action.CLOAK)
    a.target = b.id
    w = next(w for w in a.weapons if w.tech.energy_weapon)
    assert sim._fire(a, w) and not a.cloaked and a.cloak_on
    assert sim.status_msg(a.id).flags2 & P.StatusFlags2.CLOAK_WAIT
    run(sim, 5)
    assert not a.cloaked
    run(sim, 2)
    assert a.cloaked


def test_a_badly_damaged_device_will_not_cloak(sim):
    a = pilot(sim, "ann", CLOAKED)
    sim.action(a.id, Action.CLOAK)
    m = a.hull.by_part[Pt.CLOAK][0]
    m.hp = m.max_hp * 0.24
    run(sim, 0.2)
    assert not a.cloaked and not a.cloak_on
    sim.action(a.id, Action.CLOAK)
    assert not a.cloak_on and "too damaged" in " ".join(texts(sim, a))
    bare = pilot(sim, "bob")
    sim.action(bare.id, Action.CLOAK)
    assert not bare.cloak_on


def test_sensors_against_cloaks():
    plain, best, both = 1.0, 2.5, 5.0
    assert CL.odds(plain, 1.0) == 0.0                        # a low-level sensor: never
    assert 0.2 < CL.odds(best, 2.0) < 0.6                    # a good one: sometimes
    assert 0.7 < CL.odds(both, 2.0) <= CL.ODDS_MAX           # the best: mostly
    assert CL.odds(both, 4.0) < CL.odds(both, 1.0)           # and each cloak level helps


def test_checks_come_round_and_a_found_ship_shows_until_the_next(sim):
    quiet = next((x, y) for x in range(HOME[0] - 1, HOME[0] + 2) for y in range(HOME[1] - 1, HOME[1] + 2)
                 if (x, y) not in (HOME, void_sector(SEED, 1)))
    a = pilot(sim, "ann", CLOAKED, sector=quiet)
    d = with_part(with_part(WARDEN, Pt.SENSOR, T.StatId.RANGE, 3), Pt.SENSOR, T.StatId.RANGE, 3)
    b = pilot(sim, "bob", d, at=(3000.0, 0.0, 0.0), sector=quiet)
    assert CL.sensor_strength(b) == pytest.approx(5.0)
    sim.action(a.id, Action.CLOAK)
    seen = []
    for _ in range(60):
        run(sim, CL.CHECK_TICKS / P.TICK_RATE)
        a.capacitor = a.hull.stats.capacitor
        seen.append(CL.sees(b, a))
    p = CL.odds(5.0, 1.0)
    assert abs(sum(seen) / 60 - p) < 0.2 and False in seen


def test_cloak_levels_cost_stealth_points(sim):
    a = pilot(sim, "ann", CLOAKED)
    st = sim.players[a.id]
    a.docked = 0
    sec, slot = next((s, i) for s, i, p in a.design.parts() if p.id == Pt.CLOAK)
    assert WS._upgrade(sim, a, st, sec, slot, T.StatId.CLOAK) == "Needs a stealth point."
    st.points["stealth"], cr = 2, st.credits
    got = WS.part_msg(sim, a.id, WS.OP_UPGRADE, sec, slot, T.StatId.CLOAK)
    assert st.points["stealth"] == 1 and st.credits == cr
    assert got.upgrades[0].cost == P.COST_POINTS | 1
    WS.stop(sim, a, st)
    assert st.points["stealth"] == 2 and st.credits == cr


# ---- void space

def test_readings_fail_in_void_space_only(sim):
    a, b = pilot(sim, "ann"), pilot(sim, "bob", at=(2000.0, 0.0, 0.0))
    hulls, names = [], []
    for k in range(200):
        sim.ticks += VD.ERR_TICKS
        hulls.append(next(c.hull for c in sim.contacts_msg(a.id).contacts if c.id == b.id))
        names += [x.name for x in sim.sector_msg(a.id).bodies]
    assert 0.2 < hulls.count(P.HULL_ERR) / 200 < 0.5 and 100 in hulls
    assert "ERR" in names and any(n != "ERR" for n in names)
    c = pilot(sim, "cat", sector=HOME)
    assert not any(VD.garbled(sim, c, k) for k in range(100))
    sim.players[c.id].charted.add(void_sector(SEED, 1))
    sim.request_scan(c.id)
    scan = next(m for m in sim.drain(c.id) if isinstance(m, P.LongScan))
    assert {(e.sx, e.sy) for e in scan.entries if e.hostiles == P.SCAN_ERR} == {void_sector(SEED, 1)}


def test_the_hunt_wave_by_wave_then_the_umbra(sim):
    a = pilot(sim, "ann")
    key = (a.sx, a.sy)
    st = sim.players[a.id]
    sizes = []
    for wave in range(5):
        for _ in range(60):
            a.hull.repair_all()
            a.shield = a.hull.stats.shields
            sim.ticks += ticks(1)
            sim.voids.step()
            if sim.voids.at[key].ids:
                break
        ids = sim.voids.at[key].ids
        sizes.append(len(ids))
        ships = [sim.ships[i] for i in ids]
        assert all(o.cloaked and a.id in o.hostile for o in ships)
        assert all(4000 < sim.dist(a, o) < 10_000 for o in ships)
        assert (wave == 4) == any(o.boss is not None for o in ships)
        assert {o.name for o in ships if o.boss is None} == {VD.SHADE}
        for o in ships:
            sim._destroy(o, a.id)
        assert not any(o.kind == S.HOSTILE and o.clan == VD.SHADE for o in sim.ships.values())
    for (lo, hi), n in zip(VD.WAVES + ((6, 6),), sizes):
        assert lo <= n <= hi
    assert Pt.CLOAK in st.blueprints and st.points["stealth"] == VD.STEALTH_POINTS
    assert st.points["combat"] == S.HUNT_POINTS
    sim.ticks += ticks(1)
    sim.voids.step()
    assert sim.voids.at[key].quiet > sim.ticks
    sim._feat(a.id, f"void:{key[0]},{key[1]}")               # once for each void sector
    assert st.points["stealth"] == VD.STEALTH_POINTS


def test_the_slipstream_blueprint_only_drops_further_out(sim):
    for ring, drops in ((1, {Pt.CLOAK}), (2, {Pt.CLOAK, Pt.SLIPSTREAM}), (3, {Pt.CLOAK, Pt.SLIPSTREAM})):
        key = void_sector(SEED, ring)
        a = pilot(sim, f"far{ring}", sector=key)
        v = VD.Void(wave=len(VD.WAVES))
        sim.voids._send(key, v, [a])
        boss = next(sim.ships[i] for i in v.ids if sim.ships[i].boss is not None)
        assert set(boss.boss.drops) == drops
        sim._destroy(boss, a.id)
        assert sim.players[a.id].blueprints == drops


def test_shades_show_only_while_they_fire(sim):
    a = pilot(sim, "ann")
    o = sim.spawn_shade(a.sx, a.sy, V.ZERO)
    sim.voids._place(o, a)
    o.hostile.add(a.id)
    shown = fired = 0
    total = 60 * P.TICK_RATE
    for _ in range(total):
        a.hull.repair_all()
        a.hull.dead = False
        before = o.last_fire
        was = o.cloaked
        sim.step()
        shown += not o.cloaked
        fired += o.last_fire != before
        assert not (was and o.cloaked and o.last_fire != before)
        if o.cloaked:
            assert o.id not in {c.id for c in sim.contacts_msg(a.id).contacts}
    assert fired and 0 < shown < total * 0.85


def test_an_empty_void_starts_over(sim):
    a = pilot(sim, "ann")
    key = (a.sx, a.sy)
    for _ in range(30):
        sim.ticks += ticks(1)
        sim.voids.step()
    assert sim.voids.at[key].ids
    a.warp = True
    sim.ticks += VD.RESET_TICKS
    sim.voids.step()
    assert key not in sim.voids.at and not any(o.clan == VD.SHADE for o in sim.ships.values())


# ---- temporal charges

def blast(sim, s, by=0):
    s.shield = 0
    for x in s.hull.sections:
        x.armor = 0
    return A.hit_temporal(sim, s, s.frame.fwd, SH.MUNITIONS[ItemId.TEMPORAL], 0.15, by, "tube")


def test_time_slips_an_upgrade_back_three_times_a_fight(sim, monkeypatch):
    monkeypatch.setattr(TM, "REVERT_CHANCE", 1.0)
    monkeypatch.setattr(TM, "SHIFT_CHANCE", 0.0)
    d = WARDEN.with_level(0, 0, T.StatId.DAMAGE, 3).with_level(0, 1, T.StatId.RELOAD, 3)
    a = pilot(sim, "ann", d)
    foe = sim.spawn_vex(a.sx, a.sy, a.pos)
    for _ in range(6):
        a.hull.repair_all()
        blast(sim, a, foe.id)
    assert sum(m[3] for m in a.design.mods or ()) == 6 - TM.REVERT_MAX
    assert sim.players[a.id].design_dirty and a.hull.design is a.design
    assert sum("Time slips" in t for t in texts(sim, a)) == 3
    sim.end_fight(a.id, "quiet")
    a.hull.repair_all()
    blast(sim, a, foe.id)
    assert sum(m[3] for m in a.design.mods or ()) == 2


def test_a_hit_the_shields_stop_leaves_the_modules_their_time(sim, monkeypatch):
    monkeypatch.setattr(TM, "REVERT_CHANCE", 1.0)
    a = pilot(sim, "ann", WARDEN.with_level(0, 0, T.StatId.DAMAGE, 3))
    foe = sim.spawn_vex(a.sx, a.sy, a.pos)
    sec = next(iter(a.facets))
    a.facets[sec] = 10_000.0
    A.hit_temporal(sim, a, a.frame.to_world(A.SECTION_AXES[sec]), SH.MUNITIONS[ItemId.TEMPORAL],
                   0.1, foe.id, "tube")
    assert a.design.mods[0][3] == 3


def test_a_struck_ship_may_turn_up_elsewhere(sim, monkeypatch):
    monkeypatch.setattr(TM, "SHIFT_CHANCE", 1.0)
    a = pilot(sim, "ann")
    was = a.pos
    blast(sim, a)
    assert TM.SHIFT_R[0] - 1 <= V.dist(was, a.pos) <= TM.SHIFT_R[1] + 1
    assert any(t.startswith("Displaced") for t in texts(sim, a))


def test_a_base_turns_back_time_only_under_attack(sim, monkeypatch):
    monkeypatch.setattr(TM, "REWIND_CHANCE", 1.0)
    o = sim.spawn_vex(*HOME, V.ZERO)
    o.hull.keel = 1.0
    for _ in range(TM.REWIND_TICKS + 1):
        sim.ticks += 1
        assert not TM.step_base(sim, o)
    o.last_hit = sim.ticks
    healed = 0
    for _ in range(TM.REWIND_TICKS):
        sim.ticks += 1
        healed += TM.step_base(sim, o)
    assert healed == 1 and o.hull.keel == pytest.approx(1.0 + 0.1 * o.hull.max_keel)


def test_temporal_charges_are_heavy_and_not_for_sale():
    t, heavy = SH.ITEMS[ItemId.TEMPORAL], SH.ITEMS[ItemId.HEAVY_TORPEDO]
    assert not t.stocked and heavy.mass_kg < t.mass_kg < 1676
    assert SH.PARTS[Pt.CLOAK].mass == 12 and Pt.CLOAK in SH.BLUEPRINTS
    assert math.isclose(SH.PARTS[Pt.CLOAK].tech.draw, -SH.PARTS[Pt.CLOAK].power)


# ---- a battle film of cloaked ships

def test_films_leave_cloaked_ships_out_and_bring_them_back(tmp_path):
    from expance_server import battlefilm as BF
    from expance_server import battles as B
    done = []
    sim = S.Sim(Galaxy(SEED, "alpha", rings=1), seed=4)
    quiet = next((x, y) for x in range(HOME[0] - 1, HOME[0] + 2) for y in range(HOME[1] - 1, HOME[1] + 2)
                 if (x, y) not in (HOME, void_sector(SEED, 1)))
    a = pilot(sim, "ann", CLOAKED, sector=quiet)
    foe = sim.spawn_vex(a.sx, a.sy, V.add(a.pos, (2000.0, 0.0, 0.0)))
    foe.hostile.add(a.id)
    a.frame = V.Frame((1.0, 0.0, 0.0))
    rec = B.Recorder(tmp_path, done.append, "alpha", clock=lambda: 1_800_000_000)
    hidden = 0
    for i in range(ticks(60)):
        a.hull.repair_all()
        a.capacitor = a.hull.stats.capacitor
        if foe.id in sim.ships:
            foe.hull.repair_all()
            if i % ticks(12) == 0:
                foe.pos, foe.vel = V.add(a.pos, V.mul(a.frame.fwd, 1500.0)), a.vel
                foe.hostile.add(a.id)
                sim.set_target(a.id, foe.id, follow=True)
                sim.action(a.id, Action.FIRE_AT_WILL)
            if i % ticks(12) == ticks(2) and not a.cloak_on:
                sim.action(a.id, Action.CLOAK)
        if i == ticks(48):
            sim.discard(foe.id)
        sim.step()
        sim.drain(a.id)
        hidden += a.cloaked
        rec.observe(sim)
    while not rec.offers and sim.ticks < ticks(200):
        sim.step()
        rec.observe(sim)
    assert hidden > ticks(5) and rec.keep(a.id, sim.ticks).startswith("Filming")
    film = BF.load(str(done[0]))
    shown = [BF.sample_track(film.tracks[a.id], float(k)) is not None for k in range(film.n)]
    assert True in shown and False in shown
    first_gap = shown.index(False, shown.index(True))
    assert True in shown[first_gap:]                         # it comes back
    eye, look, _ = BF.plan(film, 10)
    assert all(math.isfinite(x) for row in (*eye, *look) for x in row)
