"""Blueprints (what the bosses drop), the parts they unlock, the solar pulse
and the wake that leads a fight into the Sun."""
import dataclasses

import pytest

from expance_server import actions as A
from expance_server import advanced as AD
from expance_server import panel as PN
from expance_server import physics as PH
from expance_server import protocol as P
from expance_server import session as SS
from expance_server import ships as SH
from expance_server import sim as S
from expance_server import stations as SN
from expance_server import vec as V
from expance_server.combat import Damage, Hull
from expance_server.clock import ticks
from expance_server.galaxy import HOME, LS, Galaxy
from expance_server.ships import PartId as Pt
from expance_server.store import POINTS, PilotStore, SharedBook

from tests.test_bosses import WARDEN, body, boss
from tests.test_sim import pilot, run, texts

DRIVES = {Pt.ADVANCED_DRIVE: (4.0, 5.05), Pt.CORONA_DRIVE: (7.0, 8.05),
          Pt.SLIPSTREAM: (10.0, 11.05)}


@pytest.fixture
def sol():
    sim = S.Sim(Galaxy(11, "alpha"), seed=4)
    pid, s = pilot(sim, WARDEN)
    s.docked = None
    return sim, pid, s


def by_the_sun(sim, s, ls):
    s.pos = V.add(body(sim, s, "Sun").pos, (ls * LS, 0.0, 0.0))
    s.ref, s.vel = -2, V.ZERO


def corona(sim, pid, s, ls=160.0, off=3000.0):
    """The Corona in a fight with s, `ls` from the Sun."""
    by_the_sun(sim, s, ls)
    b = next(b for b in S.BOSSES if b.key == "corona")
    v = sim.spawn_boss(b, s.sx, s.sy, V.add(s.pos, (0.0, off, 0.0)))
    v.hostile.add(pid)
    return v


def kill(sim, key, pid, s):
    b = next(b for b in (*S.BOSSES, S.SHADE_BOSS, S.DYNAMO_BOSS, S.MAW_BOSS) if b.key == key)
    sim._destroy(sim.spawn_boss(b, s.sx, s.sy, V.add(s.pos, (3000.0, 0.0, 0.0))), pid)


def waypoint(sim, s):
    info = sim.galaxy.sector(s.sx, s.sy)
    return next(iter(info.stations()))[0]


# ---- the parts
@pytest.mark.parametrize("part", DRIVES)
def test_the_new_drives_start_and_upgrade_as_asked(part):
    base, top = DRIVES[part]
    t = SH.PARTS[part].tech
    assert t.warp == base
    assert t.upgraded({SH.StatId.WARP: 3}).warp == pytest.approx(top)


def test_blueprint_parts_have_a_realistic_mass():
    m = {p: SH.PARTS[p].mass for p in SH.PARTS}
    assert m[Pt.FUSION_DRIVE] < m[Pt.ADVANCED_DRIVE] < m[Pt.WARP_DRIVE] < m[Pt.CORONA_DRIVE] \
        < m[Pt.SLIPSTREAM] == 30
    assert m[Pt.BEAM_LASER] < m[Pt.SOLAR_PULSE] <= 16


def test_a_slipstream_drive_does_not_stack(sol):
    sim, pid, s = sol

    def warp(*aft):
        rows = list(map(list, WARDEN.slots))
        rows[SH.Section.AFT] = [*aft, 0, 0, 0][:3]
        d = dataclasses.replace(WARDEN, slots=tuple(map(tuple, rows)),
                                mods=tuple((1, i, int(SH.StatId.WARP), 3) for i in range(len(aft))))
        ship = sim._make_ship(9000, S.PLAYER, "t", s.sx, s.sy, V.ZERO, d)
        assert sim.warp_rating(ship) == pytest.approx(SH.derive(d).warp)
        return SH.derive(d).warp
    slip, corona = Pt.SLIPSTREAM, Pt.CORONA_DRIVE
    for aft in ((slip,), (slip, slip, slip), (slip, corona), (corona, slip, Pt.FUSION_DRIVE)):
        assert warp(*aft) == pytest.approx(11.05)
    assert warp(slip, corona, corona) == pytest.approx(12.88)  # (the two others' own stack)


