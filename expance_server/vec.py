"""Tiny 3-D vector / orientation helpers (stdlib only).

World axes: +x east, +y north, +z up (right-handed). Positions are metres
inside the current sector. A ship's orientation is an orthonormal basis of
three world-space unit vectors: ``fwd`` (nose), ``right`` (starboard) and
``up`` (dorsal). Body-frame components of a world vector v are
``(v.fwd, v.right, v.up)``.
"""
from __future__ import annotations

import math

Vec = tuple[float, float, float]

ZERO: Vec = (0.0, 0.0, 0.0)


def add(a: Vec, b: Vec) -> Vec:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def sub(a: Vec, b: Vec) -> Vec:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def mul(a: Vec, k: float) -> Vec:
    return (a[0] * k, a[1] * k, a[2] * k)


def dot(a: Vec, b: Vec) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def cross(a: Vec, b: Vec) -> Vec:
    return (a[1] * b[2] - a[2] * b[1],
            a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0])


def length(a: Vec) -> float:
    x, y, z = a
    return math.sqrt(x * x + y * y + z * z)


def dist(a: Vec, b: Vec) -> float:
    x, y, z = a[0] - b[0], a[1] - b[1], a[2] - b[2]
    return math.sqrt(x * x + y * y + z * z)


def norm(a: Vec, fallback: Vec = (1.0, 0.0, 0.0)) -> Vec:
    n = length(a)
    return fallback if n < 1e-12 else (a[0] / n, a[1] / n, a[2] / n)


def rotate(v: Vec, axis: Vec, ang: float) -> Vec:
    """Rodrigues rotation of v about unit axis by ang radians."""
    c, s = math.cos(ang), math.sin(ang)
    k = dot(axis, v) * (1.0 - c)
    cx = cross(axis, v)
    return (v[0] * c + cx[0] * s + axis[0] * k,
            v[1] * c + cx[1] * s + axis[1] * k,
            v[2] * c + cx[2] * s + axis[2] * k)


def angle_between(a: Vec, b: Vec) -> float:
    """Angle in radians between two (not necessarily unit) vectors."""
    na, nb = length(a), length(b)
    if na < 1e-12 or nb < 1e-12:
        return 0.0
    return math.acos(max(-1.0, min(1.0, dot(a, b) / (na * nb))))


class Frame:
    """Orientation basis (fwd, right, up), kept orthonormal."""

    __slots__ = ("fwd", "right", "up")

    def __init__(self, fwd: Vec = (1.0, 0.0, 0.0), up: Vec = (0.0, 0.0, 1.0)) -> None:
        self.fwd = norm(fwd)
        self.right = norm(cross(self.fwd, up), (0.0, -1.0, 0.0))
        self.up = cross(self.right, self.fwd)

    def copy(self) -> "Frame":
        f = Frame.__new__(Frame)
        f.fwd, f.right, f.up = self.fwd, self.right, self.up
        return f

    def pitch(self, ang: float) -> None:
        """Positive = nose up."""
        self.fwd = rotate(self.fwd, self.right, ang)
        self.up = rotate(self.up, self.right, ang)
        self._fix()

    def yaw(self, ang: float) -> None:
        """Positive = nose right (to starboard)."""
        self.fwd = rotate(self.fwd, self.up, -ang)
        self.right = rotate(self.right, self.up, -ang)
        self._fix()

    def roll(self, ang: float) -> None:
        """Positive = roll right (starboard wing down)."""
        self.right = rotate(self.right, self.fwd, ang)
        self.up = rotate(self.up, self.fwd, ang)
        self._fix()

    def turn_toward(self, target_dir: Vec, max_ang: float) -> float:
        """Rotate the nose toward a world direction by at most max_ang
        radians, keeping roll level-ish. Returns the remaining angle."""
        t = norm(target_dir, self.fwd)
        ang = angle_between(self.fwd, t)
        if ang < 1e-9:
            return 0.0
        axis = norm(cross(self.fwd, t), self.up)
        step = min(ang, max_ang)
        self.fwd = rotate(self.fwd, axis, step)
        self.up = rotate(self.up, axis, step)
        self.right = rotate(self.right, axis, step)
        self._fix()
        return ang - step

    def turn_axis_toward(self, body_axis: Vec, target_dir: Vec, max_ang: float) -> float:
        """Rotate the frame by at most max_ang radians, the shortest way, so
        that its body direction `body_axis` (fwd, right, up) swings toward a
        world direction (a side-mounted weapon onto a target). Returns the
        remaining angle."""
        a = self.to_world(body_axis)
        t = norm(target_dir, a)
        ang = angle_between(a, t)
        if ang < 1e-9:
            return 0.0
        axis = cross(a, t)
        if length(axis) < 1e-9:                  # straight behind: any perpendicular
            axis = self.up if abs(dot(self.up, a)) < 0.9 else self.right
        axis = norm(axis)
        step = min(ang, max_ang)
        self.fwd = rotate(self.fwd, axis, step)
        self.up = rotate(self.up, axis, step)
        self.right = rotate(self.right, axis, step)
        self._fix()
        return ang - step

    def to_body(self, v: Vec) -> Vec:
        """World vector -> (fwd, right, up) components."""
        return (dot(v, self.fwd), dot(v, self.right), dot(v, self.up))

    def to_world(self, b: Vec) -> Vec:
        """Body (fwd, right, up) components -> world vector."""
        f, r, u = self.fwd, self.right, self.up
        return (f[0] * b[0] + r[0] * b[1] + u[0] * b[2],
                f[1] * b[0] + r[1] * b[1] + u[1] * b[2],
                f[2] * b[0] + r[2] * b[1] + u[2] * b[2])

    def _fix(self) -> None:
        # Gram-Schmidt to stop drift from accumulating.
        self.fwd = norm(self.fwd)
        self.right = norm(sub(self.right, mul(self.fwd, dot(self.right, self.fwd))),
                          (0.0, -1.0, 0.0))
        self.up = cross(self.right, self.fwd)
