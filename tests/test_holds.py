"""The bigger cargo holds: 16, 24 and 32 t, sold from rings 1, 3 and 6 outward."""
import dataclasses

from expance_server import panel as PN
from expance_server import session as SS
from expance_server import ships as SH
from expance_server import stations as SN
from expance_server.combat import Hull, HitReport
from expance_server.tech import StatId
from tests.test_offline_modules import fitted

P = SH.PartId
SIZES = {P.CARGO_HOLD: (10, 0), P.LARGE_HOLD: (16, 1), P.FREIGHT_HOLD: (24, 3), P.BULK_HOLD: (32, 6)}


def test_their_size_and_the_ring_that_sells_them():
    assert set(SH.HOLDS) == set(SIZES) and set(SIZES) <= set(SN.STATION_PARTS)
    for part, (tonnes, ring) in SIZES.items():
        assert SH.PARTS[part].tech.kg == tonnes * 1000 and SH.OUTER_PARTS.get(part, 0) == ring
    sim, pid, s = fitted(P.FREIGHT_HOLD)
    assert SH.sold_further_out(None, s.design, 2) == P.FREIGHT_HOLD
    assert SH.sold_further_out(None, s.design, 3) is None


def test_different_holds_add_up_and_a_lost_one_takes_only_its_own():
    sim, pid, s = fitted(P.LARGE_HOLD, P.BULK_HOLD)
    own = sum(int(m.tech.kg) for m in s.hull.modules if m.part in SH.HOLDS)
    assert sim.hold_capacity(s) == s.hull.stats.hold_kg == own >= 48_000
    s.hull.by_part[P.BULK_HOLD][0].hp = 0.0
    assert sim.hold_capacity(s) == own - 32_000


def test_an_upgrade_counts_for_its_own_hold():
    sim, pid, s = fitted(P.LARGE_HOLD, P.BULK_HOLD)
    before = sim.hold_capacity(s)
    m = s.hull.by_part[P.BULK_HOLD][0]
    s.design = s.design.with_level(m.section, m.slot, StatId.CAPACITY, 1)
    s.hull = Hull(s.design)
    assert sim.hold_capacity(s) == before + 6_400 == s.hull.stats.hold_kg


def test_rounds_in_a_big_hold_explode_too():
    sim, pid, s = fitted(P.BULK_HOLD)
    m = s.hull.by_part[P.BULK_HOLD][0]
    for volatile in (False, True):
        s.hull = Hull(s.design)
        s.hull.volatile = volatile
        m = s.hull.by_part[P.BULK_HOLD][0]
        sec = s.hull.sections[m.section]
        before = sec.structure + sec.armor
        s.hull._hurt_module(m, 1e3, HitReport(m.section, 0))
        assert (sec.structure + sec.armor < before) is volatile


def test_the_catalog_fits_the_client():
    every = [p for p in SH.PARTS.values() if p.id not in SH.BASE_PARTS]
    frames = SS.parts_msgs(frozenset(SH.BLUEPRINTS))
    assert frames[-1].total == len(every) <= 48           # src/proto.h MAX_PARTS
    assert len(SN.STATION_PARTS) + 1 <= 48