@pytest.mark.parametrize("drive", [Pt.CORONA_DRIVE, Pt.SLIPSTREAM])
def test_three_of_the_fastest_drives_stay_on_the_map(sol, drive):
    sim, pid, s = sol
    rows = list(map(list, WARDEN.slots))
    rows[SH.Section.AFT] = [drive] * 3
    rows[SH.Section.VENTRAL] = [Pt.FUSION_REACTOR] * 2
    d = dataclasses.replace(WARDEN, slots=tuple(map(tuple, rows)),
                            mods=tuple((1, i, int(SH.StatId.WARP), 3) for i in range(3)))
    assert SH.validate(d).warp * 10 <= 255                 # STATUS and DESIGN_RESULT: u8 tenths
    s = sim.refit(pid, d)
    s.docked = None
    s.pos = (20_000 * LS, 0.0, 5_000 * LS)
    s.frame = V.Frame((-1.0, 0.3, 0.0))
    assert sim._engage_warp(s)
    s.warp_set = 99.0
    for _ in range(ticks(20)):
        sim.step()
        sim.status_msg(pid)
        assert abs(s.pos[0]) <= S.SECTOR_HALF and abs(s.pos[1]) <= S.SECTOR_HALF


# ---- the bosses as asked
def test_the_champion_has_one_torpedo_and_a_light_shield(sol):
    sim, pid, s = sol
    b = next(b for b in S.BOSSES if b.key == "champion")
    v = sim.spawn_boss(b, s.sx, s.sy, V.add(s.pos, (4000.0, 0.0, 0.0)))
    tubes = [w for w in v.weapons if not w.tech.energy_weapon]
    assert [w.part for w in tubes] == [Pt.TORPEDO_TUBE] and tubes[0].mag == 1
    v.target = pid
    assert A.fire_launcher(sim, v, tubes[0])
    for _ in range(ticks(30)):
        sim._reload(v)
    assert tubes[0].mag == 0                               # the one it had
    assert b.design.count(Pt.LIGHT_SHIELD) == 1 and v.shield > 0
    assert b.design.count(Pt.BEAM_LASER) >= 2


def test_the_corona_has_solar_pulses_and_heavy_shields():
    d = next(b for b in S.BOSSES if b.key == "corona").design
    assert d.count(Pt.HEAVY_SHIELD) == 2
    assert {SH.Section.FORE, SH.Section.AFT} <= {sec for sec, _, p in d.parts() if p.id == Pt.SOLAR_PULSE}


# ---- the solar pulse
def test_a_solar_pulse_is_stronger_near_a_star(sol):
    sim, pid, s = sol
    got = []
    for ls in (20_000, 499, 193, 160, 100):
        by_the_sun(sim, s, ls)
        got.append(A.star_gain(sim, s))
    assert got == sorted(got) and got[0] == A.STAR_GAIN_MIN and got[-1] <= A.STAR_GAIN_MAX
    assert got[1] == pytest.approx(1.0, abs=0.02) and got[3] == pytest.approx(3.1, abs=0.1)


def test_the_bolt_carries_the_starlight(sol):
    sim, pid, s = sol
    amounts = []
    for ls in (499, 160):
        v = corona(sim, pid, s, ls, off=1500.0)
        v.target, v.frame = pid, V.Frame((0.0, -1.0, 0.0))
        sim.bolts.clear()
        w = next(w for w in v.weapons if w.part == Pt.SOLAR_PULSE and w.section == SH.Section.FORE)
        assert A.fire_emitter(sim, v, w)
        amounts.append(next(iter(sim.bolts.values())).amount)
        del sim.ships[v.id]
    assert amounts[0] == pytest.approx(SH.PARTS[Pt.SOLAR_PULSE].tech.damage, rel=0.02)
    assert amounts[1] / amounts[0] == pytest.approx(499 / 160, rel=0.02)


