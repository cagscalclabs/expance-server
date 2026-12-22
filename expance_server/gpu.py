"""Sprite rasterising on the GPU: OpenGL 3.3 core, headless (moderngl).

raster.py hands over what it would otherwise loop over in numpy: the
supersampled grid of a mesh sprite (z-buffered triangles lit per sample,
then the detail lines) or of a textured sphere. The GPU fills it and the
pixels come back as floats; raster.py then box-filters, quantises and
encodes them as before. The shaders follow raster.py's maths line for
line (in float32), so a sprite looks the same either way to the eye; a
few edge pixels may differ.

Optional: needs `pip install moderngl` and a GPU. On Linux the context is
made with EGL (no display needed); in a container that needs the host's
/dev/dri passed in (and permission to open it: see docker-entrypoint.sh;
dri_problem() says which is missing). A software OpenGL driver (llvmpipe and friends) would
just be the CPU again, so `open()` refuses one unless told otherwise.
"""
from __future__ import annotations

import glob
import logging
import os
import sys

import numpy as np

log = logging.getLogger("expance.gpu")

MAX_GRID = 1024              # framebuffer side (sprites are at most 255 px x 2 supersampled)
SOFTWARE = ("llvmpipe", "softpipe", "swrast", "software", "lavapipe")

_MESH_VS = """
#version 330
uniform vec2 grid;              // framebuffer size in samples
uniform vec2 zmap;              // depth -> NDC: z * zmap.x + zmap.y
in vec3 pos;                    // grid x, y, depth
in vec3 nrm;
in vec3 base;
in vec2 mat;                    // spec, emit
out vec3 v_n;
flat out vec3 v_base;
flat out vec2 v_mat;
void main() {
    gl_Position = vec4(pos.xy / grid * 2.0 - 1.0, pos.z * zmap.x + zmap.y, 1.0);
    v_n = nrm;
    v_base = base;
    v_mat = mat;
}
"""
_MESH_FS = """
#version 330
uniform vec3 light;
uniform vec3 hv;
in vec3 v_n;
flat in vec3 v_base;
flat in vec2 v_mat;
out vec4 color;
void main() {
    vec3 n = v_n / max(length(v_n), 1e-6);
    float lam = clamp(dot(n, light), 0.0, 1.0);
    float sp = pow(clamp(dot(n, hv), 0.0, 1.0), 24.0) * v_mat.x * 255.0;
    vec3 lit = v_base * (0.22 + 0.95 * lam) + sp;
    if (v_mat.y != 0.0)
        lit = lit * (1.0 - v_mat.y) + v_base * v_mat.y;
    color = vec4(lit, 1.0);
}
"""
_LINE_VS = """
#version 330
uniform vec2 grid;
uniform vec2 zmap;
in vec3 pos;                    // centre of a 2 x 2 sample square, depth
in vec3 col;
flat out vec3 v_col;
void main() {
    gl_Position = vec4(pos.xy / grid * 2.0 - 1.0, pos.z * zmap.x + zmap.y, 1.0);
    gl_PointSize = 2.0;
    v_col = col;
}
"""
_LINE_FS = """
#version 330
flat in vec3 v_col;
out vec4 color;
void main() { color = vec4(v_col, 1.0); }
"""
_RESOLVE_FS = """
#version 330
uniform sampler2D src;          // the supersampled grid (alpha > 0.5: covered)
uniform int f;
out vec4 color;
void main() {
    ivec2 o = ivec2(gl_FragCoord.xy) * f;
    vec3 s = vec3(0.0);
    float n = 0.0;
    for (int j = 0; j < f; j++)
        for (int i = 0; i < f; i++) {
            vec4 v = texelFetch(src, o + ivec2(i, j), 0);
            float c = v.a > 0.5 ? 1.0 : 0.0;
            s += v.rgb * c;
            n += c;
        }
    // raster._downsample: colour averaged over covered samples, alpha = coverage
    color = vec4(n > 0.0 ? s / n : vec3(0.0), n / float(f * f));
}
"""
_QUAD_VS = """
#version 330
in vec2 pos;
void main() { gl_Position = vec4(pos, 0.0, 1.0); }
"""
_SPHERE_FS = """
#version 330
uniform vec4 frame;             // gx0, gy0, s / f, r
uniform vec2 centre;
uniform mat3 to_world;
uniform vec3 light;
uniform int lit;                // 0: self-lit (a star)
uniform int has_atmo;
uniform vec3 atmo;
uniform float glow;
uniform vec3 halo_col;
uniform int lumpy_n;            // 0: round
uniform sampler2D tex;          // equirectangular, repeat in u, clamp in v
uniform sampler2D lumpy;        // lumpy_n x 1 radius factors, repeat
out vec4 color;
const float PI = 3.14159265358979;
void main() {
    float X = (frame.x + gl_FragCoord.x * frame.z - centre.x) / frame.w;
    float Y = (frame.y + gl_FragCoord.y * frame.z - centre.y) / frame.w;
    float d2 = X * X + Y * Y;
    float rad = 1.0;
    if (lumpy_n > 0) {
        float a = fract(atan(Y, X) / (2.0 * PI)) * float(lumpy_n);
        rad = texture(lumpy, vec2((a + 0.5) / float(lumpy_n), 0.5)).r;
    }
    float q2 = d2 / (rad * rad);
    bool disc = q2 < 1.0;
    float z = -sqrt(clamp(1.0 - q2, 0.0, 1.0));
    vec3 n = vec3(X / rad, -Y / rad, z);
    n /= max(length(n), 1e-6);
    vec3 w = to_world * n;
    float lon = atan(w.y, w.x);
    float lat = asin(clamp(w.z, -1.0, 1.0));
    vec3 col = texture(tex, vec2(lon / (2.0 * PI), 0.5 - lat / PI)).rgb;
    float mu = -n.z;
    vec3 rgb;
    if (lit == 0) {
        rgb = col * (0.55 + 0.45 * mu);
    } else {
        float lam = dot(n, light);
        float l = clamp(lam * 1.15 + 0.08, 0.0, 1.0);
        rgb = col * (0.06 + 0.94 * l);
        if (has_atmo != 0) {
            float rim = pow(clamp(1.0 - mu, 0.0, 1.0), 3.0) * clamp(lam + 0.35, 0.0, 1.0);
            rgb += atmo * rim * 0.9;
        }
    }
    float alpha = disc ? 1.0 : 0.0;
    if (glow > 0.0) {
        float halo = disc ? 0.0 : pow(clamp(1.0 - (sqrt(d2) - 1.0) / glow, 0.0, 1.0), 2.0);
        if (!disc)
            rgb = halo_col * halo * 0.9;
        alpha = max(alpha, halo > 0.12 ? 1.0 : 0.0);
    }
    color = vec4(clamp(rgb, 0.0, 255.0), alpha);
}
"""


