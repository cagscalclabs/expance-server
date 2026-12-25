"""Planet missions (errands.py): the offers, each of the 16 kinds flown from
start to end, raids in waves, saving, and the Missions screen."""
import dataclasses
import json
import math
import random

import pytest

from expance_server import errands as ER
from expance_server import panel as PN
from expance_server import protocol as P
from expance_server import ships as SH
from expance_server import sim as S
from expance_server import stations as SN
from expance_server import vec as V
from expance_server.clock import ticks
from expance_server.galaxy import ALPHA_EPOCH_UNIX, HOME, Galaxy
from expance_server.protocol import Action, PanelId, PanelKey
from expance_server.ships import ItemId

from tests.test_physics import PATROL, RACER, WARDEN
from tests.test_sim import clear_vex, pilot, run, texts

DAY = 86400.0


class Clock:
    t = 1_797_800_000.0

    def __call__(self):
        return self.t


def world(design=WARDEN, start=ALPHA_EPOCH_UNIX):
    clock = Clock()
    sim = S.Sim(Galaxy(11, "alpha", start), seed=3, stations=SN.StationBook(None, clock))
    sim._step_bosses = lambda pilots: None
    sim._spawn_posts = lambda pilots=None: None            # (nobody but the mission's own)
    sim._step_vex_respawn = lambda near: None
    clear_vex(sim)
    pid, s = pilot(sim, design)
    sim.clock_ = clock
    return sim, pid, s


def body(sim, name):
    info = sim.galaxy.sector(*HOME)
    return next(i for i, b in enumerate(info.bodies) if b.name == name)


def go(sim, s, i, k=3.0, orbit=True):
    """s is at body i at once, in orbit of it."""
    info = sim.galaxy.sector(*HOME)
    s.docked = s.orbit = s.course = None
    s.warp, s.vel, s.fall, s.set_speed = False, V.ZERO, V.ZERO, 0.0
    b = info.bodies[i]
    at = sim.body_pos(info, i)
    s.pos = V.add(at, (0.0, k * b.radius, 0.0)) if b.kind == P.BodyKind.PLANET else V.add(sim.body_arrival(info, i),
                                                                                         (0.0, 5000.0, 0.0))
    s.ref = sim.frame_at(s.sx, s.sy, s.pos)
    if orbit and b.kind == P.BodyKind.PLANET:
        sim.action(s.id, Action.DOCK_ORBIT)
        assert s.orbit is not None and s.orbit.body == i


def make(sim, kind, giver="Mars", **kw):
    """A job of this kind from `giver` (the first the dice make)."""
    info, i = sim.galaxy.sector(*HOME), body(sim, giver)
    for n in range(50):
        e = sim.errands._make(random.Random(n), info, i, kind)
        if e is not None:
            return dataclasses.replace(e, **kw)
    raise AssertionError(kind)


def take(sim, pid, kind, giver="Mars", **kw):
    s, e = sim.ships[pid], make(sim, kind, giver, **kw)
    go(sim, s, e.giver)
    sim.errands._day = (sim.errands.today(), {(*HOME, e.giver): [e]})
    sim.drain(pid)
    sim.players[pid].errands_had.clear()
    note = sim.errands.take(pid, e)
    assert note.startswith("Taken"), note
    return sim.players[pid].errand


def second(sim, n=1):
    run(sim, ticks(n))


def kill(sim, pid, only=None):
    """The pilot destroys the ships that came for them."""
    c = sim.errands.scenes[pid]
    ids = [only] if only else [*c.foes, *([c.prey] if c.prey else [])]
    for i in ids:
        if i in sim.ships:
            v = sim.ships[i]
            v.hull.dead = True
            sim._destroy(v, pid)
    return len(ids)


def paid(sim, pid, was, e):
    st = sim.players[pid]
    assert st.errand is None and st.credits - was >= e.pay
    return st.credits - was


# ---- what is on offer ---------------------------------------------------------------------

def test_there_are_sixteen_kinds_and_each_can_come_up():
    sim, pid, s = world()
    assert len(ER.KINDS) == 16
    seen = set()
    info = sim.galaxy.sector(*HOME)
    for day in range(60):
        for i in ER.givers(info):
            got = sim.errands.offers(*HOME, i)
            assert len(got) == ER.OFFERS and len({e.kind for e in got}) == ER.OFFERS
            for e in got:
                seen.add(e.kind)
                text = sim.errands.says(e, s)
                assert "{" not in text and len(PN._wrap(text).replace("|", " ")) == len(text), text
                assert 500 <= e.pay <= 60_000 and sim.errands.rating(e)
                assert ER.Errand.from_json(json.loads(json.dumps(e.to_json())), sim) == e
        sim.clock_.t += DAY
    assert seen == set(ER.KINDS)


