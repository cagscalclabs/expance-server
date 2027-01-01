"""The end of the map: the Relic (relic.py), the QI Drive (qi.py) and the
Time-shifters' invasion (endgame.py)."""
import json
import math

import pytest

from expance_server import endgame as EG
from expance_server import fleet as FL
from expance_server import galaxy as G
from expance_server import protocol as P
from expance_server import qi as QI
from expance_server import relic as RE
from expance_server import ships as SH
from expance_server import sim as S
from expance_server import stations as SN
from expance_server import vec as V
from expance_server.combat import Damage
from expance_server.galaxy import FINAL_RING, HOME, LS, MAX_RINGS, Galaxy, ring_of
from expance_server.news import News
from expance_server.protocol import Action, BodyKind
from expance_server.ships import ItemId, PartId as Pt
from expance_server.tech import StatId

from tests.test_outer import WARDEN, pilot, run, with_part
from tests.test_sim import texts

SEED = 7470
OUT = (HOME[0] + 7, HOME[1])


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def world(tmp_path=None, clock=None, seed=3):
    """A map of all nine rings, saved in tmp_path like a server's."""
    clock = clock or Clock()
    at = (lambda n: str(tmp_path / n)) if tmp_path is not None else (lambda n: None)
    end = EG.Endgame(at("endgame.json"), clock)
    sim = S.Sim(Galaxy(SEED, "alpha", rings=MAX_RINGS, final=end.final()), seed=seed,
                stations=SN.StationBook(at("stations.json"), clock),
                news=News(at("news.json"), clock), endgame=end)
    sim.clock = clock
    return sim


@pytest.fixture
def sim():
    return world()


def opened(sim):
    sim.endgame.start("Ann")
    sim.clock.t += EG.COUNTDOWN
    run(sim, 1.2)
    assert sim.endgame.phase == EG.OPEN
    return sim


def home_station(sim, owner="Ann", at=OUT, guns=3):
    st = sim.book.found("Haven", owner, *at, (3.0e12, 0.0, 0.0))
    st.done_at = sim.book.now()
    st.slots = 12
    st.modules = [[int(Pt.FUSION_REACTOR), {}], [int(Pt.SHIELD), {}]] + [[int(Pt.LASER), {}] for _ in range(guns)]
    SN.spawn(sim, st)
    run(sim, 1.1)
    return st


# ---- the map
@pytest.mark.parametrize("seed", range(12))
def test_ring_nine_has_one_relic_and_ring_ten_five_bases(seed):
    plan = G.ring_plan(seed, MAX_RINGS)
    kinds = list(plan.values())
    assert kinds.count(G.RELIC) == 1 and kinds.count(G.VOID) == 1 and kinds.count(G.WAYPOINT) == 18
    assert G.RELIC not in G.ring_plan(seed, MAX_RINGS - 1).values()
    last = list(G.ring_plan(seed, FINAL_RING).values())
    assert last.count(G.SHIFTED) == 5 and len(last) == 80
    assert not {G.VOID, G.WAYPOINT, G.RELIC} & set(last)


def test_the_relic_is_a_world_of_its_own(sim):
    at = G.relic_sector(SEED)
    info = sim.galaxy.sector(*at)
    relic = next(b for b in info.bodies if b.name == "Relic")
    assert info.env == G.RELIC and relic.look == "relic" and relic.kind == BodyKind.PLANET
    assert not info.stations() and not info.garrisons
    from expance_server import defaults as D
    assert D.planet(5, "relic").name.startswith("planet:relic")


def test_the_last_ring_opens_under_a_running_game_and_changes_nothing_else():
    g = Galaxy(SEED, "alpha", rings=MAX_RINGS)
    before = {c: g.sector(*c) for c in G.ring_cells(MAX_RINGS)}
    edge = (HOME[0] + FINAL_RING, HOME[1])
    assert not g.valid(*edge)
    assert g.open_final(99) and g.valid(*edge) and not g.valid(edge[0] + 1, edge[1])
    assert not g.open_final(100) and g.final == 99
    again = Galaxy(SEED, "alpha", rings=MAX_RINGS, final=99)
    assert again.sector(*edge) == g.sector(*edge)
    assert {c: again.sector(*c) for c in before} == before
    assert not Galaxy(SEED, "alpha", rings=MAX_RINGS - 1).open_final(1)      # only a full map has it