class Gpu:
    def __init__(self, ctx) -> None:
        import moderngl
        self.mgl = moderngl
        self.ctx = ctx
        self.renderer = ctx.info.get("GL_RENDERER", "?")
        self.grid = ctx.texture((MAX_GRID, MAX_GRID), 4, dtype="f4")
        self.grid.filter = (moderngl.NEAREST, moderngl.NEAREST)
        self.fbo = ctx.framebuffer(color_attachments=[self.grid],
                                   depth_attachment=ctx.depth_renderbuffer((MAX_GRID, MAX_GRID)))
        half = MAX_GRID // 2
        self.small = ctx.framebuffer(
            color_attachments=[ctx.renderbuffer((half, half), 4, dtype="f4")])
        self.mesh_prog = ctx.program(vertex_shader=_MESH_VS, fragment_shader=_MESH_FS)
        self.line_prog = ctx.program(vertex_shader=_LINE_VS, fragment_shader=_LINE_FS)
        self.sphere_prog = ctx.program(vertex_shader=_QUAD_VS, fragment_shader=_SPHERE_FS)
        self.resolve_prog = ctx.program(vertex_shader=_QUAD_VS, fragment_shader=_RESOLVE_FS)
        quad = ctx.buffer(np.array([-1, -1, 1, -1, -1, 1, 1, 1], np.float32).tobytes())
        self.quad = ctx.vertex_array(self.sphere_prog, [(quad, "2f", "pos")])
        self.resolve_quad = ctx.vertex_array(self.resolve_prog, [(quad, "2f", "pos")])
        self.textures: dict[int, tuple[np.ndarray, object]] = {}
        self.no_lumps = ctx.texture((1, 1), 1, np.ones(1, np.float16).tobytes(), dtype="f2")
        self._buffers: dict[str, object] = {}
        ctx.enable(moderngl.PROGRAM_POINT_SIZE)

    # ------------------------------------------------------------ helpers
    def _buffer(self, name: str, data: np.ndarray):
        """A reusable vertex buffer (grown as needed)."""
        raw = np.ascontiguousarray(data, np.float32).tobytes()
        buf = self._buffers.get(name)
        if buf is None or buf.size < len(raw):
            if buf is not None:
                buf.release()
            buf = self._buffers[name] = self.ctx.buffer(reserve=max(len(raw), 4096) * 2)
        buf.write(raw)
        return buf

    def _resolve(self, W: int, H: int, f: int) -> tuple[np.ndarray, np.ndarray]:
        """Box-filter the f x supersampled W x H grid on the GPU and read
        back the result: (rgb (h, w, 3), alpha (h, w)) as raster._downsample."""
        w, h = W // f, H // f
        self.small.use()
        self.ctx.viewport = (0, 0, w, h)
        self.grid.use(0)
        self.resolve_prog["src"].value = 0
        self.resolve_prog["f"].value = f
        self.resolve_quad.render(self.mgl.TRIANGLE_STRIP)
        data = self.small.read(viewport=(0, 0, w, h), components=4, dtype="f4")
        out = np.frombuffer(data, np.float32).reshape(h, w, 4)
        return out[..., :3], out[..., 3]

    def _texture(self, tex: np.ndarray):
        hit = self.textures.get(id(tex))
        if hit is not None and hit[0] is tex:
            return hit[1]
        if len(self.textures) >= 64:
            for _, t in self.textures.values():
                t.release()
            self.textures.clear()
        h, w = tex.shape[:2]
        rgba = np.ones((h, w, 4), np.float32)
        rgba[..., :3] = tex[..., :3]
        # half floats: filterable on every GL 3.3 GPU (32-bit float
        # textures are not, on some); 0-255 keeps ~0.1 of precision
        t = self.ctx.texture((w, h), 4, rgba.astype(np.float16).tobytes(), dtype="f2")
        t.filter = (self.mgl.LINEAR, self.mgl.LINEAR)
        t.repeat_x, t.repeat_y = True, False
        self.textures[id(tex)] = (tex, t)          # holding tex keeps its id unique
        return t

    # ------------------------------------------------------------ meshes
    def mesh(self, tv: np.ndarray, tn: np.ndarray, tm: np.ndarray, pts: np.ndarray,
             pcol: np.ndarray, light: np.ndarray, hv: np.ndarray, W: int, H: int,
             f: int) -> tuple[np.ndarray, np.ndarray]:
        """Triangles tv/tn/tm (as accel.mesh_tris) and line samples pts
        (n, 3: x, y, depth; drawn 2 x 2 from there) with colours pcol, on a
        W x H grid supersampled f x. Returns the filtered (rgb, alpha)."""
        ctx = self.ctx
        # a line sample shows where its depth <= the face's * 1.02 + 0.5:
        # compare (z - 0.5) / 1.02 against the face depth instead
        lz = (pts[:, 2] - 0.5) / 1.02 if len(pts) else np.zeros(0)
        zs = np.concatenate([tv[:, :, 2].ravel(), lz])
        lo, hi = float(zs.min()), float(zs.max())
        hi += (hi - lo) * 0.01 + 1e-3                  # nothing on the far plane
        zmap = (2.0 / (hi - lo), -1.0 - 2.0 * lo / (hi - lo))
        self.fbo.use()
        ctx.viewport = (0, 0, W, H)
        self.fbo.clear(0.0, 0.0, 0.0, 0.0, depth=1.0, viewport=(0, 0, W, H))
        ctx.enable(self.mgl.DEPTH_TEST)
        if len(tv):
            T = len(tv)
            v = np.empty((T, 3, 11), np.float32)
            v[..., 0:3] = tv
            v[..., 3:6] = tn
            v[..., 6:9] = tm[:, None, 0:3]
            v[..., 9:11] = tm[:, None, 3:5]
            for k, val in (("grid", (W, H)), ("zmap", zmap), ("light", tuple(light)),
                           ("hv", tuple(hv))):
                self.mesh_prog[k].value = val
            ctx.depth_func = "<"
            vao = ctx.vertex_array(self.mesh_prog, [(self._buffer("mesh", v), "3f 3f 3f 2f",
                                                     "pos", "nrm", "base", "mat")])
            vao.render(self.mgl.TRIANGLES, vertices=T * 3)
            vao.release()
        if len(pts):
            p = np.empty((len(pts), 6), np.float32)
            p[:, 0:2] = pts[:, 0:2] + 1.0              # centre of the 2 x 2 square
            p[:, 2] = lz
            p[:, 3:6] = pcol
            self.line_prog["grid"].value = (W, H)
            self.line_prog["zmap"].value = zmap
            ctx.depth_func = "<="
            vao = ctx.vertex_array(self.line_prog, [(self._buffer("line", p), "3f 3f",
                                                     "pos", "col")])
            vao.render(self.mgl.POINTS, vertices=len(p))
            vao.release()
        ctx.disable(self.mgl.DEPTH_TEST)
        return self._resolve(W, H, f)

    # ------------------------------------------------------------ spheres
    def sphere(self, gx0: int, gy0: int, step: float, cx: float, cy: float, r: float,
               tex: np.ndarray, to_world: np.ndarray, light, atmosphere, glow: float,
               halo: np.ndarray, lumpy: np.ndarray | None, W: int, H: int, f: int
               ) -> tuple[np.ndarray, np.ndarray]:
        """raster.sphere_rgba on a W x H grid supersampled f x: the
        filtered (rgb, alpha)."""
        ctx = self.ctx
        pr = self.sphere_prog
        pr["frame"].value = (gx0, gy0, step, r)
        pr["centre"].value = (cx, cy)
        pr["to_world"].write(np.ascontiguousarray(to_world.T, np.float32).tobytes())
        pr["lit"].value = 0 if light is None else 1
        pr["light"].value = tuple(float(c) for c in (light if light is not None else (0, 0, 1)))
        pr["has_atmo"].value = 0 if atmosphere is None else 1
        pr["atmo"].value = tuple(float(c) for c in (atmosphere or (0, 0, 0)))
        pr["glow"].value = float(glow)
        pr["halo_col"].value = tuple(float(c) for c in halo[:3])
        self._texture(tex).use(0)
        pr["tex"].value = 0
        lump = None
        if lumpy is not None:
            lump = ctx.texture((len(lumpy), 1), 1,
                               np.asarray(lumpy, np.float16).tobytes(), dtype="f2")
            lump.filter = (self.mgl.LINEAR, self.mgl.LINEAR)
            lump.repeat_x = True
            lump.use(1)
        else:
            self.no_lumps.use(1)
        pr["lumpy"].value = 1
        pr["lumpy_n"].value = 0 if lumpy is None else len(lumpy)
        self.fbo.use()
        ctx.viewport = (0, 0, W, H)
        self.fbo.clear(0.0, 0.0, 0.0, 0.0, viewport=(0, 0, W, H))
        self.quad.render(self.mgl.TRIANGLE_STRIP)
        if lump is not None:
            lump.release()
        return self._resolve(W, H, f)


