"""The transporter's screen (panel 7, protocol 1.37): it opens as the
calculator asks for it, and what it answers fits on the wire."""
import dataclasses

import pytest

from expance_server import protocol as P
from expance_server import ships as SH
from tests.test_physics import WARDEN, sol


def fitted():
    """A Warden with a teleporter for one of its other modules, shields down."""
    slots = [list(r) for r in WARDEN.slots]
    sec, k = next((i, j) for i, r in enumerate(slots) for j, p in enumerate(r) if p == SH.PartId.CARGO_HOLD)
    slots[sec][k] = SH.PartId.QTEL
    sim, pid, s = sol(design=dataclasses.replace(WARDEN, slots=tuple(map(tuple, slots))))
    s.docked, s.facets = None, {}
    return sim, pid, s


def ask(sim, pid, sub, key):
    return sim.panel_op(pid, P.UiAck(P.UiClass.TRANSPORT, sub, 0, 0, key))


@pytest.mark.parametrize("sub", [0, 1])
def test_the_transporter_screen_opens_and_goes_on_the_wire(sub):
    sim, pid, s = fitted()
    ui = ask(sim, pid, sub, P.PanelKey.OPEN)
    assert ui.class_ == P.UiClass.TRANSPORT and ui.title == "Transporter"
    assert P.encode(ui)
    for key in (P.PanelKey.SELECT, P.PanelKey.SECOND, P.PanelKey.ALPHA):
        got = ask(sim, pid, sub, key)
        assert got is not None and P.encode(got)


def test_it_stays_shut_with_the_shields_up():
    sim, pid, s = fitted()
    s.facets = {0: 10.0}
    ui = ask(sim, pid, 0, P.PanelKey.OPEN)
    assert ui.class_ == P.UiClass.TRANSPORT and "shields" in ui.note and P.encode(ui)


def test_no_teleporter_is_refused_not_a_crash():
    sim, pid, s = sol()
    s.docked = None
    ui = ask(sim, pid, 0, P.PanelKey.OPEN)
    assert ui.note.startswith("!No quantum teleporter") and P.encode(ui)
