"""Irregular nesting through PackingSolver.

Single-copy strategy (all inside one time budget):

1. Knapsack (profit 1 per copy) on the real bed -> baseline count.
2. "Does N fit?" probes for N = best+1, best+2, ...: an open-dimension strip
   packing of exactly N copies (strip along X or Y, several sets of rotations).
   As soon as the strip length fits within the bed the probe stops early
   and N becomes the new best. Strip packing compacts far better than the
   knapsack mode for many identical parts.

Kits probe fixed multiples of the requested quantities on the bed and
in strips. Only complete sets are published.

Where a limit ended the search, ``pull_together`` finds a small group for the
middle of the bed.

Every layout returned is checked again by ``validator`` on the exact
footprint, so solver tolerances can never leak into the output.
"""

from __future__ import annotations

from .i18n import count_text, tr

import math
import threading
import time
from contextvars import copy_context
from dataclasses import dataclass, field
from typing import Callable

from shapely.geometry import Polygon
from shapely.geometry.base import BaseGeometry

from . import geometry as geo
from ._compat import free_memory
from .project3mf import Placement

# Extra solver-side clearance (mm) so the exact-geometry validator never trips.
SAFETY = 0.02

# The solver only gives memory back at the end of a run, and until then
# it takes up to this much more every second, in bytes.
_GROWTH = 10e6


class Cancelled(Exception):
    pass


class _Stop(Exception):
    pass


@dataclass
class NestParams:
    max_count: int = 60
    spacing: float = 2.0          # part to part, mm
    margin: float = 3.0           # part to bed edge, mm
    time_limit: float = 120.0     # seconds
    rotation_step: float = 0.0    # 0 = any angle allowed, else only multiples of this (deg)


@dataclass
class NestResult:
    placements: list[Placement]
    elapsed: float
    history: list[tuple[float, int]] = field(default_factory=list)
    log: list[str] = field(default_factory=list)
    area_sets: int = 0    # by area alone, ignoring max_count


ProgressFn = Callable[[int, float, str], None]
LayoutFn = Callable[[list[Placement]], None]


@dataclass(frozen=True)
class Choice:
    """A shape for every part, and the rotations that it covers.

    Parts without rotations of their own turn as ``rotation_step`` allows.
    """
    parts: tuple[BaseGeometry, ...]
    angles: tuple[tuple[int, ...], ...]

    @property
    def name(self) -> str:
        return "/".join(map(str, min(filter(None, self.angles), key=len, default=())))


@dataclass(frozen=True)
class Way:
    """One way to search: a choice of shapes, and rotations for the parts that are free to turn."""
    name: str
    choice: Choice
    rotations: list


def _shape_with_holes(ir, poly: Polygon):
    outer = ir.build_shape(geo.ring_points(poly.exterior, ccw=True))
    holes = [ir.build_shape(geo.ring_points(h, ccw=True)) for h in poly.interiors]
    return ir.ShapeWithHoles(outer, holes)


def _discrete(step: float):
    n = max(1, int(round(360.0 / step)))
    return [(i * 360.0 / n, i * 360.0 / n, False) for i in range(n)]


def rotation_sets(step: float) -> list[tuple[str, list]]:
    """Rotations to try for parts without rotations of their own, most effective first."""
    if step and step > 0:
        return [(f"{step:g}deg", _discrete(step))]
    return [("0/180", _discrete(180)), ("90deg", _discrete(90)),
            ("free", [(0.0, 360.0, False)]), ("15deg", _discrete(15))]


def ways(choices: list[Choice], step: float) -> list[Way]:
    """Every choice and every set of rotations at least once, most effective first."""
    if all(choices[0].angles):
        return [Way(c.name, c, []) for c in choices]
    free = rotation_sets(step)
    out = []
    for i in range(max(len(free), len(choices))):
        (name, rotations), choice = free[i % len(free)], choices[i % len(choices)]
        out.append(Way(" · ".join(filter(None, (name, choice.name))), choice, rotations))
    return out


