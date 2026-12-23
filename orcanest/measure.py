"""Measure how far brim and support reach beyond each part, from sliced G-code.

Distances are taken from the part's XY projection, the same outline that nesting
keeps clear, so a measured value can be used as its one-sided reserve directly.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Iterable

import numpy as np
import shapely

from .clearance import MAX_CLEARANCE
from .i18n import tr

_STEP = 0.4       # sampling along a path, mm
_GRID = 0.05      # support repeats on every layer, keep one point per cell
_WALLS = 400      # outer wall samples kept per printed instance
_OFFSET = 1.0     # walls further out than this mean the coordinates do not match


@dataclass
class Paths:
    """Points on the paths, by kind. Labels are Orca's "printing object" comments."""
    brim: dict = field(default_factory=lambda: defaultdict(list))      # width: segments
    support: dict = field(default_factory=lambda: defaultdict(list))   # (label, width): segments
    walls: dict = field(default_factory=lambda: defaultdict(list))     # label: points


@dataclass(frozen=True)
class Reach:
    brim: float = 0.0
    support: float = 0.0
    crowded: bool = False   # a neighbour is close enough to have cut the brim short

    @property
    def reserve(self) -> float:
        # Round up to 0.1 mm. The tolerance absorbs G-code's three decimals.
        return min(MAX_CLEARANCE, max(0.0, math.ceil((max(self.brim, self.support) - 0.02) * 10) / 10))


def _comment(line: str) -> tuple[str, str]:
    """Bambu machines get "; FEATURE: Brim", others ";TYPE:Brim". Widths differ alike."""
    text = line[1:].strip()
    # Bambu machines also close each object by ID, but only after the next one's
    # "printing object" line. Taking that as a stop would drop the new label.
    if text.startswith("stop printing object,"):
        return "", ""
    for tag, kind in (("TYPE:", "feature"), ("FEATURE:", "feature"), ("WIDTH:", "width"), ("LINE_WIDTH:", "width"),
                      ("printing object ", "start"), ("stop printing object", "stop")):
        if text.startswith(tag):
            return kind, text[len(tag):].strip()
    return "", ""


def _arc(x0, y0, x1, y1, i, j, clockwise):
    """Split G2/G3 into chords."""
    cx, cy = x0 + i, y0 + j
    radius = math.hypot(i, j)
    a, b = math.atan2(y0 - cy, x0 - cx), math.atan2(y1 - cy, x1 - cx)
    sweep = (a - b if clockwise else b - a) % math.tau or math.tau
    n = max(1, math.ceil(sweep * radius / _STEP))
    angles = a + np.arange(n + 1) * (-sweep if clockwise else sweep) / n
    xs, ys = (cx + radius * np.cos(angles)).tolist(), (cy + radius * np.sin(angles)).tolist()
    xs[-1], ys[-1] = x1, y1
    return zip(xs, ys, xs[1:], ys[1:])


def read_gcode(lines: Iterable[str]) -> Paths:
    paths = Paths()
    x = y = 0.0
    e = 0.0
    absolute, absolute_e = True, True
    width, label = 0.45, None
    brim = support = wall = False
    for line in lines:
        first = line[:1]
        if first == ";":
            kind, value = _comment(line)
            if kind == "feature":
                brim, support, wall = value == "Brim", value.startswith("Support"), value == "Outer wall"
            elif kind == "width":
                try:
                    width = float(value)
                except ValueError:
                    pass
            elif kind == "start":
                label = value
            elif kind == "stop":
                label = None
            continue
        if first not in "GM":
            continue
        words = line.split(";", 1)[0].split()
        code = words[0] if words else ""
        if code in ("G1", "G0", "G2", "G3"):
            nx, ny, ne = None, None, None
            i = j = 0.0
            try:
                for word in words[1:]:
                    axis = word[0]
                    if axis == "X":
                        nx = float(word[1:])
                    elif axis == "Y":
                        ny = float(word[1:])
                    elif axis == "E":
                        ne = float(word[1:])
                    elif axis == "I":
                        i = float(word[1:])
                    elif axis == "J":
                        j = float(word[1:])
            except ValueError:
                continue  # an unexpanded macro in custom G-code
            if ne is not None:
                extruding = ne > e if absolute_e else ne > 0
                e = ne
            else:
                extruding = False
            if nx is None and ny is None and not (i or j):
                continue
            if absolute:
                nx, ny = x if nx is None else nx, y if ny is None else ny
            else:
                nx, ny = x + (nx or 0.0), y + (ny or 0.0)
            if extruding:
                if brim or support:
                    target = paths.brim[width] if brim else paths.support[label, width]
                    if code in ("G2", "G3"):
                        target.extend(_arc(x, y, nx, ny, i, j, code == "G2"))
                    else:
                        target.append((x, y, nx, ny))
                elif wall and len(paths.walls[label]) < _WALLS * (1 if label else 50):
                    paths.walls[label].append((nx, ny))
            x, y = nx, ny
        elif code == "G90":
            absolute = True
        elif code == "G91":
            absolute = False
        elif code == "M82":
            absolute_e = True
        elif code == "M83":
            absolute_e = False
        elif code == "G92":
            for word in words[1:]:
                if word[0] == "E":
                    try:
                        e = float(word[1:] or 0)
                    except ValueError:
                        pass
    return paths


