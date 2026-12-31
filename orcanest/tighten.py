"""Spend only time left after the normal, fully checked result on fixed-count layouts."""

from __future__ import annotations

import logging
import math
import time
from copy import copy
from dataclasses import dataclass, replace

from shapely.geometry import Polygon
from shapely.ops import unary_union

from . import compact, geometry as geo, outcome
from .nesting import SAFETY, Cancelled
from .project3mf import Placement
from .validator import TOL

BAND = .1


@dataclass(frozen=True)
class Score:
    edge: float
    area: float
    offset: float

    def better(self, best, peak, floor):
        # Comparing just to the last winner would allow repeated 0.1 mm losses.
        if self.edge < max(floor, peak - BAND):
            return False
        if self.edge > best.edge + BAND:
            return True
        return (round(self.area, 6), round(self.offset, 6), -self.edge) < (
            round(best.area, 6), round(best.offset, 6), -best.edge)


def improves_original(edge, original):
    # Ignore floating point noise at the strict 0.1 mm threshold.
    return edge > original + BAND + 1e-9


def outer_edge(job, poses, report=None):
    """The display and incumbent comparison use the plate, even with limited nozzle reach."""
    if report is not None and job.bed.plate is job.bed.shape:
        return report.min_edge
    return measure(job, poses, report).edge if poses else math.inf


def measure(job, poses, report):
    """Net of each part's reserve. A nozzle reach boundary is not a plate edge."""
    plate = job.bed.plate
    use_report = report is not None and plate is job.bed.shape
    edge = report.min_edge if use_report else math.inf
    x0 = y0 = math.inf
    x1 = y1 = -math.inf
    for p in poses:
        fp = job.footprints[p.part]
        g = geo.place(fp.at(p.angle), p.angle, p.x, p.y)
        a, b, c, d = g.bounds
        r = fp.clearance
        x0, y0, x1, y1 = min(x0, a - r), min(y0, b - r), max(x1, c + r), max(y1, d + r)
        if not use_report:
            edge = min(edge, g.distance(plate.exterior) - r)
    a, b, c, d = plate.bounds
    return Score(edge, (x1 - x0) * (y1 - y0), math.hypot(x0 + x1 - a - c, y0 + y1 - b - d) / 2)


def bounds(job, count, start):
    """Area necessity ignores spacing and reserves. Density only sizes the first step."""
    required = count * sum(q * min((g.area for g in fp.outlines.values()), default=fp.exact.area)
                           for q, fp in zip(job.quantities, job.footprints))
    outer = Polygon(job.bed.plate.exterior)
    free = job.bed.shape.difference(unary_union(job.obstacles)) if job.obstacles else job.bed.shape
    low, high = start, min(job.bed.size) / 2 + TOL
    while high - low > .05:
        mid = (low + high) / 2
        if outer.buffer(-max(0, mid - TOL)).intersection(free).area < required:
            high = mid
        else:
            low = mid
    estimate = (min(job.bed.size) - math.sqrt(required / .75)) / 2
    return high, min(1., max(.2, (estimate - start) / 4))


def edge_limit(job, params):
    """Every individual footprint must fit in the inset plate's bounding box.

    Ignoring the rest of the parts, obstacles and cutouts only enlarges this
    box. For unrestricted rotation the convex hull must fit by area alone.
    """
    a, b, c, d = job.bed.plate.bounds
    width, height = c - a, d - b
    limit = math.inf
    for fp in job.footprints:
        angles = fp.angles
        if not angles and params.rotation_step:
            n = max(1, round(360 / params.rotation_step))
            angles = [i * 360 / n for i in range(n)]
        if angles:
            def room(angle):
                x, y, u, v = geo.place(fp.at(angle), angle, 0, 0).bounds
                return min(width - (u - x), height - (v - y)) / 2
            bound = max(map(room, angles))
        else:
            area = min(g.convex_hull.area for g in (fp.outlines.values() or [fp.exact]))
            bound = (width + height - math.hypot(width - height, 2 * math.sqrt(area))) / 4
        limit = min(limit, bound - fp.clearance)
    return limit


def exhausted(edge, limit, original=None):
    """Proof that nothing better can be delivered. ``original`` is the edge of a protected plate."""
    return edge >= limit or original is not None and not improves_original(limit, original)


