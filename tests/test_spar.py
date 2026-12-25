"""Dogfights that cost nothing (/spar, spar.py)."""
import asyncio
import copy
import math

import pytest

from expance_server import protocol as P
from expance_server import sim as S
from expance_server import spar as SQ
from expance_server import vec as V
from expance_server.clock import ticks
from expance_server.galaxy import HOME
from expance_server.combat import Damage
from expance_server.ships import ItemId

from .test_physics import WARDEN as SHIP
from .test_commands import game, join, say
from .test_errands import body, clear_vex, go, pilot, world
from .test_login import provider                                    # noqa: F401 (fixture)

HIT, KILL = Damage(kinetic=40.0), Damage(kinetic=1e6)


def two(apart=4000.0, agreed=True):
    """Two pilots near Mars, `apart` m from each other."""
    sim, a, s = world()
    b, t = pilot(sim, SHIP)
    sim.players[a].name, sim.players[b].name = "ACE", "BOB"
    s.name, t.name = "ACE", "BOB"
    clear_vex(sim)
    i = body(sim, "Mars")
    go(sim, s, i, k=6.0, orbit=False)
    go(sim, t, i, k=6.0, orbit=False)
    t.pos = V.add(s.pos, (apart, 0.0, 0.0))
    for x in (s, t):
        x.cargo.clear()
        x.cargo.update({int(ItemId.ROCKET): 5, int(ItemId.STEEL): 2})
    if agreed:
        sim.spars.ask(a, b)
        sim.spars.accept(b)
    said(sim, a), said(sim, b)
    return sim, a, b, s, t


def said(sim, pid):
    out = " / ".join(m.text for m in sim.players[pid].outbox if isinstance(m, P.Msg))
    sim.players[pid].outbox.clear()
    return out


def run(sim, seconds):
    for _ in range(ticks(seconds)):
        sim.step()


def began(**kw):
    sim, a, b, s, t = two(**kw)
    run(sim, 1.1)
    assert (s.spar, t.spar) == (b, a) and (s.target, t.target) == (b, a)
    return sim, a, b, s, t


def state(sim, pid):
    s, st = sim.ships[pid], sim.players[pid]
    return copy.deepcopy(([(x.structure, x.armor) for x in s.hull.sections], [m.hp for m in s.hull.modules],
                          [w.mag for w in s.weapons], dict(s.cargo), s.gas, round(s.shield, 6), st.jobs))


def test_asking_and_answering():
    sim, a, b, s, t = two(agreed=False)
    assert "2 minutes" in sim.spars.ask(a, b)
    assert said(sim, b) == ("Player ACE has requested a dogfight. Damage will not persist. "
                            "Reply /spar accept|reject in chat.")
    assert "Give them a moment" in sim.spars.ask(a, b)
    assert "Nobody has asked" in sim.spars.accept(a)
    assert "Declined" in sim.spars.reject(b) and "BOB declines" in said(sim, a)
    assert "Nobody has asked" in sim.spars.accept(b)
    run(sim, 31)
    sim.spars.ask(a, b)
    run(sim, 122)
    assert "did not answer" in said(sim, a) and "Nobody has asked" in sim.spars.accept(b)
    sim.spars.ask(a, b)
    assert "taken back" in sim.spars.reject(a) and "no longer" in said(sim, b)
    assert sim.spars.ask(a, a) == "That is you."
    run(sim, 31)
    sim.spars.ask(a, b)
    assert "Accepted" in sim.spars.ask(b, a)                  # asking back is a yes
    assert sim.spars.of(a).a == a


def test_the_challenger_flies_there_from_another_sector():
    sim, a, b, s, t = two(agreed=False)
    go(sim, s, body(sim, "Earth"), orbit=False)
    s.sx, s.sy, s.pos = HOME[0] + 1, HOME[1], (0.0, 3e11, 0.0)       # (this map has one sector: the edge)
    if not sim.galaxy.valid(s.sx, s.sy):
        s.sx, s.pos = HOME[0], (-3e11, 3e11, 0.0)
    sim.detect_range = lambda _: 1000.0                       # out of sight all the way
    sim.spars.ask(a, b)
    sim.spars.accept(b)
    assert "on the way to BOB" in said(sim, a)
    for _ in range(ticks(3600)):
        sim.step()
        assert not s.destroyed
        if s.spar:
            break
    assert s.spar == b and s.course is None and not s.warp