def test_bases_stand_clear_of_everything():
    for seed in range(20):
        g = Galaxy(SEED, "alpha", rings=MAX_RINGS, final=seed)
        for c in G.base_sectors(seed):
            info = g.sector(*c)
            at = G.base_place(seed, info)
            assert info.env == G.SHIFTED
            for b in info.bodies:
                assert V.dist(at, b.pos) > 500 * LS + (b.radius if b.kind != BodyKind.NEBULA else 0)


# ---- the Relic
def at_relic(sim, name="Ann", off=6000.0, design=WARDEN):
    c = G.relic_sector(SEED)
    info = sim.galaxy.sector(*c)
    i = next(i for i, b in enumerate(info.bodies) if b.name == "Relic")
    s = pilot(sim, name, design, sector=c)
    s.pos = V.add(sim.body_arrival(info, i), (off, 0.0, 0.0))
    sim.activate_around(*c)
    return s


def custodian(sim):
    return sim.ships.get(sim.bosses.get(RE.KEY, 0))


def test_the_custodian_wakes_and_its_sentinels_feed_it(sim):
    s = at_relic(sim)
    s.hull.scale(1000.0)
    run(sim, 4)
    v = custodian(sim)
    assert v.name == RE.CUSTODIAN and s.id in v.hostile and v.might > 1
    guards = [sim.ships[i] for i in sim.endgame.relic.ids]
    assert len(guards) == RE.FIRST and all(o.name == RE.SENTINEL and s.id in o.hostile for o in guards)
    v.facets = dict.fromkeys(v.facets, 0.0)
    v.shield_cd = 10 ** 6                                  # (its own recharge is off)
    sim.endgame.relic.step()
    assert v.shield == pytest.approx(RE.FEED * sim.shield_max(v))
    for o in guards:
        sim._destroy(o, s.id)
    v.facets = dict.fromkeys(v.facets, 0.0)
    sim.endgame.relic.step()
    assert v.shield == 0
    sim.endgame.relic.due = sim.ticks                      # one more comes in time
    sim.endgame.relic.step()
    assert len(sim.endgame.relic.ids) == 1


def test_a_pilot_is_warned_of_the_relic(sim):
    s = at_relic(sim)
    S.SE.enter(sim, s)
    assert any("outmatch you" in t for t in texts(sim.drain(s.id)))


def test_its_fall_begins_the_countdown_once(sim):
    s, far = at_relic(sim), pilot(sim, "Bee", sector=HOME)
    run(sim, 2)
    sim.drain(far.id)
    sim.damage(custodian(sim), (1.0, 0.0, 0.0), Damage(kinetic=1.0), s.id)
    sim._destroy(custodian(sim), s.id)
    st = sim.players[s.id]
    assert Pt.QI_DRIVE in st.blueprints and st.points["combat"] == 5
    told = [m.text for m in sim.drain(far.id) if isinstance(m, P.Msg)]
    assert " ".join(t for t in told if "destroyed the" not in t) == EG.FELL_TEXT
    assert all(len(t) <= 96 for t in told)
    assert sim.endgame.phase == EG.COUNTDOWN_ON and sim.endgame.at == sim.clock.t + 7 * 86400
    assert [x["kind"] for x in sim.news.items] == ["boss", "invasion", "invasion"]
    at = sim.endgame.at
    sim.clock.t += 1000
    sim.endgame.relic_fell("Bee")
    assert sim.endgame.at == at


