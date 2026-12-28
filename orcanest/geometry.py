"""Footprint extraction: exact XY projection of a triangle mesh, plus a
conservative simplified version for the solver."""

from __future__ import annotations

import math
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import numpy as np
import shapely
from shapely import affinity
from shapely.errors import GEOSException
from shapely.geometry import MultiPolygon, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import polylabel

from .i18n import chinese, tr

# Tiny morphological closing radius (mm) that seals float pinholes between
# projected triangles. Closing only ever grows the shape, so it is safe.
_CLOSE_EPS = 0.005

# Triangles per union. Small spatial tiles merge faster than one big union,
# and GEOS releases the GIL, so tiles also run in parallel.
_TILE = 4000
_THREADS = max(1, min(4, (os.cpu_count() or 2) // 2))


def _is_closed(t: np.ndarray, n: int) -> bool:
    """Whether every directed edge is matched by its reverse."""
    a, b = t.reshape(-1), np.roll(t, -1, axis=1).reshape(-1)
    return np.array_equal(np.sort(a * n + b), np.sort(b * n + a))


def _tiles(centres: np.ndarray, index: np.ndarray) -> list[np.ndarray]:
    if len(index) <= _TILE:
        return [index]
    axis = int(np.argmax(np.ptp(centres[index], axis=0)))
    order = index[np.argsort(centres[index, axis])]
    half = len(order) // 2
    return _tiles(centres, order[:half]) + _tiles(centres, order[half:])


def _union(polys) -> BaseGeometry:
    # Nearly coincident projected edges can break floating-point noding, and GEOS may also leave out
    # a piece without an error. The exact check uses the same outline, so nothing later would notice.
    # Retry on grids well below the 0.005 mm closing radius, and hold every result to the same rule.
    for grid in (None, 1e-6, 1e-5):
        try:
            whole = shapely.union_all(polys, grid_size=grid)
            if whole.is_valid and _missing(whole, polys) < 1e-4:
                return whole
        except GEOSException as exc:
            if "TopologyException" not in str(exc):
                raise
    raise ValueError(tr("The outline of a part could not be worked out. Repair the model in Orca and try again.",
                        "无法算出零件的轮廓。请先在 Orca 中修复模型，再重试。"))


def _missing(whole: BaseGeometry, polys) -> float:
    """The area (mm2) that a union lacks, where that is wider than 2e-5 mm.

    Tips and slivers narrower than the grid vanish on it. Fine walls that are almost upright
    consist of thousands of them, which together would look like a lost piece.
    """
    # Prepared geometry must not be shared between threads. Every call makes its own.
    room = whole.buffer(1e-4, quad_segs=1)
    shapely.prepare(room)
    out = np.asarray(polys, dtype=object)[~shapely.covers(room, polys)]
    return float(shapely.area(shapely.buffer(shapely.difference(out, room), -1e-5)).sum())


def mesh_footprint(vertices: np.ndarray, triangles: np.ndarray) -> BaseGeometry:
    """Exact XY projection (shadow) of a mesh given in world coordinates.

    Keeps real concavities and through-holes; no convex hull or bbox.
    """
    v = np.asarray(vertices, dtype=np.float64)
    t = np.asarray(triangles, dtype=np.int64)
    if len(v) == 0 or len(t) == 0:
        raise ValueError("empty mesh")
    v = v[:, :2]
    a, b, c = (v[t[:, k]] for k in range(3))
    area2 = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0])
    up, down = area2 > 1e-10, area2 < -1e-10  # vertical faces project to nothing
    if _is_closed(t, len(v)):
        # A vertical line through a closed surface crosses it upwards as often
        # as downwards, so either side alone casts the whole shadow.
        side = up if np.count_nonzero(up) <= np.count_nonzero(down) else down
    else:
        side = up | down
    if not side.any():
        raise ValueError("mesh has no XY extent")

    def shadow(tile):
        # A polygon takes far more memory than its triangle, so only make those of one tile at a time.
        return _union(shapely.polygons(v[t[tile]]))

    tiles = _tiles((a + b + c) / 3, np.flatnonzero(side))
    if len(tiles) == 1:
        shape = shadow(tiles[0])
    else:
        # Threads of a pool do not take over the language by themselves.
        with ThreadPoolExecutor(_THREADS, initializer=chinese.set, initargs=(chinese.get(),)) as pool:
            parts = list(pool.map(shadow, tiles))
            while len(parts) > 1:   # neighbours stay adjacent, so merge in pairs
                parts = list(pool.map(_union, [parts[k:k + 2] for k in range(0, len(parts), 2)]))
        shape = parts[0]
    shape = shape.buffer(_CLOSE_EPS, join_style="mitre").buffer(-_CLOSE_EPS, join_style="mitre")
    return _clean(shape.buffer(0))


