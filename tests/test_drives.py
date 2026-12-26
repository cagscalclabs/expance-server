"""The Quantum drive, and how many warp drives stack (tech.ship_warp)."""
import dataclasses

import pytest

from expance_server import advanced as AD
from expance_server import ships as SH
from expance_server import sim as S
from expance_server.galaxy import Galaxy
from expance_server.ships import FrameId, PartId as Pt, StatId

from tests.test_sim import pilot, texts

Q, C, A, SL = Pt.QUANTUM_DRIVE, Pt.CORONA_DRIVE, Pt.ADVANCED_DRIVE, Pt.SLIPSTREAM


def ship(*drives, level=3):
    """A Heavy Corvette with room aft for 5 drives (its frame adds no speed)."""
    aft = (*drives, 0, 0, 0, 0, 0)[:5]
    rows = ((Pt.LASER, 0, 0), aft, (Pt.FUSION_REACTOR, 0, 0), (Pt.FUSION_REACTOR, 0, 0), (Pt.BRIDGE, 0, 0),
            (Pt.FUSION_REACTOR, 0, 0))
    return SH.Design(FrameId.HEAVY_CORVETTE, rows, extra=(0, 2, 0, 0, 0, 0),
                     mods=tuple((1, i, int(StatId.WARP), level) for i in range(len(drives))) if level else None)


def warp(*drives, level=3):
    d = ship(*drives, level=level)
    got = SH.validate(d).warp
    sim = S.Sim(Galaxy(1))
    assert sim.warp_rating(sim._make_ship(900, S.PLAYER, "t", 128, 128, (0.0, 0.0, 0.0), d)) == pytest.approx(got)
    return got


def test_the_quantum_drive_is_a_corona_and_a_half_with_the_same_upgrades():
    q, c = SH.PARTS[Q], SH.PARTS[C]
    assert q.tech.warp == c.tech.warp + 1.5 == 8.5
    assert q.tech.upgrades == c.tech.upgrades and warp(Q) == pytest.approx(9.55)
    assert c.mass < q.mass < SH.PARTS[SL].mass
    assert Q not in SH.BLUEPRINTS and Q not in SH.STATION_MODULES


def test_two_quantum_drives_just_beat_three_coronas():
    two, three = warp(Q, Q), warp(C, C, C)
    assert three == pytest.approx(17.71) and two == pytest.approx(18.145)
    assert 0 < two - three < 0.5


def test_no_more_than_three_coronas_and_two_quantums_stack():
    assert warp(C, C) < warp(C, C, C) == warp(C, C, C, C) == warp(C, C, C, C, C)
    assert warp(Q) < warp(Q, Q) == warp(Q, Q, Q) == warp(Q, Q, Q, Q, Q)
    assert warp(C, C, C, A, A) == warp(C, C, C)                    # three drives in all
    assert SH.derive(ship(C, C, C, C)).thrust > SH.derive(ship(C, C, C)).thrust      # it still pushes


def test_quantum_drives_stack_only_with_each_other():
    assert warp(Q, C) == warp(Q)
    assert warp(Q, Q, C, C, C) == warp(Q, Q)                       # the faster of the two stacks
    assert warp(Q, C, C, C) == warp(C, C, C)
    assert warp(Q, SL) == warp(SL)


def test_adding_a_drive_never_slows_a_ship():
    for have in ((A, A, A, A), (A, A, Pt.WARP_DRIVE, Pt.WARP_DRIVE), (C, C), (Q,), (SL,), (C, A, A)):
        for more in (Q, C, A, SL, Pt.WARP_DRIVE, Pt.ION_DRIVE):
            level = 0
            assert warp(*have, more, level=level) >= warp(*have, level=level) - 1e-9


def test_the_other_drives_stack_as_before():
    assert warp(A, A, A, A, level=0) == pytest.approx(4 + 0.6 * 12)
    assert warp(C, A, level=0) == pytest.approx(7 + 0.6 * 4)


def test_ships_with_more_coronas_than_stack_are_still_valid():
    d = ship(C, C, C, C)
    assert SH.Design.from_json(d.to_json()) == d
    SH.validate(d)


def test_it_is_sold_from_ring_3():
    skiff, new = SH.TEMPLATES[0].design, ship(Q)
    assert SH.sold_further_out(skiff, new, 2) == Q and SH.sold_further_out(skiff, new, 3) is None
    sim = S.Sim(Galaxy(1))
    pid, _ = pilot(sim)
    AD.reached(sim, pid, 128 + 3, 128)
    assert any("Quantum drive" in t for t in texts(sim.drain(pid)))


def test_a_lost_drive_lets_the_spare_into_the_stack():
    sim = S.Sim(Galaxy(1))
    d = dataclasses.replace(ship(C, C, C, C))
    s = sim._make_ship(900, S.PLAYER, "t", 128, 128, (0.0, 0.0, 0.0), d)
    full = sim.warp_rating(s)
    s.hull.module_at(1, 0).hp = 0
    assert sim.warp_rating(s) == pytest.approx(full)
