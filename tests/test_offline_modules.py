"""A module switched off on the Systems screen stays off across a login and a
server restart, until the pilot switches it on again (or fits another part)."""
import asyncio
import dataclasses

import pytest

from expance_server import cloak as CL
from expance_server import protocol as P
from expance_server import ships as SH
from expance_server import transport as TR
from expance_server import workshop as WS
from expance_server.combat import Hull
from expance_server.store import PilotStore
from tests.test_session import PATROL, Client, run
from tests.test_physics import WARDEN, sol


def gun(design):
    return next((i, k) for i, r in enumerate(design.slots) for k, p in enumerate(r)
                if p and SH.PARTS[p].is_weapon)


def test_offline_lasts_through_a_login_and_a_restart(tmp_path):
    sec, slot = gun(SH.TEMPLATES[0].design)

    async def shown(c):
        c.send(P.SystemsOp(WS.OP_QUERY, 0, 0, 0))
        m, _ = await c.until(lambda m: isinstance(m, P.Systems))
        return next(r.plates & 0x80 for r in m.rows if (r.section, r.slot) == (sec, slot))

    async def leave(c):
        c.send(P.Bye())
        assert await c.closed()
        await asyncio.sleep(0.05)

    async def first(server, port):
        c = await Client.connect(port)
        await c.play("Kai", PATROL)
        assert not await shown(c)
        c.send(P.SystemsOp(WS.OP_POWER, sec, slot, 0))
        await c.until(lambda m: isinstance(m, P.Systems))
        assert await shown(c)
        await leave(c)
        c = await Client.connect(port)                  # the same server
        await c.play("Kai", PATROL)
        assert await shown(c)
    run(first, data_dir=str(tmp_path))

    async def second(server, port):
        c = await Client.connect(port)
        await c.play("Kai", PATROL)
        assert await shown(c)
        sim = server.sim
        s = next(x for x in sim.ships.values() if x.name == "Kai")
        await asyncio.sleep(0.2)
        assert s.hull.module_at(sec, slot).off
        c.send(P.SystemsOp(WS.OP_POWER, sec, slot, 1))
        await c.until(lambda m: isinstance(m, P.Systems))
        await leave(c)
    run(second, data_dir=str(tmp_path))      # read back from the file
    assert PilotStore(tmp_path / "designs.json").offline_slots("Kai") == {}


def off(sim, pid, s, part, on=0):
    m = s.hull.by_part[part][0]
    return m, sim.systems(pid, WS.OP_POWER, m.section, m.slot, on).text


def test_another_part_in_the_slot_is_not_off():
    sim, pid, s = sol()
    st, w = sim.players[pid], s.weapons[0]
    m = s.hull.modules[w.module_index]
    st.offline_slots = {(w.section, w.slot): int(w.part)}
    WS.switch(s, st)
    assert m.off and not m.online
    st.offline_slots = {(w.section, w.slot): int(w.part) + 1}
    WS.switch(s, st)
    assert not m.off and m.online


def fitted(*parts):
    """A Warden in space with `parts` in place of its armor and hold."""
    slots, left = [list(r) for r in WARDEN.slots], list(parts)
    for r in slots:
        for k, p in enumerate(r):
            if left and p in (SH.PartId.ARMOR, SH.PartId.CARGO_HOLD):
                r[k] = left.pop()
    assert not left
    sim, pid, s = sol()
    s.design = dataclasses.replace(WARDEN, slots=tuple(map(tuple, slots)))
    s.hull = Hull(s.design)
    s.docked = None
    s.shield, s.capacitor = 1e6, s.hull.stats.capacitor
    sim._step_player(s)
    return sim, pid, s


def test_a_shield_emitter_off_has_no_facet_and_draws_nothing():
    sim, pid, s = fitted()
    part = next(p for p in SH.SHIELDS if p in s.hull.by_part)
    draw = s.req[P.System.SHIELDS]
    assert s.facets and draw > 0
    for m in s.hull.by_part[part]:
        assert "set offline" in sim.systems(pid, WS.OP_POWER, m.section, m.slot, 0).text
    s.shield_cd = 0
    sim._step_player(s)
    assert not s.facets and s.req[P.System.SHIELDS] == 0
    m, _ = off(sim, pid, s, part, on=1)
    sim._step_player(s)
    assert set(s.facets) == {m.section} and s.shield < 0.1 * sum(s.facet_max().values())   # (it charges anew)