def test_a_solar_pulse_mostly_heats_and_radiators_answer_it():
    def cooked(radiators):
        rows = list(map(list, WARDEN.slots))
        rows[SH.Section.STARBOARD] = [Pt.RADIATOR] * radiators + [0] * (2 - radiators)
        h = Hull(dataclasses.replace(WARDEN, slots=tuple(map(tuple, rows))))
        for _ in range(12):                                # a pulse every 2 s
            h.apply(SH.Section.AFT, Damage(thermal=14.0, heat=42.0))
            for _ in range(32):
                h.step_heat(1.0, 1 / 16)
        return max(x.heat for x in h.sections), h.integrity
    (hot, hurt), (cool, whole) = cooked(0), cooked(2)
    assert cool < hot * 0.7 and whole >= hurt
    h = Hull(WARDEN)
    before = h.sections[1].armor
    h.apply(1, Damage(heat=40.0))
    assert h.sections[1].heat == 40.0 and h.sections[1].armor == before and h.integrity == 1.0


def test_a_shield_soaks_a_solar_pulse(sol):
    sim, pid, s = sol
    s.shield = 40.0
    A.hit_solar(sim, s, (1.0, 0.0, 0.0), None, 30.0, 0, "Solar pulse")
    assert s.shield == pytest.approx(10.0) and max(x.heat for x in s.hull.sections) == 0.0


# ---- the HUD's shield ring (STATUS shield_sections)
def test_status_shows_each_sections_own_facet(sol):
    sim, pid, s = sol
    def ring():
        return sim.status_msg(pid).shield_sections
    assert ring() == (100,) * 6                            # one emitter covers all of it
    s.shield = 10.0
    assert ring() == (25,) * 6
    s.facets = {}
    assert ring() == (0,) * 6                              # down, but fitted
    rows = list(map(list, WARDEN.slots))
    rows[SH.Section.PORT] = [Pt.ARMOR, 0]
    def fit(*secs):
        r = [list(x) for x in rows]
        for sec in secs:
            r[sec][-1] = Pt.SHIELD
        return sim.refit(pid, dataclasses.replace(WARDEN, slots=tuple(map(tuple, r)), mods=None))
    s = fit()
    assert ring() == (255,) * 6                            # none fitted
    s = fit(SH.Section.FORE, SH.Section.AFT)
    s.facets = {0: 40.0, 1: 8.0}
    fore, aft, *sides = ring()
    assert (fore, aft) == (100, 20) and sides == [100] * 4  # (a tie goes to the stronger)
    next(m for m in s.hull.modules if m.part == Pt.SHIELD and m.section == 0).hp = 0
    s.facets = {1: 8.0}
    assert ring() == (20,) * 6                             # the aft one covers for it


# ---- toward the Sun
def test_the_corona_leads_the_fight_sunward_together(sol):
    sim, pid, s = sol
    v = corona(sim, pid, s)
    wing = sim.launch(sim.add_player("B"), WARDEN)
    wing.docked, wing.pos, wing.ref = None, V.add(s.pos, (0.0, -12_000.0, 0.0)), -2
    sun = body(sim, s, "Sun").pos
    r0, near0, wing0 = V.dist(s.pos, sun), sim.dist(s, v), sim.dist(s, wing)
    sim.drain(pid)
    run(sim, ticks(5))
    assert (r0 - V.dist(s.pos, sun)) / LS == pytest.approx(1.5, abs=0.1)        # 0.3c
    assert abs(sim.dist(s, v) - near0) < 2_500 and abs(sim.dist(s, wing) - wing0) < 2_500
    assert sum("drawing you into the Sun" in t for t in texts(sim.drain(pid))) == 1
    assert s.speed < 1_000                                 # its own flying is untouched


def test_the_wake_ends_at_range_in_warp_and_short_of_the_well(sol):
    sim, pid, s = sol
    v = corona(sim, pid, s)
    v.pos = V.add(s.pos, (0.0, S.WAKE_START + 2_000.0, 0.0))
    sim._boss_wakes()
    assert not sim.towed
    v.pos = V.add(s.pos, (0.0, 2_000.0, 0.0))
    sim._boss_wakes()
    assert set(sim.towed) == {pid, v.id}
    s.warp = True
    sim._boss_wakes()
    assert not sim.towed
    s.warp = False
    info = sim.galaxy.sector(s.sx, s.sy)
    i = next(i for i, b in enumerate(info.bodies) if b.name == "Sun")
    by_the_sun(sim, s, info.wells[i] * S.WAKE_STOP / LS - 0.5)
    v.pos = V.add(s.pos, (0.0, 2_000.0, 0.0))
    sim._boss_wakes()
    assert not sim.towed and sim.well_at(s.sx, s.sy, s.pos) is None              # warp still works


