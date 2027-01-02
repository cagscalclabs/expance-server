"""Sprite rasterising on the GPU: OpenGL 3.3 core, headless (moderngl).

raster.py hands over what it would otherwise loop over in numpy: the
supersampled grid of a mesh sprite (z-buffered triangles lit per sample,
then the detail lines) or of a textured sphere. The GPU also box-filters
the grid. Solid mesh batches share a readback and get a first palette
lookup on the GPU. The CPU retains the exact median cut and RLE encoding. The shaders follow raster.py's maths line for
line (in float32), so a sprite looks the same either way to the eye; a
few edge pixels may differ.

Optional: needs `pip install moderngl` and a GPU. On Linux the context is
made with EGL (no display needed); in a container that needs the host's
/dev/dri passed in and its group added (dri_problem() says which is
missing). A software OpenGL driver (llvmpipe and friends) would
just be the CPU again, so `open()` refuses one unless told otherwise.
"""
from __future__ import annotations

from collections import OrderedDict
import glob
import logging
import os
import sys

import numpy as np

log = logging.getLogger("expance.gpu")

MAX_GRID = 1024              # framebuffer side (sprites are at most 255 px x 2 supersampled)
SOFTWARE = ("llvmpipe", "softpipe", "swrast", "software", "lavapipe")

MAX_VERTICES = 192
MAX_FACES = 512

# The cache key needs exact projected coordinates on the CPU. Index each
# projected vertex once per model and scale by powers of two in the shader.
_MESH_BODY = """
uniform vec2 grid;
uniform vec2 zmap;
#ifdef INDEXED
uniform vec3 projected[MAX_VERTICES];
uniform float scale;
in float vertex;
#else
in vec3 pos;
#endif
in vec3 nrm;
in vec3 base;
in vec2 mat;
out vec3 v_n;
flat out vec3 v_base;
flat out vec2 v_mat;
void main() {
#ifdef INDEXED
    vec3 pos = projected[int(vertex)];
    pos.xy *= scale;
#endif
    gl_Position = vec4(pos.xy / grid * 2.0 - 1.0, pos.z * zmap.x + zmap.y, 1.0);
    v_n = nrm;
    v_base = base;
    v_mat = mat;
}
"""
_MESH_VS = "#version 330\n" + _MESH_BODY
_INDEXED_VS = f"#version 330\n#define INDEXED\n#define MAX_VERTICES {MAX_VERTICES}\n" + _MESH_BODY
_MESH_FS = """
#version 330
uniform vec3 light;             // raster.lamp: toward it, what it lights, what shows anyway
uniform vec3 key;
uniform vec3 fill;
uniform vec3 hv;
in vec3 v_n;
flat in vec3 v_base;
flat in vec2 v_mat;
out vec4 color;
void main() {
    vec3 n = v_n / max(length(v_n), 1e-6);
    float lam = clamp(dot(n, light), 0.0, 1.0);
    float sp = pow(clamp(dot(n, hv), 0.0, 1.0), 24.0) * v_mat.x * 255.0;
    vec3 lit = v_base * (fill + key * lam) + sp * key / 0.95;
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
_RESOLVE_BODY = """
#ifdef BATCH
uniform usampler2D palette;
uniform int offset_x;
#endif
uniform sampler2D src;          // the supersampled grid (alpha > 0.5: covered)
uniform int f;
out vec4 color;
void main() {
    ivec2 o = ivec2(gl_FragCoord.xy) * f;
#ifdef BATCH
    o.x -= offset_x * f;
#endif
    vec3 s = vec3(0.0);
    float n = 0.0;
    for (int j = 0; j < f; j++)
        for (int i = 0; i < f; i++) {
            vec4 v = texelFetch(src, o + ivec2(i, j), 0);
            float c = v.a > 0.5 ? 1.0 : 0.0;
            s += v.rgb * c;
            n += c;
        }
    vec3 rgb = n > 0.0 ? s / n : vec3(0.0);
#ifdef BATCH
    // Match Palette.nearest. Keep RGB for median cut and distance ties.
    // Coverage (0..4) and the palette index fit exactly in one float.
    ivec3 q = ivec3(roundEven(clamp(rgb, 0.0, 255.0))) >> 3;
    int k = (q.r << 10) | (q.g << 5) | q.b;
    float idx = float(texelFetch(palette, ivec2(k & 255, k >> 8), 0).r);
    color = vec4(rgb, n + 8.0 * idx);
#else
    color = vec4(rgb, n / float(f * f));
#endif
}
"""
_RESOLVE_FS = "#version 330\n" + _RESOLVE_BODY
_BATCH_FS = "#version 330\n#define BATCH\n" + _RESOLVE_BODY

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


_HOLE_FS = """
#version 330
// Schwarzschild black hole — geodesic ray tracer.
// G=c=1, M=1.  r_s=2, r_photon=3, r_isco=6, b_crit=3√3≈5.196.
//
// For each fragment we find the closest-approach radius r_min by solving the
// Schwarzschild orbit equation  u²(1−2u) = 1/b²  for u=1/r_min with
// Newton iterations (~10 steps, machine-precision convergence), then map
// r_min to accretion-disc emission via Novikov-Thorne + Doppler + redshift.
//
// Three regions (b = impact parameter in M=1 units):
//   b < b_crit           → shadow (r_min < r_photon, photon captured)
//   b ≈ b_crit           → photon ring  (r_min just above r_photon = 3M)
//   b_crit < b < 1.41·b_crit → inner ring region (r_photon < r_min < r_isco)
//                          photon crossed disc at r_isco on the way in
//   b > 1.41·b_crit      → direct disc (r_min ≥ r_isco = 6M)
uniform vec2  offset;       // (gx0, gy0) — window origin in view space
uniform float step;         // view-space pixels per grid pixel (s / f)
uniform vec2  centre;       // hole centre in view space
uniform float r_shadow;     // apparent shadow radius in pixels (b_crit in px)
uniform float r_outer_M;    // disc outer edge in M=1 units
uniform vec3  disc_col;     // disc base colour (0..1)
uniform vec3  hot_col;      // photon ring / hot core colour (0..1)
uniform vec3  bg_col;       // ambient background colour (0..1); outer glow fades toward this
out vec4 color;

