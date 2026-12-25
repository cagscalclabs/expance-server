"""Scanning a locked ship (intel.py) and its screen."""
import pytest

from expance_server import advanced as AD
from expance_server import intel as IN
from expance_server import panel as PN
from expance_server import protocol as P
from expance_server import ships as SH
from expance_server import stations as SN
from expance_server import tech as T
from expance_server.protocol import PanelId, PanelKey
from expance_server.ships import PartId as Pt

from tests.test_advanced import hit, pilot as flyer, points, sim as two   # noqa: F401
from tests.test_vex_ai import make_arena

COURIER = next(t.design for t in SH.TEMPLATES if t.design.count(Pt.SENSOR))


class Dice:
    """sim.rng with the d20 and the chances loaded."""
    def __init__(self, rng, d20, luck=1.0):
        self._rng, self.d20, self.luck = rng, d20, luck

    def randint(self, a, b):
        return self.d20 if (a, b) == (1, 20) else self._rng.randint(a, b)

    def random(self):
        return self.luck

    def __getattr__(self, k):
        return getattr(self._rng, k)


def arena(d20, luck=1.0):
    sim, pid, s, v = make_arena()
    v.hostile.clear()
    s.target = v.id
    sim.rng = Dice(sim.rng, d20, luck)
    sim.drain(pid)
    return sim, pid, s, v


def math_key(sim, pid):
    got = sim.panel_op(pid, P.PanelOp(PanelId.INTEL, 0, 0, PanelKey.OPEN, ""))
    return got, [m.text for m in sim.drain(pid) if isinstance(m, P.Msg)]


def arrays(design, stat=None, level=0):
    for sec, slot, p in design.parts():
        if p.id == Pt.SENSOR and stat is not None:
            design = design.with_level(sec, slot, stat, level)
    return design


def test_a_scan_that_works_then_the_screen():
    sim, pid, s, v = arena(20)
    got, said = math_key(sim, pid)
    assert got is None and "[math] shows it" in said[0] and pid not in v.hostile
    got, said = math_key(sim, pid)
    assert got.panel == PanelId.INTEL and got.flags & P.PANEL_SHOW and not said
    assert got.title == f"Scan: {v.name}"
    text = "\n".join(c for _, c, _ in IN.rows(v))
    for sec, _, part in v.design.parts():
        assert part.name in text and SH.SECTION_NAMES[sec].capitalize() in text


def test_a_noticed_scan_works_and_turns_it_hostile():
    sim, pid, s, v = arena(20, luck=0.0)
    math_key(sim, pid)
    assert v.id in sim.intel.known[pid] and pid in v.hostile


def test_a_failed_scan_turns_it_hostile_and_takes_a_while():
    sim, pid, s, v = arena(1)
    got, said = math_key(sim, pid)
    assert got is None and "failed" in said[0] and pid in v.hostile and pid not in sim.intel.known
    sim.rng.d20 = 20
    assert "on guard" in math_key(sim, pid)[1][0]
    sim.ticks += IN.AGAIN_TICKS
    assert "[math] shows it" in math_key(sim, pid)[1][0]


def test_what_cannot_be_scanned():
    sim, pid, s, v = arena(20)
    s.target = 0
    assert "lock a ship" in math_key(sim, pid)[1][0]
    s.target, v.pos = v.id, (v.pos[0] + 2 * IN.RANGE, *v.pos[1:])
    assert "within 100 km" in math_key(sim, pid)[1][0]
    assert not sim.intel.known


def test_sensors_against_sensors():
    sim, pid, s, v = arena(10)
    plain = IN.odds(s, v)
    s.design = arrays(COURIER, T.StatId.INTEL, 3)
    s.hull = hull_of(s.design)
    assert IN.reading(s) == 5 and IN.odds(s, v) == pytest.approx(plain + 0.25)
    v.design = arrays(COURIER, T.StatId.RESIST, 7)
    v.hull = hull_of(v.design)
    assert IN.guard(v) >= 9 and IN.odds(s, v) < plain
    s.levels[P.System.SENSORS] = 0
    assert IN.reading(s) == 0


