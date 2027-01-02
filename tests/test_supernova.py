"""Late-stage stars, supernovae, ejected fragments, starbase-in-path defense,
proportional credit pools, and hostile-sector diplomacy truces."""
import json

import pytest

from expance_server import galaxy as G
from expance_server import glow as GL
from expance_server import panel as PN
from expance_server import protocol as P
from expance_server import ships as SH
from expance_server import sim as S
from expance_server import stations as SN
from expance_server import supernova as SNV
from expance_server import treaty as TY
from expance_server import vec as V
from expance_server.clock import ticks
from expance_server.combat import Damage
from expance_server.galaxy import HOME, LS, MAGNETAR, SINGULAR, UNSTABLE, Galaxy
from expance_server.growth import World
from expance_server.protocol import BodyKind, PanelKey
from expance_server.ships import PartId

from tests.test_sim import PATROL, WARDEN, clear_vex, pilot, run


class FakeClock:
    def __init__(self, t: float = 1_800_000_000.0) -> None:
        self.t = float(t)

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


def _make_world(tmp_path=None, rings: int = 3, clock=None):
    clk = clock or FakeClock()
    g = Galaxy(7470, "alpha", start=clk(), rings=rings,
               opened_at=tuple(clk() for _ in range(rings)))
    path = str(tmp_path / "supernovae.json") if tmp_path is not None else None
    novae = SNV.Supernovae(path, clock=clk)
    book = SN.StationBook(clock=clk)
    sim = S.Sim(g, seed=1, stations=book, novae=novae)
    clear_vex(sim)
    return sim, novae, clk


def _build_starbase(sim, owner_name: str, sx: int, sy: int, pos, clock, armed: bool = False):
    st = sim.book.found("Bulwark", owner_name, sx, sy, pos)
    st.steel = SN.STATION_STEEL
    st.done_at = clock() - 10.0
    st.opened = True
    if armed:
        # Add generator + lasers so the starbase is powered and can fire at passing fragments
        st.slots = max(st.slots, 6)
        st.modules.append((PartId.FUSION_REACTOR, {}))
        st.modules.append((PartId.LASER, {}))
        st.modules.append((PartId.LASER, {}))
    ship = SN.spawn(sim, st)
    return st, ship


# ---- 1. ring spawning & backward compatibility

def test_unstable_star_spawns_rarely_and_never_clobbers_special_sectors(tmp_path):
    hits = 0
    total = 0
    for seed in range(1, 41):
        for ring in range(1, 5):
            total += 1
            base = G.ring_plan(seed, ring, True, True, False)
            plan = G.ring_plan(seed, ring, True, True, True)
            unst = [c for c, k in plan.items() if k == UNSTABLE]
            assert len(unst) <= 1
            if unst:
                hits += 1
                assert base[unst[0]] not in (G.WAYPOINT, G.VOID, G.RELIC, MAGNETAR, SINGULAR)
    # ~25% spawn chance across 160 rolls
    assert 20 <= hits <= 65

    # Old world.json without supernova_from preserves prior rings
    path = tmp_path / "world.json"
    path.write_text(json.dumps({"v": 1, "born": 100.0, "rings": 2, "seeds": [1, 2], "asked": 3,
                                "odd_from": 1, "magnetar_from": 1, "singular_from": 1, "systems_from": 1}))
    clk = FakeClock(500.0)
    w = World(str(path), clock=clk)
    assert w.rings == 3 and w.supernova_from == 3
    assert len(w.opened_at) == 3 and w.opened_at[2] == pytest.approx(500.0)
    assert World(str(tmp_path / "fresh.json"), clock=clk).supernova_from == 1


# ---- 2. countdown, warnings, glow, detonation & outcomes