def test_offers_are_the_same_for_all_day_and_change_with_the_date():
    a, _, _ = world()
    b, _, _ = world(start=ALPHA_EPOCH_UNIX + 40 * DAY)     # (the planets are elsewhere: a restart)
    i = body(a, "Mars")
    assert a.errands.offers(*HOME, i) == b.errands.offers(*HOME, i)
    days = []
    for _ in range(6):
        days.append(a.errands.offers(*HOME, i))
        a.clock_.t += DAY
    assert len({json.dumps([e.to_json() for e in d]) for d in days}) == 6


def test_outer_sectors_have_work_that_pays_more():
    g = Galaxy(7470, "alpha", rings=4)
    sim = S.Sim(g, seed=3)
    n = 0
    for sx in range(HOME[0] - 4, HOME[0] + 5):
        info = g.sector(sx, HOME[1] + 4)
        for i in ER.givers(info):
            for e in sim.errands.offers(info.sx, info.sy, i):
                n += 1
                assert e.level > 1.5 or not ER.KINDS[e.kind].fight
                text = sim.errands.says(e)
                assert e.pay > 0 and "{" not in text and PN._wrap(text).replace("|", " ") == text
    assert n > 10


def test_pay_follows_the_difficulty():
    sim, _, _ = world()
    info = sim.galaxy.sector(*HOME)
    for kind in ("defend", "bounty", "escort", "hunt"):
        e = make(sim, kind)
        weak, strong = (sim.errands._pay(info, dataclasses.replace(e, level=x)) for x in (0.4, 2.7))
        assert strong > 2 * weak
    level = {"level": 1.0, "might": 1.0}
    pays = {k: sim.errands._pay(info, make(sim, k, **level)) for k in ER.KINDS}
    assert pays["defend"] > pays["bounty"] > pays["recon"]      # the hardest pays best
    assert pays["defend"] >= 15_000


# ---- each kind, start to end --------------------------------------------------------------

def test_taking_one_at_a_time_and_giving_up():
    sim, pid, s = world()
    e = take(sim, pid, "survey")
    st = sim.players[pid]
    other = make(sim, "hunt")
    sim.errands._day[1][*HOME, e.giver].append(other)
    assert sim.errands.take(pid, other) == "!One planet mission at a time."
    assert sim.errands.open_offers(st, *HOME, e.giver) == [other]
    was = st.credits
    sim.errands.give_up(pid)
    assert st.errand is None and st.credits == was                   # free ...
    assert sim.errands.open_offers(st, *HOME, e.giver) == []         # ... but no more there today
    sim.clock_.t += DAY
    assert len(sim.errands.open_offers(st, *HOME, e.giver)) == ER.OFFERS
    s.orbit = None
    assert sim.errands.take(pid, sim.errands.offers(*HOME, e.giver)[0]) == "!Orbit the planet first."


@pytest.mark.parametrize("kind", ["collect", "supply"])
def test_bring_something(kind):
    sim, pid, s = world()
    e = take(sim, pid, kind)
    was = sim.players[pid].credits
    second(sim, 2)
    assert sim.players[pid].errand is e
    s.cargo[e.item] = e.n + 1
    second(sim, 2)
    paid(sim, pid, was, e)
    assert s.cargo[e.item] == 1


def test_freight_takes_room_and_is_lost_with_the_ship():
    sim, pid, s = world()
    e = take(sim, pid, "freight", n=4)
    assert s.cargo[ItemId.FREIGHT] == 4
    was = sim.players[pid].credits
    go(sim, s, e.place)
    second(sim, 2)
    paid(sim, pid, was, e)
    assert ItemId.FREIGHT not in s.cargo
    e = take(sim, pid, "freight", n=4)
    s.hull.dead = True
    sim._destroy(s, 0)
    assert sim.players[pid].errand is None and ItemId.FREIGHT not in s.cargo
    assert any(t.startswith("FREIGHT FAILED") for t in texts(sim.drain(pid)))


@pytest.mark.parametrize("kind", ["courier", "race"])
def test_in_time_or_not(kind):
    sim, pid, s = world()
    e = take(sim, pid, kind)
    assert e.limit > 0
    was = sim.players[pid].credits
    go(sim, s, e.place)
    second(sim, 2)
    paid(sim, pid, was, e)
    e = take(sim, pid, kind)
    e.left = 2.0
    was = sim.players[pid].credits
    second(sim, 4)
    assert sim.players[pid].errand is None and sim.players[pid].credits == was
    assert any("out of time" in t for t in texts(sim.drain(pid)))


