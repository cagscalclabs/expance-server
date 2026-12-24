#!/usr/bin/env python3
"""Dev tool: run the sim headless and rasterise VIEW draw lists to PNG.

Lets you check the server-side rendering without the calculator. It
draws what the client draws (no HUD), including sprites, which it decodes
from the SPRITE messages like the client's pool. Needs Pillow; the server
itself does not.

    python3 tools/viewpreview.py --out /tmp/vp --ticks 120
    python3 tools/viewpreview.py --pack /tmp/pack.bin   # mkassets.py --raw output
"""
from __future__ import annotations

import argparse
import math
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PIL import Image, ImageDraw  # noqa: E402

from expance_server import protocol as P  # noqa: E402
from expance_server import defaults as DF  # noqa: E402
from expance_server import raster as R  # noqa: E402
from expance_server import ships as SH  # noqa: E402
from expance_server.galaxy import Galaxy  # noqa: E402
from expance_server.protocol import Controls, Op  # noqa: E402
from expance_server.sim import Sim  # noqa: E402

PALETTE = [(0, 0, 10), (255, 255, 255), (70, 74, 96), (150, 156, 176), (255, 224, 72),
           (255, 140, 24), (240, 48, 48), (72, 224, 104), (96, 208, 255), (48, 96, 220),
           (150, 72, 220), (12, 20, 48), (110, 16, 24), (24, 96, 48), (140, 96, 56),
           (230, 96, 200), (16, 36, 88), (24, 96, 128), (150, 200, 255), (60, 24, 96)]


class Pool:
    """The client's sprite pool, rebuilt from SPRITE chunks."""

    def __init__(self) -> None:
        self.data: dict[int, bytearray] = {}
        self.sprites: dict[int, tuple] = {}

    def feed(self, m: P.Sprite) -> None:
        if m.at == 0:
            self.data[m.slot] = bytearray()
        self.sprites.pop(m.slot, None)
        self.data[m.slot] += m.data
        if m.at + len(m.data) == m.length:
            img, mask = R.decode_rle4(bytes(self.data[m.slot]), m.w, m.h)
            self.sprites[m.slot] = (img, mask, (m.flags >> P.SPRITE_SCALE_SHIFT) & 3)


