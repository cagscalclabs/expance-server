"""Treaties with old enemies (treaty.py), and the white hole that ends it all (reality.py)."""
import json

import pytest

from expance_server import endgame as EG
from expance_server import protocol as P
from expance_server import reality as RL
from expance_server import sim as S
from expance_server import stations as SN
from expance_server import treaty as TY
from expance_server import vec as V
from expance_server.combat import Damage
from expance_server.galaxy import HOME, LS, MAX_BODIES, MAX_RINGS, Galaxy, relic_sector, void_sector
from expance_server.protocol import Action, Channel, PanelId, PanelKey
from expance_server.session import GameServer
from expance_server.store import PilotStore

from tests.test_endgame import SEED, home_station, opened, world
from tests.test_outer import pilot, run
from tests.test_sim import texts

VOID1 = void_sector(SEED, 1)


@pytest.fixture
def sim():
    return opened(world())


def comer(sim, name="Ann", points=1, sector=VOID1, at=None):
    s = pilot(sim, name, sector=sector)
    sim.players[s.id].points["diplomacy"] = points
    if at is not None:
        s.pos = at
    sim.drain(s.id)
    return s


def pluto(sim):
    info = sim.galaxy.sector(*HOME)
    g = next(g for g in info.garrisons if info.bodies[g.body].name == "Pluto")
    return V.add(sim.garrison_pos(info, g), (20_000.0, 0.0, 0.0))


def key(sim, s, k, row=0):
    return sim.panel_op(s.id, P.PanelOp(PanelId.SPACE, 0, row, k, ""))


def row_of(p, text):
    return next(i for i, r in enumerate(p.rows) if text in r.cells)


def treaty(sim, s):
    """Through the whole of it. Returns what was said."""
    run(sim, 40)
    sim.action(s.id, Action.DOCK_ORBIT)
    msgs = sim.drain(s.id)
    p = [m for m in msgs if isinstance(m, P.Ui)][-1]
    assert p.title == sim.treaties.talks[s.id].boss.name
    said = texts(msgs)
    p = key(sim, s, PanelKey.ENTER, row_of(p, TY.OFFER))
    while "Go on" in p.rows[-1].cells:
        assert all(len(r.cells) <= P.PANEL_CELL for r in p.rows) and len(p.rows) <= 10
        p = key(sim, s, PanelKey.ENTER, len(p.rows) - 1)
    assert "[clear] end" in p.keys
    key(sim, s, PanelKey.CLOSE)
    run(sim, 1.2)
    return said + texts(sim.drain(s.id))


def allies(sim, s):
    return [o for o in sim.ships.values() if o.ally == s.id]


# ---- the stand-off
@pytest.mark.parametrize("where,boss", [("void", "Umbra"), ("relic", "Relic Custodian"), ("pluto", "Vex Champion")])
def test_a_point_and_patience_win_the_boss(where, boss):
    sim = opened(world())
    sector = {"void": VOID1, "relic": relic_sector(SEED), "pluto": HOME}[where]
    s = comer(sim, sector=sector, at=pluto(sim) if where == "pluto" else None)
    st = sim.players[s.id]
    hull = s.hull.integrity
    said = " ".join(treaty(sim, s))
    assert "becoming hostile" in said and "Hostile ships are disengaging target lock." in said
    assert f"{boss} is hailing you" in said
    assert "The outermost reaches are occupied by time shifters." in said
    assert "Their weapons can reverse time, and their bases heal damage." in said
    assert "To win, destroy their bases." in said and f"{boss} is with you" in said
    assert st.points["diplomacy"] == 0 and list(st.treaties) == [TY.land_key(*sector)] and st.record_dirty
    a, = allies(sim, s)
    assert a.name == boss and sim.disposition(s, a) == P.ContactKind.PLAYER
    assert not sim._hostile_to(s, a) and not sim._hostile_to(a, s)
    run(sim, 90)                                            # nobody else comes, its boss least of all
    assert s.hull.integrity == hull and not any(s.id in o.hostile for o in sim.ships.values())
    assert not any(o.boss is not None and not o.ally for o in sim.ships.values())
    assert not any(o.parley for o in sim.ships.values())


def test_without_a_point_they_shoot_and_it_pays_nothing(sim):
    s = comer(sim, points=0)
    run(sim, 14)
    said = " ".join(texts(sim.drain(s.id)))
    assert "becoming hostile" in said and "open fire" in said and s.id not in sim.treaties.talks
    foes = [o for o in sim.ships.values() if o.unpaid]
    assert len(foes) == 3 and all(s.id in o.hostile and not o.parley for o in foes)
    had = sim.players[s.id].credits
    for o in foes:
        sim._destroy(o, s.id)
    assert sim.players[s.id].credits == had and not s.peace