@pytest.mark.parametrize("outcome,expect_env,expect_kind", [
    ("pulsar", "", BodyKind.STAR),
    ("magnetar", MAGNETAR, BodyKind.STAR),
    ("black_hole", SINGULAR, BodyKind.BLACK_HOLE),
    ("type_ia", "", BodyKind.NEBULA),
])
def test_supernova_detonation_transforms_sector_and_spawns_fragments(tmp_path, outcome, expect_env, expect_kind):
    clk = FakeClock()
    sim, novae, _ = _make_world(tmp_path, rings=3, clock=clk)
    sx, sy = HOME[0] + 1, HOME[1]
    novae.register_custom_star(sx, sy, explode_at=clk() + 4 * SNV.DAY, outcome=outcome)

    # Plant an unprotected player starbase in the exploding star's sector
    st, _ = _build_starbase(sim, "Ace", sx, sy, (2000 * LS, 0.0, 0.0), clk)
    assert st.id in sim.book.stations

    # Advance to 2 days out -> 3-day warning fires
    clk.advance(2 * SNV.DAY)
    novae.step()
    assert any("3 days" in item["text"] for item in sim.news.items)

    # Advance to 6 hours out -> escalating glow boost active
    clk.advance(2 * SNV.DAY - 6 * SNV.HOUR)
    novae.step()
    assert novae.glow_boost(sx, sy) > 0.3

    # Trigger detonation
    clk.advance(6 * SNV.HOUR + 1.0)
    novae.step()

    # Starbase in the exploding star's sector was destroyed
    assert st.id not in sim.book.stations
    assert novae.glow_boost(sx, sy) > 0.5

    # Sector transformed to expected remnant
    info = sim.galaxy.sector(sx, sy)
    assert info.env == expect_env
    assert info.bodies[0].kind == expect_kind
    if outcome == "type_ia":
        assert not any(b.kind == BodyKind.STAR for b in info.bodies)
    elif outcome == "pulsar":
        assert info.bodies[0].look == "pulsar"

    # 3-5 fragments spawned onto other valid sectors, never HOME
    frags = novae.active_fragments()
    assert 3 <= len(frags) <= 5
    for f in frags:
        assert (f["tx"], f["ty"]) != HOME
        assert (f["tx"], f["ty"]) != (sx, sy)
        assert novae.fragment_ship(f["id"]) is not None


def test_classical_nova_erupts_and_reschedules_without_collapsing(tmp_path):
    clk = FakeClock()
    sim, novae, _ = _make_world(tmp_path, rings=2, clock=clk)
    sx, sy = HOME[0] + 1, HOME[1] + 1
    rec = novae.register_custom_star(sx, sy, explode_at=clk() + 60.0,
                                     outcome="classical_nova", name="Nova binary",
                                     progenitor="nova_binary")
    clk.advance(61.0)
    novae.step()
    assert not rec["collapsed"]
    assert rec["eruptions"] == 1
    assert clk() + SNV.COLLAPSE_MIN_S - 1.0 <= rec["explode_at"] <= clk() + SNV.COLLAPSE_MAX_S + 1.0
    assert len(novae.active_fragments()) >= 2


# ---- 3. inverse-time credit pools & material weapon resistances

def test_faster_fragments_award_more_credits_than_slower_ones():
    fast = SNV.pool_for_duration(8 * SNV.HOUR)
    med = SNV.pool_for_duration(48 * SNV.HOUR)
    slow = SNV.pool_for_duration(6 * SNV.DAY)
    assert fast > med == SNV.BASE_POOL > slow
    assert SNV.MIN_POOL <= slow and fast <= SNV.MAX_POOL


def test_fragment_material_determines_weapon_resistances(tmp_path):
    clk = FakeClock()
    sim, novae, _ = _make_world(tmp_path, rings=2, clock=clk)
    pid, s = pilot(sim, WARDEN, name="Ace")
    tx, ty = HOME[0] + 1, HOME[1]
    s.sx, s.sy = tx, ty

    f_iron = novae.spawn_fragment((HOME[0] - 1, HOME[1]), "planet", tx, ty, 1, "TargetA",
                                  duration=48 * SNV.HOUR, max_hp=10_000.0, material="iron_nickel")
    sh_iron = novae.fragment_ship(f_iron["id"])
    sim.damage(sh_iron, (1.0, 0.0, 0.0), Damage(thermal=100.0), pid)
    hp_after_therm = f_iron["hp"]
    sim.damage(sh_iron, (1.0, 0.0, 0.0), Damage(kinetic=100.0), pid)
    hp_after_kin = f_iron["hp"]
    assert (10_000.0 - hp_after_therm) > 3.0 * (hp_after_therm - hp_after_kin)

    # Degenerate alloy takes strong electric/jolt damage while resisting kinetic
    f_deg = novae.spawn_fragment((HOME[0] - 1, HOME[1]), "planet", tx, ty, 1, "TargetB",
                                 duration=48 * SNV.HOUR, max_hp=10_000.0, material="degenerate")
    sh_deg = novae.fragment_ship(f_deg["id"])
    sim.damage(sh_deg, (1.0, 0.0, 0.0), Damage(electric=100.0), pid, jolt=50.0)
    assert 10_000.0 - f_deg["hp"] == pytest.approx(150.0 * SNV.MATERIALS["degenerate"].electric)


