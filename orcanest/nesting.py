"""Irregular nesting through PackingSolver.

The search asks the solver one question again and again: do exactly N copies,
or N sets, fit on this bed, with its real shape and its excluded areas?

1. Start in the middle of what the area allows, go up after a yes and halfway
   back after a no. That gives a good layout within a second.
2. Single parts only: short knapsack runs (as many copies as possible), which
   are good at many small parts.
3. Ask for one more, for twice as long after every no. From the second no on,
   also look for the shortest strip that holds N copies. That finds some
   layouts which the question about the bed misses, and uses holes in parts.

Where a limit ended the search, ``pull_together`` finds a small group for the
middle of the bed.

``check`` tests every better layout on the exact footprint before anyone sees
it, so solver tolerances can never leak into the output. The search itself goes
by the number that the solver reached. Otherwise a layout that loses a part to
the check would be asked for again and again.
"""

from __future__ import annotations

from .i18n import count_text, tr

import atexit
import threading
import time
from copy import deepcopy
from contextvars import copy_context
from functools import cache
from dataclasses import dataclass, field
from typing import Callable

from shapely.geometry import Polygon
from shapely.geometry.base import BaseGeometry

from . import geometry as geo
from ._compat import free_memory
from .project3mf import Placement

# Extra solver-side clearance (mm) so the exact-geometry validator never trips.
SAFETY = 0.02

# The longest that the solver may think about one question, in seconds. After
# Stop it runs out in the background.
LONGEST = 20.0

# The solver only gives memory back at the end of a run, and until then
# it takes up to this much more every second, in bytes.
_GROWTH = 10e6


# With ``give_up``, a question may take this much longer than it should, in
# seconds. Then the search goes on, while the solver runs out in the background.
# Only so many of its runs may be left over when the next question starts.
_PATIENCE = 1.0
_MOST_LEFT = 2
# Shared across requests, including stopped runs whose native call has not returned.
_SOLVER_SLOTS = threading.BoundedSemaphore(_MOST_LEFT + 1)


@cache
def _register_margin_cleanup():
    # Register after the native module loads, so this runs before its teardown.
    # Stop and window close must never wait for an uninterruptible native call.
    @atexit.register
    def drain():
        until = time.monotonic() + 8.5
        workers = [t for t in threading.enumerate() if hasattr(t, "_orcanest_margin_cancel")]
        for worker in workers:
            worker._orcanest_margin_cancel.set()
        for worker in workers:
            worker.join(max(0., until - time.monotonic()))


def native_available():
    if not _SOLVER_SLOTS.acquire(blocking=False):
        return False
    _SOLVER_SLOTS.release()
    return True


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
    explicit_limit: bool = True   # False for an empty field or a lower host capacity


@dataclass
class NestResult:
    placements: list[Placement]
    elapsed: float
    history: list[tuple[float, int]] = field(default_factory=list)
    log: list[str] = field(default_factory=list)
    area_sets: int = 0    # by area alone, ignoring max_count
    solver_count: int = 0       # parts in the solver's best layout, before the check
    search: dict = field(default_factory=dict)


ProgressFn = Callable[[int, float, str], None]
LayoutFn = Callable[[list[Placement]], None]
CheckFn = Callable[[list[Placement]], list[Placement]]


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

    @property
    def turn(self) -> int:
        """All parts can be turned by this angle and still have the same rotations."""
        allowed = [set(own) or {r[0] for r in self.rotations} for own in self.choice.angles]
        return next((t for t in (90, 180) if all({(a + t) % 360 for a in s} == s for s in allowed)), 0)


def _shape_with_holes(ir, poly: Polygon):
    outer = ir.build_shape(geo.ring_points(poly.exterior, ccw=True))
    holes = [ir.build_shape(geo.ring_points(h, ccw=True)) for h in poly.interiors]
    return ir.ShapeWithHoles(outer, holes)


def _discrete(step: float):
    n = max(1, int(round(360.0 / step)))
    return [(i * 360.0 / n, i * 360.0 / n, False) for i in range(n)]