# ---- the countdown
def test_a_week_of_warnings_and_then_the_ring_opens(sim):
    s = pilot(sim, "Ann", sector=HOME)
    sim.endgame.start("Ann")
    sim.drain(s.id)
    said = []
    for hours in range(0, 7 * 24 + 1):
        said += [t for t in texts(sim.drain(s.id)) if "nvasion" in t]
        sim.endgame.step()
        sim.clock.t += 3600
    said += [t for t in texts(sim.drain(s.id)) if "nvasion" in t]
    assert [t.split(" away")[0].split("is ")[-1] for t in said[:3]] == ["three days", "one day", "one hour"]
    assert sim.endgame.phase == EG.OPEN and "invasion has begun" in said[3]
    assert sim.galaxy.rings == FINAL_RING and len(sim.endgame.bases()) == 5
    assert [st.name for st in sim.endgame.bases()] == ["Epoch I", "Epoch II", "Epoch III", "Epoch IV", "Epoch V"]
    for st in sim.endgame.bases():
        assert ring_of(st.sx, st.sy) == FINAL_RING and st in sim.charted(st.sx, st.sy)
        assert not sim._may_dock(s, st)[0]


def test_it_outlasts_restarts(tmp_path):
    clock = Clock()
    sim = world(tmp_path, clock)
    sim.endgame.start("Ann")
    clock.t += 5 * 86400
    sim = world(tmp_path, clock)
    assert sim.endgame.phase == EG.COUNTDOWN_ON and "2 days" in sim.endgame.greeting()
    clock.t += 2 * 86400
    run(sim, 1.1)
    names = {(st.name, st.sx, st.sy) for st in sim.endgame.bases()}
    sim = world(tmp_path, clock)
    run(sim, 1.1)
    assert {(st.name, st.sx, st.sy) for st in sim.endgame.bases()} == names and len(names) == 5
    for st in sim.endgame.bases():
        o = sim.ships[st.ship]
        assert o.rewinds and o.might == EG.BASE_MIGHT and o.hull.keel == 15000 * EG.BASE_LEVEL
    (tmp_path / "stations.json").unlink()                  # lost: they are still there
    sim = world(tmp_path, clock)
    run(sim, 1.1)
    assert sim.endgame.phase == EG.OPEN and len(sim.endgame.bases()) == len(sim.endgame.first) == 5


def test_a_small_map_has_no_last_ring():
    sim = S.Sim(Galaxy(SEED, "alpha", rings=2), seed=3)
    assert not sim.endgame.open() and sim.endgame.phase == EG.NONE and not sim.endgame.bases()


# ---- their space
def by_base(sim, name="Ann", off=10_000.0, design=WARDEN):
    st = sim.endgame.bases()[0]
    o = sim.ships[st.ship]
    s = pilot(sim, name, design, sector=(st.sx, st.sy))
    s.pos = V.add(o.pos, (off, 0.0, 0.0))
    return st, o, s


def test_whoever_enters_is_swarmed_and_again(sim):
    opened(sim)
    st, base, s = by_base(sim, off=400_000.0)
    s.hull.scale(1e6)
    run(sim, 11.5)
    ids = sim.endgame.swarms[st.id].ids
    assert 1 <= len(ids) <= 5
    for i in ids:
        o = sim.ships[i]
        assert o.clan == EG.SHIFTER and o.name in {c.name for c in FL.CLASSES} and s.id in o.hostile and sim.dist(o, s) < 20_000
        assert {w.munition for w in o.weapons if w.munition} <= {ItemId.TEMPORAL}
        sim._destroy(o, s.id)
    run(sim, 40)
    assert not sim.endgame.swarms[st.id].ids
    run(sim, 8)
    assert sim.endgame.swarms[st.id].ids


def test_as_many_come_as_they_have_bases(sim):
    opened(sim)
    got = {sim.endgame.strength() for _ in range(300)}
    assert got == {1, 2, 3, 4, 5}
    for st in sim.endgame.bases()[1:]:
        SN.collapse(sim, st)
    assert {sim.endgame.strength() for _ in range(50)} == {1}