def test_tour_any_order():
    sim, pid, s = world()
    e = take(sim, pid, "tour")
    was, stops = sim.players[pid].credits, list(e.stops)
    for i in reversed(stops):
        assert sim.players[pid].errand is e
        go(sim, s, i, orbit=False)
        second(sim, 2)
    paid(sim, pid, was, e)


def test_survey_and_star_reading():
    sim, pid, s = world()
    e = take(sim, pid, "survey", n=20)
    was = sim.players[pid].credits
    second(sim, 5)
    assert e.done == 0
    go(sim, s, e.place)
    second(sim, 22)
    paid(sim, pid, was, e)
    e = take(sim, pid, "star", n=20)
    was = sim.players[pid].credits
    s.orbit = None
    s.pos, s.ref, s.vel = (e.reach * 0.95, 0.0, 0.0), -1, V.ZERO
    second(sim, 22)
    paid(sim, pid, was, e)
    assert max(x.heat for x in s.hull.sections) < 100 and not s.destroyed


def test_recon_starts_again_if_the_pilot_fires():
    sim, pid, s = world()
    e = take(sim, pid, "recon", n=20)
    was = sim.players[pid].credits
    go(sim, s, e.place, orbit=False)
    second(sim, 8)
    assert e.done >= 6
    s.last_fire = sim.ticks
    second(sim, 1)
    assert e.done <= 1
    second(sim, 24)
    paid(sim, pid, was, e)


def test_hunt_counts_the_sectors_hostiles():
    sim, pid, s = world()
    e = take(sim, pid, "hunt", n=2)
    was = sim.players[pid].credits
    for _ in range(2):
        v = sim.spawn_vex(s.sx, s.sy, V.add(s.pos, (5000.0, 0, 0)))
        v.hull.dead = True
        sim._destroy(v, pid)
    assert paid(sim, pid, was, e) > e.pay                   # and their bounties


@pytest.mark.parametrize("kind", ["bounty", "strike"])
def test_a_ship_to_destroy(kind):
    sim, pid, s = world()
    e = take(sim, pid, kind)
    was = sim.players[pid].credits
    go(sim, s, e.place)
    second(sim, 2)
    c = sim.errands.scenes[pid]
    v = sim.ships[c.prey]
    assert s.orbit is None and sim.dist(s, v) < 20_000
    assert len(c.foes) == (kind == "strike")
    if kind == "strike":
        assert v.peaceful and pid not in v.hostile
    s.pos = V.add(s.pos, (0.0, 2 * ER.LEFT_R, 0.0))         # gone: so is it; back: there again
    second(sim, 2)
    assert v.id not in sim.ships and sim.players[pid].errand is e
    go(sim, s, e.place)
    second(sim, 2)
    kill(sim, pid, sim.errands.scenes[pid].prey)
    paid(sim, pid, was, e)
    assert not [x for x in sim.ships.values() if x.errand]   # its escort has gone too


def test_rescue_and_salvage_bring_it_back():
    sim, pid, s = world()
    for kind in ("rescue", "salvage"):
        e = take(sim, pid, kind, giver="Earth" if kind == "rescue" else "Mars", n=3)
        was = sim.players[pid].credits
        go(sim, s, e.place)
        second(sim, 2)
        c = sim.errands.scenes[pid]
        o = sim.ships[c.prop]
        assert sim.disposition(s, o) == P.ContactKind.PLAYER
        assert sim.errands.course(pid).startswith("Course set")     # an intercept
        s.course = None
        for i in list(c.foes):
            kill(sim, pid, i)
        s.pos, s.vel = V.add(o.pos, (2000.0, 0.0, 0.0)), V.ZERO
        second(sim, ER.PICKUP_S + 2)
        assert e.stage == 1 and (kind == "salvage") == (o.id in sim.ships)
        if kind == "salvage":
            assert s.cargo[ItemId.FREIGHT] == 3
        go(sim, s, e.giver)
        second(sim, 2)
        paid(sim, pid, was, e)


def test_rescue_runs_out_of_air():
    sim, pid, s = world()
    e = take(sim, pid, "rescue")
    e.left = 2.0
    second(sim, 4)
    assert sim.players[pid].errand is None
    assert any("air ran out" in t for t in texts(sim.drain(pid)))