def rotation_sets(step: float) -> list[tuple[str, list]]:
    """Rotations to try for parts without rotations of their own."""
    if step and step > 0:
        return [(f"{step:g}deg", _discrete(step))]
    return [("0/180", _discrete(180)), ("90deg", _discrete(90)), ("free", [(0.0, 360.0, False)])]


def ways(choices: list[Choice], rotations: list[tuple[str, list]]) -> list[Way]:
    """Every choice with every set of rotations, as far as any part is free to use them."""
    if all(choices[0].angles):
        return [Way(c.name, c, []) for c in choices]
    return [Way(" · ".join(filter(None, (name, c.name))), c, r) for name, r in rotations for c in choices]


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
                 on_log: Callable[[str], None] | None = None, check: CheckFn | None = None, give_up: bool = False,
                 incumbent: list[Placement] | None = None, search: dict | None = None):
        """``part`` may list several choices of shapes for the same parts. ``check`` returns what is valid of a layout.
        ``give_up`` goes on when the solver ignores its time, as it does with many obstacles."""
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
        choices, sets = sorted(part, key=self._set_area), rotation_sets(params.rotation_step)
        self.ways = ways(choices, sets[1:2] or sets)    # for the question about the bed, the last success first
        self.strips = ways(choices, sets[:2])
        self.fillings = ways(choices, sets)
        self.asked = deepcopy((search or {}).get("asked", {}))
        self.round = (search or {}).get("round", 0)
        for sequence in (self.ways, self.strips, self.fillings):
            offset = self.round % len(sequence)
            sequence[:] = sequence[offset:] + sequence[:offset]
        # Parts that lie askew in the project pack badly in steps of 90 degrees.
        # The solver gets them upright, if they may be turned by any angle.
        self.upright = [0.0 if own or len(sets) == 1 else geo.upright(g) for g, own in zip(choices[0].parts, choices[0].angles)]
        self.obstacles = obstacles or []
        self.on_progress = on_progress
        self.on_layout = on_layout
        self.on_log = on_log
        self.cancel = cancel or threading.Event()
        self.check = check or (lambda placements: placements)
        self.give_up = give_up
        self.left: list[threading.Event] = []   # one per run that was given up, set at its end
        self.best: list[Placement] = []         # of the solver, which steers the search
        self.checked: list[Placement] = list(incumbent or [])
        self.seed_count = len(self.checked)    # does not steer the independent search's self.best
        self._probing = False
        self._margin_probe = False
        self._reserved = False
        self.history: list[tuple[float, int]] = []
        self.log: list[str] = []
        self.t0 = time.time()
        self.deadline = self.t0 + params.time_limit
        x0, y0, x1, y1 = bed.bounds
        self.rect = abs(bed.area - (x1 - x0) * (y1 - y0)) < 1e-6 * bed.area
        self.shapes = {}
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

    @property
    def sets(self) -> int:
        return len(self.best) // self.per_set

    def _shape(self, part: BaseGeometry, turn: float) -> list:
        key = id(part), turn
        if key not in self.shapes:
            self.shapes[key] = [_shape_with_holes(self.ir, p) for p in geo.polygons(geo.place(part, turn, 0, 0))]
        return self.shapes[key]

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
            self.best, found = placements, len(placements)
            placements = self.check(placements)
            if len(placements) < found:
                self._note(tr(f"{count_text(found)} found, {len(placements)} of them pass the exact check ({how})",
                              f"找到 {found} 件，精确校验后保留 {len(placements)} 件 ({how})"))
            if len(placements) <= len(self.checked):
                return
            self.checked = placements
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

    def _builder(self, objective, bin_shape, way: Way, copies, aspect: float | None = None, turn: int = 0,
                 more: float = 0.0):
        """``aspect`` is the height / width of a box to keep small, away from the bed and its obstacles.
        The solver gets all parts turned by ``turn``, and ``_items`` needs to know that.
        ``more`` is added to the space between them."""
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
        for part, own, quantity, upright in zip(way.choice.parts, way.choice.angles, self.quantities, self.upright):
            items = [ir.ItemShape(s) for s in self._shape(part, turn + upright)]
            # In partial knapsack solutions avoid favouring tiny parts by count.
            profit = part.area if len(self.quantities) > 1 else 1.0
            b.add_item_type(items if len(items) > 1 else items[0],
                            allowed_rotations=[(a, a, False) for a in own] or way.rotations,
                            profit=profit, copies=int(copies * quantity))
        b.set_item_item_minimum_spacing(self.params.spacing + SAFETY + more)
        return b.build()

    def _crowded(self) -> bool:
        return sum(not ended.is_set() for ended in self.left) > _MOST_LEFT

    @property
    def needs_search(self):
        return len(self.checked) // self.per_set < self.upper

    def reserve(self, on_wait=None):
        """Wait outside a new UI search budget, retaining one slot for its first call."""
        if not _SOLVER_SLOTS.acquire(blocking=False):
            if on_wait:
                on_wait()
            while not _SOLVER_SLOTS.acquire(timeout=.05):
                if self.cancel.is_set():
                    raise Cancelled()
        self._reserved = True
        if self.cancel.is_set():
            self.release_reservation()
            raise Cancelled()

    def release_reservation(self):
        if self._reserved:
            self._reserved = False
            _SOLVER_SLOTS.release()

    def _optimize(self, instance, budget: float, on_solution):
        while self._crowded() and not self.cancel.is_set():
            if self._remaining() < .05:
                return
            time.sleep(.05)
        if self.cancel.is_set():
            raise Cancelled()
        # Native calls cannot always stop between solutions. Bound their total,
        # even when a new request starts while old calls are still running out.
        if self._reserved:
            self._reserved = False
        else:
            while not _SOLVER_SLOTS.acquire(timeout=.05):
                if self.cancel.is_set():
                    raise Cancelled()
                if self._remaining() < .05:
                    return
        if self.cancel.is_set() or self._remaining() < .05:
            _SOLVER_SLOTS.release()
            if self.cancel.is_set():
                raise Cancelled()
            return
        ir = self.ir
        try:
            p = ir.OptimizeParameters()
            # A run may use half of the free memory. That only shortens very long ones.
            p.time_limit = max(0.05, min(float(budget), self._remaining(), free_memory() / 2 / _GROWTH))
            p.verbosity_level = 0
            context = copy_context()    # the solver calls back from threads of its own
            publishing, finished, errors = threading.Lock(), threading.Event(), []
            over = threading.Event()    # given up, set under the lock
        except BaseException:
            _SOLVER_SLOTS.release()
            raise

        def cb(output):
            with publishing:
                if self.cancel.is_set() or over.is_set() or context.copy().run(on_solution, output.solution):
                    raise _Stop()

        def solve():
            try:
                ir.optimize(instance, p)
            except _Stop:
                pass
            except Exception as e:
                errors.append(e)
            finally:
                finished.set()
                _SOLVER_SLOTS.release()

        # The solver cannot be interrupted between two solutions. After Stop
        # it runs out in a thread of its own, and nothing it finds then counts.
        try:
            p.new_solution_callback = cb
            worker = threading.Thread(target=solve, name="OrcaNest solver", daemon=True)
            if self._margin_probe:
                _register_margin_cleanup()
                worker._orcanest_margin_cancel = self.cancel
            worker.start()
        except BaseException:
            _SOLVER_SLOTS.release()
            raise
        latest = min(self.deadline, time.time() + p.time_limit) + _PATIENCE if self.give_up else self.deadline + _PATIENCE
        if self._probing:
            latest = min(latest, self.deadline)
        while not finished.wait(.01 if self._margin_probe else .05):
            if self.cancel.is_set() or time.time() > latest:
                break
        if not finished.is_set():
            self.left.append(finished)
            with publishing:    # a layout on its way still counts, a later one does not
                over.set()
        if self.cancel.is_set():
            with publishing:    # a layout on its way still counts
                raise Cancelled()
        for e in errors:
            if not isinstance(e, RuntimeError):
                raise e
            self._note(f"solver error: {e}")    # solver-internal geometry failure: skip this config

    def _items(self, solution, turn: int = 0) -> list[Placement]:
        if solution.number_of_bins() == 0:
            return []
        return [Placement((float(it.angle) + turn + self.upright[int(it.item_type_id)]) % 360.0,
                          float(it.bl_corner.x), float(it.bl_corner.y), int(it.item_type_id))
                for it in solution.bin(0).items]

    # -------------------------------------------------------------- phases
    def _bed_shape(self):
        return self.ir.build_shape(geo.ring_points(self.bed.exterior, ccw=True))

    def knapsack(self, budget: float, way: Way):
        """As many copies as possible, for single parts."""
        self._note(tr(f"Knapsack {way.name} · Up to {count_text(self.upper)} ({budget:.1f}s)", f"背包求解 {way.name} · 最多 {self.upper} 件 ({budget:.1f}s)"))
        try:
            inst = self._builder(self.Objective.Knapsack, self._bed_shape(), way, self.upper,
                                 more=min(.002, self.round * 1e-4))
        except RuntimeError as e:
            self._note(f"instance error: {e}")
            return

        def on_sol(sol):
            n = sol.number_of_items()
            if n > len(self.best):
                self._improve(self._items(sol), f"knapsack {way.name}")
            return n >= self.upper

        self._optimize(inst, budget, on_sol)

    def bed_fits(self, n: int, way: Way, budget: float) -> bool:
        """Do exactly n copies or sets fit on the bed? The solver only answers a yes."""
        # The same question would get the same answer again, and the solver's
        # random numbers cannot be changed from here. Turned parts lead its
        # local search along another way to the same layouts. So does a
        # ten-thousandth of a millimetre more between them, which is only used
        # where the solver would not get more time than before.
        earlier = self.asked.setdefault((way.name, n), [])
        turn = len(earlier) * way.turn % 360
        more = 1e-4 * sum(t == turn and seconds >= .9 * budget for t, seconds in earlier)
        earlier.append((turn, budget))
        try:
            inst = self._builder(self.Objective.Feasibility, self._bed_shape(), way, n, turn=turn, more=more)
        except RuntimeError as e:
            self._note(f"instance error: {e}")
            return False

        def on_sol(sol):
            if sol.number_of_items() < n * self.per_set:
                return False
            self._improve(self._items(sol, turn), f"bed {way.name}")
            return True

        self._optimize(inst, budget, on_sol)
        return self.sets >= n

    def strip_fits(self, n: int, axis: str, way: Way, budget: float) -> bool:
        """Can the shortest strip that holds n copies be cut from the bed? For rectangular beds."""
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
            self._note(f"instance error: {e}")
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
        return self.sets >= n

    def pull_together(self, n: int, way: Way, budget: float) -> list[Placement]:
        """Exactly n copies in a small box with the proportions of the bed. The group still needs a place on it."""
        if self._crowded():
            return []       # not worth waiting for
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
            self._note(f"instance error: {e}")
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
            if self.checked:
                self.history.append((self._elapsed(), len(self.checked)))
                if self.on_layout:
                    self.on_layout(self.checked)
                if self.needs_search:
                    self._prefer_improvement()
            if self.needs_search:
                self._search()
        except Cancelled:
            self._note(tr("stopped by user", "用户已停止求解"))
        finally:
            self.release_reservation()
        return NestResult(self.checked, self._elapsed(), self.history, self.log, self.area_sets, len(self.best),
                          {"asked": self.asked, "round": self.round + 1})

    def _prefer_improvement(self):
        """Briefly try larger *freely rearranged* layouts, then keep the old independent path."""
        floor = self.seed_count // self.per_set
        if floor >= self.upper or self._remaining() <= .05:
            return
        deadline = self.deadline
        self.deadline = min(deadline, time.time() + min(2.0, .12 * self.params.time_limit))
        before = len(self.checked)
        self._probing = True
        try:
            # Alternate a larger jump and the adjacent count on continuation.
            targets = list(dict.fromkeys([min(self.upper, floor + max(2, (self.upper - floor) // 4)), floor + 1]))
            if self.round % 2:
                targets.reverse()
            for n in targets:
                self._on_bed(n, min(.5, max(.05, self._remaining() / len(targets))))
        finally:
            self.deadline = deadline
            self._probing = False
        if len(self.checked) == before:
            # A failed preference must not lock the search at N+1, nor let an
            # unvalidated solver score suppress the usual independent exploration.
            self.best = []

    def _try(self, n: int, where: str, way: Way, budget: float) -> bool:
        """Ask for n copies or sets, on the bed or in a strip along x or y."""
        budget = min(budget, self._remaining())
        if budget < .05:
            return False
        name = "bed" if where == "bed" else f"strip {where.upper()}"
        self._note(tr(f"Trying {count_text(n, sets=self.per_set > 1)} · {name} {way.name} ({budget:.1f}s)",
                      f"尝试 {count_text(n, sets=self.per_set > 1)} · {name} {way.name} ({budget:.1f}s)"))
        return self.bed_fits(n, way, budget) if where == "bed" else self.strip_fits(n, where, way, budget)

    def _on_bed(self, n: int, budget: float) -> bool:
        for i, way in enumerate(self.ways):
            if self._try(n, "bed", way, budget):
                self.ways.insert(0, self.ways.pop(i))
                return True
        return False

    def _filling_time(self, way: Way) -> float:
        """How long a knapsack run needs for nearly all that it is good for. 0 if there is not enough time."""
        limit, points = self.params.time_limit, max(map(geo.vertex_count, way.choice.parts))
        low, high, _ = way.rotations[0] if way.rotations else (0, 0, False)
        if low != high:
            return min(1.0, .35 * limit, self._remaining()) if points <= 50 else 0.0    # any angle
        # Nothing comes before the first layout, which takes seconds for many parts with many points.
        turns = len(way.rotations) or max(map(len, way.choice.angles))
        first = self.upper * points * turns / 14000
        if turns <= 2:
            seconds = min(max(.5, points / 50, 1.6 * first), .6 * limit, self._remaining())
        else:
            seconds = min(max(.8, points / 28, 1.6 * first), .35 * limit, max(3.5, limit / 12), self._remaining())
        return seconds if seconds > first else 0.0

    def _fill(self, way: Way):
        seconds = self._filling_time(way)
        if self.sets < self.upper and seconds > .05:
            self.knapsack(seconds, way)

    def _search(self):
        if not self.upper:
            return
        limit, kit = self.params.time_limit, self.per_set > 1
        points = max(geo.vertex_count(g) for way in self.ways for g in way.choice.parts)
        first = min(max(1.0, limit / 60, points / 80), LONGEST)

        # 1) from the middle, for no more than a third of a short search
        fillings = [] if kit else list(self.fillings)
        low, high, n = 0, self.upper + 1, max(1, int(self.upper * (.35 if kit else .55)))
        while high - low > max(1, .02 * self.upper) and self._elapsed() < .3 * limit:
            if self._on_bed(n, min(first, .3 * limit)):
                low = max(n, self.sets)
            else:
                high = n
            if fillings and self.upper > 100 and len(fillings) == len(self.fillings):
                self._fill(fillings.pop(0))     # with many parts, this is hard to beat
                low = max(low, self.sets)
                high = high if high > low else self.upper + 1
            step = (low + high) // 2 if high <= self.upper else low + (self.upper - low + 2) // 3
            n = min(high - 1, max(low + 1, step))

        # 2) as many as possible
        for way in fillings:
            self._fill(way)

        # 3) one more
        budget = first
        strips = [(axis, way) for way in self.strips for axis in "xy"] if self.rect else []
        while self.sets < self.upper and self._remaining() > .05:
            n, started = self.sets + 1, time.time()
            if self._on_bed(n, budget):
                # The next one is harder.
                budget = max(first, min(budget, 1.5 * (time.time() - started)))
                continue
            if strips and budget > first:
                axis, way = strips.pop(0)
                found = self._try(n, axis, way, budget)
                strips.insert(0 if found else len(strips), (axis, way))
                if found:
                    continue
            if budget == LONGEST and time.time() - started < .1 * budget:
                break       # the solver gives up at once, so there is nothing left to try
            budget = min(2 * budget, LONGEST)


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