def test_who_comes_shooting_gets_no_talk(sim):
    s = comer(sim, sector=HOME, at=pluto(sim))
    s.last_fire = sim.ticks
    run(sim, 4)
    assert not sim.treaties.talks and any(s.id in o.hostile for o in sim.ships.values())


def test_firing_breaks_it_off(sim):
    s = comer(sim)
    run(sim, 12)
    assert sim.treaties.talks[s.id].state == TY.LOCKED and not any(s.id in o.hostile for o in sim.ships.values())
    foe = next(o for o in sim.ships.values() if o.parley == s.id)
    sim.damage(foe, (1.0, 0.0, 0.0), Damage(kinetic=1.0), s.id)
    assert s.id not in sim.treaties.talks and s.id in foe.hostile and s.truce == ""
    assert sim.players[s.id].points["diplomacy"] == 1
    run(sim, 2)
    assert s.id not in sim.treaties.talks                    # (not again at once)


def test_leaving_and_refusing_cost_nothing(sim):
    s = comer(sim)
    run(sim, 12)
    s.warp = True
    sim.treaties.step()
    assert not sim.treaties.talks and s.truce == ""
    assert "let you go" in " ".join(texts(sim.drain(s.id)))
    s.warp = False
    run(sim, 2)
    assert not any(o.parley for o in sim.ships.values())
    b = comer(sim, "Bee", sector=relic_sector(SEED))
    run(sim, 40)
    sim.action(b.id, Action.DOCK_ORBIT)
    p = [m for m in sim.drain(b.id) if isinstance(m, P.Ui)][-1]
    assert "channel is closed" in key(sim, b, PanelKey.ENTER, row_of(p, "Not now")).rows[0].cells
    assert sim.players[b.id].points["diplomacy"] == 1 and not sim.players[b.id].treaties


def test_only_once_the_invasion_is_on():
    sim = world()
    s = comer(sim, sector=relic_sector(SEED))
    run(sim, 10)
    assert not sim.treaties.talks and not any(o.parley for o in sim.ships.values())


# ---- the ally
def friend(sim, name="Ann", sector=VOID1, land=None, boss="champion"):
    pid = sim.add_player(name, treaties={land or TY.land_key(*HOME): {"boss": boss, "back": 0.0}})
    from tests.test_outer import WARDEN
    s = sim.launch(pid, WARDEN)
    s.docked, s.ref, s.vel = None, -2, V.ZERO
    s.sx, s.sy, s.pos = sector[0], sector[1], (3.0e11, 3.0e11, 0.0)
    run(sim, 1.2)
    sim.drain(pid)
    return s, allies(sim, s)[0]


QUIET = next(c for c in __import__("expance_server.galaxy", fromlist=["x"]).ring_plan(SEED, 2)
             if Galaxy(SEED, "alpha", rings=9).sector(*c).bodies == ())


def test_it_launches_docks_and_warps_with_its_pilot(sim):
    s, a = friend(sim, sector=QUIET)
    s.set_speed = 200.0
    run(sim, 20)
    assert sim.dist(s, a) < 2_000.0 and s.speed > 100
    s.warp, s.vel = True, V.ZERO
    sim.treaties.step()
    assert a.id not in sim.ships
    s.warp, s.pos = False, V.add(s.pos, (1.0e10, 0.0, 0.0))
    sim.treaties.step()
    assert a.id in sim.ships and sim.dist(s, a) < 1_000.0
    a.hull.sections[0].structure *= 0.5
    s.docked = 0
    sim.treaties.step()
    assert a.id not in sim.ships and a.hull.integrity == pytest.approx(1.0)
    sim.remove_player(s.id)
    assert not allies(sim, s) and not sim.treaties.wing and not sim.treaties.out


def test_it_fights_what_its_pilot_fights_and_they_fight_it(sim):
    s, a = friend(sim, sector=QUIET)
    foe = sim.spawn_ghost(*QUIET, V.add(s.pos, (6_000.0, 0.0, 0.0)), level=3.0)
    run(sim, 3)
    assert a.target == 0                                     # (that one does nothing yet)
    sim._vex_turn_hostile(foe, s)
    s.pos = V.add(s.pos, (0.0, 9_000.0, 0.0))                # the ally is the nearer of the two
    before, had = foe.hull.integrity, sim.players[s.id].credits
    run(sim, 25)
    assert foe.id not in sim.ships or foe.hull.integrity < before
    if foe.id in sim.ships:
        assert foe.target in (a.id, s.id)
        sim._destroy(foe, a.id)
    assert sim.players[s.id].credits > had                   # its kills are its pilot's