def test_escort_through_the_trap_and_the_welcome():
    sim, pid, s = world(design=RACER)
    e = take(sim, pid, "escort", giver="Mars", place=11)
    was = sim.players[pid].credits
    second(sim, 2)
    c = sim.errands.scenes[pid]
    f = sim.ships[c.prop]
    assert sim.dist(s, f) < 2000 and f.ally == pid
    far = sim.body_pos(sim.galaxy.sector(*HOME), e.place)
    s.orbit, s.ref = None, -1
    s.pos = V.add(far, V.mul(V.norm(V.sub(s.pos, far)), 0.45 * e.span))
    s.warp = True
    s.warp_set = 1.0
    second(sim, 2)
    assert not s.warp and c.trap and c.foes and sim.errands.holds(s)
    sim.action(pid, Action.WARP)
    assert not s.warp and any("gravity trap holds" in t for t in texts(sim.drain(pid)))
    assert c.prop in sim.ships
    kill(sim, pid)
    second(sim, 2)
    sim.action(pid, Action.WARP)
    assert s.warp
    second(sim, 2)
    assert c.prop == 0                                       # at warp too: not in sight
    go(sim, s, e.place)
    second(sim, 2)
    assert len(c.foes) == 2 and c.prop in sim.ships
    kill(sim, pid)
    second(sim, 3)
    paid(sim, pid, was, e)
    assert not [x for x in sim.ships.values() if x.errand]


def test_the_freighter_can_be_lost():
    sim, pid, s = world()
    take(sim, pid, "escort")
    second(sim, 2)
    f = sim.ships[sim.errands.scenes[pid].prop]
    f.hull.dead = True
    sim._destroy(f, 0)
    assert sim.players[pid].errand is None
    assert any(t.startswith("ESCORT FAILED") for t in texts(sim.drain(pid)))


def test_raiders_you_outrun_let_go_of_you():
    sim, pid, s = world()
    e = take(sim, pid, "escort")
    second(sim, 2)
    c = sim.errands.scenes[pid]
    s.orbit = None
    c.trap = True
    sim.errands._raiders(s, e, c, 1, 1.0, "x")
    assert sim.errands.holds(s)
    s.pos = V.add(s.pos, (3 * ER.LEFT_R, 0.0, 0.0))
    second(sim, 2)
    assert not sim.errands.holds(s) and not c.foes


# ---- the raid -----------------------------------------------------------------------------

def wave(sim, pid, n):
    """The next wave comes: n ships."""
    second(sim, ER.WAVE_GAP + 3)
    c = sim.errands.scenes[pid]
    assert len(c.foes) == n
    return [sim.ships[i] for i in c.foes]


def test_a_raid_comes_in_three_growing_waves_and_pays_a_bonus():
    sim, pid, s = world()
    e = take(sim, pid, "defend", giver="Earth")
    was = sim.players[pid].credits
    levels = []
    for k in range(ER.WAVES):
        ships = wave(sim, pid, ER.WAVE_SHIPS[k])
        levels.append(ships[0].level)
        s.hull.repair_all()
        kill(sim, pid)
        s.hull.repair_all()
    assert levels == sorted(levels) and levels[0] < levels[-1]
    second(sim, 2)
    assert paid(sim, pid, was, e) >= e.pay
    assert sim.errands.wave_pay(e, 3) < e.pay                # (the bonus)


@pytest.mark.parametrize("beaten", [0, 1, 2])
@pytest.mark.parametrize("how", ["shot down", "left"])
def test_a_lost_raid_pays_for_the_waves_beaten(beaten, how):
    sim, pid, s = world()
    e = take(sim, pid, "defend")
    st = sim.players[pid]
    for k in range(beaten):
        wave(sim, pid, ER.WAVE_SHIPS[k])
        kill(sim, pid)
        s.hull.repair_all()
    wave(sim, pid, ER.WAVE_SHIPS[beaten])
    was = st.credits
    if how == "left":
        s.pos = V.add(s.pos, (2 * ER.LEFT_R, 0.0, 0.0))
        second(sim, 2)
    else:
        s.hull.dead = True
        sim._destroy(s, 0)
    assert st.errand is None
    assert st.credits - was == sim.errands.wave_pay(e, beaten)
    assert (st.credits > was) == (beaten > 0)
    second(sim, 2)
    assert not [x for x in sim.ships.values() if x.errand]


def test_the_raiders_fight():
    sim, pid, s = world(design=PATROL)
    take(sim, pid, "defend")
    wave(sim, pid, 1)
    hit = sim.players[pid].combat["hit_by"]
    for _ in range(ticks(120)):
        sim.step()
        if sim.players[pid].combat["hit_by"] > hit:
            break
    assert sim.players[pid].combat["hit_by"] > hit


