"""Local translations on a rectangular bed, starting from a verified layout."""

from __future__ import annotations

import heapq
from dataclasses import dataclass, replace

import numpy as np
from shapely import STRtree

from . import geometry as geo, outcome
from .validator import TOL

_EPS = 1e-9


def _segments(shape, axis):
    rings = [np.asarray(r.coords) for g in geo.polygons(shape) for r in (g.exterior, *g.interiors)]
    a = np.concatenate([r[:-1] for r in rings])
    b = np.concatenate([r[1:] for r in rings])
    return a[:, axis], a[:, 1-axis], b[:, axis], b[:, 1-axis]


def _contact(vertices, edges, gap, sign, tick):
    """First entry into any segment's open gap capsule along a horizontal ray.

    Test both vertex/edge orders (reverse the ray for the other order).
    At fixed y the rightmost contact is on the offset line or an end cap.
    Exclude tangencies at the top and bottom so adjacent rows can slide.
    """
    px, py = vertices[:2]
    x, y, u, v = edges
    lo, hi = np.minimum(y, v), np.maximum(y, v)
    # At zero spacing include endpoint contacts between aligned edges.
    radius = max(gap, 2 * _EPS)
    best = np.inf
    # One real contact gives an upper bound. No vertex/edge pair whose
    # axial projections are farther apart can enter the gap any earlier.
    if len(px) * len(x) > 16384 and len(px) > 1:
        front = np.argmin(sign * px)
        best = _contact((px[front:front+1], py[front:front+1]), edges, gap, sign, tick)
        if np.isfinite(best):
            reach = best + radius + 4 * _EPS
            far = np.maximum(sign * x, sign * u)
            keep = sign * px <= far.max() + reach
            px, py = px[keep], py[keep]
            keep = far >= (sign * px).min() - reach
            x, y, u, v, lo, hi = (a[keep] for a in (x, y, u, v, lo, hi))
    # Bound temporary arrays even for highly tessellated meshes.
    batch = max(1, 65536 // len(x))
    for start in range(0, len(px), batch):
        tick()
        rows = py[start:start+batch, None]
        i, j = np.nonzero((rows > lo - radius + _EPS) & (rows < hi + radius - _EPS))
        if not len(i):
            continue
        i += start
        dx, dy = sign * (u[j] - x[j]), v[j] - y[j]
        # The extremum of x(t) + sqrt(r² - (py - y(t))²), clipped to the segment.
        shift = radius * dx * np.sign(dy) / np.maximum(np.hypot(dx, dy), _EPS)
        t = np.divide(py[i] - y[j] + shift, dy, where=dy != 0, out=(dx > 0).astype(float))
        t = np.clip(t, 0, 1)
        side = py[i] - (y[j] + t * dy)
        distance = sign * (px[i] - x[j]) - t * dx - np.sqrt(np.maximum(0, radius**2 - side**2))
        best = min(best, np.min(distance, where=distance >= -3 * _EPS, initial=np.inf))
    return max(0., best)


def _push(shapes, extras, count, spacing, axis, tick, cache, turned, direction=1):
    """Advance one edge towards its opposite, moving only its blockers.

    After the edge advances D, part i must move max(0, D - slack[i]).
    Contact after g mm transfers that demand to j with slack[i] + g.
    Shortest paths propagate the earliest demands, even through cycles.
    Stop at the first fixed obstacle or the opposite side of the group.
    """
    def limits(shape):
        b = shape.bounds
        ends = direction * b[axis], direction * b[axis+2]
        return min(ends), max(ends), b[1-axis], b[3-axis]

    bounds = [limits(g) for g in shapes]
    left = min(b[0] - r for b, r in zip(bounds[:count], extras))
    right = max(b[1] + r for b, r in zip(bounds[:count], extras))
    fixed = len(shapes) - count
    room = [right - b[1] - r for b, r in zip(bounds[:count], extras)] + [0.] * fixed
    slack = [b[0] - r - left for b, r in zip(bounds[:count], extras)] + [np.inf] * fixed
    advance = min(d + r for d, r in zip(slack, room))
    queue = [(d, i, -1) for i, d in enumerate(slack[:count])]
    heapq.heapify(queue)
    segments = {}

    def outline(i):
        if i not in segments:
            segments[i] = _segments(shapes[i], axis)
        return segments[i]

    while queue:
        tick()
        d, j, i = heapq.heappop(queue)
        if d >= advance:
            break
        if i < 0:
            # Settled part j. Queue potential contacts by a lower bound only.
            # Later propagation often makes distant pairs irrelevant.
            if d != slack[j]:
                continue
            a = bounds[j]
            for k, b in enumerate(bounds):
                gap = spacing + extras[j] + extras[k]
                if (slack[k] <= d or a[2] >= b[3] + gap - _EPS or b[2] >= a[3] + gap - _EPS
                        or b[1] + gap <= a[0]):
                    continue
                lower = d + max(0., b[0] - a[1] - gap)
                if lower < min(slack[k], advance):
                    heapq.heappush(queue, (lower, k, j))
            continue

        if d >= slack[j]:
            continue
        # Only one part can turn. A half-turn may preserve its bounds.
        key = axis, direction, i, j, bounds[i], bounds[j], i == turned, j == turned
        if key not in cache:
            gap = spacing + extras[i] + extras[j]
            # A verified seed can be just inside the validator tolerance.
            if gap > _EPS and shapes[i].dwithin(shapes[j], gap - _EPS):
                gap = shapes[i].distance(shapes[j])
            cache[key] = min(_contact(outline(i), outline(j), gap, -direction, tick),
                             _contact(outline(j), outline(i), gap, direction, tick))
        bound = slack[i] + cache[key]
        if bound < slack[j]:
            slack[j] = bound
            advance = min(advance, bound + room[j])
            heapq.heappush(queue, (bound, j, -1))
    return [direction * max(0., float(advance - d)) for d in slack[:count]]


def _shape(fp, p):
    return geo.place(fp.at(p.angle), p.angle, p.x, p.y)


def _turn(fp, p, shape, step):
    angle = (p.angle + 180) % 360
    if not outcome.allowed(fp, angle, step):
        return None
    a, b, c, d = shape.bounds
    turned = replace(p, angle=angle, x=a+c-p.x, y=b+d-p.y)
    if not fp.outlines and shape.equals(_shape(fp, turned)):
        return None
    return turned


@dataclass
class Progress:
    """Two directions per layout, starting with the two unturned pushes."""
    step: int = 0


def candidates(job, params, original, middle, check, tick, progress=None):
    """Each turn starts from the same layout. Never feed a local result back in."""
    progress = progress or Progress()
    fps = [job.footprints[p.part] for p in original]
    shapes = []
    for fp, p in zip(fps, original):
        tick()
        shapes.append(_shape(fp, p))
    extras = [fp.clearance for fp in fps] + list(job.obstacle_clearances)
    n = len(original)
    cache = {}
    tree = STRtree(shapes)
    for index in range(progress.step // 2, n + 1):
        k = index - 1 if index else None
        progress.step = max(progress.step, 2 * index)
        tick()
        poses = list(original)
        group = shapes + job.obstacles
        if k is not None:
            turned = _turn(fps[k], poses[k], shapes[k], params.rotation_step)
            if turned is None:
                continue
            poses[k] = turned
            tick()
            group[k] = _shape(fps[k], turned)
            # Only the turned outline changed. Reject definite conflicts
            # cheaply before running the full in-place check and host plan.
            if params.spacing > TOL:
                near = tree.query(group[k], predicate="dwithin", distance=params.spacing - TOL)
                if any(j != k and group[k].distance(shapes[j]) < params.spacing - TOL for j in near):
                    continue
            if not check(poses):
                continue
        # Opposite edges can engage different blockers on the second axis.
        # Both passes start from the same verified, uncompressed candidate.
        previous = None
        for offset, direction in enumerate((1, -1)):
            step = 2 * index + offset
            if step < progress.step:
                continue
            progress.step = step
            tick()
            dx = _push(group, extras, n, params.spacing, 0, tick, cache, k, direction)
            shifted = [replace(p, x=p.x + d) for p, d in zip(poses, dx)]
            columns = [_shape(fp, p) for fp, p in zip(fps, shifted)] + job.obstacles
            dy = _push(columns, extras, n, params.spacing, 1, tick, cache, k, direction)
            moved = [replace(p, y=p.y + d) for p, d in zip(shifted, dy)]
            tick()
            centered = middle(job, params, moved)
            if centered and centered[1] != previous:
                previous = centered[1]
                yield previous
            progress.step += 1
