"""Neutronium & Voidsteel alloys, Fabricator recipes, Umbra ring 5+ dark-energy
scan unlock, Void dark-energy cloud anomalies/harvesting, temporal resistance,
and Voidsteel homing projectile interference."""
import math
import pytest

from expance_server import fabricator as FB
from expance_server import protocol as P
from expance_server import ships as SH
from expance_server import sim as S
from expance_server import stations as SN
from expance_server import temporal as TM
from expance_server import vec as V
from expance_server import void as VD
from expance_server import workshop as WS
from expance_server.clock import ticks
from expance_server.galaxy import HOME, Galaxy, void_sector
from expance_server.ships import Alloy, ItemId as I, PartId
from expance_server.tech import StatId

from tests.test_fabricator import Clock, factory, texts, work
from tests.test_sim import WARDEN, clear_vex, pilot

SEED = 7470


def _world(rings=6):
    clk = Clock()
    sim = S.Sim(Galaxy(SEED, "alpha", rings=rings), seed=1,
                stations=SN.StationBook(None, clk))
    clear_vex(sim)
    return sim, clk


# ---- 1. Alloy stats & Fabricator recipes

def test_neutronium_and_voidsteel_stats_and_recipes():
    elec = SH.ALLOYS[Alloy.ELECTRUM]
    neut = SH.ALLOYS[Alloy.NEUTRONIUM]
    void = SH.ALLOYS[Alloy.VOIDSTEEL]

    # Neutronium is stronger than Electrum on hull, thermal, kinetic, explosive
    assert neut.strength > elec.strength
    assert neut.thermal < elec.thermal
    assert neut.kinetic < elec.kinetic
    assert neut.explosive < elec.explosive

    # Voidsteel matches Neutronium's base durability ratings
    assert void.strength == neut.strength
    assert (void.thermal, void.kinetic, void.explosive, void.electric) == (
        neut.thermal, neut.kinetic, neut.explosive, neut.electric
    )

    assert FB.RECIPES[I.NEUTRONIUM_PLATE].needs == {I.DURASTEEL: 1, I.ELECTRUM: 2, I.DEUTERIUM: 2}
    assert FB.RECIPES[I.VOIDSTEEL_PLATE].needs == {
        I.DURASTEEL: 1, I.ELECTRUM: 1, I.DEUTERIUM: 1, I.EXOTIC_PARTICLE: 2,
    }


def test_fabricator_forges_neutronium_and_voidsteel_plates_and_systems_msg_has_6_alloys():
    sim, clk = _world(rings=6)
    pid, s, st = factory(sim, clk, n=2)
    p = sim.players[pid]

    # Electrum teaches Neutronium; Exotic particle teaches Voidsteel
    s.cargo[I.ELECTRUM] = 1
    sim._cargo_changed(s)
    assert I.NEUTRONIUM_PLATE in FB.choices(p)
    assert I.VOIDSTEEL_PLATE not in FB.choices(p)

    s.cargo[I.EXOTIC_PARTICLE] = 1
    sim._cargo_changed(s)
    assert I.VOIDSTEEL_PLATE in FB.choices(p)

    # Fabricate 1 Neutronium plate (auto-crafting Durasteel & Deuterium from steel)
    st.steel = 100
    st.stock = {int(I.ELECTRUM): 4, int(I.EXOTIC_PARTICLE): 4}
    st.fabs[0]["make"], st.fabs[0]["keep"] = int(I.NEUTRONIUM_PLATE), 1
    st.fabs[1]["make"], st.fabs[1]["keep"] = int(I.VOIDSTEEL_PLATE), 1
    work(sim, st, 3000)
    assert st.stock.get(I.NEUTRONIUM_PLATE, 0) >= 1
    assert st.stock.get(I.VOIDSTEEL_PLATE, 0) >= 1

    # Systems wire message carries all 6 alloys and encodes/decodes cleanly at v1.42
    s.cargo[I.NEUTRONIUM_PLATE] = 7
    s.cargo[I.VOIDSTEEL_PLATE] = 9
    msg = WS.systems_msg(sim, pid)
    assert len(msg.plates) == 6
    assert msg.plates[Alloy.NEUTRONIUM] == 7 and msg.plates[Alloy.VOIDSTEEL] == 9
    raw = P.encode(msg)
    dec = P.decode_frame(raw)
    assert isinstance(dec, P.Systems) and dec.plates == msg.plates


# ---- 2. Umbra Ring 5+ unlock & Dark-Energy cloud harvesting / anomalies

def test_umbra_in_ring_5_unlocks_void_scans_but_ring_4_does_not():
    sim, _ = _world(rings=6)
    pid, s = pilot(sim, WARDEN, name="Hunter")

    # Ring 4 Umbra kill does NOT unlock void_scans
    v4_sec = void_sector(SEED, 4)
    b4, _ = VD.umbra(*v4_sec)
    boss4 = sim.spawn_boss(b4, *v4_sec, V.ZERO)
    boss4.fought.add("hunter")
    sim._boss_feat(boss4, pid)
    assert not VD.has_scans(sim, pid)

    # Ring 5 Umbra kill unlocks void_scans and notifies the pilot
    sim.drain(pid)
    v5_sec = void_sector(SEED, 5)
    b5, _ = VD.umbra(*v5_sec)
    boss5 = sim.spawn_boss(b5, *v5_sec, V.ZERO)
    boss5.fought.add("hunter")
    sim._boss_feat(boss5, pid)
    assert VD.has_scans(sim, pid)
    assert any("Umbra's computer" in t and "dark energy" in t for t in texts(sim, pid))


