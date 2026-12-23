#!/usr/bin/env python3
"""ExpanCE fake client for manual debugging (current protocol).

Connects, sends HELLO, commissions a ship (a starter template, or the saved
design with --saved), prints every decoded server message, and drives the
ship from a script (``--script``) or interactively from stdin
(``--interactive``). VIEWs are acknowledged (VIEW_ACK) like the calculator
does, unless --no-ack is given (to watch the flow control kick in).

Commands (script items separated by ';', or one per stdin line):
  up | down | left | right | rolll | rollr | fire
                       hold these controls (combine with '+': ``fire+left``)
  stop                 release all controls
  weapon | target | camera | allstop | + | - | warp | cancel | dock     ACTION
                       (+/- step the sublight speed, or the warp factor in warp)
  power SYSTEM LEVEL   POWER_SET (system 0-5 or engines/shields/sensors/weapons/
                       cooling/rcs, level 0-10)
  course SX SY [BODY]  COURSE (BODY omitted = sector centre)
  scan                 request LONGSCAN
  trade ITEM COUNT     TRADE while docked (1 = homing rocket; COUNT < 0 sells,
                       0 just asks for the MARKET)
  panel KEY [TAB [ROW [TEXT]]]
                       PANEL_OP on the open panel (KEY open, select, tab, add,
                       sub, enter, del, second, text, close; `panel open` at
                       a station, `panel open space` in empty space)
  ping                 send PING
  chat TEXT...         CHAT: a line for everyone on the server
  wait SECONDS         (script only) pause
  bye                  send BYE and exit

Examples:
  python3 tools/fakeclient.py --duration 5
  python3 tools/fakeclient.py --template 3 --script "target; weapon; fire; wait 3; stop; bye"
  python3 tools/fakeclient.py --template 2 --script "course 128 128 3; wait 60; bye" --quiet-view
  python3 tools/fakeclient.py --assets  # upload a test ship model + texture manifest
  python3 tools/fakeclient.py --interactive --quiet-view
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from expance_server import protocol as P  # noqa: E402
from expance_server import ships as SH  # noqa: E402
from expance_server.protocol import Action, Controls  # noqa: E402

CTRL = {"up": Controls.PITCH_UP, "down": Controls.PITCH_DOWN, "left": Controls.YAW_LEFT,
        "right": Controls.YAW_RIGHT, "rolll": Controls.ROLL_LEFT, "rollr": Controls.ROLL_RIGHT,
        "fire": Controls.FIRE}
ACTIONS = {"weapon": Action.NEXT_WEAPON, "target": Action.ENGAGE,
           "camera": Action.TOGGLE_CAMERA, "allstop": Action.ALL_STOP,
           "+": Action.SPEED_UP, "-": Action.SPEED_DOWN, "warp": Action.WARP,
           "cancel": Action.CANCEL_COURSE, "dock": Action.DOCK_ORBIT}
SYSTEMS = {s.name.lower(): int(s) for s in P.System}
# a small arrowhead for --assets (verts fwd, right, up; edges a, b, section, colour)
TEST_MODEL = P.WireModel(
    [(60, 0, 0), (-30, 40, 0), (-30, -40, 0), (-20, 0, 20), (-30, 0, -10)],
    [(0, 1, 2, 0), (0, 2, 3, 0), (0, 3, 4, 0), (1, 3, 4, 0), (2, 3, 4, 0),
     (1, 4, 5, 0), (2, 4, 5, 0), (0, 4, 5, 0)])
SECT = "FAPSDV"


def _name(enum, v):
    return enum(v).name if v in enum._value2member_map_ else v


def fmt(msg: P.Message) -> str:
    if isinstance(msg, P.Status):
        secs = " ".join(f"{SECT[i]}{s.structure}/{s.armor}/{s.heat}"
                        for i, s in enumerate(msg.sections))
        weps = " ".join(f"{_name(SH.PartId, w.part)}{'*' if i == msg.weapon_sel else ''}"
                        f"({w.ready}%{'' if w.ammo == 255 else f' x{w.ammo}+{w.reserve}'})"
                        for i, w in enumerate(msg.weapons))
        tgt = (f" target={msg.target_id}@{msg.target_range}m {msg.target_hull}%"
               if msg.target_id else "")
        pos = "/".join(f"{v / P.FIX_ONE:.1f}" for v in (msg.x, msg.y, msg.z))
        warp = f" warp={msg.warp_set / 10:.1f}/{msg.warp_max / 10:.1f}" if msg.warp_max else ""
        sh = "" if msg.shields == 255 else f" shields={msg.shields}"
        return (f"STATUS sector={msg.sx},{msg.sy} pos={pos}ls hull={msg.hull} "
                f"cap={msg.capacitor}{sh} speed={speed(msg.speed)} set={speed(msg.set_speed)}"
                f"/{speed(msg.max_speed)}{warp} cr={msg.credits} "
                f"flags={P.StatusFlags(msg.flags)!s} [{secs}] {weps}{tgt}")
    if isinstance(msg, P.Power):
        syss = " ".join(f"{_name(P.System, x.system)}:L{x.level} {x.draw / 10:.1f}"
                        f"{'' if x.supplied == 100 else f' ({x.supplied}%)'}"
                        for x in msg.systems)
        return (f"POWER gen={msg.gen / 10:.1f}/{msg.gen_max / 10:.1f} "
                f"demand={msg.demand / 10:.1f} cap={msg.cap / 10:.0f}/{msg.cap_max / 10:.0f} "
                f"{syss}")
    if isinstance(msg, P.View):
        ops: dict[str, int] = {}
        for p in msg.prims:
            k = _name(P.Op, p.op)
            ops[k] = ops.get(k, 0) + 1
        return f"VIEW tick={msg.tick} flags={msg.flags:#x} n={len(msg.prims)} {ops}"
    if isinstance(msg, P.Contacts):
        cs = " ".join(f"[{c.id}:{_name(P.ContactKind, c.kind)} {c.range_m}m "
                      f"brg{c.bearing} {c.hull}%]"
                      for c in msg.contacts)
        return f"CONTACTS {cs}"
    if isinstance(msg, P.Sector):
        bodies = " ".join(f"{i}:{_name(P.BodyKind, b.kind)}@{b.x / P.FIX_ONE:.0f},"
                          f"{b.y / P.FIX_ONE:.0f}ls r{b.radius_km}km"
                          for i, b in enumerate(msg.bodies))
        return f"SECTOR {msg.sx},{msg.sy} seed={msg.seed} bodies={len(msg.bodies)} {bodies}"
    if isinstance(msg, P.Event):
        kind = _name(P.EventKind, msg.kind)
        if msg.kind == P.EventKind.SECTOR_ENTERED:
            return f"EVENT {kind} sector={msg.a >> 8},{msg.a & 0xFF}"
        if msg.kind == P.EventKind.WARP_ENGAGED:
            return f"EVENT {kind} factor={msg.a / 10:.1f}"
        if msg.kind == P.EventKind.WARP_DROPPED:
            return f"EVENT {kind} reason={_name(P.WarpDrop, msg.a)}"
        if msg.kind == P.EventKind.CREDITS:
            return f"EVENT {kind} +{msg.a} cr ({_name(P.CreditReason, msg.b)})"
        if msg.kind == P.EventKind.HIT:
            return f"EVENT HIT target={msg.a} section={SECT[msg.b & 7]} kinds={msg.b >> 8:#x}"
        return f"EVENT {kind} a={msg.a} b={msg.b}"
    if isinstance(msg, P.Msg):
        return f"MESSAGE [{_name(P.Channel, msg.channel)}] {msg.text}"
    if isinstance(msg, P.Parts):
        return "PARTS " + ", ".join(f"{p.abbr}:{p.name}" for p in msg.parts)
    if isinstance(msg, P.Panel):
        rows = "\n".join(f"  {'>' if msg.first + i == msg.sel else ' '} {r.cells}"
                          for i, r in enumerate(msg.rows))
        tabs = " | ".join(f"[{t}]" if i == msg.tab else t for i, t in enumerate(msg.tabs))
        return (f"PANEL {_name(P.PanelId, msg.panel)} {tabs} flags={msg.flags} "
                f"'{msg.title}' '{msg.corner}' {msg.info} note='{msg.note}'\n{rows}")
    if isinstance(msg, P.Templates):
        cur = " (+saved design)" if msg.current else ""
        return "TEMPLATES " + ", ".join(t.name for t in msg.templates) + cur
    return f"{type(msg).__name__.upper()} {msg}"


def speed(v: int) -> str:
    if v >= 0.01 * SH.C:
        return f"{v / SH.C:.2f}c"
    return f"{v / 1000:.1f}km/s" if v >= 10_000 else f"{v}m/s"


def wire(d: SH.Design) -> P.WireDesign:
    return P.WireDesign(int(d.frame), tuple(tuple(int(p) for p in r) for r in d.slots))


class Client:
    def __init__(self, args):
        self.args = args
        self.controls = 0
        self.seq = 0
        self.writer: asyncio.StreamWriter | None = None
        self.done = asyncio.Event()
        self.saved: P.WireDesign | None = None
        self.launched = asyncio.Event()
        self.panel = P.Panel()      # the last PANEL (its id and tab)

    def send(self, msg: P.Message) -> None:
        self.writer.write(P.encode(msg))

    def set_controls(self, c: int) -> None:
        self.controls = c
        self.seq = (self.seq + 1) & 0xFF
        self.send(P.Input(self.seq, c))

    async def command(self, line: str) -> None:
        parts = line.strip().split()
        if not parts:
            return
        cmd = parts[0].lower()
        if cmd == "stop":
            self.set_controls(0)
        elif all(p in CTRL for p in cmd.split("+")):
            c = 0
            for p in cmd.split("+"):
                c |= CTRL[p]
            self.set_controls(c)
        elif cmd in ACTIONS:
            self.send(P.ActionMsg(ACTIONS[cmd]))
        elif cmd == "power" and len(parts) == 3:
            sys_ = SYSTEMS.get(parts[1].lower())
            self.send(P.PowerSet(int(parts[1]) if sys_ is None else sys_, int(parts[2])))
        elif cmd == "course" and len(parts) in (3, 4):
            body = int(parts[3]) if len(parts) == 4 else 0xFF
            self.send(P.Course(int(parts[1]), int(parts[2]), body))
        elif cmd == "scan":
            self.send(P.Scan())
        elif cmd == "trade" and len(parts) == 3:
            self.send(P.Trade(int(parts[1]), int(parts[2])))
        elif cmd == "panel" and len(parts) >= 2 and parts[1].upper() in P.PanelKey.__members__:
            key = P.PanelKey[parts[1].upper()]
            if key == P.PanelKey.OPEN:
                pid = P.PanelId.SPACE if parts[2:3] == ["space"] else P.PanelId.STATION
                self.send(P.PanelOp(pid, 0, 0, key))
            else:
                tab = int(parts[2]) if len(parts) > 2 else self.panel.tab
                row = int(parts[3]) if len(parts) > 3 else self.panel.sel
                self.send(P.PanelOp(self.panel.panel, tab, row, key, " ".join(parts[4:])))
        elif cmd == "chat" and len(parts) > 1:
            self.send(P.ChatSend(line.strip()[4:].strip()))
        elif cmd == "ping":
            self.send(P.Ping(0x1234))
        elif cmd == "wait" and len(parts) == 2:
            await asyncio.sleep(float(parts[1]))
        elif cmd == "bye":
            self.send(P.Bye())
            self.done.set()
        else:
            print(f"?? {line}", file=sys.stderr)

    def commission(self) -> None:
        if self.args.saved and self.saved is not None:
            d = self.saved
        else:
            d = wire(SH.TEMPLATES[self.args.template].design)
        self.send(P.DesignMsg(1, d))

    async def reader_task(self, reader: asyncio.StreamReader) -> None:
        dec = P.FrameDecoder()
        a = self.args
        while True:
            data = await reader.read(4096)
            if not data:
                print("-- server closed connection")
                self.done.set()
                return
            for t, payload in dec.feed(data):
                try:
                    msg = P.decode(t, payload)
                except P.UnknownMessage:
                    print(f"?? unknown type 0x{t:02x} ({len(payload)} bytes)")
                    continue
                if isinstance(msg, P.Welcome) and a.assets:
                    self.send(P.AssetManifest([(P.AssetTag.SHIP, P.AssetFormat.MODEL)]))
                    self.send(P.Asset(P.AssetTag.SHIP, TEST_MODEL))
                if isinstance(msg, P.Templates):
                    self.saved = msg.current
                    self.commission()
                elif isinstance(msg, P.Event) and msg.kind == P.EventKind.LAUNCHED:
                    self.launched.set()
                elif isinstance(msg, P.Panel):
                    self.panel = msg
                elif isinstance(msg, P.View) and not a.no_ack:
                    self.send(P.ViewAck(msg.tick))
                if (isinstance(msg, P.View) and a.quiet_view) or \
                        (isinstance(msg, P.Status) and a.no_status) or \
                        (isinstance(msg, P.Contacts) and a.quiet_view):
                    continue
                print(fmt(msg), flush=True)

    async def keepalive(self) -> None:
        while True:
            await asyncio.sleep(2.0)
            if self.launched.is_set():
                self.send(P.Input(self.seq, self.controls))
            else:
                self.send(P.Ping(0))

    async def stdin_task(self) -> None:
        loop = asyncio.get_running_loop()
        await self.launched.wait()
        while not self.done.is_set():
            line = await loop.run_in_executor(None, sys.stdin.readline)
            if not line:
                self.done.set()
                return
            await self.command(line)

    async def run(self) -> None:
        a = self.args
        reader, self.writer = await asyncio.open_connection(a.host, a.port)
        major, _, minor = a.version.partition(".")
        self.send(P.Hello(int(major), int(minor or 0), a.name))
        tasks = [asyncio.create_task(self.reader_task(reader)),
                 asyncio.create_task(self.keepalive())]
        if a.script:
            async def script():
                await self.launched.wait()
                for item in a.script.split(";"):
                    await self.command(item)
            tasks.append(asyncio.create_task(script()))
        if a.interactive:
            tasks.append(asyncio.create_task(self.stdin_task()))
        try:
            if a.duration and not a.interactive:
                await asyncio.wait_for(self.done.wait(), a.duration)
            else:
                await self.done.wait()
        except asyncio.TimeoutError:
            self.send(P.Bye())
        await asyncio.sleep(0.2)
        for t in tasks:
            t.cancel()
        self.writer.close()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=P.DEFAULT_PORT)
    ap.add_argument("--name", default="Tester")
    ap.add_argument("--version", default=f"{P.PROTO_MAJOR}.{P.PROTO_MINOR}",
                    help="protocol version to claim, X.Y")
    ap.add_argument("--template", type=int, default=0, choices=range(len(SH.TEMPLATES)),
                    help="starter template to commission")
    ap.add_argument("--saved", action="store_true", help="commission the saved design if any")
    ap.add_argument("--script", help="';'-separated commands (run after launch)")
    ap.add_argument("--interactive", action="store_true", help="read commands from stdin")
    ap.add_argument("--duration", type=float, default=10.0,
                    help="seconds before BYE (non-interactive)")
    ap.add_argument("--quiet-view", action="store_true", help="don't print VIEW/CONTACTS")
    ap.add_argument("--no-status", action="store_true")
    ap.add_argument("--no-ack", action="store_true", help="don't send VIEW_ACK")
    ap.add_argument("--assets", action="store_true",
                    help="upload a test ship model and claim star/planet textures")
    asyncio.run(Client(ap.parse_args()).run())


if __name__ == "__main__":
    main()