def test_a_film_follows_the_fight_into_the_sun(sol, tmp_path):
    from expance_server import battles as B
    sim, pid, s = sol
    corona(sim, pid, s, off=2000.0)
    s.hull.scale(50.0)                                     # it only has to last
    rec = B.Recorder(tmp_path, lambda p: None)
    for _ in range(ticks(12)):
        sim.step()
        rec.observe(sim)
    b = rec.battles[0]
    assert len(b.last_pos) >= 2                            # carried 3.6 light-seconds, but
    assert all(V.length(p) < 20_000 for p in b.last_pos.values())     # the film stays with it
    rec.close()


# ---- blueprints
def test_no_shipyard_drive_is_above_warp_4():
    for p, d in SH.ENGINES.items():
        assert d.warp <= 4.0 or p in SH.BLUEPRINTS or p in SH.OUTER_PARTS
    top = SH.ENGINES[Pt.WARP_DRIVE].warp
    assert top == 3.0 < SH.ENGINES[Pt.ADVANCED_DRIVE].warp


def station(monkeypatch, sim, owner):
    """Docked: berth 99 is a player station of `owner`, A a member of it."""
    base = SN.Station(7, "Base", owner, *S.HOME, (0.0, 0.0, 0.0), founded=0.0)
    base.members = ["A"]
    real = sim.station_at
    monkeypatch.setattr(sim, "station_at", lambda info, i: base if i == 99 else real(info, i))


def refit_tab(sim, pid):
    """The Refit tab as sent: (its index, the rows)."""
    ui = PN._ui(sim, pid)
    ui.panel = P.PanelId.STATION
    ui.tab = [k for k, _ in PN._tabs(sim, sim.ships[pid])].index("refit")
    return ui.tab, PN.build(sim, pid).rows


def press(sim, pid, text):
    """[enter] on the Refit tab's row that starts with `text`."""
    tab, rows = refit_tab(sim, pid)
    i = next(i for i, r in enumerate(rows) if r.cells.startswith(text))
    return PN.op(sim, pid, P.PanelOp(P.PanelId.STATION, tab, i, P.PanelKey.ENTER, ""))


def test_a_shared_blueprint_is_everyones_and_pays_once(sol):
    sim, pid, s = sol
    st = sim.players[pid]
    other, _ = pilot(sim, WARDEN, name="Bee")
    sim.players[other].blueprints = {Pt.CORONA_DRIVE}
    kill(sim, "corona", pid, s)
    assert st.blueprints == {Pt.CORONA_DRIVE, Pt.SOLAR_PULSE} and st.record_dirty
    assert any("Corona drive and Solar pulse" in t for t in texts(sim.drain(pid)))
    sim._dock(s, waypoint(sim, s))
    assert not sim.builds(pid)                             # docking alone does nothing
    assert any("Refit tab" in t for t in texts(sim.drain(pid)))
    sim.drain(other)
    before, st.catalog_dirty = st.credits, False
    note = press(sim, pid, "Corona drive").note
    assert "10,000" in note and "diplomacy" in note
    assert st.credits == before + 10_000 and st.points["diplomacy"] == 1
    assert st.blueprints == {Pt.SOLAR_PULSE} and not st.unlocked
    for p in (pid, other, sim.add_player("Later")):
        assert sim.builds(p) == {Pt.CORONA_DRIVE}
    assert st.catalog_dirty and sim.players[other].catalog_dirty
    assert not sim.players[other].blueprints               # that copy is worth nothing now
    assert any("A shared the Corona drive" in t for t in texts(sim.drain(other)))
    assert sim.redeem_blueprint(pid, Pt.CORONA_DRIVE).startswith("!")
    assert st.credits == before + 10_000 and st.points["diplomacy"] == 1
    st.blueprints = set()
    kill(sim, "corona", pid, s)
    assert st.blueprints == {Pt.SOLAR_PULSE}               # the shared one drops no more


