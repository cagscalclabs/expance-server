"""The Time-shifters' war of resources (fleet.py, endgame.py), and what pilots are told of it."""
import random

import pytest

from expance_server import endgame as EG
from expance_server import fleet as FL
from expance_server import helptables as HT
from expance_server import panel as PN
from expance_server import protocol as P
from expance_server import stations as SN
from expance_server import treaty as TY
from expance_server.galaxy import HOME
from expance_server.protocol import PanelId, PanelKey

from tests.test_endgame import Clock, OUT, by_base, home_station, opened, pilot, run, world
from tests.test_sim import texts

DAY = 86400.0


@pytest.fixture
def sim():
    return world()


def striking(sim):
    """A raid on Haven, just begun."""
    st = home_station(sim)
    opened(sim)
    sim.clock.t = sim.endgame.next_raid
    run(sim, 1.1)
    sim.clock.t += EG.WARNING
    run(sim, 1.1)
    assert sim.endgame.raid["state"] == "fight"
    return st


# ---- the treasury
def test_a_day_buys_all_three_classes():
    f = FL.Fleet()
    f.supply(5, 0.0)
    assert {c.kind for c in f.crafts} == {0, 1, 2} and 6 <= len(f.crafts) <= 10
    assert f.credits + sum(c.cls.price for c in f.crafts) == 5 * FL.INCOME
    assert f.credits < min(c.price for c in FL.CLASSES)


def test_nobody_fighting_them_does_not_make_them_endless():
    f = FL.Fleet()
    for d in range(30):
        f.supply(5, d * DAY)
    assert f.worth() <= 5 * FL.INCOME * FL.HOLD_DAYS and f.strength() == "overwhelming"
    f.crafts.clear()
    f.credits = 0
    assert f.strength() == "no ships left"
    f.supply(1, 31 * DAY)                                  # one base left: a fifth
    assert f.worth() == FL.INCOME


def test_mending_takes_time_and_credits_and_comes_first():
    f = FL.Fleet(crafts=[FL.Craft(1, 2, FL.OUT, ship=9)], next_id=2)
    c = f.crafts[0]
    f.home(c, 0.5, {}, 0.0)
    assert c.state == FL.WAITING and not f.ready()         # nothing to pay it with
    f.supply(1, 100.0)
    assert c.state == FL.REPAIR and c.until == 100.0 + FL.REPAIR_TIME / 2
    assert f.worth() == round(FL.INCOME * FL.HOLD_DAYS) - round(10_000 * FL.REPAIR_SHARE / 2)
    assert not f.mend(c.until - 1) and f.mend(c.until) and c in f.ready() and c.left == 1.0


def test_a_scratch_needs_no_yard():
    f = FL.Fleet(crafts=[FL.Craft(1, 0, FL.OUT, ship=9)])
    f.home(f.crafts[0], 0.95, {}, 0.0)
    assert f.ready() and f.crafts[0].hull is None


def test_the_file_keeps_it():
    f = FL.Fleet()
    f.supply(5, 7.0)
    f.next_supply = 99.0
    f.home(f.crafts[0], 0.4, {"keel": 0.4}, 7.0)
    assert FL.Fleet.from_json(f.to_json()) == f


# ---- in space
def test_a_destroyed_raider_is_gone_until_the_next_supply(sim):
    striking(sim)
    f = sim.endgame.fleet
    s = pilot(sim, "Ann", sector=HOME)
    n = len(f.crafts)
    sim._destroy(sim.ships[next(iter(sim.endgame.raiders))], s.id)
    run(sim, 1.1)
    assert len(f.crafts) == n - 1 and f.lost == 1
    sim.clock.t += 3600
    run(sim, 1.1)
    assert len(f.crafts) == n - 1
    sim.clock.t = f.next_supply
    run(sim, 1.1)
    assert len(f.crafts) >= n and f.lost == 0 and f.next_supply > sim.clock.t + DAY - 10
    assert any("1 Time-shifter ship destroyed" in item["text"] for item in sim.news.items)


def test_a_hurt_one_breaks_off_and_comes_back_mended(sim):
    striking(sim)
    e, f = sim.endgame, sim.endgame.fleet
    v = sim.ships[next(iter(e.raiders))]
    c = f.by_ship(v.id)
    v.hull.keel = v.hull.max_keel * 0.3
    run(sim, 1.1)
    assert v.flee_at and v.id in sim.ships
    run(sim, FL.FLEE_TICKS / P.TICK_RATE + 1.1)
    assert v.id not in sim.ships and v.id not in e.raiders
    if c in f.crafts:                                      # (unless Haven's guns got it first)
        assert c.state in (FL.REPAIR, FL.WAITING) and f.lost == 0
        f.credits = 10_000
        f.mend(sim.clock.t)
        assert c.state == FL.REPAIR and f.mend(c.until) and c.state == FL.READY


def test_a_sector_runs_out_of_guards(sim):
    opened(sim)
    st, base, s = by_base(sim, off=400_000.0)
    s.hull.scale(1e6)
    f = sim.endgame.fleet
    f.crafts = f.crafts[:1]
    run(sim, 11.5)
    ids = set(sim.endgame.swarms[st.id].ids)
    assert len(ids) == 1
    sim._destroy(sim.ships[ids.pop()], s.id)
    sim.drain(s.id)
    run(sim, 100)
    assert not sim.endgame.swarms[st.id].ids and not f.crafts
    assert sum("no ship to spare" in t for t in texts(sim.drain(s.id))) == 1


