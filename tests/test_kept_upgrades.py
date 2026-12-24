"""An improved module's upgrades and alloy outlive its coming off the ship."""
import asyncio

import pytest

from expance_server import protocol as P
from expance_server import ships as SH
from expance_server import sim as S
from expance_server import workshop as WS
from expance_server.galaxy import Galaxy
from expance_server.ships import Alloy, ItemId, Kept, PartId
from expance_server.store import PilotStore
from expance_server.tech import StatId

from tests.test_sim import LANCER, PATROL, clear_vex, dock, pilot, texts

WARDEN = SH.TEMPLATES[3].design
LEVELS = {StatId.DAMAGE: 3, StatId.EFFICIENCY: 2}


@pytest.fixture
def world():
    w = S.Sim(Galaxy(7470))
    clear_vex(w)
    return w


def slot_of(d, part, n=0):
    return [(int(s), i) for s, i, p in d.parts() if p.id == part][n]


def swap(d, at, part):
    """The bare design a shipyard sends: `part` (0: nothing) in slot `at`."""
    rows = [list(r) for r in d.slots]
    rows[at[0]][at[1]] = int(part)
    return SH.Design(d.frame, tuple(map(tuple, rows)))


def improved(d, at, alloy=Alloy.TITANIUM, levels=None):
    d = d.with_alloy(*at, alloy) if alloy else d
    for stat, lvl in (LEVELS if levels is None else levels).items():
        d = d.with_level(*at, stat, lvl)
    return d


def test_swapped_off_and_back_it_is_as_it_was():
    at = slot_of(PATROL, PartId.LASER)
    old = improved(PATROL, at)
    off, kept = SH.refit_design(old, swap(old, at, PartId.PLASMA_CANNON))
    assert off.mods is None and off.alloys is None              # not on the plasma cannon
    assert kept == (Kept(PartId.LASER, Alloy.TITANIUM, tuple(sorted(LEVELS.items()))),)
    back, left = SH.refit_design(off, swap(off, at, PartId.LASER), kept)
    assert back == old and left == ()
    two, _ = SH.refit_design(back, swap(back, slot_of(back, PartId.ROCKET_POD), PartId.LASER), left)
    assert two.mods == old.mods                                 # given back once, not copied


def test_moving_a_module_or_changing_ship_keeps_them():
    at = slot_of(PATROL, PartId.LASER)
    pod = slot_of(PATROL, PartId.ROCKET_POD)
    old = improved(PATROL, at)
    moved, left = SH.refit_design(old, swap(swap(old, at, PartId.ROCKET_POD), pod, PartId.LASER))
    assert moved.levels(*pod) == LEVELS and moved.alloy(*pod) == Alloy.TITANIUM
    assert moved.levels(*at) == {} and left == ()
    d = improved(PATROL, slot_of(PATROL, PartId.RADIATOR), levels={StatId.COOLING: 3})
    big, left = SH.refit_design(d, WARDEN)                      # its radiator is in another slot
    assert big.levels(*slot_of(big, PartId.RADIATOR)) == {StatId.COOLING: 3} and left == ()


def test_the_best_goes_in_first_and_stock_parts_leave_nothing():
    at = slot_of(PATROL, PartId.LASER)
    a = Kept(PartId.LASER, Alloy.STEEL, ((StatId.DAMAGE, 1),))
    b = Kept(PartId.LASER, Alloy.STEEL, ((StatId.DAMAGE, 3),))
    bare = swap(PATROL, at, 0)
    d, left = SH.refit_design(bare, PATROL, (a, b))
    assert d.level(*at, StatId.DAMAGE) == 3 and left == (a,)
    assert SH.refit_design(PATROL, bare) == (SH.carry_alloys(PATROL, bare), ())
    assert SH.refit_design(None, PATROL)[1] == ()


def test_a_rebuild_in_another_alloy_keeps_the_upgrades(world):
    pid, s = pilot(world)
    dock(world, s)
    at = slot_of(PATROL, PartId.LASER)
    s.design = improved(s.design, at, alloy=0)
    s.hull.refresh(s.design)
    world.rearm(s)
    s.cargo[ItemId.TITANIUM] = SH.build_plates(PartId.LASER)
    world.systems(pid, WS.OP_BUILD, *at, Alloy.TITANIUM)
    world.players[pid].jobs[0].done = 1e9
    world.step()
    assert s.design.alloy(*at) == Alloy.TITANIUM and s.design.levels(*at) == LEVELS
    gun = next(w for w in s.weapons if (w.section, w.slot) == at)
    assert gun.tech.damage == pytest.approx(1.3 * SH.EMITTERS[PartId.LASER].damage)


