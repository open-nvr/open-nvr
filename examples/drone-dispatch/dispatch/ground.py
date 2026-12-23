# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""From a place in a fixed camera's picture to a place on the ground.

Four or more spots seen in the picture and surveyed on the ground give
the one projection that maps the picture of a flat ground onto the
ground itself (a homography). It holds for flat ground, a camera that
does not move or zoom, and a lens without strong fisheye.

Picture positions are fractions of the frame, 0 to 1, from the top left:
the same whatever size the detector or a snapshot runs at.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

_M_PER_DEG = math.radians(1) * 6_371_000.0      # the same Earth as geo.distance_m
#: More than four spots are checked against each other: one that lands
#: further than this from where it was surveyed is a mistake to fix.
MAX_ERROR_M = 5.0


@dataclass(frozen=True)
class Spot:
    """One place known both in the picture and on the ground."""

    u: float
    v: float
    lat: float
    lon: float


def _solve(a: list[list[float]], b: list[float]) -> list[float]:
    """Gaussian elimination with partial pivoting; ValueError when singular."""
    n = len(b)
    rows = [[*row, y] for row, y in zip(a, b, strict=True)]
    for i in range(n):
        p = max(range(i, n), key=lambda r: abs(rows[r][i]))
        if abs(rows[p][i]) < 1e-12:
            raise ValueError("singular")
        rows[i], rows[p] = rows[p], rows[i]
        for r in range(i + 1, n):
            f = rows[r][i] / rows[i][i]
            for c in range(i, n + 1):
                rows[r][c] -= f * rows[i][c]
    x = [0.0] * n
    for i in reversed(range(n)):
        x[i] = (rows[i][n] - sum(rows[i][c] * x[c] for c in range(i + 1, n))) / rows[i][i]
    return x


def _cross(o: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def _hull(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """The convex outline, in order (Andrew's monotone chain)."""
    pts = sorted(set(points))

    def half(seq: list[tuple[float, float]]) -> list[tuple[float, float]]:
        out: list[tuple[float, float]] = []
        for p in seq:
            while len(out) >= 2 and _cross(out[-2], out[-1], p) <= 0:
                out.pop()
            out.append(p)
        return out[:-1]

    return half(pts) + half(pts[::-1])


def _area(poly: list[tuple[float, float]]) -> float:
    return abs(sum(a[0] * b[1] - b[0] * a[1]
                   for a, b in zip(poly, poly[1:] + poly[:1], strict=True))) / 2


class Ground:
    """One camera's picture-to-ground projection. ``ValueError`` on spots
    that cannot give one, in words for the person who surveyed them."""

    def __init__(self, spots: list[Spot]) -> None:
        if len(spots) < 4:
            raise ValueError(f"needs at least 4 spots, got {len(spots)}")
        n = len(spots)
        # Everything is measured from the middle of the spots. That place is
        # on the ground, so the projection's scale there can be fixed at 1;
        # at the picture's corner, which may be sky, it could not.
        self._u0 = sum(s.u for s in spots) / n
        self._v0 = sum(s.v for s in spots) / n
        self._lat0 = sum(s.lat for s in spots) / n
        self._lon0 = sum(s.lon for s in spots) / n
        self._k = math.cos(math.radians(self._lat0))
        ground = [((s.lon - self._lon0) * _M_PER_DEG * self._k, (s.lat - self._lat0) * _M_PER_DEG)
                  for s in spots]
        self._size = max(math.hypot(x, y) for x, y in ground)
        if self._size < 1.0:
            raise ValueError("the spots are all at one place on the ground")
        self._outline = _hull([(s.u, s.v) for s in spots])
        on_ground = _hull(ground)
        if (len(self._outline) < 3 or _area(self._outline) < 0.005
                or len(on_ground) < 3 or _area(on_ground) < 1.0):
            raise ValueError("the spots are (nearly) on one line; spread them over the ground "
                             "the camera sees")

        rows, rhs = [], []
        for s, (gx, gy) in zip(spots, ground, strict=True):
            u, v, x, y = s.u - self._u0, s.v - self._v0, gx / self._size, gy / self._size
            rows += [[u, v, 1, 0, 0, 0, -u * x, -v * x], [0, 0, 0, u, v, 1, -u * y, -v * y]]
            rhs += [x, y]
        # Least squares through the normal equations; exact for four spots.
        ata = [[sum(r[i] * r[j] for r in rows) for j in range(8)] for i in range(8)]
        atb = [sum(r[i] * y for r, y in zip(rows, rhs, strict=True)) for i in range(8)]
        try:
            self._h = _solve(ata, atb)
        except ValueError:
            raise ValueError("three of the spots are on one line; move one of them") from None

        wrong = "the spots do not fit one flat ground; check that each picture position is " \
                "matched with its own lat and lon"
        errors = []
        for s, (gx, gy) in zip(spots, ground, strict=True):
            got = self._metres(s.u, s.v)
            if got is None:
                raise ValueError(wrong)
            errors.append(math.hypot(got[0] - gx, got[1] - gy))
        #: The worst spot's distance from where it was surveyed. With exactly
        #: four spots it is always 0 and says nothing.
        self.error_m = max(errors)
        if self.error_m > MAX_ERROR_M:
            i = errors.index(self.error_m)
            raise ValueError(f"{wrong} (spot {i + 1} is off by {self.error_m:.0f} m)")

    def _metres(self, u: float, v: float) -> tuple[float, float] | None:
        """Metres east and north of the middle; None at or above the horizon."""
        a, b, c, d, e, f, g, h = self._h
        u, v = u - self._u0, v - self._v0
        w = g * u + h * v + 1.0
        if w <= 1e-3:
            return None
        return ((a * u + b * v + c) / w * self._size, (d * u + e * v + f) / w * self._size)

    def covers(self, u: float, v: float) -> bool:
        """Inside the surveyed spots' outline. Not a little outside it either:
        towards the horizon a few pixels are tens of metres."""
        poly = self._outline            # counter-clockwise: inside is left of every edge
        for a, b in zip(poly, poly[1:] + poly[:1], strict=True):
            if _cross(a, b, (u, v)) < -1e-9:        # the spots themselves count as inside
                return False
        return True

    def locate(self, u: float, v: float) -> tuple[float, float] | None:
        """The (lat, lon) of a ground spot in the picture; None where the
        projection was not surveyed."""
        if not (math.isfinite(u) and math.isfinite(v)) or not self.covers(u, v):
            return None
        m = self._metres(u, v)
        if m is None:
            return None
        return (self._lat0 + m[1] / _M_PER_DEG, self._lon0 + m[0] / (_M_PER_DEG * self._k))