@pytest.mark.parametrize("how", ["shot", "crash"])
def test_the_beaten_respawns_and_all_is_as_before(how):
    sim, a, b, s, t = began()
    sim.damage(s, (1.0, 0.0, 0.0), HIT, 0)                     # (a rock: that is part of it)
    before = state(sim, a), state(sim, b)
    snaps = sim.spars.of(a).snaps
    st, points = sim.players[b], dict(sim.players[a].points)
    st.blueprints = {24}
    sim.damage(s, (1.0, 0.0, 0.0), HIT, b)
    t.cargo[int(ItemId.ROCKET)] = 1
    t.gas.clear()
    if how == "shot":
        sim.damage(t, (1.0, 0.0, 0.0), KILL, a)
    else:
        sim._crash(t, body(sim, "Mars"))
    assert t.destroyed and not s.spar and not t.spar and not sim.spars.live
    assert state(sim, a)[3] == snaps[a].cargo and s.hull is snaps[a].hull
    assert "You won" in said(sim, a) and "ACE won" in said(sim, b)
    run(sim, S.RESPAWN_TICKS / P.TICK_RATE + 0.2)
    assert not t.destroyed and t.hull is snaps[b].hull and not sim.spars.back
    now = state(sim, b)
    assert now[2] == before[1][2] and now[3] == before[1][3]
    assert sum(now[4].values()) == pytest.approx(sum(before[1][4].values()), abs=0.01)
    assert min(m.hp for m in t.hull.modules) > 0
    assert t.cargo is st.cargo and s.cargo is sim.players[a].cargo
    assert st.blueprints == {24} and st.combat["deaths"] == 0 and sim.players[a].combat["kills"] == 0
    assert sim.players[a].points == points and not sim.duels.live and not st.attacked_by


def test_a_damaged_ship_is_not_repaired_by_it():
    sim, a, b, s, t = two()
    for _ in range(3):
        sim.damage(s, (1.0, 0.0, 0.0), HIT, 0)
    armor = [x.armor for x in s.hull.sections]
    run(sim, 1.1)
    snap = [x.armor for x in sim.spars.of(a).snaps[a].hull.sections]
    sim.damage(t, (1.0, 0.0, 0.0), KILL, a)
    assert [x.armor for x in s.hull.sections] == snap
    assert sum(snap) < sum(x.max_armor for x in s.hull.sections)
    assert sum(snap) == pytest.approx(sum(armor), abs=5)


def test_it_goes_with_pvp_off_and_in_the_no_combat_zone():
    sim, a, b, s, t = two()
    sim.pvp = False
    assert not sim._hostile_to(s, t)
    sim.in_safe_zone = lambda s: True
    run(sim, 1.1)
    assert sim._hostile_to(s, t) and sim.disposition(s, t) == P.ContactKind.HOSTILE
    assert sim.damage(t, (1.0, 0.0, 0.0), HIT, a) is not None
    sim.spars.reject(b)
    assert not sim._hostile_to(s, t) and sim.damage(t, (1.0, 0.0, 0.0), HIT, a) is None


def test_a_hit_begins_it_and_what_is_in_flight_after_it_does_nothing():
    sim, a, b, s, t = two()
    full = state(sim, b)
    assert sim.damage(t, (1.0, 0.0, 0.0), HIT, a) is not None and s.spar == b
    sim.spars.reject(a)
    assert "ACE called the dogfight off" in said(sim, b) and state(sim, b) == full
    assert sim.damage(t, (1.0, 0.0, 0.0), KILL, a) is None and not t.destroyed
    run(sim, 11)
    assert sim.damage(t, (1.0, 0.0, 0.0), HIT, a) is not None          # (a real attack now)


def test_an_outsider_ends_it_and_their_hit_counts():
    sim, a, b, s, t = began()
    sim.damage(t, (1.0, 0.0, 0.0), HIT, a)
    v = sim.spawn_vex(*HOME, V.add(t.pos, (0.0, 3000.0, 0.0)))
    snap = sim.spars.of(b).snaps[b]
    sim.damage(t, (0.0, 1.0, 0.0), KILL, v.id)
    assert not sim.spars.live and t.hull is snap.hull and t.destroyed
    assert not t.cargo and sim.players[b].combat["deaths"] == 1 and not s.destroyed