def test_a_base_fires_at_who_comes_near_and_shows_as_hostile(sim):
    opened(sim)
    st, base, s = by_base(sim, off=2500.0)
    assert sim.disposition(s, base) == S.HOSTILE
    s.hull.scale(1000.0)
    run(sim, 3)
    assert s.last_hit > 0 and base.target == s.id


def test_their_own_shots_do_not_hurt_a_base(sim):
    opened(sim)
    st, base, s = by_base(sim, off=50_000.0)
    v = sim.endgame._ship(st.sx, st.sy, V.add(base.pos, (900.0, 0.0, 0.0)), base.pos)
    assert not sim._hostile_to(v, base)
    assert sim.damage(base, (1.0, 0.0, 0.0), Damage(kinetic=500.0), v.id) is None
    assert base.hull.integrity == 1.0


# ---- raids
def test_raiders_fight_a_station_with_nobody_there_and_take_it(sim):
    st = home_station(sim, guns=0)
    opened(sim)
    s = pilot(sim, "Bee", sector=HOME)
    sim.clock.t = sim.endgame.next_raid
    run(sim, 1.1)
    r = sim.endgame.raid
    assert r["state"] == "coming" and r["name"] == "Haven"
    assert any("headed for Haven" in t for t in texts(sim.drain(s.id)))
    assert any("raided Haven" in t for t in sim.book.notices["ann"])
    sim.clock.t += EG.WARNING
    run(sim, 1.1)
    assert 4 <= len(sim.endgame.raiders) <= 6 and len(r["ships"]) == len(sim.endgame.raiders)
    base = sim.ships[st.ship]
    run(sim, 150)
    assert base.hull.integrity < 1 or base.id not in sim.ships
    for _ in range(12):
        if base.id not in sim.ships:
            break
        run(sim, 60)
    assert base.id not in sim.ships and sim.endgame.raid["state"] == "hold"
    assert any("has fallen" in t for t in texts(sim.drain(s.id)))
    sim.clock.t += EG.REBUILD
    run(sim, 1.1)
    taken = sim.book.in_sector(*OUT)
    assert [(x.name, x.faction) for x in taken] == [("Epoch VI", EG.FACTION)]
    assert sim.endgame.raid is None and not sim.endgame.raiders and len(sim.endgame.bases()) == 6
    assert max(sim.endgame.strength() for _ in range(300)) == 6


def test_a_beaten_raid_ends_and_a_beaten_guard_stops_the_rebuilding(sim):
    home_station(sim)
    opened(sim)
    s = pilot(sim, "Bee", sector=HOME)
    for hold in (False, True):
        sim.clock.t = sim.endgame.next_raid
        run(sim, 1.1)
        sim.clock.t += EG.WARNING
        run(sim, 1.1)
        st = sim.book.stations[sim.endgame.raid["station"]]
        if hold:
            sim._destroy(sim.ships[st.ship], next(iter(sim.endgame.raiders)))
            assert sim.endgame.raid["state"] == "hold"
        for i in list(sim.endgame.raiders):
            sim._destroy(sim.ships[i], s.id)
        sim.drain(s.id)
        if hold:
            sim.clock.t += EG.CONVERT_WAIT  # let quiet_since be set
            run(sim, 1.1)
            sim.clock.t += EG.CONVERT_WAIT  # let timer expire → conversion attempt fires
        run(sim, 1.1)
        said = " ".join(texts(sim.drain(s.id)))
        if hold:
            assert sim.endgame.raid is None and ("converted" in said or "couldn't hold" in said)
        else:
            assert sim.endgame.raid is None and "Haven held" in said
        assert sim.endgame.next_raid >= sim.clock.t + EG.RAID_EVERY[0]
    sim.clock.t += 86400
    run(sim, 1.1)
    assert sim.endgame.raid is None  # raid cycle stopped; station may still be EG faction if conversion failed