def test_guards_left_alone_go_back_to_the_fleet(sim):
    opened(sim)
    st, base, s = by_base(sim, off=400_000.0)
    s.hull.scale(1e6)
    run(sim, 11.5)
    n = len(sim.endgame.fleet.crafts)
    assert any(c.state == FL.OUT for c in sim.endgame.fleet.crafts)
    s.sx, s.sy = HOME
    sim.endgame.swarms[st.id].seen -= EG.SWARM_RESET
    run(sim, 1.1)
    assert len(sim.endgame.fleet.crafts) == n and not any(c.state == FL.OUT for c in sim.endgame.fleet.crafts)


def test_no_raid_with_too_few_ships(sim):
    home_station(sim)
    opened(sim)
    sim.endgame.fleet.crafts = sim.endgame.fleet.crafts[:1]
    sim.clock.t = sim.endgame.next_raid
    run(sim, 1.1)
    assert sim.endgame.raid is None and sim.endgame.next_raid > sim.clock.t


def test_a_restart_changes_nothing_and_an_older_file_gets_a_fleet(tmp_path):
    clock = Clock()
    sim = world(tmp_path, clock)
    striking(sim)
    e = sim.endgame
    v = sim.ships[next(iter(e.raiders))]
    c = e.fleet.by_ship(v.id)
    v.hull.keel = v.hull.max_keel * 0.9
    n = len(e.fleet.crafts)
    e.checkpoint()
    SN.save_hulls(sim)
    sim.book.save(True)
    sim = world(tmp_path, clock)
    run(sim, 1.1)
    f = sim.endgame.fleet
    assert len(f.crafts) == n and len(sim.endgame.raiders) == len(sim.endgame.raid["ships"])
    again = sim.ships[next(x for x in f.crafts if x.id == c.id).ship]
    assert again.hull.keel <= again.hull.max_keel * 0.91
    import json
    d = json.loads((tmp_path / "endgame.json").read_text())
    del d["fleet"]
    d["raid"] = None
    (tmp_path / "endgame.json").write_text(json.dumps(d))
    sim = world(tmp_path, clock)
    run(sim, 1.1)
    assert sim.endgame.fleet.crafts


# ---- what pilots are told
def rows(sim, pid):
    return PN._rows_missions(sim, pid, sim.ships[pid])


def test_the_missions_screen_has_a_section(sim):
    s = pilot(sim, "Ann", sector=HOME)
    assert not any("invasion" in r.cells for r in rows(sim, s.id))
    sim.endgame.start("Ann")
    assert rows(sim, s.id)[1].cells == "Something is coming||in 7 days"
    st = home_station(sim)
    sim.clock.t += EG.COUNTDOWN
    run(sim, 1.2)
    sim.clock.t = sim.endgame.next_raid
    run(sim, 1.1)
    got = PN._rows_invasion(sim)
    assert got[1].cells == f"Raid: {st.name}||in 15 min" and got[1].act == ("raid", *OUT)
    for r in got:
        assert len(r.cells) <= P.PANEL_CELL and all(len(x) <= 39 for x in r.detail.split("|"))
    said = " ".join(r.cells + r.detail for r in got)
    assert "Epoch" not in said and "five" not in said and " base" not in said      # (to be found out)
    sim.players[s.id].charted.add(OUT)
    key = lambda k, row=0: sim.panel_op(s.id, P.PanelOp(PanelId.MISSIONS, 2, row, k, ""))
    key(PanelKey.OPEN)
    assert key(PanelKey.ENTER, 2).note == ""               # nothing to be done about their fleet here
    assert key(PanelKey.ENTER, 1).note == "Course set." and s.course is not None


def test_the_pda_has_the_summaries(sim):
    s = pilot(sim, "Ann", sector=HOME)
    opened(sim)
    got = [x["text"] for x in sim.news.items if x["text"].startswith("TACTICAL SUMMARY")]
    assert len(got) == 2 and "7 days" in got[0] and all(c.name in got[1] for c in FL.CLASSES)
    assert "6 to 12 hours" in got[1] and "15 minutes" in got[1] and "former enemies" in got[1].lower()
    assert not any(w in t for t in got for w in ("Epoch", "five", "destroy their base", "{"))
    assert not any("TACTICAL" in t for t in texts(sim.drain(s.id)))      # too long for a calculator
    assert sim.endgame.info()["supply"] == round(sim.endgame.fleet.next_supply)
    assert any("once a day" in t for t in TY.COMMON)       # an ally tells the rest


def test_the_website_does_not_tell_the_end():
    from pathlib import Path
    site = Path(EG.__file__).parent / "site"
    text = (site / "help.html").read_text() + (site / "index.html").read_text() + (site / "map.html").read_text() \
        + HT.items() + HT.rounds() + HT.launchers()
    for word in ("nvasion", "nvader", "hifter", "emporal", "white hole"):
        assert word not in text, word