def test_your_own_station_unlocks_it_for_you_alone(sol, monkeypatch):
    sim, pid, s = sol
    st = sim.players[pid]
    other = sim.add_player("Bee")
    kill(sim, "champion", pid, s)
    station(monkeypatch, sim, "A")
    sim._dock(s, 99)
    before = st.credits
    press(sim, pid, "Advanced drive")
    assert sim.builds(pid) == {Pt.ADVANCED_DRIVE} and not sim.builds(other)
    assert not st.blueprints and st.credits == before and not st.points["diplomacy"]
    assert s.design.count(Pt.ADVANCED_DRIVE) == 0          # unlocked, still to be bought
    # it can win another, which only a Waypoint takes
    kill(sim, "champion", pid, s)
    assert st.blueprints == {Pt.ADVANCED_DRIVE}
    assert sim.redeem_blueprint(pid, Pt.ADVANCED_DRIVE).startswith("!Yours already")
    assert any("yours already" in r.cells for r in refit_tab(sim, pid)[1])
    sim._dock(s, waypoint(sim, s))
    press(sim, pid, "Advanced drive")
    assert sim.builds(other) == {Pt.ADVANCED_DRIVE} and st.points["diplomacy"] == 1


@pytest.mark.parametrize("part", sorted(SH.BLUEPRINTS - SH.PERSONAL))
def test_every_blueprint_can_be_won_and_handed_in_both_ways(sol, monkeypatch, part):
    sim, pid, s = sol
    st, name = sim.players[pid], SH.print_name(part)
    other = sim.add_player("Bee")
    boss = next(b.key for b in (*S.BOSSES, S.SHADE_BOSS, S.DYNAMO_BOSS, S.MAW_BOSS) if part in b.drops)

    def sold(p):
        if part not in SH.PARTS:                           # (an item's: on every station's Buy tab)
            return AD.sold(sim.players[p], SH.ITEMS[part - 128])
        if part in SH.BASE_PARTS:                          # (starbases only: no shipyard shows it)
            assert part not in {x.id for m in SS.parts_msgs(sim.builds(p)) for x in m.parts}
            return SH.buildable(part, sim.builds(p))
        return part in {x.id for m in SS.parts_msgs(sim.builds(p)) for x in m.parts}
    assert part not in SH.STATION_MODULES and not sold(pid)    # no other way to get one
    station(monkeypatch, sim, "A")
    kill(sim, boss, pid, s)
    sim._dock(s, 99)                                       # their own station
    before = st.credits
    press(sim, pid, name)
    assert sold(pid) and not sold(other) and part not in st.blueprints
    assert st.credits == before and st.points["diplomacy"] == 0
    kill(sim, boss, pid, s)
    sim._dock(s, waypoint(sim, s))                         # a Waypoint
    before = st.credits
    press(sim, pid, name)
    assert sold(other) and sold(sim.add_player("Later")) and part not in st.blueprints
    assert st.credits == before + SH.BLUEPRINT_PAY and st.points["diplomacy"] == 1


def test_a_members_docking_redeems_nothing(sol, monkeypatch):
    sim, pid, s = sol
    kill(sim, "champion", pid, s)
    station(monkeypatch, sim, "Someone")
    sim._dock(s, 99)
    assert sim.redeem_blueprint(pid, Pt.ADVANCED_DRIVE).startswith("!Only")
    assert sim.players[pid].blueprints == {Pt.ADVANCED_DRIVE} and not sim.builds(pid)
    s.docked = None
    assert sim.redeem_blueprint(pid, Pt.ADVANCED_DRIVE).startswith("!")


# ---- points
def corona_fight(sim, s, hitters):
    for p in sim.players:                                  # (clear of the Waypoint's truce)
        by_the_sun(sim, sim.ships[p], 160.0)
        sim.ships[p].docked = None
    b = next(b for b in S.BOSSES if b.key == "corona")
    v = sim.spawn_boss(b, s.sx, s.sy, V.add(s.pos, (3000.0, 0.0, 0.0)))
    for p in hitters:
        sim.damage(v, (1.0, 0.0, 0.0), Damage(kinetic=1.0), p)
    return v