def test_dark_energy_cloud_causes_exotic_anomalies_and_harvests_when_idling():
    sim, _ = _world(rings=6)
    pid, s = pilot(sim, WARDEN, name="Explorer")
    vsec = void_sector(SEED, 5)
    s.sx, s.sy = vsec
    s.docked, s.warp = None, False
    clouds = VD.dark_clouds(sim, *vsec)
    assert len(clouds) >= 3
    _, cpos, _ = clouds[0]
    s.pos = cpos
    s.vel = V.ZERO
    fwd0 = s.frame.fwd
    cap0 = s.capacitor = s.hull.stats.capacitor

    # Without Umbra scans: anomalies still occur while lingering, but NO exotic particles harvested
    for _ in range(VD.PARTICLE_S + 5):
        VD.step_exotic(sim, s)
    assert I.EXOTIC_PARTICLE not in s.cargo
    assert s.void_cloud == 0
    assert s.void_exposure == VD.PARTICLE_S + 5
    # Attitude drift and capacitor fluctuation occurred without killing the ship
    assert not s.destroyed
    assert V.dist(s.frame.fwd, fwd0) > 1e-4
    assert s.capacitor < cap0 and s.capacitor >= s.hull.stats.capacitor * 0.15

    # Unlock scans and idle inside the cloud -> harvests exotic particles
    VD.unlock_scans(sim, pid)
    sim.drain(pid)
    for _ in range(VD.PARTICLE_S * 2):
        VD.step_exotic(sim, s)
    assert s.cargo.get(I.EXOTIC_PARTICLE, 0) == 2
    assert not s.destroyed
    assert any("voidsteel" in t.lower() for t in texts(sim, pid))

    # Moving too fast prevents harvesting
    s.vel = (VD.IDLE_SPEED + 200.0, 0.0, 0.0)
    for _ in range(VD.PARTICLE_S * 2):
        VD.step_exotic(sim, s)
    assert s.cargo.get(I.EXOTIC_PARTICLE, 0) == 2


# ---- 3. Voidsteel temporal weapon resistance & projectile tracking interference

def test_voidsteel_resists_temporal_revert_and_displacement():
    sim, _ = _world(rings=2)
    pid, s = pilot(sim, WARDEN, name="Chrono")
    # Build Voidsteel hull + Voidsteel upgraded laser
    d = s.design.with_hull_alloy(Alloy.VOIDSTEEL).with_alloy(0, 0, Alloy.VOIDSTEEL).with_level(0, 0, StatId.DAMAGE, 2)
    s.design = d
    s.hull.refresh(d)
    sim.players[pid].fight = S.Fight(start=sim.ticks, last=sim.ticks, design=s.design)

    # Attempting to revert an upgrade on a Voidsteel module is blocked
    assert TM.revert(sim, s) is False
    assert s.design.level(0, 0, StatId.DAMAGE) == 2

    # Mixed ship: only non-Voidsteel upgraded module can be reverted
    d2 = d.with_level(0, 1, StatId.DAMAGE, 2)
    s.design = d2
    s.hull.refresh(d2)
    assert TM.revert(sim, s) is True
    assert s.design.level(0, 0, StatId.DAMAGE) == 2
    assert s.design.level(0, 1, StatId.DAMAGE) == 1


def test_voidsteel_interferes_with_homing_projectile_pathing():
    sim, _ = _world(rings=2)
    pid, s = pilot(sim, WARDEN, name="Target")
    # Full Voidsteel ship
    d = s.design.with_hull_alloy(Alloy.VOIDSTEEL)
    for sec, row in enumerate(d.slots):
        for sl, p in enumerate(row):
            if p:
                d = d.with_alloy(sec, sl, Alloy.VOIDSTEEL)
    s.design = d
    s.hull.refresh(d)
    assert sim._voidsteel_share(s) == pytest.approx(1.0)

    # Spawn a homing rocket steering toward s and compare deflected vs clean tracking
    s.docked = None
    s.pos = (5000.0, 0.0, 0.0)
    s.vel = V.ZERO
    spec = SH.MUNITIONS[I.ROCKET]
    off_axis = 0
    for seed in range(1, 200):
        sim.rng.seed(seed)
        sim.rockets.clear()
        rk = S.Rocket(id=999, owner=0, faction=P.ContactKind.HOSTILE, name="Rocket",
                      sx=s.sx, sy=s.sy, pos=(0.0, 0.0, 0.0), vel=(400.0, 0.0, 0.0),
                      base_vel=V.ZERO, target=s.id, fuel=100, ttl=100, spec=spec)
        sim.rockets[rk.id] = rk
        sim._step_rockets()
        if rk.id in sim.rockets:
            # Pure pursuit along +x stays strictly (1, 0, 0); Voidsteel perturbation adds y/z component
            v_norm = V.norm(rk.vel)
            if abs(v_norm[1]) > 1e-4 or abs(v_norm[2]) > 1e-4:
                off_axis += 1
    # ~4% per tick across 199 trials -> expect several interference events, not 0 and not 100%
    assert 2 <= off_axis <= 25