def _samples(segments) -> np.ndarray:
    s = np.asarray(segments, dtype=float).reshape(-1, 4)
    n = np.maximum(1, np.ceil(np.hypot(s[:, 2] - s[:, 0], s[:, 3] - s[:, 1]) / _STEP)).astype(int)
    index = np.repeat(np.arange(len(s)), n + 1)
    offset = np.arange(len(index)) - np.repeat(np.cumsum(n + 1) - (n + 1), n + 1)
    t = (offset / n[index])[:, None]
    points = s[index, :2] * (1 - t) + s[index, 2:] * t
    _, unique = np.unique(np.round(points / _GRID).astype(np.int64), axis=0, return_index=True)
    return points[unique]


def _farthest(shape, points) -> float:
    """Greatest distance from the shape, 0 when every point is on it."""
    outside = points[~shapely.contains_xy(shape, points[:, 0], points[:, 1])]
    return float(shapely.distance(shape, shapely.points(outside)).max()) if len(outside) else 0.0


def reaches(paths: Paths, owners: list[str], shapes: list) -> dict[str, Reach]:
    """Largest reach for each object. ``shapes`` holds one outline per printed instance."""
    shapes = [s.simplify(0.01) for s in shapes]
    shapely.prepare(shapes)
    tree = shapely.STRtree(shapes)

    def nearest(points):
        (_, owner), distance = tree.query_nearest(shapely.points(points), return_distance=True, all_matches=False)
        return owner, distance

    # Walls say which instance a label stands for. They also prove that the file
    # uses the plate's coordinates. A tool offset or a stale file would not.
    instance = {}
    misses = total = 0
    for label, points in paths.walls.items():
        owner, distance = nearest(np.asarray(points))
        misses += int((distance > _OFFSET).sum())
        total += len(points)
        if label is not None:
            instance[label] = Counter(owner.tolist()).most_common(1)[0][0]
    if not total or misses > 0.02 * total:
        raise ValueError(tr("The sliced paths do not line up with the objects on this plate. Enter the reserves manually.",
                            "切片路径与本盘零件的位置对不上，请手动填写预留"))

    brim, support = np.zeros(len(shapes)), np.zeros(len(shapes))

    def by_nearest(store, points, width):
        owner, distance = nearest(points)
        outside = distance > 0
        np.maximum.at(store, owner[outside], distance[outside] + width / 2)

    # Orca joins touching brims and prints them before any label.
    for width, segments in paths.brim.items():
        by_nearest(brim, _samples(segments), width)
    for (label, width), segments in paths.support.items():
        points = _samples(segments)
        if label in instance:
            n = instance[label]
            distance = _farthest(shapes[n], points)
            if distance:
                support[n] = max(support[n], distance + width / 2)
        else:
            by_nearest(support, points, width)

    crowded = set()
    for a, b in zip(*tree.query(shapes, predicate="dwithin", distance=float(2 * brim.max(initial=0)))):
        if a < b and shapes[a].distance(shapes[b]) < brim[a] + brim[b] + 0.1:
            crowded.update((owners[a], owners[b]))
    result = {}
    for oid in dict.fromkeys(owners):
        mine = [n for n, owner in enumerate(owners) if owner == oid]
        result[oid] = Reach(float(brim[mine].max()), float(support[mine].max()), oid in crowded)
    return result


def measure(path: str, projections) -> dict[str, Reach]:
    """Read one plate's G-code against the project it was sliced from."""
    owners, shapes = [], []
    for oid, obj in projections.project.objects.items():
        for i, item in enumerate(obj.items):
            if item.printable:
                owners.append(oid)
                shapes.append(projections.world(oid, i))
    with open(path, encoding="utf-8", errors="replace") as file:
        return reaches(read_gcode(file), owners, shapes)