# ---- 4. proportional pool split (online + offline)

def test_credit_pool_splits_proportionally_including_offline_pilots(tmp_path):
    clk = FakeClock()
    sim, novae, _ = _make_world(tmp_path, rings=2, clock=clk)
    pid1, s1 = pilot(sim, WARDEN, name="Alpha")
    pid2, s2 = pilot(sim, WARDEN, name="Bravo")
    tx, ty = HOME[0] + 1, HOME[1]
    s1.sx, s1.sy = tx, ty
    s2.sx, s2.sy = tx, ty
    c1_0, c2_0 = sim.players[pid1].credits, sim.players[pid2].credits

    # Use silicate (kinetic mult = 1.05 -> clean proportional ratio)
    frag = novae.spawn_fragment((HOME[0] - 1, HOME[1]), "planet", tx, ty, 1, "WorldX",
                                duration=48 * SNV.HOUR, max_hp=1_000.0, material="silicate",
                                pool=1_000_000)
    sh = novae.fragment_ship(frag["id"])

    # Alpha deals 25% damage, then signs off
    sim.damage(sh, (1.0, 0.0, 0.0), Damage(kinetic=250.0 / 1.05), pid1)
    assert frag["alive"]
    sim.remove_player(pid1)

    # Bravo finishes the remaining 75%
    sim.damage(sh, (1.0, 0.0, 0.0), Damage(kinetic=800.0), pid2)
    assert not frag["alive"]
    assert sim.players[pid2].credits - c2_0 == pytest.approx(750_000, abs=10)

    # Alpha signs back in and receives their queued 25% share
    pid1_back = sim.add_player("Alpha", credits=c1_0)
    sim.launch(pid1_back, WARDEN)
    assert sim.players[pid1_back].credits - c1_0 == pytest.approx(250_000, abs=10)


# ---- 5. starbase-in-path defense tactic

def test_starbase_planted_in_fragment_path_fires_and_earns_credit_share(tmp_path):
    clk = FakeClock()
    sim, novae, _ = _make_world(tmp_path, rings=2, clock=clk)
    pid, s = pilot(sim, WARDEN, name="Builder")
    tx, ty = HOME[0] + 1, HOME[1]
    s.sx, s.sy = tx, ty
    cr0 = sim.players[pid].credits

    frag = novae.spawn_fragment((HOME[0] - 1, HOME[1]), "planet", tx, ty, 1, "WorldY",
                                duration=48 * SNV.HOUR, max_hp=10_000.0, material="iron_nickel",
                                pool=1_000_000)
    fship = novae.fragment_ship(frag["id"])

    # Plant an armed starbase 2 km directly ahead on the fragment's path
    ahead = V.add(fship.pos, V.mul(tuple(frag["dir"]), 2_000.0))
    _st, bship = _build_starbase(sim, "Builder", tx, ty, ahead, clk, armed=True)

    # Step sim for 2 seconds: starbase should lock onto and damage the fragment
    run(sim, ticks(2))
    assert bship.target == fship.id
    assert frag["hp"] < 10_000.0
    assert frag["damage_by"].get("builder", 0.0) > 0.0

    # Finishing the fragment pays Builder 100% of the pool (all damage came from their starbase)
    sim.damage(fship, (1.0, 0.0, 0.0), Damage(thermal=100_000.0), bship.id)
    assert not frag["alive"]
    assert sim.players[pid].credits - cr0 == 1_000_000


# ---- 6. hostile-sector calm during threat + diplomacy point & 7-day truce on kill