def test_each_upgrade_does_its_own_half():
    sim, pid, s, v = arena(10)
    for stat, reads, guards in ((T.StatId.RANGE, 2, 2), (T.StatId.INTEL, 5, 2), (T.StatId.RESIST, 2, 5)):
        s.design = arrays(COURIER, stat, 3)
        s.hull = hull_of(s.design)
        assert (IN.reading(s), IN.guard(s)) == (reads, guards)


def hull_of(design):
    from expance_server.combat import Hull
    return Hull(design)


def test_the_screen_follows_the_ship_and_fits():
    sim, pid, s, v = arena(20)
    math_key(sim, pid), math_key(sim, pid)
    gun = next(m for m in v.hull.modules if m.part == Pt.LASER)
    gun.hp, v.hull.modules[-1].scrambled = 0.0, 5.0
    sim.intel.step()
    msg = next(m for m in sim.drain(pid) if isinstance(m, P.Panel))
    assert not msg.flags & P.PANEL_SHOW and any("destroyed" in r.cells for r in msg.rows)
    assert any("scrambled" in c for _, c, _ in IN.rows(v))
    sim.discard(v.id)
    sim.intel.step()
    assert "lost" in next(m for m in sim.drain(pid) if isinstance(m, P.Panel)).rows[0].cells
    for d in [t.design for t in SH.TEMPLATES] + [SH.VEX_CORONA_DESIGN, SH.CUSTODIAN_DESIGN]:
        v.design, v.hull = d, hull_of(d)
        sim._arm(v)
        for _, cells, more in IN.rows(v):
            a, *rest = cells.split("|")
            assert len(cells) <= P.PANEL_CELL and len(a) <= 17 and all(len(x) <= 39 for x in more.split("|"))
            if len(rest) == 2:                       # (the state starts at 144, the last cell ends at 316)
                assert 144 + 8 * len(rest[0]) <= 316 - 8 * len(rest[1]), cells


def test_closed_it_is_not_sent_any_more():
    sim, pid, s, v = arena(20)
    math_key(sim, pid), math_key(sim, pid)
    sim.panel_op(pid, P.PanelOp(PanelId.INTEL, 0, 0, PanelKey.CLOSE, ""))
    v.hull.modules[0].hp = 1.0
    sim.intel.step()
    assert not [m for m in sim.drain(pid) if isinstance(m, P.Panel)]


def test_a_pilot_who_catches_a_scan_may_answer_it(two):      # noqa: F811
    a, b = flyer(two, "ann"), flyer(two, "bob", 1)
    two.rng = Dice(two.rng, 1)
    two.ships[a].target = b
    math_key(two, a)
    assert any("ann has scanned" in m.text for m in two.drain(b) if isinstance(m, P.Msg))
    assert two.disposition(two.ships[b], two.ships[a]) == P.ContactKind.HOSTILE
    assert two.disposition(two.ships[a], two.ships[b]) != P.ContactKind.HOSTILE
    had = points(two, b)
    hit(two, b, a)
    assert points(two, b) == had                     # not unprovoked


def test_intel_resist_goes_further_with_advanced_defense(two):      # noqa: F811
    st = two.players[flyer(two, "ann")]
    top = lambda stat: AD.top(st, Pt.SENSOR, stat)                  # noqa: E731
    assert top(T.StatId.RESIST) == top(T.StatId.INTEL) == 3
    full = AD.upgrade_price(st, Pt.SENSOR, T.StatId.RESIST, 1)
    st.advanced = {"defense": 1}
    assert top(T.StatId.RESIST) == 5
    st.advanced = {"defense": 2}
    assert top(T.StatId.RESIST) == 7 and top(T.StatId.INTEL) == 3
    st.advanced = {"combat": 2}
    assert top(T.StatId.INTEL) == 7 and top(T.StatId.RESIST) == top(T.StatId.RANGE) == 3
    st.advanced = {"defense": 2}
    assert AD.upgrade_price(st, Pt.SENSOR, T.StatId.RESIST, 1) < full
    d = arrays(COURIER, T.StatId.RESIST, 7)
    assert SH.Design.from_json(d.to_json()) == d
    assert not {T.StatId.INTEL, T.StatId.RESIST} & set(SN.upgrades_of(Pt.SENSOR))          # (stations are not scanned)
