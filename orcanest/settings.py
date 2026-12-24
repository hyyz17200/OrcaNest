"""Orca's settings. A plugin gets them as text, a project file holds text or lists of text."""

from __future__ import annotations

from shapely.geometry import Polygon


def first(v):
    if isinstance(v, (list, tuple)):
        return v[0] if v else None
    if isinstance(v, str) and "," in v:
        return v.split(",")[0]
    return v


def truthy(v) -> bool:
    return str(first(v) if v is not None else "").strip().lower() in ("1", "true")


def numbers(v, default: float = 0.0) -> list[float]:
    """At least one number. Entries that are missing, or not numbers, get the default."""
    out = []
    for item in v if isinstance(v, (list, tuple)) else str(v).split(","):
        try:
            out.append(float(str(item).strip(" %")))
        except ValueError:
            out.append(default)
    return out or [default]


def polygon(v) -> Polygon | None:
    """An area from its corners: '0x0,256x0,...' or ['0x0', ...]."""
    if v is None:
        return None
    if isinstance(v, str):
        v = v.split(",")
    pts = []
    try:
        for p in v:
            x, y = str(p).strip().lower().split("x")
            pts.append((float(x), float(y)))
    except ValueError:
        return None
    if len(pts) < 3:
        return None
    poly = Polygon(pts)
    return poly if poly.is_valid and poly.area > 0 else None