def test_hostile_sector_holds_fire_during_threat_and_grants_diplomacy_and_week_truce(tmp_path):
    clk = FakeClock()
    sim, novae, _ = _make_world(tmp_path, rings=2, clock=clk)
    # Pick the ring-1 SINGULAR sector (always hostile-patrolled by Baryx)
    tx, ty = G.singular_sector(sim.galaxy.ring_seed(HOME[0] + 1, HOME[1]), 1)
    lk = TY.land_key(tx, ty)
    pid, s = pilot(sim, WARDEN, name="Defender")
    s.sx, s.sy = tx, ty
    s.docked = None
    dip0 = sim.players[pid].points["diplomacy"]

    assert novae.is_hostile_sector(tx, ty)
    assert not sim.treaties.calm(s, lk)

    frag = novae.spawn_fragment((HOME[0] + 2, HOME[1]), "planet", tx, ty, 1, "BaryxWorld",
                                duration=48 * SNV.HOUR, max_hp=500.0, material="iron_nickel",
                                pool=1_000_000)
    # While fragment threatens the sector, hostiles hold fire
    assert sim.treaties.calm(s, lk)

    # Destroy the fragment while in-sector
    fship = novae.fragment_ship(frag["id"])
    sim.damage(fship, (1.0, 0.0, 0.0), Damage(thermal=5_000.0), pid)
    assert not frag["alive"]
    assert sim.players[pid].points["diplomacy"] == dip0 + 1
    assert sim.treaties.calm(s, lk)

    # Still peaceful 6 days later, expired after 7 days
    clk.advance(6 * SNV.DAY)
    assert sim.treaties.calm(s, lk)
    clk.advance(1.1 * SNV.DAY)
    novae.step()
    assert not sim.treaties.calm(s, lk)


# ---- 7. unstopped fragment impact (planet shatter & starbase destruction)

def test_unstopped_fragment_shatters_planet_and_destroys_starbase(tmp_path):
    clk = FakeClock()
    sim, novae, _ = _make_world(tmp_path, rings=2, clock=clk)
    # Find an outer-ring sector with at least one planet
    tx, ty, bi, pname = None, None, None, None
    for c in G.ring_cells(1):
        info = sim.galaxy.sector(*c)
        for i, b in enumerate(info.bodies):
            if b.kind == BodyKind.PLANET:
                tx, ty, bi, pname = c[0], c[1], i, b.name or "World"
                break
        if tx is not None:
            break
    assert tx is not None

    # 1. Planet impact shatters planet into asteroid rubble
    f1 = novae.spawn_fragment((HOME[0] + 2, HOME[1]), "planet", tx, ty, bi, pname,
                              duration=10.0, max_hp=50_000.0)
    # 2. Starbase impact destroys player starbase
    st, _ = _build_starbase(sim, "Owner", tx, ty, (5000 * LS, 0.0, 0.0), clk)
    f2 = novae.spawn_fragment((HOME[0] + 2, HOME[1]), "starbase", tx, ty, st.id, st.name,
                              duration=10.0, max_hp=50_000.0)

    clk.advance(11.0)
    novae.step()
    assert not f1["alive"] and not f2["alive"]
    assert sim.galaxy.sector(tx, ty).bodies[bi].kind == BodyKind.ASTEROIDS
    assert "Shattered" in sim.galaxy.sector(tx, ty).bodies[bi].name
    assert st.id not in sim.book.stations

    # Persistence across restart preserves shattered body
    novae2 = SNV.Supernovae(str(tmp_path / "supernovae.json"), clock=clk)
    g2 = Galaxy(7470, "alpha", start=clk(), rings=2, opened_at=(clk(), clk()))
    sim2 = S.Sim(g2, seed=1, novae=novae2)
    assert sim2.galaxy.sector(tx, ty).bodies[bi].kind == BodyKind.ASTEROIDS


# ---- 8. Missions panel shows fragments & sets intercept course

def test_missions_panel_lists_fragments_and_sets_intercept_course(tmp_path):
    clk = FakeClock()
    sim, novae, _ = _make_world(tmp_path, rings=2, clock=clk)
    pid, s = pilot(sim, WARDEN, name="Scout")
    s.docked = None
    tx, ty = HOME[0] + 1, HOME[1]
    frag = novae.spawn_fragment((HOME[0] + 2, HOME[1]), "planet", tx, ty, 1, "TargetWorld",
                                duration=12 * SNV.HOUR, max_hp=45_000.0, material="crystalline")
    rows = PN._rows_missions(sim, pid, s)
    frag_row = next(r for r in rows if r.act == ("frag", frag["id"]))
    assert "TargetWorld" in frag_row.cells
    assert "Vitrified Crystal" in frag_row.detail

    note = PN._act_missions(sim, pid, sim.panel_ui(pid), frag_row, PanelKey.ENTER)
    assert "intercepting" in note.lower()
    assert s.course is not None and s.course.ship == novae.fragment_ship(frag["id"]).id