def _clean(g: BaseGeometry, min_area: float = 1e-4) -> BaseGeometry:
    polys = [p for p in _polygons(g) if p.area > min_area]
    if not polys:
        raise ValueError("footprint is empty")
    return polys[0] if len(polys) == 1 else MultiPolygon(polys)


def _polygons(g: BaseGeometry) -> list[Polygon]:
    if g.is_empty:
        return []
    if isinstance(g, Polygon):
        return [g]
    if hasattr(g, "geoms"):
        out = []
        for sub in g.geoms:
            out.extend(_polygons(sub))
        return out
    return []


def polygons(g: BaseGeometry) -> list[Polygon]:
    return _polygons(g)


def drop_useless_holes(g: BaseGeometry, min_hole_area: float) -> BaseGeometry:
    """Fill holes too small to ever contain another copy of the part."""
    out = []
    for p in _polygons(g):
        holes = [h for h in p.interiors if Polygon(h).area >= min_hole_area]
        out.append(Polygon(p.exterior, holes))
    return out[0] if len(out) == 1 else MultiPolygon(out)


def conservative_simplify(g: BaseGeometry, max_vertices: int = 100, tol: float = 0.03) -> BaseGeometry:
    """Simplified shape with few vertices that is guaranteed to contain ``g``.

    Douglas-Peucker keeps every original edge within ``tol`` of the simplified
    outline, so growing it by ``tol`` contains the original again. The
    tolerance is raised until the vertex count suits the solver (PackingSolver
    slows down sharply with vertex count).
    """
    pts = shapely.points(np.vstack([np.asarray(r.coords) for p in _polygons(g)
                                    for r in (p.exterior, *p.interiors)]))
    while True:
        s = g.simplify(tol, preserve_topology=True)
        shapely.prepare(s)
        # grow only by how far the original actually sticks out (max at a vertex)
        outside = pts[~shapely.covers(s, pts)]
        grow = float(shapely.distance(s.boundary, outside).max()) + 1e-6 if len(outside) else 1e-6
        for _ in range(4):
            c = s.buffer(grow, join_style="mitre", mitre_limit=2.0)
            # snap to a 1 um grid and drop collinear / duplicate points: the
            # solver rejects near-degenerate edges (sub-um bevels at sharp tips)
            c = shapely.set_precision(c, 1e-3).simplify(0)
            if c.buffer(2e-3).contains(g):   # 2 um snapping slack, absorbed by solver safety
                break
            grow *= 1.5
        else:
            c = g.convex_hull if tol > 1.0 else None
        if c is not None and (vertex_count(c) <= max_vertices or tol > 1.0):
            return c
        tol *= 1.5


def vertex_count(g: BaseGeometry) -> int:
    n = 0
    for p in _polygons(g):
        n += len(p.exterior.coords) - 1
        n += sum(len(h.coords) - 1 for h in p.interiors)
    return n


def place(g: BaseGeometry, angle_deg: float, x: float, y: float) -> BaseGeometry:
    """Rotate about the local origin (counter-clockwise, degrees) then translate."""
    return affinity.translate(affinity.rotate(g, angle_deg, origin=(0.0, 0.0)), x, y)


def upright(g: BaseGeometry) -> float:
    """The rotation that makes the box around ``g`` smallest, long side along X. 0 if that saves next to nothing."""
    (ax, ay), (bx, by), (cx, cy) = shapely.minimum_rotated_rectangle(g).exterior.coords[:3]
    sides = (bx - ax, by - ay), (cx - bx, cy - by)
    x, y = max(sides, key=lambda side: math.hypot(*side))
    x0, y0, x1, y1 = g.bounds
    if math.hypot(*sides[0]) * math.hypot(*sides[1]) > .99 * (x1 - x0) * (y1 - y0):
        return 0.0
    return -math.degrees(math.atan2(y, x))


def reserved(g: BaseGeometry, distance: float) -> BaseGeometry:
    """Round outward offset for nesting and display. Keep the original for distance checks."""
    if distance == 0:
        return g
    # Keep chord error small compared to the solver's 0.02 mm safety allowance.
    return g.buffer(distance, quad_segs=max(16, math.ceil(8 * math.sqrt(distance))))


def inner_radius(g: BaseGeometry) -> float:
    """About the radius of the largest disc inside."""
    p = max(_polygons(g), key=lambda p: p.area)
    return polylabel(p, .1).distance(p.boundary)