def test_refits_and_the_stations_module_trade_keep_them(world):
    pid, s = pilot(world)
    dock(world, s)
    st = world.players[pid]
    st.credits = 50_000
    at = slot_of(PATROL, PartId.RADIATOR)
    s.design = improved(s.design, at, levels={StatId.COOLING: 2})
    world.drain(pid)
    world.trade(pid, SH.MODULE_ITEM | PartId.RADIATOR, -1)      # sold on the Buy tab
    assert len(st.kept) == 1 and st.record_dirty
    assert "Upgrades kept for later: Radiator." in texts(world.drain(pid))
    world.trade(pid, SH.MODULE_ITEM | PartId.RADIATOR, 1)       # and bought again
    d = world.ships[pid].design
    new = slot_of(d, PartId.RADIATOR)
    assert d.levels(*new) == {StatId.COOLING: 2} and d.alloy(*new) == Alloy.TITANIUM
    assert st.kept == () and "Upgrades back in: Radiator." in texts(world.drain(pid))
    m = world.ships[pid].hull.module_at(*new)
    assert m.tech.cooling > SH.PARTS[PartId.RADIATOR].tech.cooling       # it works, too
    world.refit(pid, LANCER)
    world.refit(pid, PATROL)
    assert world.ships[pid].design.levels(*at) == {StatId.COOLING: 2}


def test_kept_upgrades_are_saved_and_nonsense_is_not_loaded(tmp_path):
    k = Kept(PartId.LASER, Alloy.TITANIUM, tuple(sorted(LEVELS.items())))
    a = PilotStore(tmp_path / "p.json")
    a.put("Kai", kept=(k,))
    a.put("Kai", credits=5)
    b = PilotStore(tmp_path / "p.json")
    assert b.kept("kai") == (k,) and b.kept("nobody") == ()
    for bad in ("x", [None, 3, [1]], [[999, 0, [[1, 1]]]], [[PartId.LASER, 77, []]],
                [[PartId.LASER, 0, [[StatId.COOLING, 1], [StatId.DAMAGE, 99], [True, 1], 4]]],
                [[PartId.LASER, 0, "x"]]):
        b.data["kai"]["kept"] = bad
        assert b.kept("kai") == ()


def test_kept_through_the_shipyard_and_the_next_session(tmp_path):
    """Swapped off while docked, signed off, a new server: swapped back in at
    the shipyard before launch, the upgrades are there, once."""
    from tests.test_session import Client, wire
    from tests.test_session import run as serve
    at = slot_of(PATROL, PartId.LASER)
    other = swap(PATROL, at, PartId.BURST_LASER)

    async def order(c, d):
        c.send(P.DesignMsg(1, wire(d)))
        r, _ = await c.until(lambda m: isinstance(m, P.DesignResult))
        assert r.ok, r.text

    async def first(server, port):
        c = await Client.connect(port)
        await c.play("Kai", wire(PATROL))
        sim = server.sim
        pid = next(i for i, p in sim.players.items() if p.name == "Kai")
        s = sim.ships[pid]
        s.docked = sim.galaxy.nearest_station(s.sx, s.sy)[1]
        s.design = improved(s.design, at)
        sim.players[pid].design_dirty = True
        await order(c, other)
        assert sim.ships[pid].design.mods is None and len(sim.players[pid].kept) == 1
        c.send(P.Bye())
        assert await c.closed()
        while server.player_count():
            await asyncio.sleep(0.01)

    async def second(server, port):
        c = await Client.connect(port)
        await c.join("Kai")
        await order(c, PATROL)
        pid = next(i for i, p in server.sim.players.items() if p.name == "Kai")
        assert server.sim.ships[pid].design == improved(PATROL, at)
        assert server.store.get("Kai") == improved(PATROL, at)
        assert server.sim.players[pid].kept == () == server.store.kept("Kai")
    serve(first, data_dir=str(tmp_path))
    serve(second, data_dir=str(tmp_path))


@pytest.mark.parametrize("alloy", [Alloy.STEEL, Alloy.TITANIUM])
def test_moving_modules_in_one_refit_costs_nothing(world, alloy):
    """Only what the ship gains or loses in all is bought or sold: modules
    moved about, or taken off and put back before launching, are free."""
    at, pod = slot_of(WARDEN, PartId.LASER), slot_of(WARDEN, PartId.ROCKET_POD)
    old = improved(WARDEN, at, alloy=alloy)
    for new in (swap(swap(old, at, PartId.ROCKET_POD), pod, PartId.LASER),
                swap(swap(old, at, 0), at, PartId.LASER)):
        d, left = SH.refit_design(old, new)
        assert SH.refit_charge(old, d) == 0 and left == ()
        assert d.levels(*slot_of(d, PartId.LASER)) == LEVELS