def test_a_raid_goes_on_after_a_restart(tmp_path):
    clock = Clock()
    sim = world(tmp_path, clock)
    home_station(sim)
    opened(sim)
    clock.t = sim.endgame.next_raid
    run(sim, 1.1)
    clock.t += EG.WARNING
    run(sim, 1.1)
    n = len(sim.endgame.raid["ships"])
    sim.endgame.checkpoint()
    SN.save_hulls(sim)
    sim.book.save(True)
    sim = world(tmp_path, clock)
    run(sim, 1.1)
    assert len(sim.endgame.raiders) == n and sim.endgame.raid["state"] == "fight"


def test_only_the_outer_rings_are_raided_until_they_have_taken_more(sim):
    near = home_station(sim, at=(HOME[0] + 4, HOME[1]))
    opened(sim)
    assert sim.endgame._prey() is None
    sim.endgame.taken = 2
    assert sim.endgame._prey() is near
    sim.book.stations[near.id].sx = HOME[0]
    sim.endgame.taken = 50
    assert sim.endgame._prey() is None                     # home never


# ---- the end
def test_five_bases_down_ends_it(sim):
    opened(sim)
    a, b = pilot(sim, "Ann", sector=HOME), pilot(sim, "Bee", sector=HOME)
    pos = sim.endgame._found(*OUT, (3.0e12, 0.0, 0.0))     # one they had taken
    first = [st for st in sim.endgame.bases() if st is not pos]
    for k, st in enumerate(first):
        o = sim.ships[st.ship]
        a.sx, a.sy, a.pos = st.sx, st.sy, V.add(o.pos, (30_000.0, 0.0, 0.0))
        if k == 0:
            sim.damage(o, (1.0, 0.0, 0.0), Damage(kinetic=1.0), a.id)
            sim.endgame.fought.add("gone")                 # (someone who has signed off since)
        before = sim.players[a.id].credits
        sim._destroy(o, a.id)
        assert sim.players[a.id].credits - before >= EG.BASE_POOL // 2
    # Failed captures respawn after cooldown; destroy rebuilt originals until WON
    for _ in range(20):
        if sim.endgame.phase == EG.WON:
            break
        a.sx, a.sy = HOME          # leave base sectors so respawn fires, not surge
        sim.clock.t += EG.CAPTURE_COOLDOWN + 1
        run(sim, 1.1)
        for st in list(sim.endgame.bases()):
            if st.id in sim.endgame.first:
                o = sim.ships[st.ship]
                a.sx, a.sy, a.pos = st.sx, st.sy, V.add(o.pos, (30_000.0, 0.0, 0.0))
                sim._destroy(o, a.id)
    assert sim.endgame.phase == EG.WON and not sim.endgame.bases()
    assert sim.players[a.id].points["combat"] >= 3 and sim.players[b.id].points["combat"] == 0
    assert sim.shared.owed["gone"] == [EG.FEAT]
    said = " ".join(texts(sim.drain(b.id)))
    assert EG.WON_TEXT in said and EG.HOLE_TEXT in said
    assert "sensors detect the presence of a white hole" in said.lower() and "Congratulations" in said
    run(sim, 3)
    info = sim.endgame.info()
    assert info["phase"] == "won" and "resets" in info and info["resets"] > sim.clock.t
    assert sim.galaxy.rings == FINAL_RING


def test_nobody_is_told_what_to_look_for(sim):
    a = pilot(sim, "Ann", sector=HOME)
    opened(sim)
    said = " ".join(texts(sim.drain(a.id))) + sim.endgame.greeting() + str(sim.endgame.info())
    assert said.count("You may find that former enemies may now share a common goal.") == 2
    assert "base" not in said and "ime-shifter" not in said and " 5" not in said
    from expance_server import webmap as WM
    assert "Epoch" not in str(WM.snapshot(sim, "alpha", 0.0))


def test_base_names():
    assert [EG.numeral(n) for n in (1, 4, 5, 9, 14, 40)] == ["I", "IV", "V", "IX", "XIV", "XL"]
    assert all(len(f"{EG.BASE_NAME} {EG.numeral(n)}") <= P.BODY_NAME_MAX for n in range(1, 28))