def join_close(shapes: list[BaseGeometry], radius: float, min_hole_area: float) -> list[BaseGeometry]:
    """Fill small holes and the gaps that a disc of this radius cannot enter. The result covers all shapes and has no holes."""
    whole = _union([g.simplify(.05).buffer(.05, join_style="mitre") for g in shapes])     # fewer points, never smaller
    return _cut_open(drop_useless_holes(_union([whole, whole.buffer(radius).buffer(-radius)]), min_hole_area))


def _cut_open(g: BaseGeometry) -> list[Polygon]:
    """The same area in pieces without holes."""
    out = []
    for p in _polygons(g):
        if p.interiors:
            x, (x0, y0, x1, y1) = p.interiors[0].centroid.x, p.bounds
            out += _cut_open(p.intersection(box(x0, y0, x, y1))) + _cut_open(p.intersection(box(x, y0, x1, y1)))
        else:
            out.append(p)
    return out


def ring_points(ring, ccw: bool = True) -> list[tuple[float, float]]:
    """Ring coordinates without the closing duplicate, in the given winding."""
    coords = list(ring.coords)[:-1]
    signed = 0.0
    for (x1, y1), (x2, y2) in zip(coords, coords[1:] + coords[:1]):
        signed += x1 * y2 - x2 * y1
    if (signed > 0) != ccw:
        coords.reverse()
    return [(float(x), float(y)) for x, y in coords]


def to_svg_path(g: BaseGeometry) -> str:
    parts = []
    for p in _polygons(g):
        for ring in [p.exterior, *p.interiors]:
            pts = list(ring.coords)
            parts.append("M" + " L".join(f"{x:.2f},{-y:.2f}" for x, y in pts) + "Z")
    return " ".join(parts)


@dataclass
class Footprint:
    exact: BaseGeometry       # true projection, local frame (instance origin = 0,0)
    solver: BaseGeometry      # simplified, including the one-sided clearance
    clearance: float = 0.0
    angles: tuple[int, ...] = ()      # the only rotations allowed, or none given for a free choice
    outlines: dict[int, BaseGeometry] = field(default_factory=dict)   # with support, for each of them
    narrower: tuple[Footprint, ...] = ()    # fewer rotations, with a clearly smaller solver shape

    def at(self, angle: float) -> BaseGeometry:
        """What to keep clear when turned by this angle, still in the local frame."""
        return self.outlines[round(angle) % 360] if self.outlines else self.exact

    @property
    def area(self) -> float:
        return self.exact.area

    @property
    def size(self) -> tuple[float, float]:
        x0, y0, x1, y1 = self.exact.bounds
        return x1 - x0, y1 - y0


def build_footprint(world_vertices: np.ndarray, triangles: np.ndarray,
                    origin_xy: tuple[float, float], max_vertices: int = 100) -> Footprint:
    exact = mesh_footprint(world_vertices, triangles)
    exact = affinity.translate(exact, -origin_xy[0], -origin_xy[1])
    return simplify_footprint(exact, exact.area, max_vertices)


def simplify_footprint(exact: BaseGeometry, min_area: float, max_vertices: int = 100, clearance: float = 0.0,
                       angles: tuple[int, ...] = (), outlines: dict[int, BaseGeometry] | None = None) -> Footprint:
    # Support differs from one rotation to the next. The solver works with a
    # single shape per part, so give it one that covers them all.
    whole = _union(list(outlines.values())) if outlines else exact
    solver = drop_useless_holes(reserved(whole, clearance), min_hole_area=min_area)
    solver = conservative_simplify(solver, max_vertices=max_vertices)
    solver = drop_useless_holes(solver, min_hole_area=min_area)
    return Footprint(exact, solver, clearance, angles, outlines or {})


def narrower(fp: Footprint, min_area: float) -> tuple[Footprint, ...]:
    """The best single rotation and the best two opposite ones, where they save a lot of space.

    A branch to one side may reach out differently in every rotation, which
    makes the shape that covers all of them far larger than each.
    """
    out = []
    pairs = [(a, a + 180) for a in fp.angles if a + 180 in fp.angles]
    for options in ([(a,) for a in fp.angles], pairs):
        areas = {o: _union([fp.outlines[a] for a in o]).area for o in options if len(o) < len(fp.angles)}
        if areas and min(areas.values()) < 0.95 * _union(list(fp.outlines.values())).area:
            best = min(areas, key=areas.get)
            out.append(simplify_footprint(fp.exact, min_area, clearance=fp.clearance, angles=best,
                                          outlines={a: fp.outlines[a] for a in best}))
    return tuple(out)


def rotation_z(angle_deg: float) -> np.ndarray:
    a = math.radians(angle_deg)
    c, s = math.cos(a), math.sin(a)
    m = np.eye(4)
    m[0, 0], m[0, 1], m[1, 0], m[1, 1] = c, -s, s, c
    return m