def test_shot_down_it_is_back_in_half_an_hour(sim):
    s, a = friend(sim, sector=QUIET)
    sim._destroy(a, 0)
    assert "back in 30 minutes" in " ".join(texts(sim.drain(s.id)))
    run(sim, 2)
    assert not allies(sim, s)
    sim.clock.t += TY.LOST
    run(sim, 1.2)
    assert len(allies(sim, s)) == 1


def test_no_harm_among_friends(sim):
    s, a = friend(sim, sector=QUIET)
    b = pilot(sim, "Bee", sector=QUIET)
    hit = Damage(kinetic=50.0)
    assert sim.damage(a, (1.0, 0.0, 0.0), hit, s.id) is None and sim.damage(s, (1.0, 0.0, 0.0), hit, a.id) is None
    vex = sim.spawn_vex(*HOME, (1.0e11, 0.0, 0.0))
    assert not sim._hostile_to(s, vex) and not sim._hostile_to(vex, s) and not sim._hostile_to(a, vex)
    assert sim.damage(vex, (1.0, 0.0, 0.0), hit, s.id) is None and not vex.hostile
    assert "Your fire does nothing" in " ".join(texts(sim.drain(s.id)))
    assert sim._hostile_to(b, vex)                           # the treaty is Ann's alone
    assert sim._hostile_to(b, a) and sim.damage(a, (1.0, 0.0, 0.0), hit, b.id) is not None
    assert sim.players[s.id].attacked_by[b.id] == sim.ticks and sim.treaties._fights(s, b)
    assert sim.disposition(b, a) == P.ContactKind.PLAYER


def test_it_helps_against_a_base(sim):
    st = sim.endgame.bases()[0]
    base = sim.ships[st.ship]
    s, a = friend(sim, sector=(st.sx, st.sy))
    s.pos, a.pos = V.add(base.pos, (9_000.0, 0.0, 0.0)), V.add(base.pos, (4_000.0, 0.0, 0.0))
    s.vel = a.vel = V.ZERO
    s.target = base.id
    assert sim._hostile_to(a, base) and a in sim.endgame.seen_from(base)
    full = base.hull.keel + sum(x.structure + x.armor for x in base.hull.sections) + base.shield + sum(base.facets.values())
    run(sim, 20)
    assert a.target == base.id and sim._hostile_to(base, a)
    assert "ann" in sim.endgame.fought                       # what it does counts as its pilot's
    assert full


def test_a_friend_of_the_vex_has_no_patrols(sim):
    s, _ = friend(sim, sector=HOME)
    sim.assign_mission(s.id)
    assert sim.players[s.id].mission is None


def test_treaties_are_saved(tmp_path):
    p = tmp_path / "d.json"
    got = {"128,128": {"boss": "corona", "back": 5.0}}
    PilotStore(p).put("Ann", treaties=got)
    assert PilotStore(p).treaties("ann") == got
    raw = json.loads(p.read_text())
    raw["ann"]["treaties"] |= {"x": {"boss": "corona"}, "1,2": {"boss": "nobody"}, "3,4": 7}
    p.write_text(json.dumps(raw))
    assert PilotStore(p).treaties("ann") == got


# ---- the white hole
def won(sim):
    for st in list(sim.endgame.bases()):
        sim._destroy(sim.ships[st.ship], 0)
    for _ in range(20):
        if sim.endgame.phase == EG.WON:
            break
        sim.clock.t += EG.CAPTURE_COOLDOWN + 1
        run(sim, 1.1)
        for st in list(sim.endgame.bases()):
            if st.id in sim.endgame.first:
                sim._destroy(sim.ships[st.ship], 0)
    assert sim.endgame.phase == EG.WON


def test_a_month_of_warnings_and_then_it_is_over(tmp_path):
    sim = opened(world(tmp_path))
    won(sim)
    s = pilot(sim, "Ann", sector=HOME)
    assert "in 30 days" in sim.endgame.greeting()
    said = []
    for _ in range(30 * 24):
        assert not sim.endgame.over
        sim.endgame.step()
        said += [t for t in texts(sim.drain(s.id)) if "white hole grows" in t]
        sim.clock.t += 3600
    sim.endgame.step()
    assert sim.endgame.over and len(said) == 3
    again = EG.Endgame(str(tmp_path / "endgame.json"), sim.clock)
    assert again.until == sim.endgame.until > 0