def test_a_weapon_off_draws_nothing_and_does_not_fire():
    sim, pid, s = fitted()
    draw, w = s.req[P.System.WEAPONS], s.weapons[0]
    n = len(s.weapons)
    sim.systems(pid, WS.OP_POWER, w.section, w.slot, 0)
    sim._step_player(s)
    assert s.req[P.System.WEAPONS] == pytest.approx(draw * (n - 1) / n)
    assert not sim._weapon_ready(s, w)
    assert sim.status_msg(pid).weapons[0].state == P.WeaponState.OFF
    gun = s.hull.modules[w.module_index]
    gun.off, gun.scrambled = False, 3.0
    assert sim.status_msg(pid).weapons[0].state == P.WeaponState.SCRAMBLED
    gun.hp = 0.0
    assert sim.status_msg(pid).weapons[0].state == P.WeaponState.OFFLINE


def test_the_selection_passes_weapons_switched_off():
    sim, pid, s = fitted(SH.PartId.ROCKET_POD, SH.PartId.TORPEDO_TUBE)
    sim._arm(s)
    kinds = list(dict.fromkeys(w.part for w in s.weapons))
    assert len(kinds) >= 3

    def power(part, on):
        for w in s.weapons:
            if w.part == part:
                sim.systems(pid, WS.OP_POWER, w.section, w.slot, on)

    def selected():
        return s.weapons[s.weapon_sel].part

    def seen():
        got = set()
        for _ in range(2 * len(s.weapons)):
            sim.action(pid, P.Action.NEXT_WEAPON)
            got.add(selected())
        return got
    assert seen() == set(kinds)
    power(kinds[1], 0)
    assert seen() == set(kinds) - {kinds[1]}
    gone = selected()
    power(gone, 0)                                      # the selected type: on to the next
    left = set(kinds) - {kinds[1], gone}
    assert selected() in left and seen() == left
    for k in left:
        power(k, 0)
    sim.action(pid, P.Action.NEXT_WEAPON)               # none on: nothing to pass to
    power(kinds[1], 1)
    assert selected() == kinds[1]


def test_the_cloak_drops_and_the_teleporter_is_refused():
    sim, pid, s = fitted(SH.PartId.CLOAK, SH.PartId.QTEL)
    CL.toggle(sim, s)
    assert s.cloak_on and TR._teleporter(s) is not None
    off(sim, pid, s, SH.PartId.CLOAK)
    off(sim, pid, s, SH.PartId.QTEL)
    CL.step(sim)
    assert not s.cloak_on and not s.cloaked and "switched off" in CL.problem(s)
    assert TR._teleporter(s) is None


def test_only_what_fights_switches_off():
    sim, pid, s = fitted()
    parts = [p for p in s.hull.by_part if not SH.switchable(p)]
    assert SH.PartId.BRIDGE in parts and len(parts) >= 4
    for part in parts:
        refused(sim, pid, s, part)


def refused(sim, pid, s, part):
    m, said = off(sim, pid, s, part)
    assert said.startswith("Only weapons") and len(said) <= 60
    assert not m.off and not sim.players[pid].offline_slots
    sim.players[pid].offline_slots = {(m.section, m.slot): int(part)}     # (saved before the rule)
    WS.switch(s, sim.players[pid])
    assert m.online and not any(r.plates & 0x80 for r in WS.systems_msg(sim, pid).rows)
    sim.players[pid].offline_slots = {}


def test_a_bad_record_is_ignored():
    store = PilotStore()
    for raw in (None, 3, "x", [[1, 2]], [[1, "a", 3]], [[1, 2, 300]], [[True, 0, 1]]):
        store.data["kai"] = {"design": None, "offline": raw}
        assert store.offline_slots("Kai") == {}


def test_status_tells_the_standing_orders():
    sim, pid, s = fitted()
    assert sim.status_msg(pid).orders == 0
    s.shield_face = True
    assert sim.status_msg(pid).orders == P.Orders.SHIELDS_FACE
    s.shield_face, s.point_defense = False, True
    m = sim.status_msg(pid)
    assert m.orders == P.Orders.POINT_DEFENSE
    assert P.decode_frame(P.encode(m)).orders == m.orders