def test_the_corona_gives_each_participant_its_combat_points_once(sol):
    sim, pid, s = sol
    two, s2 = pilot(sim, WARDEN, name="Bee")
    idle, _ = pilot(sim, WARDEN, name="Cee")
    v = corona_fight(sim, s, (pid, two))
    sim._destroy(s2, v.id)                                 # shot down on the way: still in it
    sim._destroy(v, pid)
    pts = [sim.players[p].points["combat"] for p in (pid, two, idle)]
    assert pts == [2, 2, 0]
    assert any("+2 combat points" in t for t in texts(sim.drain(two)))
    for _ in range(2):
        sim._destroy(corona_fight(sim, s, (pid, idle)), idle)
    assert [sim.players[p].points["combat"] for p in (pid, two, idle)] == [2, 2, 2]
    kill(sim, "champion", pid, s)
    assert sim.players[pid].points["combat"] == 3
    old = sim.players[idle]                                # from when the Corona gave one
    old.feats, old.points["combat"] = {"corona"}, 1
    sim._feat(idle, "corona")
    sim._feat(idle, "corona")
    assert old.points["combat"] == 2


def test_the_harder_a_boss_the_more_points():
    def combat(key):
        return sum(n for _, kind, n in S.feat_points(key) if kind == "combat")
    assert [combat(b.key) for b in S.BOSSES] == [1, 2, 5]
    x, y = HOME
    for kind in ("void", "magnetar", "singularity"):
        assert [combat(f"{kind}:{x + r},{y}") for r in range(1, 10)] == [2, 2, 2, 3, 3, 3, 4, 4, 4]
    assert S.feat_points("nobody") == S.feat_points("void") == ()


def test_the_corona_dying_to_the_sun_still_counts(sol):
    sim, pid, s = sol
    sim._destroy(corona_fight(sim, s, (pid,)), 0)
    assert sim.players[pid].points["combat"] == 2


def test_a_participant_who_signed_off_gets_the_point_later(sol):
    sim, pid, s = sol
    two, _ = pilot(sim, WARDEN, name="Bee")
    v = corona_fight(sim, s, (pid, two))
    sim.remove_player(two)
    sim._destroy(v, pid)
    for want in (2, 0):                                    # (once: a fresh record shows it)
        back, _ = pilot(sim, WARDEN, name="bee")
        assert sim.players[back].points["combat"] == want
        sim.remove_player(back)


def test_the_cargo_screen_shows_points_and_blueprints(sol):
    sim, pid, s = sol
    kill(sim, "champion", pid, s)
    sim.players[pid].points["diplomacy"] = 3
    ui = PN._ui(sim, pid)
    ui.panel = P.PanelId.CARGO
    cells = [r.cells for r in PN._rows(sim, pid)]
    assert "Advanced drive" in cells and "Diplomacy|3|" in cells
    assert "Combat|1|" in cells and "Stealth|0|" in cells


def test_shared_blueprints_and_points_survive_a_restart(tmp_path):
    a = SharedBook(tmp_path / "shared.json")
    a.share(Pt.CORONA_DRIVE, "Kai")
    a.owe("Kai", "corona")
    b = SharedBook(tmp_path / "shared.json")
    assert b.parts == {Pt.CORONA_DRIVE: "Kai"}
    assert b.take_owed("KAI") == ["corona"] and not SharedBook(tmp_path / "shared.json").owed
    (tmp_path / "shared.json").write_text('{"parts": {"999": "x", "y": 1}, "owed": 3}')
    assert not SharedBook(tmp_path / "shared.json").parts  # nonsense is ignored
    s = PilotStore(tmp_path / "p.json")
    s.put("Kai", points={"diplomacy": 2, "combat": 1}, feats={"corona"})
    s.put("Kai", credits=5)
    s = PilotStore(tmp_path / "p.json")
    assert s.points("kai") == {"diplomacy": 2, "combat": 1, "stealth": 0}
    assert s.feats("kai") == {"corona"} and s.points("new") == dict.fromkeys(POINTS, 0)
    s.data["kai"].update(points={"combat": "x", "stealth": -4}, feats=[1, None])
    assert not any(s.points("kai").values()) and not s.feats("kai")