@pytest.mark.parametrize("how", ["dock", "warp", "far", "quiet", "gone"])
def test_how_it_is_called_off(how):
    sim, a, b, s, t = began()
    before = sim.spars.of(a).snaps[a].cargo.copy()
    sim.damage(s, (1.0, 0.0, 0.0), HIT, b)
    s.cargo.clear()
    if how == "dock":
        sim._dock(t, 0)
        assert not s.spar                                     # at once: nothing can be sold first
    elif how == "warp":
        t.warp = True
    elif how == "far":
        t.pos = V.add(s.pos, (60_000.0, 0.0, 0.0))
    elif how == "gone":
        sim.ship_state(b)
        sim.remove_player(b)
    run(sim, 125 if how == "quiet" else 1.1)
    assert not s.spar and not sim.spars.live and s.cargo == before
    assert "Dogfight off" in said(sim, a)


def test_a_docked_pilot_is_waited_for():
    sim, a, b, s, t = two()
    t.docked = 0
    run(sim, 3)
    assert not s.spar and "undock to begin" in said(sim, b)
    t.docked = None
    t.pos = V.add(s.pos, (3000.0, 0.0, 0.0))
    run(sim, 1.1)
    assert s.spar == b


def test_what_is_saved_meanwhile_is_from_before():
    sim, a, b, s, t = began()
    before = sim.ship_state(b, leaving=False)
    hold = dict(t.cargo)
    sim.damage(t, (1.0, 0.0, 0.0), HIT, a)
    t.cargo.clear()
    now = sim.ship_state(b, leaving=False)
    assert all(now[k] == before[k] for k in ("sections", "keel", "modules", "mags", "gas", "capacitor"))
    assert sim.spars.cargo(b) == hold
    sim.damage(t, (1.0, 0.0, 0.0), KILL, a)
    assert sim.ship_state(b, leaving=False)["sections"] == before["sections"]
    left = sim.ship_state(b)                                  # signing off as a wreck
    assert left["sections"] == before["sections"] and left["mags"] == before["mags"] and t.cargo == hold


def test_the_missions_and_the_hold_wait():
    sim, a, b, s, t = began()
    key = P.PanelOp(P.PanelId.MISSIONS, 2, 0, P.PanelKey.OPEN)
    sim.panel_op(a, key)
    got = sim.panel_op(a, P.PanelOp(P.PanelId.MISSIONS, 2, 0, P.PanelKey.ENTER))
    assert "Not during a dogfight" in got.note
    assert "Not during" in sim.systems(a, 1, 0, 0, 0).text


def test_a_real_exchange_of_fire():
    """Both on target, firing, until one of them is beaten."""
    sim, a, b, s, t = began(apart=2500.0)
    for x, y in ((s, t), (t, s)):
        x.frame = V.Frame(V.norm(sim.rel(x, y)))
    for _ in range(ticks(240)):
        for x, y in ((s, t), (t, s)):
            if not x.destroyed and not y.destroyed:
                x.controls = P.Controls.FIRE
                x.frame.turn_toward(sim.rel(x, y), math.pi)
        sim.step()
        if not sim.spars.live:
            break
    assert s.destroyed != t.destroyed
    run(sim, 8)
    assert not s.destroyed and not t.destroyed and not sim.spars.back
    assert all(x.armor == x.max_armor for y in (s, t) for x in y.hull.sections)


# ---------------------------------------------------------------- the command
def test_the_command(provider):                                    # noqa: F811
    async def body(server, port):
        a = await join(server, port, "ACE", "id-a", launch=True)
        b = await join(server, port, "BOB 2", "id-b", launch=True)
        c = await join(server, port, "CAT", "id-c")
        assert "/spar NAME|accept|reject" in await say(a, "/help")
        assert (await say(a, "/spar")).endswith("Usage: /spar NAME|accept|reject")   # (the daily pay may come first)
        assert "Nobody of that callsign" in await say(a, "/spar DAN")
        assert "CAT is not flying" in await say(a, "/spar cat")
        assert "Launch your ship" in await say(c, "/spar ace")
        assert "requested" in await say(a, "/spar bob 2")
        await asyncio.sleep(0.3)                              # (it goes with the next tick)
        assert "Player ACE has requested a dogfight." in await say(b, "/who")
        assert "Accepted" in await say(b, "/spar accept")
        assert server.sim.spars.of(a.sess.pid).b == b.sess.pid
        await say(a, "/spar reject")
        await asyncio.sleep(0.3)
        assert "called the dogfight off" in await say(a, "/who") and not server.sim.spars.live
        for x in (a, b, c):
            x.close()
    game(provider, body)


def test_grace_is_forgotten_with_the_pilot():
    sim, a, b, s, t = began()
    sim.spars.reject(a)
    assert sim.spars.grace
    sim.remove_player(b)
    assert not sim.spars.grace and not sim.spars.last
    assert SQ.GRACE_TICKS < SQ.QUIET_TICKS
