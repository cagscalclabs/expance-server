"""Ship design rules: validation, derived stats, prices, templates."""
import pytest

from expance_server import ships as SH
from expance_server.clock import seconds, ticks
from expance_server.ships import FrameId, PartId as P, Section


def skiff(*rows):
    return SH.Design(FrameId.SKIFF, tuple(tuple(r) for r in rows))


PATROL = SH.TEMPLATES[0].design
COURIER = SH.TEMPLATES[2].design


@pytest.mark.parametrize("t", SH.TEMPLATES, ids=lambda t: t.name)
def test_templates_are_valid_affordable_and_fit_the_wire(t):
    st = SH.validate(t.design)
    assert st.price <= SH.START_CREDITS            # a new pilot can fly any of them
    assert st.price <= 0xFFFF and st.gen > 0 and st.sublight > 0
    assert len(t.name) <= 16 and len(t.blurb) <= 31
    assert all(len(r) <= SH.MAX_SLOTS for r in t.design.slots)


def test_catalog_fits_the_wire():
    for p in SH.PARTS.values():
        assert len(p.name) <= 16 and len(p.abbr) <= 4 and len(p.blurb) <= 30
        assert 0 <= p.cost <= 0xFFFF and -3276 <= p.power <= 3276
    assert len(SH.PARTS) <= 32                    # client MAX_PARTS
    for f in SH.FRAMES.values():
        assert f.cost <= 0xFFFF and len(f.name) <= 16


def test_vex_design_is_ai_only():
    with pytest.raises(SH.DesignError, match="Unknown hull"):
        SH.validate(SH.VEX_DESIGN)
    SH.validate(SH.VEX_DESIGN, allow_ai=True)


def test_patrol_stats():
    st = SH.validate(PATROL)
    assert (st.price, st.mass, st.rockets, st.hold_kg) == (7300, 166, 4, 10_000)
    assert (st.gen, st.draw) == (12.0, 11.5)
    assert st.armor == [8, 8, 28, 28, 8, 8]          # frame base 8 + plates (port, stbd)
    assert st.sublight == pytest.approx(0.3 * SH.C) and st.warp == 2.0
    assert round(st.accel) == 27 and round(st.turn) == 61
    assert st.capacitor == 40.0 and st.shields == 0.0


def test_courier_has_warp_3_sensors_and_capacitor():
    st = SH.validate(COURIER)
    assert st.warp == 3.0 and st.sublight == pytest.approx(0.2 * SH.C)
    assert st.sensor_range == SH.SENSOR_BASE + SH.SENSOR_PER_ARRAY
    assert st.capacitor == 40.0 + SH.CAPACITOR_BANK


def test_best_engine_sets_the_ratings():
    ion = skiff((0, 0), (P.ION_DRIVE, 0), (0, 0), (0, 0), (P.BRIDGE,), (P.FISSION,))
    st = SH.validate(ion)
    assert st.warp == 0.0 and st.sublight == pytest.approx(0.1 * SH.C)
    both = skiff((0, 0), (P.ION_DRIVE, P.WARP_DRIVE), (0, 0), (0, 0), (P.BRIDGE,), (P.FISSION,))
    st = SH.validate(both)
    assert st.warp == 3.0 and st.sublight == pytest.approx(0.2 * SH.C)


@pytest.mark.parametrize("design,msg", [
    (SH.Design(99, PATROL.slots), "Unknown hull"),
    (SH.Design(FrameId.SKIFF, PATROL.slots[:5]), "all 6"),
    (skiff((P.LASER,), (P.FUSION_DRIVE, 0), (0, 0), (0, 0), (P.BRIDGE,), (P.FISSION,)),
     "slot count"),
    (skiff((0, 0), (P.FUSION_DRIVE, 0), (P.FUSION_DRIVE, 0), (0, 0), (P.BRIDGE,), (P.FISSION,)),
     "can't go port"),
    (skiff((0, 0), (P.LASER, P.ROCKET_POD), (0, 0), (0, 0), (P.BRIDGE,), (P.FISSION,)),
     "One weapon aft"),
    (skiff((P.WARP_DRIVE, 0), (0, 0), (0, 0), (0, 0), (P.BRIDGE,), (P.FISSION,)),
     "can't go fore"),
    (skiff((0, 0), (P.FUSION_DRIVE, 0), (0, 0), (0, 0), (0,), (P.FISSION,)), "one bridge"),
    (skiff((0, 0), (P.FUSION_DRIVE, 0), (P.BRIDGE, 0), (0, 0), (P.BRIDGE,), (P.FISSION,)),
     "one bridge"),
    (skiff((0, 0), (P.FUSION_DRIVE, 0), (0, 0), (0, 0), (P.BRIDGE,), (0,)), "generator"),
    (skiff((0, 0), (0, 0), (0, 0), (0, 0), (P.BRIDGE,), (P.FISSION,)), "engine"),
    (skiff((77, 0), (P.FUSION_DRIVE, 0), (0, 0), (0, 0), (P.BRIDGE,), (P.FISSION,)),
     "Unknown part"),
])
def test_validation_errors(design, msg):
    with pytest.raises(SH.DesignError, match=msg):
        SH.validate(design)


