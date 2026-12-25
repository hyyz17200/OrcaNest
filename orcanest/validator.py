"""Independent layout check on the exact (unsimplified) footprints."""

from __future__ import annotations

from dataclasses import dataclass, field

from shapely.geometry import Polygon
from shapely.geometry.base import BaseGeometry
from shapely.strtree import STRtree

from . import geometry as geo
from .project3mf import Placement
from .nesting import complete_sets

TOL = 1e-3  # mm


@dataclass
class Violation:
    kind: str          # "bed", "overlap", "spacing", "obstacle", "hull"
    items: tuple[int, ...]
    value: float
    obstacle: int | None = None


@dataclass
class Report:
    count: int
    violations: list[Violation] = field(default_factory=list)
    min_gap: float = float("inf")
    min_edge: float = float("inf")

    @property
    def ok(self) -> bool:
        return not self.violations


Part = BaseGeometry | geo.Footprint


def check(part: Part | tuple[Part, ...], placements: list[Placement], bed: Polygon,
          spacing: float, margin: float, obstacles: list[BaseGeometry] | None = None, *,
          clearances: tuple[float, ...] = (), obstacle_clearances: tuple[float, ...] = (),
          hull_free: Polygon | None = None) -> Report:
    parts = part if isinstance(part, tuple) else (part,)

    def outline(p):
        shape = parts[p.part]
        return shape.at(p.angle) if isinstance(shape, geo.Footprint) else shape

    shapes = [geo.place(outline(p), p.angle, p.x, p.y) for p in placements]
    extras = [clearances[p.part] if clearances else 0.0 for p in placements]
    report = check_shapes(shapes, extras, bed, spacing, margin, obstacles, obstacle_clearances)
    if hull_free is not None:
        models = [shape.exact if isinstance(shape, geo.Footprint) else shape for shape in parts]
        report.violations += check_hulls([geo.place(models[p.part], p.angle, p.x, p.y) for p in placements], hull_free)
    return report


def check_hulls(models: list[BaseGeometry], zone: Polygon) -> list[Violation]:
    """Models that are clear of the zone while their convex hull is not. Support does not count here."""
    def inside(shape):
        return shape.intersection(zone).area > 1e-9
    return [Violation("hull", (i,), 0.0) for i, model in enumerate(models) if inside(model.convex_hull) and not inside(model)]


def check_shapes(shapes: list[BaseGeometry], extras: list[float], bed: Polygon,
                 spacing: float, margin: float, obstacles: list[BaseGeometry] | None = None,
                 obstacle_clearances: tuple[float, ...] = (), *, preview_limit: int = 0) -> Report:
    """Check world-space projections. All reported distances are net of both reserves.

    The interactive preview only needs conflicts, so it can skip measuring
    distant neighbours and stop after enough marks have been collected.
    """
    rep = Report(len(shapes))
    if not shapes:
        return rep
    obstacles = obstacles or []
    obstacle_clearances = obstacle_clearances or (0.0,) * len(obstacles)
    edge = bed.exterior
    tree, obstacle_tree = STRtree(shapes), STRtree(obstacles)
    widest = max(obstacle_clearances, default=0.0)
    largest = max(extras)
    if len(shapes) > 1 and not preview_limit:
        rep.min_gap = shapes[0].distance(shapes[1]) - extras[0] - extras[1]
    for i, s in enumerate(shapes):
        extra = extras[i]
        inside = bed.contains(s)
        d = s.distance(edge) - extra if inside else -extra
        rep.min_edge = min(rep.min_edge, d)
        if not inside or d < margin - TOL:
            rep.violations.append(Violation("bed", (i,), d))
        # Those further away cannot be too close, and measuring them takes long with many detailed outlines.
        for k in sorted(map(int, obstacle_tree.query(s, predicate="dwithin", distance=spacing + extra + widest))):
            ob = obstacles[k]
            raw = s.distance(ob)
            d = raw - extra - obstacle_clearances[k]
            if d < spacing - TOL or (raw == 0 and s.intersection(ob).area > 1e-9):
                rep.violations.append(Violation("obstacle", (i,), d, k))
        if preview_limit and len(rep.violations) >= preview_limit:
            break
        if len(shapes) == 1:
            continue
        # The closest original outlines need not have the smallest net gap.
        radius = spacing if preview_limit else max(spacing, rep.min_gap)
        for j in tree.query(s, predicate="dwithin", distance=radius + extra + largest):
            j = int(j)
            if j <= i:
                continue
            raw = s.distance(shapes[j])
            d = raw - extra - extras[j]
            rep.min_gap = min(rep.min_gap, d)
            if raw == 0 and s.intersection(shapes[j]).area > 1e-9:
                rep.violations.append(Violation("overlap", (i, j), d))
            elif d < spacing - TOL:
                rep.violations.append(Violation("spacing", (i, j), d))
            if preview_limit and len(rep.violations) >= preview_limit:
                return rep
    return rep


def legalize(part: Part | tuple[Part, ...], placements: list[Placement], bed: Polygon, spacing: float,
             margin: float, obstacles: list[BaseGeometry] | None = None,
             quantities: tuple[int, ...] = (1,), **rules) -> tuple[list[Placement], Report]:
    """Drop the fewest offending copies until the layout is fully legal."""
    placements = list(placements)

    def verify(items):
        return check(part, items, bed, spacing, margin, obstacles, **rules)

    while True:
        rep = verify(placements)
        if rep.ok:
            balanced = complete_sets(placements, quantities)
            if len(balanced) != len(placements):
                rep = verify(balanced)
            return balanced, rep
        score: dict[int, int] = {}
        for v in rep.violations:
            w = 1000 if len(v.items) == 1 else 1
            for i in v.items:
                score[i] = score.get(i, 0) + w
        worst = max(score, key=score.get)
        placements.pop(worst)