def test_blueprints_go_down_with_the_ship(sol):
    sim, pid, s = sol
    st = sim.players[pid]
    kill(sim, "champion", pid, s)
    sim.drain(pid)
    sim._destroy(s, 0)
    assert not st.blueprints and not sim.builds(pid)
    assert any("Blueprints lost" in t for t in texts(sim.drain(pid)))


def test_the_catalog_grows_with_the_blueprints():
    def ids(unlocked):
        return {p.id for m in SS.parts_msgs(unlocked) for p in m.parts}
    assert not ids(()) & SH.BLUEPRINTS and len(ids(())) == len(set(SH.PARTS) - SH.BLUEPRINTS)
    assert ids({Pt.CORONA_DRIVE}) & SH.BLUEPRINTS == {Pt.CORONA_DRIVE}
    assert ids(SH.BLUEPRINTS) == set(SH.PARTS) - SH.BASE_PARTS


def test_blueprints_survive_a_restart(tmp_path):
    a = PilotStore(tmp_path / "p.json")
    a.put("Kai", unlocked={Pt.CORONA_DRIVE}, blueprints={Pt.SOLAR_PULSE})
    a.put("Kai", credits=5)
    b = PilotStore(tmp_path / "p.json")
    assert b.unlocked("kai") == {Pt.CORONA_DRIVE} and b.blueprints("kai") == {Pt.SOLAR_PULSE}
    b.data["kai"]["unlocked"] = [1, "x", None, 999]        # nonsense is ignored
    assert b.unlocked("kai") == set() and b.unlocked("nobody") == set()


def test_the_server_refuses_a_locked_part_and_builds_it_once_unlocked():
    from tests.test_session import Client
    from tests.test_session import run as serve
    rows = list(map(list, WARDEN.slots))
    rows[SH.Section.AFT][0] = Pt.ADVANCED_DRIVE

    async def t(server, port):
        c = await Client.connect(port)
        w, *_ = await c.join("Kai")
        ask = P.DesignMsg(0, P.WireDesign(int(WARDEN.frame), tuple(map(tuple, rows))))
        c.send(ask)
        r, _ = await c.until(lambda m: isinstance(m, P.DesignResult))
        assert not r.ok and "no blueprint" in r.text
        st = server.sim.players[w.player_id]
        st.unlocked, st.catalog_dirty = {Pt.ADVANCED_DRIVE}, True
        await c.until(lambda m: isinstance(m, P.Parts)
                      and any(p.id == Pt.ADVANCED_DRIVE for p in m.parts))      # sent again
        c.send(ask)
        r, _ = await c.until(lambda m: isinstance(m, P.DesignResult))
        assert "no blueprint" not in r.text
    serve(t)


def test_a_share_reaches_every_connection_and_the_disk(tmp_path):
    from tests.test_session import Client
    from tests.test_session import run as serve

    def grown(m):
        return isinstance(m, P.Parts) and any(p.id == Pt.CORONA_DRIVE for p in m.parts)

    async def t(server, port):
        a, b = await Client.connect(port), await Client.connect(port)
        w = await a.play("Kai")
        await b.join("Lee")                                # (still in the shipyard)
        sim = server.sim
        sim.shared.path = tmp_path / "shared.json"
        sim.players[w.player_id].blueprints = {Pt.CORONA_DRIVE}
        s = sim.ships[w.player_id]
        sim._dock(s, waypoint(sim, s))
        assert not sim.redeem_blueprint(w.player_id, Pt.CORONA_DRIVE).startswith("!")
        await a.until(grown)
        await b.until(grown)
        await a.until(lambda m: isinstance(m, P.Status))
        assert server.store.points("Kai")["diplomacy"] == 1
        assert SharedBook(tmp_path / "shared.json").parts == {Pt.CORONA_DRIVE: "Kai"}
    serve(t)