def test_raiders_shoot_at_the_freighter():
    sim, pid, s = world()
    e = take(sim, pid, "escort", level=3.0)
    second(sim, 2)
    c = sim.errands.scenes[pid]
    sim._leave_orbit(s)
    s.vel, s.set_speed = V.ZERO, 0.0
    second(sim, 1)
    sim.errands._raiders(s, e, c, 2, 1.0, "x")
    f = sim.ships[c.prop]
    for _ in range(ticks(180)):
        sim.step()
        s.hull.repair_all()
        if f.last_hit > 0:
            break
    assert f.last_hit > 0


# ---- saved, and the screen ----------------------------------------------------------------

def test_it_is_saved_with_the_pilot():
    sim, pid, s = world()
    e = take(sim, pid, "defend")
    wave(sim, pid, 1)
    kill(sim, pid)
    second(sim, 2)
    assert e.stage == 1
    saved = json.loads(json.dumps(sim.errands_saved(pid)))
    sim.remove_player(pid)
    assert not [x for x in sim.ships.values() if x.errand] and not sim.errands.scenes
    pid = sim.add_player("Kai", errands=saved)
    st = sim.players[pid]
    assert st.errand == e and st.errands_had == {f"{HOME[0]},{HOME[1]},{e.giver},0"}
    s = sim.launch(pid, WARDEN)
    clear_vex(sim)
    second(sim, 2)
    go(sim, s, e.giver)
    wave(sim, pid, ER.WAVE_SHIPS[1])                         # it goes on with the second
    for bad in ({"now": {"kind": "x"}}, {"now": 3, "had": 4}, {"now": {**e.to_json(), "place": 200}},
                {"now": {**e.to_json(), "left": math.nan}}, {"now": {**e.to_json(), "stage": 9}}):
        assert sim.players[sim.add_player("Bad", errands=bad)].errand is None


def key(sim, pid, k, row=0):
    return sim.panel_op(pid, P.PanelOp(PanelId.MISSIONS, 2, row, k, ""))


def row(p, text):
    return next(p.first + i for i, r in enumerate(p.rows) if r.cells.startswith(text))


def test_the_missions_screen():
    sim, pid, s = world()
    st = sim.players[pid]
    st.mission = S.Mission(HOME, body(sim, "Moon"), 2, 1)
    p = key(sim, pid, PanelKey.OPEN)
    assert list(p.tabs) == ["Sector", "Tactical", "Missions"] and p.tab == 2
    cells = [r.cells for r in p.rows]
    assert "Destroy 2 at Moon|1/2|1,200 cr" in cells
    k = row(p, "Planets with work") + 1
    p = key(sim, pid, PanelKey.ENTER, k)
    assert s.course is not None and p.note == "Course set."
    i = body(sim, "Mars")
    go(sim, s, i)
    p = key(sim, pid, PanelKey.OPEN)
    at = row(p, "Mars has today") + 1
    p = key(sim, pid, PanelKey.SELECT, at)
    assert p.detail and all(len(x) <= 39 for x in p.detail.split("|"))
    s.cargo.clear()
    p = key(sim, pid, PanelKey.ENTER, at)
    assert st.errand is not None and p.note.startswith("Taken")
    assert p.sel == row(p, ER.KINDS[st.errand.kind].title)
    assert all(len(x) <= 39 for x in p.keys.split("|"))
    k = row(p, ER.KINDS[st.errand.kind].title)
    p = key(sim, pid, PanelKey.DEL, k)
    assert st.errand is not None and p.note == PN.SURE
    p = key(sim, pid, PanelKey.SELECT, k)                    # (thought better of it)
    p = key(sim, pid, PanelKey.DEL, k)
    assert st.errand is not None
    p = key(sim, pid, PanelKey.DEL, k)
    assert st.errand is None and p.note.startswith("Given up")
    assert P.decode_frame(P.encode(p)) == p


def test_an_open_screen_keeps_up():
    sim, pid, s = world()
    take(sim, pid, "race")
    key(sim, pid, PanelKey.OPEN)
    second(sim, 5)
    got = [m for m in sim.drain(pid) if isinstance(m, P.Panel)]
    assert 1 <= len(got) <= 3 and not any(m.flags & P.PANEL_SHOW for m in got)
    key(sim, pid, PanelKey.CLOSE)
    second(sim, 5)
    assert not [m for m in sim.drain(pid) if isinstance(m, P.Panel)]