def trial(parent, job, target, attempt, seconds):
    """One fixed-count query. No count history, solver cache or parameter writes."""
    solver = copy(parent)
    solver.shapes, solver.log, solver.on_log = {}, [], None
    solver._probing = True
    solver._margin_probe = True
    solver.deadline = min(parent.deadline, time.time() + seconds)
    plate = job.bed.plate
    if plate is job.bed.shape and not plate.interiors:
        solver.params = replace(parent.params, margin=target)
    else:
        # Retain the original margin against nozzle reach. Inset only the outer ring.
        inset = Polygon(plate.exterior).buffer(-(target - parent.params.margin))
        regions = geo.polygons(job.bed.shape.intersection(inset))
        # A narrow neck can split during erosion. Try individual components
        # and the original domain (which permits using both) in turn.
        if len(regions) == 1:
            solver.bed = regions[0]
        elif regions:
            solver.bed = (regions + [job.bed.shape])[attempt % (len(regions) + 1)]
    variant = getattr(parent, "_variant", 0)
    ways = solver.fillings if variant else solver.ways
    # Undo the count search's round offset on continuation.
    way = ways[(attempt - (solver.round if variant else 0)) % len(ways)]
    turn = (attempt // len(ways)) * way.turn % 360
    # With locked orientations, change the packing direction by rotating
    # the entire coordinate system. Undo it before any preview or validation.
    frame = 0 if way.turn else (variant % 4) * 90
    if frame:
        solver.bed = geo.place(solver.bed, frame, 0, 0)
        solver.obstacles = [geo.place(g, frame, 0, 0) for g in solver.obstacles]
    # Change the native search path without ever relaxing the user's gap.
    # Two different irrational increments distribute gap and inset samples
    # without cycling through a short table when rotations are locked.
    more = .06 * ((variant * (math.sqrt(2) - 1)) % 1)
    objective = solver.Objective.Knapsack if variant % 5 == 4 else solver.Objective.Feasibility
    n = solver.params.max_count
    instance = solver._builder(objective, solver._bed_shape(), way, n, turn=turn + frame, more=more)
    poses = []

    def found(solution):
        if solution.number_of_items() == n * solver.per_set:
            poses[:] = solver._items(solution, turn)
            # _items adds only the actual part turn. Rotate positions back.
            for _ in range(frame // 90):
                poses[:] = [replace(p, x=p.y, y=-p.x) for p in poses]
            return True
        return False

    solver._optimize(instance, seconds, found)
    return poses


def improve(result, solver, previous, middle, timings, notify):
    """Keep the result usable even if a later probe, validation or preview fails."""
    job, params = result.job, result.params
    if (not params.explicit_limit or job.kept or not result.report.ok or params.max_count <= 0
            or result.count != params.max_count * sum(job.quantities)
            or solver.cancel.is_set() or solver._remaining() < .05):
        return

    def active():
        return not solver.cancel.is_set() and solver._remaining() > 0

    def check(poses):
        if len(poses) == result.count and active():
            with timings.measure("validation"):
                return outcome.checked_report(job, params, poses)

    started = time.perf_counter()
    checked = timings.seconds.get("validation", 0.)
    try:
        report = check(result.placements)
        if not report or not active():
            return
        best = measure(job, result.placements, report)
        if not active():
            return
        floor = best.edge
        # Even after accepting a first improvement, a compact tie must never
        # move the user's qualified plate for a negligible gain.
        protected = result.source == "current"
        state = dict(previous or {})
        peak = max(floor, state.get("peak", floor))
        state.update(start=floor, edge=floor, peak=peak)
        result.search["tighten"] = state

        # A strong local improvement must not raise the targets of the native
        # search. Its next winner can still contain much more removable space.
        delivered = best
        global_poses = result.placements
        rectangular = (result.count > 1 and job.bed.shape.equals(job.bed.shape.envelope)
                       and job.bed.plate.equals(job.bed.plate.envelope))
        if rectangular and "global" in state:
            # The incumbent was checked above. Recheck the independent native
            # winner before trusting its cursor (including on a resumed Stop).
            saved = state["global"]
            try:
                poses = [Placement(*row) for row in saved["poses"]]
                saved_peak = float(saved["peak"])
                if not all(math.isfinite(v) for p in poses for v in (p.angle, p.x, p.y)):
                    poses = []
            except (KeyError, TypeError, ValueError):
                poses = []
            checked_global = check(poses)
            if not active():
                return
            score = measure(job, poses, checked_global) if checked_global else None
            if score and score.edge <= saved_peak <= min(score.edge + BAND + 1e-9, peak):
                best, global_poses, peak = score, poses, saved_peak
                floor = best.edge
            else:
                state.clear()
                peak = floor
                state.update(start=floor, edge=floor, peak=peak)

        def remember():
            if rectangular:
                state["global"] = dict(peak=peak, poses=[(p.angle, p.x, p.y, p.part) for p in global_poses])

        def publish():
            if notify:
                notify(result.placements, state["start"], delivered.edge)

        def consider(poses, local_tick=None):
            nonlocal best, peak, delivered, global_poses
            report = check(poses)
            if not report:
                return
            score = measure(job, poses, report)
            if not active():
                return
            local = local_tick is not None
            if local:
                local_tick()
            if not local:
                peak = max(peak, score.edge)
                state["peak"] = max(peak, delivered.edge)
            if protected and not improves_original(score.edge, state["start"]):
                return
            if not local and score.better(best, peak, floor):
                best, global_poses = score, poses
            # A global tie may still beat the delivered layout by more than
            # BAND. Keep the two decisions independent on compactable beds.
            if rectangular:
                if not score.better(delivered, state["peak"], delivered.edge):
                    return
            elif score is not best:
                return
            delivered = score
            result.placements, result.report, result.source = poses, report, "search"
            state["edge"] = score.edge
            state["peak"] = max(peak, score.edge)
            publish()

        publish()
        # An already full plate may need only a translation.
        if result.source != "search" and active() and "global" not in state:
            centered = middle(job, params, result.placements)
            if centered:
                consider(centered[1])
        if not active():
            return
        # Work with a private cursor. The native count solver and all user
        # settings stay untouched, including when cancellation interrupts a trial.
        solver = copy(solver)
        limit = edge_limit(job, params)
        if exhausted(best.edge, limit, state["start"] if protected else None):
            return
        local_budget = min(6., solver._remaining() * .05)
        turn_budget = local_budget * .25
        remember()

        # Two direct directions, then two directions per single-part turn.
        # Store the first unfinished direction and whether it timed out once.
        finish = 2 * (result.count + 1)

        def push():
            nonlocal local_budget, turn_budget
            if not rectangular or local_budget < .01 or not active():
                return
            step, retried = state.get("cursor", (0, False))
            if step >= finish or (step >= 2 and turn_budget <= 0):
                return
            progress = compact.Progress(step)
            start = time.perf_counter()
            end = start + min(2., local_budget, solver._remaining() * .1)
            turning = None

            def tick():
                nonlocal turning
                now = time.perf_counter()
                if progress.step >= 2:
                    if turning is None:
                        turning = now
                    if now - turning >= min(.4, turn_budget):
                        raise Cancelled
                if not active() or now >= end:
                    raise Cancelled

            state["pushes"] = state.get("pushes", 0) + 1
            state["cursor"] = (finish, False)
            try:
                for poses in compact.candidates(job, params, global_poses, middle, check, tick, progress):
                    tick()
                    consider(poses, tick)
                    # The generator advances on next(), even when validation
                    # returned early because Stop arrived inside the check.
                    if not active():
                        raise Cancelled
            except Cancelled:
                stalled = retried and progress.step == step
                if not active():
                    state["cursor"] = (progress.step, stalled)
                elif not stalled:
                    state["cursor"] = (progress.step, True)
            except Exception:
                local_budget = 0
                result.margin_failed = True
                logging.getLogger("orcanest.solver").exception("Skipping local compaction")
            finally:
                now = time.perf_counter()
                elapsed = now - start
                if turning is not None:
                    turn_budget -= now - turning
                local_budget -= elapsed
                state["push_seconds"] = state.get("push_seconds", 0.) + elapsed

        push()
        if not active():
            return
        high, initial = bounds(job, params.max_count, peak)
        step = state.get("step", initial)
        misses = state.get("misses", 0)
        variant = state.get("variant", 0)
        extended = variant or state.get("extended") or high - peak <= BAND
        while active() and solver._remaining() >= .05 and delivered.edge < limit:
            before = peak
            attempt = state.get("attempt", 0)
            if extended:
                # Keep the short successful sequence intact. Then sample both
                # sides of the solver's extra safety gap near the actual peak.
                variant += 1
                solver._variant = variant
                delta = .22 * ((variant * ((math.sqrt(5) - 1) / 2)) % 1) - SAFETY
                target = max(params.margin, min(limit, peak + delta))
                budget = 4. if variant <= 3 else 8.
                # Never give back the best delivered by the short sequence.
                floor = max(floor, best.edge)
            else:
                step = min(step, high - peak)
                target = peak + step
                if state.get("target") == target:
                    target += .0001
                budget = 2.
            state.update(attempt=attempt + 1, target=target, variant=variant)
            poses = trial(solver, job, target, attempt, min(budget, solver._remaining()))
            prior = best
            if poses and active():
                centered = middle(job, params, poses)
                if centered and centered[1] != poses:
                    consider(centered[1])
                # With an irregular edge or an obstacle, moving can cost margin.
                if peak < target or not solver.rect or (variant and (not centered or centered[1] == poses)):
                    consider(poses)
                remember()
            if rectangular:
                if best is not prior:
                    state.pop("cursor", None)
                    push()
                elif 2 <= state.get("cursor", (0,))[0] < finish:
                    # Resume optional turns only after a native miss. A direct
                    # push that timed out waits for Continue as before.
                    push()
            if variant:
                continue
            at_min = step <= BAND
            if peak > before + .01:
                step, misses, at_min = min(4., step * 1.7), 0, False
            else:
                misses += 1
                step = max(BAND, step / 2)
            extended = (misses >= 5 or high - peak <= BAND
                        or (at_min and (state.get("at_min", False) or not solver.ways[0].turn)))
            state.update(step=step, misses=misses, at_min=at_min, extended=extended)
    except Cancelled:
        pass
    except Exception:
        result.margin_failed = True
        logging.getLogger("orcanest.solver").exception("Keeping the last checked layout")
    finally:
        elapsed = time.perf_counter() - started
        result.solve_elapsed += elapsed
        timings.add("solve", elapsed - (timings.seconds.get("validation", 0.) - checked))