def raster(view: P.View, pool: Pool | None = None, scale: int = 2,
           palette=None) -> Image.Image:
    pal = palette if palette is not None else DF.PALETTE.rgb
    im = Image.new("RGB", (P.VIEW_W, P.VIEW_H), PALETTE[0])
    d = ImageDraw.Draw(im)
    if view.glow is not None:
        g = view.glow
        im.putdata([tuple(int(a + (c - a) * k) for c, a in zip(g.core, g.ambient))
                    for y in range(P.VIEW_H) for x in range(P.VIEW_W)
                    for k in (g.weight(math.hypot(x - g.x, y - g.y)) if g.r else 0.0,)])
    for p in reversed(view.prims):          # background first, like the client
        if p.op == Op.SPRITE:
            spr = pool.sprites.get(p.args[0]) if pool else None
            if spr is not None:
                img, mask, k = spr
                rgb = pal[img].astype("uint8")
                tile = Image.fromarray(rgb, "RGB")
                alpha = Image.fromarray((mask * 255).astype("uint8"), "L")
                size = (img.shape[1] << k, img.shape[0] << k)
                im.paste(tile.resize(size, Image.NEAREST), (p.args[1], p.args[2]),
                         alpha.resize(size, Image.NEAREST))
            continue
        c = PALETTE[p.args[0]]
        if p.op == Op.LINE:
            d.line(p.args[1:5], fill=c)
        elif p.op == Op.DOT:
            _, x, y, s = p.args
            d.rectangle((x, y, x + s - 1, y + s - 1), fill=c)
        elif p.op in (Op.DISC, Op.RING):
            _, x, y, r = p.args
            box = (x - r, y - r, x + r, y + r)
            d.ellipse(box, fill=c) if p.op == Op.DISC else d.ellipse(box, outline=c)
        elif p.op == Op.BRACKET:
            _, x, y, h = p.args
            k = max(3, h // 3)
            for sx, sy in ((-1, -1), (1, -1), (-1, 1), (1, 1)):
                d.line((x + sx * h, y + sy * h, x + sx * (h - k), y + sy * h), fill=c)
                d.line((x + sx * h, y + sy * h, x + sx * h, y + sy * (h - k)), fill=c)
        elif p.op == Op.CROSS:
            _, x, y, s = p.args
            d.line((x - s, y, x - 2, y), fill=c)
            d.line((x + 2, y, x + s, y), fill=c)
            d.line((x, y - s, x, y - 2), fill=c)
            d.line((x, y + 2, x, y + s), fill=c)
        elif p.op == Op.ARROW:
            a = p.args[1] * math.tau / 256
            x, y = 160 + math.cos(a) * 80, 96 + math.sin(a) * 80
            d.ellipse((x - 3, y - 3, x + 3, y + 3), outline=c)
    return im.resize((P.VIEW_W * scale, P.VIEW_H * scale), Image.NEAREST)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="/tmp/viewpreview")
    ap.add_argument("--ticks", type=int, default=120)
    ap.add_argument("--every", type=int, default=20)
    ap.add_argument("--first", action="store_true", help="first-person camera")
    ap.add_argument("--template", type=int, default=0)
    ap.add_argument("--pack", help="an asset pack (mkassets.py --raw) to upload first")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    sim = Sim(Galaxy(7470), training_drones=True)
    pid = sim.add_player("Preview")
    pool = Pool()
    if a.pack:
        pack = Path(a.pack).read_bytes()
        pos, entries, values = len(P.ASSET_MAGIC), [], []
        while pos < len(pack):
            tag, ln = struct.unpack_from("<BH", pack, pos)
            values.append((tag, pack[pos + 3:pos + 3 + ln]))
            entries.append((tag, pack[pos + 3]))
            pos += 3 + ln
        sim.set_manifest(pid, entries)
        for tag, value in values:
            for ch in P.Asset.chunks(tag, value):
                why = sim.asset_chunk(pid, ch)
            print(f"asset {tag}: {why or 'ok'}")
    ship = sim.launch(pid, SH.TEMPLATES[a.template].design)
    ship.third_person = not a.first
    sim._cycle_target(ship)   # a plain lock (ENGAGE would follow too)
    for t in range(a.ticks):
        # fly toward the drone and shoot
        if t < 3:
            sim.action(pid, P.Action.SPEED_UP)        # 10, 25, 50 m/s
        c = 0
        tgt = sim.ships.get(ship.target)
        if tgt is not None:
            b = ship.frame.to_body(sim.rel(ship, tgt))
            if b[1] > 20:
                c |= Controls.YAW_RIGHT
            elif b[1] < -20:
                c |= Controls.YAW_LEFT
            if b[2] > 20:
                c |= Controls.PITCH_UP
            elif b[2] < -20:
                c |= Controls.PITCH_DOWN
            if t > 40:
                c |= Controls.FIRE
            if t == 80:
                sim.action(pid, P.Action.NEXT_WEAPON)
        else:
            sim._cycle_target(ship)   # a plain lock (ENGAGE would follow too)
        sim.set_input(pid, t & 255, int(c))
        sim.step()
        if t % a.every == 0 or t == a.ticks - 1:
            *sprites, v = sim.view_msgs(pid)
            for m in sprites:
                pool.feed(m)
            raster(v, pool, palette=sim.players[pid].palette.rgb).save(out / f"{t:04d}.png")
            st = sim.status_msg(pid)
            print(f"t={t} prims={len(v.prims)} bytes={len(P.encode(v))} "
                  f"sprite bytes={sum(len(m.data) for m in sprites)} "
                  f"speed={st.speed} tgt={st.target_range}m thull={st.target_hull}")
    sim.drain(pid)


if __name__ == "__main__":
    main()