# ---- the QI Drive
QI_SHIP = WARDEN
for _p in (Pt.QI_DRIVE, Pt.CAPACITOR, Pt.CAPACITOR, Pt.CAPACITOR):
    QI_SHIP = with_part(QI_SHIP, _p, StatId.CAPACITY if _p == Pt.CAPACITOR else None,
                        3 if _p == Pt.CAPACITOR else 0)


def test_the_qi_drive_takes_a_ship_across_the_map(sim):
    s = pilot(sim, "Ann", QI_SHIP, sector=HOME)
    far = (HOME[0] - 9, HOME[1] + 4)
    sim.players[s.id].charted.add(far)
    sim.action(s.id, Action.INTERPOSE)
    assert any("set a course first" in t for t in texts(sim.drain(s.id)))
    assert sim.set_course(s.id, *far, 0xFF)
    s.capacitor = 299.0
    sim.action(s.id, Action.INTERPOSE)
    assert (s.sx, s.sy) == HOME and any("charging, 299 of 300" in t for t in texts(sim.drain(s.id)))
    s.capacitor = 310.0
    sim.action(s.id, Action.INTERPOSE)
    assert (s.sx, s.sy) == far and s.capacitor == pytest.approx(10.0) and s.course is None
    msgs = sim.drain(s.id)
    assert any(isinstance(m, P.Sector) and (m.sx, m.sy) == far for m in msgs)
    run(sim, 1)


@pytest.mark.parametrize("level,km", [(0, 1000), (1, 500), (2, 200), (3, 50)])
def test_it_lands_as_near_as_its_precision(sim, level, km):
    d = QI_SHIP
    sec, slot = next((s, i) for s, row in enumerate(d.slots) for i, p in enumerate(row) if p == Pt.QI_DRIVE)
    if level:
        d = d.with_level(sec, slot, StatId.PRECISION, level)
    s = pilot(sim, "Ann", d, sector=HOME)
    info = sim.galaxy.sector(*HOME)
    way = next(iter(info.stations()))[0]
    got = []
    for _ in range(40):
        sim.set_course(s.id, *HOME, way)
        s.capacitor = 348.0
        assert QI.jump(sim, s)
        got.append(V.dist(s.pos, sim.body_pos(info, way)) / 1000)
    assert km * 0.7 < max(got) <= km * 1.001
    for name in ("Sun", "Earth", "Jupiter"):               # never inside anything, nor in the fire
        i = next(i for i, b in enumerate(info.bodies) if b.name == name)
        sim.set_course(s.id, *HOME, i)
        s.capacitor = 348.0
        assert QI.jump(sim, s)
        r = V.dist(s.pos, sim.body_pos(info, i))
        assert r > info.bodies[i].radius * 1.4 and (name != "Sun" or r >= sim.star_stop(info.bodies[i]) * 0.98)


def test_a_stock_ship_cannot_hold_enough_and_hot_guns_wait(sim):
    s = pilot(sim, "Ann", with_part(WARDEN, Pt.QI_DRIVE), sector=HOME)
    sim.set_course(s.id, *HOME, 3)
    sim.action(s.id, Action.INTERPOSE)
    assert any("takes 300 PU at once" in t for t in texts(sim.drain(s.id)))
    s.last_fire = sim.ticks
    sim.action(s.id, Action.INTERPOSE)
    assert any("weapons hot" in t for t in texts(sim.drain(s.id)))
    assert SH.PARTS[Pt.QI_DRIVE].mass > SH.PARTS[Pt.SLIPSTREAM].mass and Pt.QI_DRIVE in SH.BLUEPRINTS


# ---- the news
def test_the_news_is_kept(tmp_path):
    clock = Clock()
    n = News(str(tmp_path / "news.json"), clock)
    a, b = n.post("One", "map"), n.post("Two", "boss")
    again = News(str(tmp_path / "news.json"), clock)
    assert list(again.items) == [a, b] and again.since(a["id"]) == [b]
    assert again.post("Three", "tech")["id"] == b["id"] + 1