const float RS    = 2.0;
const float RPHOT = 3.0;            // photon sphere
const float RISCO = 6.0;            // innermost stable circular orbit
const float BCRIT = 5.19615242271;  // 3*sqrt(3): b_crit in M=1 units

// Newton's method: solve u²(1−2u) = 1/b² for u ∈ (0, 1/3].
// Returns u_max = 1/r_min.
float u_max_newton(float b) {
    float inv_b2 = 1.0 / (b * b);
    float u = 1.0 / (b * 1.03);     // good first guess
    for (int i = 0; i < 8; i++) {
        float f  = u*u*(1.0 - 2.0*u) - inv_b2;
        float fp = 2.0*u - 6.0*u*u;  // df/du
        float du = f / max(abs(fp), 1e-9);
        u -= du;
        u = clamp(u, 1e-7, 0.33332);
        if (abs(du) < 1e-8 * u) break;
    }
    return u;
}

void main() {
    vec2  p   = (offset + gl_FragCoord.xy * step) - centre;
    float d   = length(p);
    float ppm = r_shadow / BCRIT;   // pixels per M unit
    float b   = d / ppm;            // impact parameter in M=1 units

    // ── Shadow ─────────────────────────────────────────────────────────
    if (b < BCRIT) {
        color = vec4(0.0, 0.0, 0.0, 1.0);
        return;
    }

    // ── Closest-approach radius ─────────────────────────────────────────
    float um    = u_max_newton(b);
    float r_min = 1.0 / max(um, 1e-7);

    // ── Map r_min to emission radius ────────────────────────────────────
    //
    // For a face-on disc the line-of-sight at impact parameter b touches the
    // disc at r_min.  Three regions:
    //   r_min >= 1.5·r_isco: direct disc at r_min (Novikov-Thorne varies naturally)
    //   r_photon < r_min < 1.5·r_isco: inner ring region — photon entered near ISCO,
    //       collected disc emission from multiple near-ISCO crossings; floor r_emit
    //       at 1.5·r_isco so NT > 0 (NT is identically 0 at the ISCO itself)
    //   r_min > r_outer_M: outside the disc — soft exponential cutoff
    float r_emit  = max(r_min, RISCO * 1.5);  // floor avoids NT=0 at ISCO
    float disc_fac = (r_min > r_outer_M)
        ? exp(-pow((r_min - r_outer_M) / (r_outer_M * 0.5), 2.0))
        : 1.0;

    // ── Gravitational redshift at r_emit ───────────────────────────────
    float gr = sqrt(max(0.0, 1.0 - RS / max(r_emit, RS * 1.001)));

    // ── Relativistic Doppler beaming ────────────────────────────────────
    // Keplerian speed at r_emit (Schwarzschild, M=1):  v ≈ √(1/r)/(1−2/r)
    // Cap at 0.25 and use exponent 2 so the receding side stays visible:
    // ratio ≈ (1.25)²/(0.75)² ≈ 2.8:1, matching the observed EHT asymmetry.
    float v = clamp(sqrt(1.0/r_emit) / max(1.0 - RS/r_emit, 0.05), 0.0, 0.25);
    // Image-plane azimuth approximates disc azimuth at small inclination.
    // Convention: p.x > 0 is the approaching side of the ring.
    float cos_th  = p.x / max(d, 1.0);
    float doppler = pow(max(0.05, 1.0 + v * cos_th), 2.0);

    // ── Novikov-Thorne disc emissivity: ε ∝ (1−√(r_isco/r)) / r² ──────
    float nt   = max(0.0, 1.0 - sqrt(RISCO / max(r_emit, RISCO)));
    float emit = nt * pow(gr, 4.0) * doppler / (r_emit * r_emit) * disc_fac;

    // ── Photon ring: r_min → r_photon ──────────────────────────────────
    // When r_min ≈ r_photon the photon nearly orbited the photon sphere
    // (multiple disc crossings), creating a sharp bright ring.
    float ring_boost = exp(-pow((r_min - RPHOT) / (RPHOT * 0.18), 2.0));
    emit *= (1.0 + ring_boost * 3.0);

    // ── Soft synchrotron / corona glow ──────────────────────────────────
    // Wider sigma and higher weight so the ring blends smoothly outward.
    float b_norm = b / BCRIT;  // 1.0 at shadow edge
    float glow   = exp(-pow((b_norm - 1.0) / 2.5, 2.0)) * 0.40;

    float bright = emit * 400.0 + glow;

    // ── Colour ─────────────────────────────────────────────────────────
    vec3 col  = disc_col * clamp(bright / 2.2, 0.0, 1.0);
    float hot = clamp((bright - 1.3) / 1.7, 0.0, 1.0);
    col = mix(col, hot_col, hot);
    // Fade toward background colour at low brightness so the edge blends
    float bg_blend = clamp(1.0 - bright / 0.5, 0.0, 1.0);
    col = mix(col, bg_col, bg_blend);

    float alpha = clamp(bright * 1.5, 0.0, 1.0);
    color = vec4(clamp(col * 255.0, 0.0, 255.0), alpha);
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
        self.hole_prog = ctx.program(vertex_shader=_QUAD_VS, fragment_shader=_HOLE_FS)
        self.resolve_prog = ctx.program(vertex_shader=_QUAD_VS, fragment_shader=_RESOLVE_FS)
        quad = ctx.buffer(np.array([-1, -1, 1, -1, -1, 1, 1, 1], np.float32).tobytes())
        self.quad = ctx.vertex_array(self.sphere_prog, [(quad, "2f", "pos")])
        self.resolve_quad = ctx.vertex_array(self.resolve_prog, [(quad, "2f", "pos")])
        hole_buf = ctx.buffer(np.array([-1, -1, 1, -1, -1, 1, 1, 1], np.float32).tobytes())
        self.hole_quad = ctx.vertex_array(self.hole_prog, [(hole_buf, "2f", "pos")])
        self.textures: dict[int, tuple[np.ndarray, object]] = {}
        self.no_lumps = ctx.texture((1, 1), 1, np.ones(1, np.float16).tobytes(), dtype="f2")
        self._buffers = {}
        ctx.enable(moderngl.PROGRAM_POINT_SIZE)
        self.batching = False
        try:
            self._init_batches(quad)
        except moderngl.Error as exc:
            log.warning("Mesh batches unavailable (%s), using individual GPU draws", exc)
        else:
            self.batching = True

    def _init_batches(self, quad):
        ctx = self.ctx
        self.models = OrderedDict()
        self.indexed = ctx.program(vertex_shader=_INDEXED_VS, fragment_shader=_MESH_FS)
        self.normals = ctx.buffer(reserve=MAX_FACES * 3 * 12, dynamic=True)
        self.indices = ctx.buffer(reserve=MAX_FACES * 3 * 4, dynamic=True)
        self.positions = np.zeros((MAX_VERTICES, 3), np.float32)
        self.batch_prog = ctx.program(vertex_shader=_QUAD_VS, fragment_shader=_BATCH_FS)
        self.batch_quad = ctx.vertex_array(self.batch_prog, [(quad, "2f", "pos")])
        self.atlas = ctx.framebuffer(color_attachments=[ctx.renderbuffer((1024, 256), 4, dtype="f4")])
        self.lut = ctx.texture((256, 128), 1, dtype="u1")
        self.lut.filter = (self.mgl.NEAREST, self.mgl.NEAREST)
        self.last_lut = None
        self.readbacks = [None, None]
        self.next_readback = 0

    # ------------------------------------------------------------ helpers
    def _upload(self, name, data, program, layout, *attrs):
        """A VAO stays valid until its backing buffer grows."""
        pair = self._buffers.get(name)
        if pair is None or pair[0].size < data.nbytes:
            if pair is not None:
                pair[1].release()
                pair[0].release()
            buf = self.ctx.buffer(reserve=max(data.nbytes, 4096) * 2)
            vao = self.ctx.vertex_array(program, [(buf, layout, *attrs)])
            self._buffers[name] = buf, vao
        else:
            buf, vao = pair
        buf.write(data)
        return vao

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
            for k, val in (("grid", (W, H)), ("zmap", zmap), ("light", tuple(light[0])),
                           ("key", tuple(light[1])), ("fill", tuple(light[2])), ("hv", tuple(hv))):
                self.mesh_prog[k].value = val
            ctx.depth_func = "<"
            vao = self._upload("mesh", v, self.mesh_prog, "3f 3f 3f 2f", "pos", "nrm", "base", "mat")
            vao.render(self.mgl.TRIANGLES, vertices=T * 3)
        if len(pts):
            p = np.empty((len(pts), 6), np.float32)
            p[:, 0:2] = pts[:, 0:2] + 1.0              # centre of the 2 x 2 square
            p[:, 2] = lz
            p[:, 3:6] = pcol
            self.line_prog["grid"].value = (W, H)
            self.line_prog["zmap"].value = zmap
            ctx.depth_func = "<="
            vao = self._upload("line", p, self.line_prog, "3f 3f", "pos", "col")
            vao.render(self.mgl.POINTS, vertices=len(p))
        ctx.disable(self.mgl.DEPTH_TEST)
        return self._resolve(W, H, f)

    @staticmethod
    def fits(vertices, faces):
        return vertices <= MAX_VERTICES and faces <= MAX_FACES

    def indexed_mesh(self, key, faces, materials, shown, normals, scale,
                     light, hv, lo, hi, W, H):
        """Render one unclipped solid mesh into the supersampled scratch FBO."""
        ctx, prog = self.ctx, self.indexed
        pair = self.models.get(key)
        if pair is None:
            if len(self.models) >= 64:
                _, (old, vao) = self.models.popitem(last=False)
                vao.release()
                old.release()
            static = np.empty((len(faces), 3, 6), np.float32)
            static[..., 0] = faces
            static[..., 1:] = materials.astype(np.float32)[:, None, :]
            buf = ctx.buffer(static)
            vao = ctx.vertex_array(prog, [(buf, "1f 3f 2f", "vertex", "base", "mat"),
                                          (self.normals, "3f", "nrm")], self.indices)
            self.models[key] = buf, vao
        else:
            self.models.move_to_end(key)
            _, vao = pair
        prog["projected"].write(self.positions)
        prog["scale"].value = scale
        self.normals.write(np.ascontiguousarray(normals, np.float32))
        self.indices.write(shown)
        hi += (hi - lo) * 0.01 + 1e-3
        prog["zmap"].value = (2.0 / (hi - lo), -1.0 - 2.0 * lo / (hi - lo))
        prog["grid"].value = (W, H)
        for name, v in zip(("light", "key", "fill"), light):
            prog[name].value = tuple(v)
        prog["hv"].value = tuple(hv)
        self.fbo.use()
        ctx.viewport = (0, 0, W, H)
        self.fbo.clear(depth=1.0, viewport=(0, 0, W, H))
        ctx.enable(self.mgl.DEPTH_TEST)
        ctx.depth_func = "<"
        vao.render(self.mgl.TRIANGLES, vertices=shown.size)
        ctx.disable(self.mgl.DEPTH_TEST)

    def resolve_tile(self, x, w, h, lut):
        """Resolve a mesh into one horizontal strip of up to four sprites."""
        if self.last_lut is not lut:
            self.lut.write(lut)
            self.last_lut = lut
        self.atlas.use()
        self.ctx.viewport = (x, 0, w, h)
        self.grid.use(0)
        self.lut.use(1)
        self.batch_prog["src"].value = 0
        self.batch_prog["palette"].value = 1
        self.batch_prog["f"].value = 2
        self.batch_prog["offset_x"].value = x
        self.batch_quad.render(self.mgl.TRIANGLE_STRIP)

    def submit(self, width, height):
        """Queue a pixel transfer. Consume it before submitting a third strip."""
        slot = self.next_readback
        self.next_readback ^= 1
        buf = self.readbacks[slot]
        size = width * height * 16
        if buf is None or buf.size < size:
            if buf is not None:
                buf.release()
            capacity = max(4096, 1 << (size - 1).bit_length())
            buf = self.readbacks[slot] = self.ctx.buffer(reserve=capacity)
        self.atlas.read_into(buf, viewport=(0, 0, width, height), components=4, dtype="f4")

        def receive():
            return np.frombuffer(buf.read(size), np.float32).reshape(height, width, 4)
        return receive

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

    def blackhole(self, gx0: int, gy0: int, step: float,
                  cx: float, cy: float, r_shadow: float, r_outer_M: float,
                  disc_col: tuple[float, float, float],
                  hot_col: tuple[float, float, float],
                  bg_col: tuple[float, float, float],
                  W: int, H: int, f: int) -> tuple[np.ndarray, np.ndarray]:
        """Render a Schwarzschild black hole (geodesic ray tracer) on a W×H
        grid supersampled f×. r_outer_M: disc outer radius in M=1 units.
        Returns the box-filtered (rgb, alpha)."""
        ctx = self.ctx
        pr = self.hole_prog
        pr["offset"].value = (float(gx0), float(gy0))
        pr["step"].value = float(step)
        pr["centre"].value = (float(cx), float(cy))
        pr["r_shadow"].value = float(r_shadow)
        pr["r_outer_M"].value = float(r_outer_M)
        pr["disc_col"].value = tuple(float(c) for c in disc_col)
        pr["hot_col"].value = tuple(float(c) for c in hot_col)
        pr["bg_col"].value = tuple(float(c) for c in bg_col)
        self.fbo.use()
        ctx.viewport = (0, 0, W, H)
        self.fbo.clear(0.0, 0.0, 0.0, 0.0, viewport=(0, 0, W, H))
        self.hole_quad.render(self.mgl.TRIANGLE_STRIP)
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
            f"mode {st.st_mode & 0o777:o}): the container needs group {st.st_gid} added "
            f"(compose.gpu.yaml: EXPANCE_RENDER_GID, or the platform's setting)")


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
