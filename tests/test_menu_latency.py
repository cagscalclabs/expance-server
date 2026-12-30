"""Menus over a slow link (the USB bridge): what a key waits for."""

import asyncio

from expance_server import panel as PN
from expance_server import protocol as P
from expance_server.session import GameServer
from tests.test_session import Client


def _key(s, m):
    raw = P.encode(m)
    assert s.handle_frame(raw[2], raw[3:])


def _ui(sel, total=40, cells="x" * P.PANEL_CELL):
    first = max(0, min(sel - PN.WINDOW // 2, total - PN.WINDOW))
    return P.Ui(P.UiClass.DOCK, P.UiSub.WAYPOINT, 0, ["t" * 10] * P.MAX_PANEL_TABS, sel, 0, 0,
                "t" * 26, "c" * 18, "i" * 52, [0] * P.MAX_PANEL_COLS, "h" * 52, total, first,
                [P.PanelRow(0, cells) for _ in range(PN.WINDOW)], "d" * 104, "n" * 52, "k" * 120)


def test_the_selected_row_is_in_the_fullest_frame():
    for sel in range(40):
        raw = P.encode(_ui(sel))
        assert len(raw) - 2 <= P.MAX_FRAME
        ui = P.Ui.read(P.Reader(raw[3:]))
        assert 10 <= len(ui.rows) < PN.WINDOW
        assert ui.first <= sel < ui.first + len(ui.rows) <= 40


def test_rows_that_fit_all_go():
    ui = P.Ui.read(P.Reader(P.encode(_ui(39, cells="Hydrogen|2|0"))[3:]))
    assert len(ui.rows) == PN.WINDOW <= P.MAX_PANEL_ROWS and ui.first == 40 - PN.WINDOW


def test_a_level_just_set_comes_back_at_once_and_a_menu_does_not_wait_for_a_view():
    async def main():
        server = GameServer(seed=7470, tick_interval=0.03)
        port = await server.start("127.0.0.1", 0)
        try:
            c = await Client.connect(port)
            await c.play()
            s, = server.sessions
            c.auto_ack = False                             # in a menu: VIEWs are not answered
            sent = []
            real = s.send
            s.send = lambda m: (sent.append((server.sim.ticks, m)), real(m))[1]
            await asyncio.sleep(0.8)
            for level in (3, 5, 4):
                sent.clear()
                _key(s, P.PowerSet(P.System.ENGINES, level))
                at = server.sim.ticks
                await asyncio.sleep(0.12)
                t, m = next((t, m) for t, m in sent if isinstance(m, P.Power))
                assert t - at <= 2
                assert next(x.level for x in m.systems if x.system == P.System.ENGINES) == level
            s.view_due = asyncio.get_running_loop().call_later(5.0, s._view_late)
            _key(s, P.UiAck(P.UiClass.CARGO, 2, 0, 0, P.PanelKey.OPEN, ""))
            await asyncio.sleep(0.01)
            assert s.view_due is None
        finally:
            await server.stop()
    asyncio.run(main())
