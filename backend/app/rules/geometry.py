"""Plane geometry on site-plan polygons (metres). A polygon is a list of ``[x, y]``
vertices in order, not closed. ``overlap_area`` needs convex polygons; every polygon on
this site is a rectangle."""

from __future__ import annotations

import math
from typing import Sequence

Point = tuple[float, float]
Polygon = Sequence[Sequence[float]]


def contains(poly: Polygon, x: float, y: float) -> bool:
    """True if (x, y) is inside or on the boundary of ``poly``."""
    return _ray_cast(poly, x, y) or distance_to_boundary(poly, x, y) < 1e-9


def _ray_cast(poly: Polygon, x: float, y: float) -> bool:
    inside = False
    n = len(poly)
    for i in range(n):
        (x1, y1), (x2, y2) = poly[i], poly[(i + 1) % n]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def distance_to_boundary(poly: Polygon, x: float, y: float) -> float:
    best = math.inf
    n = len(poly)
    for i in range(n):
        (x1, y1), (x2, y2) = poly[i], poly[(i + 1) % n]
        dx, dy = x2 - x1, y2 - y1
        length2 = dx * dx + dy * dy
        u = 0.0 if length2 == 0 else max(0.0, min(1.0, ((x - x1) * dx + (y - y1) * dy) / length2))
        best = min(best, math.hypot(x - (x1 + u * dx), y - (y1 + u * dy)))
    return best


def distance_outside(poly: Polygon, x: float, y: float) -> float:
    """Metres from (x, y) to ``poly``; 0 if the point is inside or on the boundary."""
    return 0.0 if _ray_cast(poly, x, y) else distance_to_boundary(poly, x, y)


def area(poly: Polygon) -> float:
    """Shoelace area in square metres."""
    n = len(poly)
    return abs(sum(poly[i][0] * poly[(i + 1) % n][1] - poly[(i + 1) % n][0] * poly[i][1] for i in range(n))) / 2


def overlap_area(a: Polygon, b: Polygon) -> float:
    """Area shared by two convex polygons (Sutherland-Hodgman clipping)."""
    clip = _counter_clockwise(b)
    out: list[Point] = [(float(p[0]), float(p[1])) for p in a]
    for i in range(len(clip)):
        c1, c2 = clip[i], clip[(i + 1) % len(clip)]
        src, out = out, []
        for j in range(len(src)):
            p, q = src[j], src[(j + 1) % len(src)]
            p_in, q_in = _left_of(c1, c2, p), _left_of(c1, c2, q)
            if p_in:
                out.append(p)
            if p_in != q_in:
                out.append(_intersect(p, q, c1, c2))
        if not out:
            return 0.0
    return area(out) if len(out) >= 3 else 0.0


def _counter_clockwise(poly: Polygon) -> list[Point]:
    pts = [(float(p[0]), float(p[1])) for p in poly]
    signed = sum(pts[i][0] * pts[(i + 1) % len(pts)][1] - pts[(i + 1) % len(pts)][0] * pts[i][1]
                 for i in range(len(pts)))
    return pts if signed > 0 else pts[::-1]


def _left_of(a: Point, b: Point, p: Point) -> bool:
    return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0]) >= 0


def _intersect(p: Point, q: Point, a: Point, b: Point) -> Point:
    x1, y1, x2, y2 = *p, *q
    x3, y3, x4, y4 = *a, *b
    den = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4)
    t = ((x1 - x3) * (y3 - y4) - (y1 - y3) * (x3 - x4)) / den
    return x1 + t * (x2 - x1), y1 + t * (y2 - y1)
