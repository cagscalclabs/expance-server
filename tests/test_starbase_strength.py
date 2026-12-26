"""What a pilot's starbase makes of its modules: weapons, shields and armor
worth more than aboard a ship, and the advanced modules."""
import pytest

from expance_server import panel as PN
from expance_server import ships as SH
from expance_server import sim as S
from expance_server import stations as SN
from expance_server.protocol import PanelId, PanelKey
from expance_server.ships import PartId as Pt
from expance_server.tech import StatId
from tests.test_stations import (Clock, dock_at, key, open_station, out_in_space, owned_station, pilot,  # noqa: F401
                                 clock, row_of, world)


def refitted(world, st, *modules):
    st.slots = SN.STATION_MAX_SLOTS
    st.modules = [st.modules[0], *([p, dict(lv)] for p, lv in modules)]
    SN.refit(world, st)
    return world.ships[st.ship]


def run(world, seconds):
    for _ in range(round(seconds * S.CK.TICK_RATE)):
        world.step()


def test_shields_and_plates_are_worth_half_as_much_again(world, clock):
    pid, s, st = owned_station(world, clock)
    o = refitted(world, st, (Pt.SHIELD, {}), (Pt.ARMOR, {}))
    t = SH.PARTS[Pt.SHIELD].tech
    assert world.shield_max(o) == pytest.approx(1.5 * t.pool)
    base = o.hull.frame.base_armor
    assert max(x.max_armor for x in o.hull.sections) == pytest.approx(base + 1.5 * SH.PARTS[Pt.ARMOR].tech.points)
    assert min(x.max_armor for x in o.hull.sections) == base
    assert o.might == 1.5
    o.shield, o.shield_cd = 0.0, 0
    run(world, 2)
    assert o.shield == pytest.approx(min(1.5 * t.pool, 2 * 1.5 * t.recharge), rel=0.15)
    run(world, 60)
    assert o.shield == pytest.approx(1.5 * t.pool)
    assert max(k for k in world._shield_sections(o) if k != 255) == 100
    # a ship's are as ever
    assert s.ward == 1.0
    # and it all comes back the same after a restart, damage and all
    o.hull.sections[0].armor = o.hull.sections[0].max_armor / 2
    st.hull = SN.hull_state(o.hull)
    armor = [x.max_armor for x in o.hull.sections]
    again = SN.spawn(world, st)
    assert [x.max_armor for x in again.hull.sections] == armor
    assert again.hull.sections[0].armor == pytest.approx(armor[0] / 2, rel=0.01)


def test_the_time_shifters_bases_are_no_stronger(world, clock):
    pid, s, st = owned_station(world, clock)
    st.faction = "x"
    o = SN.spawn(world, st)
    assert o.ward == 1.0


def test_the_advanced_modules_fit_a_starbase(world, clock):
    pid, s, st = owned_station(world, clock, credits=500_000)
    st.steel, st.slots = 5000, SN.STATION_MAX_SLOTS
    me = world.players[pid]
    tab = len(PN._tabs(world, s)) - 1
    names = lambda who: [r.cells.split("|")[0] for r in PN._rows(world, who) if r.act[:1] == ("fit",)]
    open_station(world, pid, tab)
    assert "Advanced shields" not in names(pid)
    me.unlocked = me.unlocked | {Pt.ADVANCED_SHIELDS}
    assert "Advanced shields" in names(pid) and "Advanced emitter" not in names(pid)
    # a member without it is not offered it, but can upgrade the one there is
    st.members = ["Bob"]
    bob, sb = pilot(world, "Bob")
    out_in_space(world, sb)
    dock_at(world, bob, sb, st)
    world.step()
    open_station(world, bob, tab)
    assert "Advanced shields" not in names(bob)
    i = row_of(world, pid, "Advanced shields")
    assert key(world, pid, PanelId.STATION, PanelKey.ENTER, i, tab).note.startswith("Fitted")
    i = row_of(world, bob, "  Boost")
    for _ in range(2):
        key(world, bob, PanelId.STATION, PanelKey.ADD, i, tab)
    assert st.modules[-1][1] == {StatId.GAIN: 2}
    assert key(world, bob, PanelId.STATION, PanelKey.ADD, i, tab).note.startswith("!")     # at the top
    for part in (Pt.ADVANCED_SHIELDS, Pt.ADVANCED_EMITTER):                                # every line fits
        for line in PN.PARTS[part].blurb.split("|"):
            assert len(line) <= 38


def test_they_give_a_starbase_free_levels_while_they_work(world, clock):
    pid, s, st = owned_station(world, clock)
    top = {StatId.POOL: 14, StatId.RECHARGE: 14}
    plain = world.shield_max(refitted(world, st, (Pt.SHIELD, top)))
    o = refitted(world, st, (Pt.SHIELD, top), (Pt.ADVANCED_SHIELDS, {StatId.GAIN: 2}),
                 (Pt.LASER, {StatId.DAMAGE: 14}), (Pt.ADVANCED_EMITTER, {StatId.GAIN: 2}))
    assert world.shield_max(o) == pytest.approx(1.5 * SH.PARTS[Pt.SHIELD].tech.upgraded({StatId.POOL: 17}).pool)
    assert world.shield_max(o) / plain == pytest.approx(1.145, abs=0.01)
    laser = next(w for w in o.weapons if w.part == Pt.LASER)
    best = laser.tech.damage
    assert best == pytest.approx(SH.PARTS[Pt.LASER].tech.upgraded({StatId.DAMAGE: 17}).damage)
    for m in o.hull.modules:
        if m.part in SH.PERSONAL:
            m.hp = 0.0
    world.step()
    assert world.shield_max(o) == pytest.approx(plain)
    assert next(w for w in o.weapons if w.part == Pt.LASER).tech.damage < best
    # saved with it
    again = SN.Station.from_json(st.to_json())
    assert again.modules[2][:2] == [Pt.ADVANCED_SHIELDS, {StatId.GAIN: 2}]
