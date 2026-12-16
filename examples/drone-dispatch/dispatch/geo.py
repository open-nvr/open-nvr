# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Distances on the ground, and the surveyed points drones are sent to."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass

_EARTH_M = 6_371_000.0


def distance_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Great-circle distance between two (lat, lon) points, in metres."""
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    h = (math.sin((la2 - la1) / 2) ** 2
         + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2)
    return 2 * _EARTH_M * math.asin(min(1.0, math.sqrt(h)))


def slug(name: str) -> str:
    """A camera's role as workflows write it: lower case, ``-`` for
    anything that is not a letter or a digit ("Front Gate" → ``front-gate``)."""
    return re.sub(r"[^a-z0-9]+", "-", str(name).strip().lower()).strip("-")


def camera_handle(value: object) -> str | None:
    """``7``, ``"7"`` and ``"cam7"`` are ``"cam7"``; anything else is None."""
    text = str(value).strip().lower()
    if text.isdigit():
        return f"cam{text}"
    if text.startswith("cam") and text[3:].isdigit():
        return text
    return None


@dataclass(frozen=True)
class Point:
    """Where a fixed camera looks, surveyed once: the place a drone is
    sent when that camera raises the alert."""

    camera: str          # "cam3"
    name: str            # "Pool"
    lat: float
    lon: float
    alt_m: float | None = None      # hover height above home; None = the cruise height

    @property
    def at(self) -> tuple[float, float]:
        return (self.lat, self.lon)


def find_point(points: list[Point], wanted: object) -> Point | None:
    """The point for a camera given as an id (``3``, ``cam3``) or by its
    role or name (``pool``, ``Pool``)."""
    handle = camera_handle(wanted)
    if handle is not None:
        return next((p for p in points if p.camera == handle), None)
    key = slug(str(wanted))
    return next((p for p in points if key and slug(p.name) == key), None)