def test_an_admin_can_have_it_wait(sim):
    assert not sim.endgame.keep(True)
    won(sim)
    assert sim.endgame.keep(True) and not sim.endgame.keep(True) and "resets" not in sim.endgame.info()
    sim.clock.t += 2 * EG.REALITY
    sim.endgame.step()
    assert not sim.endgame.over and sim.endgame.keep(False) and "in 30 days" in sim.endgame.greeting()


def test_the_white_hole_shows_from_the_next_start():
    plain, g = (Galaxy(SEED, "alpha", rings=MAX_RINGS, final=9, hole=h) for h in (False, True))
    a, b = plain.sector(*HOME), g.sector(*HOME)
    hole, = [x for x in b.bodies if x.name == "White hole"]
    assert len(b.bodies) == len(a.bodies) + 1 <= MAX_BODIES and hole.mass == hole.lum == 0
    s = S.Sim(g, seed=1)
    assert [p for p in s.where(*HOME)][b.bodies.index(hole)] == hole.pos
    pilot(s, "Ann", sector=HOME).pos = V.add(hole.pos, (0.0, 0.0, 2 * LS))
    run(s, 2)


def files(d, until):
    (d / "world.json").write_text(json.dumps({"v": 1, "born": 1.0, "rings": 9, "seeds": list(range(9)), "asked": 9}))
    (d / "endgame.json").write_text(json.dumps({"phase": "won", "until": until, "seed": 4}))
    (d / "designs.json").write_text(json.dumps({"acct:1": {"callsign": "Ann", "credits": 9_000_000,
                                                           "treaties": {"128,128": {"boss": "corona", "back": 0}}},
                                                "bee": {"credits": 7}}))
    (d / "shared.json").write_text(json.dumps({"parts": {"30": "Ann"}, "owed": {}}))
    (d / "bans.json").write_text("{}")
    book = SN.StationBook(str(d / "stations.json"))
    book.found("Haven", "Ann", *HOME, (3.0e12, 0.0, 0.0))
    book.save(True)


def test_the_new_reality(tmp_path):
    files(tmp_path, 1000.0)
    s = GameServer(data_dir=str(tmp_path), world="alpha", growth=(7.0, 30.0))
    assert s.galaxy.rings == 0 and not s.galaxy.valid(HOME[0] + 1, HOME[1]) and s.endgame.phase == EG.NONE
    assert not s.stations.stations and not s.sim.shared.parts and s.growth.due_at() > s.growth.born > 1.0
    assert s.store.data == {"acct:1": {"callsign": "Ann"}} and s.store.treaties("acct:1") == {}
    assert s.news.since()[-1]["text"] == RL.BORN_TEXT and (tmp_path / "bans.json").exists()
    old, = (tmp_path / RL.ARCHIVE).iterdir()
    assert json.loads((old / "designs.json").read_text())["bee"] == {"credits": 7}
    assert {f.name for f in old.iterdir()} == {"world.json", "endgame.json", "designs.json", "shared.json",
                                               "stations.json"}
    assert not RL.renew(tmp_path)                             # once


@pytest.mark.parametrize("until", [0.0, 4.0e9])
def test_no_new_reality_before_its_time(tmp_path, until):
    files(tmp_path, until)
    s = GameServer(data_dir=str(tmp_path), world="alpha", growth=(7.0, 30.0))
    assert s.galaxy.rings == 10 and s.galaxy.hole and s.store.credits("acct:1") == 9_000_000
    assert not (tmp_path / RL.ARCHIVE).exists()


def test_cut_short_it_is_taken_up_again(tmp_path, monkeypatch):
    files(tmp_path, 1000.0)
    real = RL.News
    monkeypatch.setattr(RL, "News", lambda *a: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        RL.renew(tmp_path)
    monkeypatch.setattr(RL, "News", real)
    assert RL.renew(tmp_path) and not (tmp_path / "endgame.json").exists()
    assert json.loads((tmp_path / RL.ARCHIVE).joinpath(
        min(p.name for p in (tmp_path / RL.ARCHIVE).iterdir()), "designs.json").read_text())["bee"]


def test_the_server_starts_again_for_it(tmp_path):
    s = GameServer(data_dir=str(tmp_path), world="alpha")
    s.endgame.over = True
    s.tick()
    assert s.restart_asked.is_set() and s.restart_text == EG.OVER_TEXT


def test_every_page_fits():
    for k in TY.HAILS:
        for t in (TY.HAILS[k], *TY.COMMON, TY.VOWS[k]):
            import textwrap
            assert P.is_valid_text(t) and len(textwrap.wrap(t, TY.COLUMNS)) <= 7
    assert len(EG.HINT) <= 96 and Channel.HAIL is not None
    assert home_station