def test_power_short_designs_are_still_valid():
    hungry = skiff((P.SHIELD, P.SHIELD), (P.WARP_DRIVE, P.RADIATOR), (P.SENSOR, P.SENSOR),
                   (P.LASER, P.LASER), (P.BRIDGE,), (P.FISSION,))
    st = SH.validate(hungry)
    assert st.draw > st.gen


def test_error_texts_fit_the_shipyard_line():
    # the client shows DESIGN_RESULT text on one 39-char line
    for s in range(6):
        for part in SH.PARTS.values():
            assert len(f"{part.name} can't go {SH.SECTION_NAMES[s]}.") <= 39
            assert len(f"Wrong slot count: {SH.SECTION_NAMES[s]}.") <= 39


def test_cargo_hold_capacity_and_pod_magazines():
    no_pods = skiff((P.LASER, P.ARMOR), (P.FUSION_DRIVE, P.RADIATOR), (P.CARGO_HOLD, P.RCS),
                    (P.CARGO_HOLD, 0), (P.BRIDGE,), (P.FISSION,))
    st = SH.validate(no_pods)
    assert st.rockets == 0 and st.hold_kg == 2 * SH.HOLD_KG
    assert SH.derive(SH.TEMPLATES[3].design).rockets == 2 * SH.POD_ROCKETS


def test_every_item_and_part_has_a_mass():
    """Rule: anything with mass gets a realistic one when it is added."""
    assert all(p.mass > 0 for p in SH.PARTS.values())
    assert all(f.mass > 0 for f in SH.FRAMES.values())
    for it in SH.ITEMS.values():
        assert it.mass_kg > 0 and (it.price > 0) == (it.id != SH.ItemId.FREIGHT) and 1 <= len(it.name) <= 16
    assert SH.ITEMS[SH.ItemId.ROCKET].mass_kg == 60
    assert SH.cargo_kg({SH.ItemId.ROCKET: 10}) == 600
    assert set(SH.AMMO.values()) <= set(SH.ITEMS)


def test_more_rcs_turns_faster_and_more_mass_accelerates_slower():
    base = SH.derive(PATROL)
    rcs = skiff((P.LASER, P.ARMOR), (P.FUSION_DRIVE, P.RADIATOR), (P.ROCKET_POD, P.RCS),
                (P.CARGO_HOLD, P.RCS), (P.BRIDGE,), (P.FISSION,))
    assert SH.derive(rcs).turn > base.turn
    heavy = skiff((P.LASER, P.ARMOR), (P.FUSION_DRIVE, P.ARMOR), (P.ROCKET_POD, P.ARMOR),
                  (P.CARGO_HOLD, P.ARMOR), (P.BRIDGE,), (P.FISSION,))
    assert SH.derive(heavy).accel < base.accel


def test_refit_charge():
    assert SH.refit_charge(None, PATROL) == SH.derive(PATROL).price
    assert SH.refit_charge(PATROL, PATROL) == 0
    # swap the cargo hold (400) for a radiator (400): pay 400, refund 200
    alt = skiff((P.LASER, P.ARMOR), (P.FUSION_DRIVE, P.RADIATOR), (P.ROCKET_POD, P.RCS),
                (P.RADIATOR, P.ARMOR), (P.BRIDGE,), (P.FISSION,))
    assert SH.refit_charge(PATROL, alt) == 200
    # strip a laser: refund half of 1400
    bare = skiff((0, P.ARMOR), (P.FUSION_DRIVE, P.RADIATOR), (P.ROCKET_POD, P.RCS),
                 (P.CARGO_HOLD, P.ARMOR), (P.BRIDGE,), (P.FISSION,))
    assert SH.refit_charge(PATROL, bare) == -700
    # hull change: new frame at full price, old one bought back at half
    warden = SH.TEMPLATES[3].design
    assert SH.refit_charge(PATROL, warden) > 2500 - 500


def test_adjacency_excludes_opposite():
    for s in Section:
        adj = SH.adjacent(s)
        assert len(adj) == 4 and s not in adj and SH.OPPOSITE[s] not in adj


def test_design_json_roundtrip():
    assert SH.Design.from_json(PATROL.to_json()) == PATROL


def test_weapon_blurbs_match_their_stats():
    """The shipyard's one-line description quotes the real damage and range."""
    for pid, e in SH.EMITTERS.items():
        b = SH.PARTS[pid].blurb
        assert f"{e.damage:g} dmg" in b and f"{e.range / 1000:g} km" in b, b
        if f"PU" in b:
            assert f"{e.energy:g} PU" in b, b
    for pid, l in SH.LAUNCHERS.items():
        b = SH.PARTS[pid].blurb
        assert str(l.mag) in b or "1 per" in b, b
        assert f"{seconds(l.reload):g}s" in b or (l.reload == ticks(1) and "1 per s" in b), b