def complete_sets(placements: list[Placement], quantities: tuple[int, ...]) -> list[Placement]:
    """Keep the largest complete subset, preserving solver order and poses."""
    if quantities == (1,):
        return placements
    counts = [0] * len(quantities)
    for p in placements:
        counts[p.part] += 1
    sets = min(c // q for c, q in zip(counts, quantities))
    remaining = [sets * q for q in quantities]
    out = []
    for p in placements:
        if remaining[p.part]:
            remaining[p.part] -= 1
            out.append(p)
    return out


class Nester:
    def __init__(self, part: BaseGeometry | tuple[BaseGeometry, ...] | list[Choice], bed: Polygon, params: NestParams,
                 obstacles: list[BaseGeometry] | None = None,
                 on_progress: ProgressFn | None = None,
                 cancel: threading.Event | None = None,
                 on_layout: LayoutFn | None = None, quantities: tuple[int, ...] = (1,),
                 on_log: Callable[[str], None] | None = None):
        """``part`` may list several choices of shapes for the same parts."""
        from ._compat import import_packingsolver
        ps = import_packingsolver()
        ir, Objective = ps.irregular, ps.Objective
        self.ir, self.Objective = ir, Objective
        self.bed, self.params = bed, params
        if not isinstance(part, list):
            parts = part if isinstance(part, tuple) else (part,)
            part = [Choice(parts, ((),) * len(parts))]
        if len(quantities) != len(part[0].parts) or not quantities or min(quantities) < 1:
            raise ValueError(tr("Specify a quantity for each object.", "每种零件需要指定每套用量"))
        self.quantities = quantities
        self.per_set = sum(quantities)
        self.ways = ways(sorted(part, key=self._set_area), params.rotation_step)
        self.obstacles = obstacles or []
        self.on_progress = on_progress
        self.on_layout = on_layout
        self.on_log = on_log
        self.cancel = cancel or threading.Event()
        self.best: list[Placement] = []
        self.history: list[tuple[float, int]] = []
        self.log: list[str] = []
        self.t0 = time.time()
        self.deadline = self.t0 + params.time_limit
        x0, y0, x1, y1 = bed.bounds
        self.rect = abs(bed.area - (x1 - x0) * (y1 - y0)) < 1e-6 * bed.area
        self.shapes = {id(g): [_shape_with_holes(ir, p) for p in geo.polygons(g)] for c in part for g in c.parts}
        self.area_sets = self._area_bound()
        self.upper = min(params.max_count, self.area_sets)

    # -------------------------------------------------------------- helpers
    def _set_area(self, choice: Choice) -> float:
        # Copies grown by half the spacing are pairwise disjoint.
        return sum(g.buffer(self.params.spacing / 2).area * q for g, q in zip(choice.parts, self.quantities))

    def _area_bound(self) -> int:
        # They also lie inside the bed grown by (spacing/2 - margin), which
        # gives a safe upper bound on the count.
        half = self.params.spacing / 2.0
        region = self.bed.buffer(half - self.params.margin, join_style="mitre")
        # Do not double-count overlapping keep-outs.
        for obstacle in self.obstacles:
            region = region.difference(obstacle)
        usable = region.area
        cell = min(self._set_area(way.choice) for way in self.ways)
        return max(0, int(usable // max(cell, 1e-9)))

    def _remaining(self) -> float:
        return self.deadline - time.time()

    def _elapsed(self) -> float:
        return time.time() - self.t0

    def _note(self, msg: str):
        line = f"{self._elapsed():6.1f}s {msg}"
        self.log.append(line)
        if self.on_log:
            self.on_log(line)

    def _improve(self, placements: list[Placement], how: str):
        placements = complete_sets(placements, self.quantities)
        if len(placements) > len(self.best):
            self.best = placements
            self.history.append((self._elapsed(), len(placements)))
            amount = count_text(len(placements))
            if self.per_set > 1:
                amount = f"{count_text(len(placements) // self.per_set, sets=True)} · {amount}"
            self._note(tr(f"Best so far · {amount} ({how})", f"当前最佳 {amount} ({how})"))
            if self.on_layout:
                try:
                    self.on_layout(placements)
                except Exception as exc:
                    self._note(f"preview error: {exc}")
            if self.on_progress:
                try:
                    self.on_progress(len(placements), self._elapsed(), how)
                except Exception:
                    pass

    def _builder(self, objective, bin_shape, way: Way, copies, aspect: float | None = None):
        """``aspect`` is the height / width of a box to keep small, away from the bed and its obstacles."""
        ir = self.ir
        b = ir.InstanceBuilder()
        b.set_objective(objective)
        if aspect:
            b.set_open_dimension_xy_aspect_ratio(aspect)
        bid = b.add_bin_type(bin_shape, item_bin_minimum_spacing=self.params.margin + SAFETY, copies=1)
        for ob in () if aspect else self.obstacles:
            for poly in geo.polygons(ob):
                did = b.add_defect(bid, 0, _shape_with_holes(self.ir, Polygon(poly.exterior)))
                b.set_item_defect_minimum_spacing(bid, did, self.params.spacing + SAFETY)
        for part, own, quantity in zip(way.choice.parts, way.choice.angles, self.quantities):
            items = [ir.ItemShape(s) for s in self.shapes[id(part)]]
            # In partial knapsack solutions avoid favouring tiny parts by count.
            profit = part.area if len(self.quantities) > 1 else 1.0
            b.add_item_type(items if len(items) > 1 else items[0],
                            allowed_rotations=[(a, a, False) for a in own] or way.rotations,
                            profit=profit, copies=int(copies * quantity))
        b.set_item_item_minimum_spacing(self.params.spacing + SAFETY)
        return b.build()

    def _optimize(self, instance, budget: float, on_solution):
        if self.cancel.is_set():
            raise Cancelled()
        ir = self.ir
        p = ir.OptimizeParameters()
        # A run may use half of the free memory. That only shortens very long ones.
        p.time_limit = max(0.05, min(float(budget), self._remaining(), free_memory() / 2 / _GROWTH))
        p.verbosity_level = 0

        context = copy_context()    # the solver calls back from threads of its own
        publishing, finished, errors = threading.Lock(), threading.Event(), []

        def cb(output):
            with publishing:
                if self.cancel.is_set() or context.copy().run(on_solution, output.solution):
                    raise _Stop()

        def solve():
            try:
                ir.optimize(instance, p)
            except _Stop:
                pass
            except Exception as e:
                errors.append(e)
            finished.set()

        # The solver cannot be interrupted between two solutions. After Stop
        # it runs out in a thread of its own, and nothing it finds then counts.
        p.new_solution_callback = cb
        threading.Thread(target=solve, name="OrcaNest solver", daemon=True).start()
        while not finished.wait(.05):
            if self.cancel.is_set():
                break
        if self.cancel.is_set():
            with publishing:    # a layout on its way still counts
                raise Cancelled()
        for e in errors:
            if not isinstance(e, RuntimeError):
                raise e
            self._note(f"solver error: {str(e)[-120:]}")    # solver-internal geometry failure: skip this config

    @staticmethod
    def _items(solution) -> list[Placement]:
        if solution.number_of_bins() == 0:
            return []
        return [Placement(float(it.angle) % 360.0, float(it.bl_corner.x), float(it.bl_corner.y), int(it.item_type_id))
                for it in solution.bin(0).items]

    # -------------------------------------------------------------- phases
    def knapsack(self, budget: float, way: Way, sets: int | None = None):
        sets = sets or self.upper
        if self.per_set == 1:
            self._note(tr(f"Knapsack {way.name} · Up to {count_text(sets)} ({budget:.1f}s)", f"背包求解 {way.name} · 最多 {sets} 件 ({budget:.1f}s)"))
        ir = self.ir
        try:
            inst = self._builder(self.Objective.Knapsack,
                                 ir.build_shape(geo.ring_points(self.bed.exterior, ccw=True)),
                                 way, sets)
        except RuntimeError as e:
            self._note(f"instance error: {str(e)[-120:]}")
            return

        def on_sol(sol):
            n = sol.number_of_items()
            if n > len(self.best):
                self._improve(self._items(sol), f"knapsack {way.name}")
            return n >= sets * self.per_set

        self._optimize(inst, budget, on_sol)

    def strip_fits(self, n: int, axis: str, way: Way, budget: float) -> bool:
        """Try to pack exactly n copies into the bed via open-dimension strip packing."""
        ir = self.ir
        x0, y0, x1, y1 = self.bed.bounds
        m = self.params.margin
        if axis == "x":
            length = max(4 * (x1 - x0), 1000.0)
            bin_shape = ir.build_rectangle(x0, x0 + length, y0, y1)
            obj, limit = self.Objective.OpenDimensionX, x1 - m
        else:
            length = max(4 * (y1 - y0), 1000.0)
            bin_shape = ir.build_rectangle(x0, x1, y0, y0 + length)
            obj, limit = self.Objective.OpenDimensionY, y1 - m
        try:
            inst = self._builder(obj, bin_shape, way, n)
        except RuntimeError as e:
            self._note(f"instance error: {str(e)[-120:]}")
            return False

        def on_sol(sol):
            if sol.number_of_items() < n * self.per_set:
                return False
            ext = sol.x_max() if axis == "x" else sol.y_max()
            if ext <= limit - 1e-6:
                # Publish before unwinding the optimizer, even if Stop follows immediately.
                self._improve(self._items(sol), f"strip {axis.upper()} {way.name}")
                return True
            return False

        self._optimize(inst, budget, on_sol)
        return len(self.best) >= n * self.per_set

    def pull_together(self, n: int, way: Way, budget: float) -> list[Placement]:
        """Exactly n copies in a small box with the proportions of the bed. The group still needs a place on it."""
        self._note(tr(f"Pulling the parts together · {way.name} ({budget:.1f}s)", f"收拢零件 · {way.name} ({budget:.1f}s)"))
        x0, y0, x1, y1 = self.bed.bounds
        side = 4 * max(x1 - x0, y1 - y0)
        best = []

        def on_sol(sol):
            if sol.number_of_items() == n * self.per_set:
                best[:] = self._items(sol)

        try:
            self._optimize(self._builder(self.Objective.OpenDimensionXY, self.ir.build_rectangle(0, side, 0, side),
                                         way, n, aspect=(y1 - y0) / (x1 - x0)), budget, on_sol)
        except RuntimeError as e:
            self._note(f"instance error: {str(e)[-120:]}")
        except Cancelled:
            pass    # the smallest group so far will do
        return best

    def run(self) -> NestResult:
        """Search until the time limit; Stop (cancel) keeps the best layout so far."""
        bound = count_text(self.upper, sets=self.per_set > 1)
        if self.upper < self.area_sets:
            self._note(tr(f"Limit · {bound}", f"数量上限 {bound}"))
        else:
            self._note(tr(f"Area upper bound · {bound}", f"面积估算上限 {bound}"))
        try:
            self._search()
        except Cancelled:
            self._note(tr("stopped by user", "用户已停止求解"))
        return NestResult(self.best, self._elapsed(), self.history, self.log, self.area_sets)

    def _search_sets(self):
        """Probe exact bills of materials, retaining only complete sets.

        Find a small feasible layout first, then bracket the best known count.
        A timed-out probe isn't proof of infeasibility. Retry with other
        rotation sets and strip directions within the shared time budget.
        """
        if not self.upper:
            return
        configs = [(axis, way) for way in self.ways for axis in (("bed", "x", "y") if self.rect else ("bed",))]
        for idx, (axis, way) in enumerate(configs):
            high = self.upper
            while len(self.best) // self.per_set < high and self._remaining() > 0.05:
                if self.cancel.is_set():
                    raise Cancelled()
                low = len(self.best) // self.per_set
                n = 1 if low == 0 else (low + high + 1) // 2
                budget = min(self._remaining(), max(0.5, self._remaining() / (len(configs) - idx + 1)))
                self._note(tr(f"Trying {count_text(n, sets=True)} · {axis} {way.name} ({budget:.1f}s)", f"尝试 {n} 套 · {axis} {way.name} ({budget:.1f}s)"))
                if axis == "bed":
                    self.knapsack(budget, way, n)
                else:
                    self.strip_fits(n, axis, way, budget)
                if len(self.best) < n * self.per_set:
                    high = n - 1
            if len(self.best) >= self.upper * self.per_set or self._remaining() <= 0.05:
                break

    def _search(self):
        if self.per_set > 1:
            return self._search_sets()
        if not self.upper:
            return
        T = self.params.time_limit

        # 1) knapsack baseline on the real bed shape
        self.knapsack(min(max(3.0, 0.12 * T), 20.0), self.ways[0])

        # 2) "does N fit" probes with strip packing (rectangular beds)
        if self.rect:
            configs = [(axis, way) for way in self.ways for axis in ("x", "y")]
            while len(self.best) < self.upper and self._remaining() > 1.0:
                n = len(self.best) + 1
                ok = False
                for i, (axis, way) in enumerate(configs):
                    rem = self._remaining()
                    if rem <= 1.0:
                        break
                    # leave room for the remaining configs of this probe
                    budget = max(2.0, min(rem, rem / (len(configs) - i) * 1.5, 0.35 * T))
                    self._note(f"probe N={n} strip {axis.upper()} {way.name} ({budget:.0f}s)")
                    if self.strip_fits(n, axis, way, budget):
                        ok = True
                        # put the winning config first for the next, larger N
                        configs.insert(0, configs.pop(i))
                        break
                if not ok:
                    break

        # 3) leftover time: knapsack with other rotation sets may still beat it
        for way in self.ways[1:]:
            if self._remaining() < 3.0 or len(self.best) >= self.upper:
                break
            self.knapsack(min(self._remaining(), 0.15 * T), way)


def nest(part: BaseGeometry, bed: Polygon, params: NestParams,
         obstacles: list[BaseGeometry] | None = None,
         on_progress: ProgressFn | None = None,
         cancel: threading.Event | None = None,
         on_layout: LayoutFn | None = None) -> NestResult:
    """Pack as many copies of ``part`` (local frame) as possible on ``bed``.

    Returns world placements (rotation about the part's local origin, then
    translation). ``obstacles`` are world footprints that must be avoided.
    """
    return Nester(part, bed, params, obstacles, on_progress, cancel, on_layout).run()