def dri_problem(pattern: str = "/dev/dri/renderD*") -> str | None:
    """Why this process cannot use the host's GPU render node (Linux), or
    None if it can open one (or this is not Linux)."""
    if not sys.platform.startswith("linux"):
        return None
    nodes = sorted(glob.glob(pattern))
    if not nodes:
        return ("no /dev/dri render node here: the host's GPU is not passed in to "
                "this container (that is up to whoever starts it)")
    if any(os.access(n, os.R_OK | os.W_OK) for n in nodes):
        return None
    st = os.stat(nodes[0])
    if st.st_gid in os.getgroups() or st.st_mode & 0o006 == 0o006:
        return (f"{nodes[0]} is here and its permissions let us in, but the container "
                f"may not use the device: it was mounted, not passed in as a device")
    return (f"{nodes[0]} is here but this process cannot open it (uid {os.getuid()}, "
            f"groups {sorted(set(os.getgroups()))}; the node is gid {st.st_gid}, "
            f"mode {st.st_mode & 0o777:o}): start the container as root so the "
            f"entrypoint can join that group, or add the group to the container")


def open_gpu(allow_software: bool = False) -> Gpu | None:
    """A headless GL context on the GPU, or None (logged) if there is none."""
    try:
        import moderngl
    except ImportError:
        log.info("no moderngl: sprites are rasterised on the CPU")
        return None
    # Linux: EGL needs no display; a machine may list a software device
    # (Mesa's llvmpipe) before or instead of its GPU, so try a few
    attempts = ([{"backend": "egl", "device_index": i} for i in range(4)]
                if sys.platform.startswith("linux") else [{}])
    err, soft = None, None
    for kw in attempts:
        try:
            ctx = moderngl.create_standalone_context(require=330, **kw)
        except Exception as e:                   # no driver, no device, no display
            err = err or e
            continue
        name = ctx.info.get("GL_RENDERER", "?")
        if not allow_software and any(s in name.lower() for s in SOFTWARE):
            soft = name
            ctx.release()
            continue
        try:
            return Gpu(ctx)
        except Exception as e:
            log.warning("OpenGL %r: setup failed (%s): sprites stay on the CPU", name, e)
            ctx.release()
            return None
    why = dri_problem()
    if soft is not None:
        log.warning("OpenGL renderer %r is software (the CPU), not a GPU: sprites are "
                    "rasterised on the CPU (%s)", soft,
                    why or "a render node is open to us, but Mesa has no driver for it")
    elif why:
        log.info("no OpenGL 3.3 context (%s): sprites are rasterised on the CPU", why)
    else:
        log.info("no OpenGL 3.3 context (%s): sprites are rasterised on the CPU", err)
    return None
