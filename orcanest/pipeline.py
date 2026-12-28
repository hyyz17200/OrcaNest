"""End-to-end job: 3MF -> footprint -> nest -> validate -> nested 3MF."""

from __future__ import annotations

from .i18n import tr

import itertools
import threading
import time
from dataclasses import dataclass, field, replace
from functools import reduce
from typing import Callable

import numpy as np
import shapely
from shapely import shortest_line
from shapely.affinity import affine_transform, translate
from shapely.geometry import Point, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import nearest_points

from . import geometry as geo
from . import clearance, validator
from . import outcome, tighten
from .nesting import SAFETY, Choice, LayoutFn, NestParams, Nester
from .project3mf import Bed, Placement, Scene, has_support, nested_path
from .settings import truthy
from .supports import Outline, Pose
from .timing import Timings

DEFAULT_BED = (256.0, 256.0)  # Bambu Lab A1, used only if the 3MF has no printer config


# With hundreds of obstacles the solver finds nothing in its time. From this many kept parts on,
# those that lie close together become one.
_MANY = 50


@dataclass
class Job:
    project: Scene
    ids: tuple[str, ...]
    quantities: tuple[int, ...]
    footprints: tuple[geo.Footprint, ...]
    bed: Bed
    obstacles: list[BaseGeometry] = field(default_factory=list)          # exact, for validation
    solver_obstacles: list[BaseGeometry] = field(default_factory=list)   # simplified supersets
    obstacle_clearances: tuple[float, ...] = ()
    fixed_models: dict[int, BaseGeometry] = field(default_factory=dict)  # obstacles that include support
    kept: int = 0       # retained printable layout objects (instances), never inferred mesh body counts
    fixed_clipped: bool = False

    @property
    def footprint(self):
        return self.footprints[0]

    @property
    def fixed_start(self):
        return len(self.bed.exclude) + int(any(o is self.bed.prime_tower for o in self.obstacles))


@dataclass
class JobResult:
    job: Job
    params: NestParams
    placements: list[Placement]
    report: validator.Report
    solver_count: int
    elapsed: float
    history: list[tuple[float, int]]
    log: list[str] = field(default_factory=list)
    area_sets: int = 0
    baseline: outcome.Baseline | None = None
    search: dict = field(default_factory=dict)
    source: str = "search"
    solve_elapsed: float = 0.0
    timings: dict = field(default_factory=dict)
    margin_failed: bool = False

    @property
    def count(self) -> int:
        return len(self.placements)

    @property
    def outer_edge(self) -> float:
        return tighten.outer_edge(self.job, self.placements, self.report)

    @property
    def sets(self) -> int:
        return self.count // sum(self.job.quantities)


def list_objects(project: Scene) -> list[dict]:
    out = []
    for oid, o in project.objects.items():
        out.append({"id": oid, "name": o.name, "instances": o.instance_count,
                    "parts": sum(1 for c in o.components
                                 if o.parts.get(c.objectid, "normal_part") == "normal_part")})
    return out


def project_warnings(project: Scene) -> list[str]:
    out = []
    if str(project.project_settings.get("print_sequence", "")).lower() == "by object":
        out.append(tr("This project prints by object, which needs extra room for the toolhead. Switch to by layer, or increase the spacing.",
                      "工程设为逐件打印，喷头需要更大间隙。请改为逐层打印，或加大间距"))
    elif truthy(project.project_settings.get("spiral_mode")):
        out.append(tr("In spiral vase mode, Orca prints only one part per plate. To print more, switch to by object and increase the spacing.",
                      "旋转花瓶模式下，Orca 一盘只打印一件。要打印多件，请改为逐件打印并加大间距"))
    if not getattr(project, "object_settings", None):     # The plugin sees supports and can keep room for brims.
        if has_support(project.project_settings):
            out.append(tr("The command line version does not see supports. Increase spacing, or use the plugin.",
                          "命令行版不识别支撑。请加大间距，或改用插件。"))
        if project.project_settings.get("brim_type") not in (None, "no_brim", ""):
            out.append(tr("No room is kept for brims. Orca joins or trims brims that meet.",
                          "排版不为 Brim 留位置，相遇的 Brim 由 Orca 合并或裁剪。"))
    if project.bed() is None:
        out.append(tr("No bed config in the 3MF. Using the current printer or default bed size.", "3MF 内没有打印机热床配置，使用当前打印机或默认热床尺寸。"))
    return out


def resolve_bed(project: Scene, bed: Bed | None = None,
                bed_size: tuple[float, float] | None = None) -> tuple[Bed, str]:
    """Bed priority: explicit size override > given bed (current printer) > 3MF > default.

    The prime tower position is per project, so it is taken from the 3MF
    whenever the 3MF defines one.
    """
    proj = project.bed()
    tower = proj.prime_tower if proj is not None else None
    if bed_size:
        return Bed(box(0, 0, *bed_size), [], tower), "manual"
    if bed is not None:
        return replace(bed, exclude=list(bed.exclude), prime_tower=tower or bed.prime_tower), "printer"
    if proj is not None:
        return proj, "project"
    return Bed(box(0, 0, *DEFAULT_BED)), "default"


class SharedOutlines:
    """Projected outlines, for every window as long as Orca runs. Copies that differ by a turn around Z share one.

    ``pose`` is what decides on the outline of a mesh: the X and Y rows of its matrix, as one complex
    number for each axis of the part. A turn around Z then is a factor of length 1.
    """
    LIMIT = 200
    TOLERANCE = 1e-8    # of the size of a pose. Matrices from a 3MF carry noise of about 1e-9.

    def __init__(self):
        self._known = []    # mesh, pose, outline and when it was last used, the oldest first
        self._clock = itertools.count()
        self._lock = threading.Lock()
        self._projecting = threading.Lock()

    def get(self, mesh: str, pose: np.ndarray, project: Callable[[np.ndarray], BaseGeometry]) -> tuple[BaseGeometry, complex]:
        """An outline and the turn that it still needs. ``project`` makes a missing one."""
        if found := self._find(mesh, pose):
            return found
        # The search and the preview often miss the same outline at the same time. Only one of them works it out.
        with self._projecting:
            if found := self._find(mesh, pose):
                return found
            # Take the turn out with the first axis that is not close to upright.
            size = np.abs(pose)
            lead = pose[np.argmax(size >= .1 * size.max())]
            plain = pose * (lead / abs(lead)).conjugate()
            outline = project(plain)
            with self._lock:
                self._known.append([mesh, plain, outline, next(self._clock)])
                if len(self._known) > self.LIMIT:
                    del self._known[min(range(len(self._known)), key=lambda k: self._known[k][3])]
            # Not the turn from above. Its last bit may differ, and a restored result would no longer match.
            return outline, self._turn(plain, pose)

    @staticmethod
    def _turn(plain, pose):
        """The turn that fits best, so no axis has to be chosen here."""
        fit = np.vdot(plain, pose)
        return fit / abs(fit) if fit else 1

    def _find(self, mesh, pose):
        with self._lock:
            # The oldest match, so that a pose always gets the same outline.
            for known in self._known:
                other, plain, outline, _ = known
                if other == mesh:
                    turn = self._turn(plain, pose)
                    if np.all(np.abs(pose - turn * plain) <= self.TOLERANCE * np.abs(plain).max()):
                        known[3] = next(self._clock)
                        return outline, turn
        return None


class Projections:
    """One immutable scene per window. Reuse projections for moved and turned copies."""
    def __init__(self, project: Scene, shared: SharedOutlines | None = None):
        self.project = project
        self.shared = SharedOutlines() if shared is None else shared
        # Orca enlarges every instance about its origin to make up for shrinkage.
        self.scale = 100 / project.shrinkage[0]
        self.cache = {}
        self._meshes = {}
        self._world = {}

    def local(self, oid, i):
        transform = self.project.objects[oid].items[i].transform
        if oid not in self._meshes:
            self._meshes[oid] = self.project.mesh_key(oid)
        key = (self._meshes[oid], transform[:2, :3].tobytes())
        if key not in self.cache:
            pose = (transform[0, :3] + 1j * transform[1, :3]) * self.scale
            outline, turn = self.shared.get(self._meshes[oid], pose, lambda plain: self._project(oid, plain))
            if turn != 1:
                outline = affine_transform(outline, (turn.real, -turn.imag, turn.imag, turn.real, 0, 0))
            self.cache.setdefault(key, outline)     # the preview tells outlines apart by identity
        return self.cache[key]

    def _project(self, oid, pose):
        matrix = np.eye(4)      # heights do not matter here
        matrix[:2, :3] = pose.real, pose.imag
        return geo.mesh_footprint(*self.project.placed_mesh(oid, matrix))

    def world(self, oid, i):
        key = (oid, i)
        if key not in self._world:
            xy = self.project.objects[oid].items[i].transform[:2, 3]
            self._world[key] = geo.place(self.local(oid, i), 0, *xy)
        return self._world[key]


def bed_obstacles(bed: Bed, avoid_prime_tower: bool) -> list[BaseGeometry]:
    obstacles = list(bed.exclude)
    if avoid_prime_tower and bed.prime_tower is not None:
        obstacles.append(bed.prime_tower)
    return obstacles


def prepare(project: Scene, object_id: str | dict[str, int], bed_size: tuple[float, float] | None = None,
            bed: Bed | None = None, avoid_prime_tower: bool = True,
            projections: Projections | None = None, clearances: dict[str, float] | None = None,
            angles: dict[str, tuple[int, ...]] | None = None, outlines: dict[Pose, Outline] | None = None,
            keep: bool = False) -> Job:
    """``angles`` restricts an object's rotations. ``outlines`` holds its support for each of them,
    and for every fixed instance. With ``keep`` all instances are fixed, and the job only adds to them."""
    recipe = {object_id: 1} if isinstance(object_id, str) else object_id
    if not recipe or any(type(q) is not int or q < 1 for q in recipe.values()):
        raise ValueError(tr("Use positive whole numbers for all quantities.", "请为参与排版的零件设置正整数用量"))
    projections = projections or Projections(project)
    extras = clearance.parse({} if clearances is None else clearances, project.objects)
    angles, outlines = angles or {}, outlines or {}
    exact = [projections.local(oid, 0) for oid in recipe]
    # A smaller component can fit inside a larger one's holes.
    min_area = min(g.area for g in exact)
    footprints = []
    for oid, g in zip(recipe, exact):
        own, turned = angles.get(oid, ()), {}
        if any(Pose(oid, 0, a) in outlines for a in own):
            turned = {a: geo.place(outlines[Pose(oid, 0, a)].shape, -a, 0, 0) for a in own
                      if not outlines[Pose(oid, 0, a)].clipped}
            own = tuple(turned)
            if not own:
                raise ValueError(tr(f"{project.objects[oid].name} does not fit on the bed with its support.",
                                    f"「{project.objects[oid].name}」连同支撑放不进热床"))
        footprints.append(geo.simplify_footprint(g, min_area, clearance=extras.get(oid, 0.0),
                                                 angles=own, outlines=turned))
        footprints[-1].narrower = geo.narrower(footprints[-1], min_area) if turned else ()
    bed, _ = resolve_bed(project, bed, bed_size)
    obstacles = bed_obstacles(bed, avoid_prime_tower)
    first_fixed = len(obstacles)
    obstacle_clearances = [0.0] * first_fixed
    fixed_models = {}
    for oid, o in project.objects.items():
        if oid in recipe and not keep:
            continue
        for i, item in enumerate(o.items):
            if item.printable:
                f = model = projections.world(oid, i)
                if outline := outlines.get(Pose(oid, i)):
                    f = geo.place(outline.shape, 0, *item.transform[:2, 3])
                extra = extras.get(oid, 0.0)
                if f.distance(bed.plate) <= extra:
                    if f is not model:
                        fixed_models[len(obstacles)] = model
                    obstacles.append(f)
                    obstacle_clearances.append(extra)
    if bed.shared is not None and not all(map(bed.shape.contains, obstacles[first_fixed:])):
        bed = replace(bed, shape=bed.shared, shared=None)       # they need another nozzle, and Orca takes one for all
    # Holes in obstacles are never used (filled), and the outline is simplified
    # conservatively so the solver stays fast; validation uses the exact shapes.
    grown = [geo.reserved(o, r) for o, r in zip(obstacles, obstacle_clearances)]
    if keep and len(grown) > _MANY:
        # Half of the largest disc inside a new part, because more would also round off corners that are of use.
        # This closes a few gaps that a thin handle could have used.
        grown = geo.join_close(grown, min(geo.inner_radius(fp.solver) for fp in footprints) / 2, min_area)
    solver_obs = [geo.conservative_simplify(geo.drop_useless_holes(o, float("inf")), max_vertices=60) for o in grown]
    return Job(project, tuple(recipe), tuple(recipe.values()), tuple(footprints), bed, obstacles, solver_obs,
               tuple(obstacle_clearances), fixed_models,
               sum(item.printable for o in project.objects.values() for item in o.items) if keep else 0,
               any(outline.clipped for pose, outline in outlines.items() if keep or pose.oid not in recipe))


def _choices(footprints) -> list[Choice]:
    """What the solver may work with: all rotations, or fewer of them where that saves space."""
    steps = max(len(fp.narrower) for fp in footprints)
    picks = [footprints] + [[fp.narrower[min(k, len(fp.narrower) - 1)] if fp.narrower else fp for fp in footprints]
                            for k in range(steps)]
    return [Choice(tuple(fp.solver for fp in pick), tuple(fp.angles for fp in pick)) for pick in picks]


def _middle(job: Job, params: NestParams, placements: list[Placement]) -> tuple[float, list[Placement]] | None:
    """The group as near to the middle of the bed as it can go in one piece, and the share of the bed that it spans."""
    hulls, points = {}, []
    for p in placements:
        fp = job.footprints[p.part]
        key = p.part, round(p.angle) % 360 if fp.outlines else 0
        if key not in hulls:
            hulls[key] = geo.reserved(fp.at(p.angle).convex_hull, fp.clearance)
        points.append(shapely.get_coordinates(geo.place(hulls[key], p.angle, p.x, p.y)))
    hull = shapely.multipoints(np.concatenate(points)).convex_hull
    corners = shapely.get_coordinates(hull)
    # All moves that keep every corner on the bed and the group off the obstacles.
    inner = job.bed.shape.buffer(-params.margin - SAFETY, join_style="mitre")
    room = reduce(shapely.intersection, (translate(inner, -x, -y) for x, y in corners))
    # Kept parts can be many. Their simplified outlines are enough here, and include the extra room.
    obstacles = [(o, 0.0) for o in job.solver_obstacles] if job.kept else zip(job.obstacles, job.obstacle_clearances)
    for obstacle, extra in obstacles:
        keep = shapely.get_coordinates(geo.reserved(obstacle.convex_hull, params.spacing + extra + SAFETY))
        room = room.difference(shapely.multipoints((keep[:, None] - corners).reshape(-1, 2)).convex_hull)
    if room.is_empty:
        return None
    (x0, y0, x1, y1), (a0, b0, a1, b1) = hull.bounds, job.bed.plate.bounds
    move = nearest_points(room, Point((a0 + a1 - x0 - x1) / 2, (b0 + b1 - y0 - y1) / 2))[0]
    return (max((x1 - x0) / (a1 - a0), (y1 - y0) / (b1 - b0)),
            [replace(p, x=p.x + move.x, y=p.y + move.y) for p in placements])


def _gap_to_kept(job: Job, placements: list[Placement]) -> float:
    """The smallest net distance between added and kept parts."""
    kept, extras = job.obstacles[job.fixed_start:], job.obstacle_clearances[job.fixed_start:]
    tree, gap = shapely.STRtree(kept), float("inf")
    for p in placements:
        fp = job.footprints[p.part]
        shape, near = geo.place(fp.at(p.angle), p.angle, p.x, p.y), range(len(kept))
        if gap < float("inf"):
            near = tree.query(shape, predicate="dwithin", distance=gap + fp.clearance + max(extras))
        gap = min([gap, *(shape.distance(kept[k]) - fp.clearance - extras[k] for k in near)])
    return gap


def run(job: Job, params: NestParams,
        on_progress: Callable[[int, float, str], None] | None = None,
        cancel: threading.Event | None = None,
        on_layout: LayoutFn | None = None,
        on_log: Callable[[str], None] | None = None, *, incumbent: list[Placement] | None = None,
        search: dict | None = None, baseline: outcome.Baseline | None = None, proposal: JobResult | None = None,
        timings: Timings | None = None, on_ready=None, wait_for_solver=False, on_phase=None, on_margin=None) -> JobResult:
    t0 = time.time()
    timings = timings or Timings()
    rules = outcome.rules(job)

    def valid(placements):
        with timings.measure("validation"):
            return validator.legalize(job.footprints, placements, job.bed.shape, params.spacing, params.margin,
                                      job.obstacles, job.quantities, **rules)

    with timings.measure("validation"):
        current = outcome.assess(job, params)
        baseline = baseline or current
        seed, source = (current.placements, "current") if current.valid and not job.kept else ([], "search")
        continuing = (search or {}).get("tighten") if params.explicit_limit and not job.kept else None
        if incumbent and len(incumbent) > len(seed) and outcome.verified(job, params, incumbent):
            seed, source = incumbent, "previous"
        elif (params.explicit_limit and not job.kept and incumbent and current.valid
              and len(incumbent) == len(seed) == params.max_count * sum(job.quantities)
              and (proposal is None or (replace(proposal.params, time_limit=params.time_limit) == params
                                        and outcome.same_geometry(proposal.job, job)))):
            # Discard clears search history. A prior preview must stand on its
            # own under today's rules, including the original plate's margin.
            checked = outcome.checked_report(job, params, incumbent)
            if checked and tighten.improves_original(tighten.outer_edge(job, incumbent, checked),
                                                     tighten.outer_edge(job, seed)):
                seed, source = incumbent, "previous"
    seed = list(seed)
    checked_before = timings.seconds.get("validation", 0.0)

    def publish(placements):
        if "first_valid" not in timings.milestones:
            timings.mark("first_valid")
        if not hasattr(publish, "count") or len(placements) > publish.count:
            timings.mark("best_valid")
            publish.count = len(placements)
        if on_layout:
            on_layout(placements)

    with timings.measure("solver_setup"):
        nester = Nester(_choices(job.footprints), job.bed.shape, params, job.solver_obstacles, on_progress, cancel, publish,
                        job.quantities, on_log, lambda placements: valid(placements)[0], give_up=bool(job.kept),
                        incumbent=seed, search=search)
    try:
        # A full plate goes straight to the margin search, unless its bound already rules out a gain.
        waits = wait_for_solver and nester.needs_search
        if (wait_for_solver and params.explicit_limit and not job.kept
                and len(seed) == params.max_count * nester.per_set > 0):
            edge = tighten.outer_edge(job, seed)
            waits = not tighten.exhausted(edge, tighten.edge_limit(job, params), edge if source == "current" else None)
        if waits:
            with timings.measure("wait"):
                nester.reserve((lambda: on_phase("wait")) if on_phase else None)
        if on_ready:
            on_ready(seed, baseline, nester._elapsed)
        nester.t0 = time.time()
        nester.deadline = nester.t0 + params.time_limit
        res = nester.run()
    finally:
        nester.release_reservation()
    timings.add("solve", res.elapsed - (timings.seconds.get("validation", 0.0) - checked_before))
    # Keep the preview's original clock and determinate bar through centring
    # and any subsequent margin search. This only controls the busy display.
    keep_clock = (params.explicit_limit and not job.kept and not nester.cancel.is_set()
                  and len(res.placements) == params.max_count * nester.per_set > 0
                  and res.elapsed < params.time_limit)
    if on_phase and not keep_clock:
        on_phase("finish")
    finish_start, checked_before = time.perf_counter(), timings.seconds.get("validation", 0.0)
    groups = []
    preserved = bool(seed) and res.placements == seed
    pull_start = time.perf_counter()
    if not preserved and len(res.placements) == params.max_count * nester.per_set > 1:
        # The limit left room to spare. A few seconds find nearly all of what there is to gain.
        groups = [nester.pull_together(params.max_count, way, 2.5) for way in nester.strips[:2]]
    pull_elapsed = time.perf_counter() - pull_start
    timings.add("solve", pull_elapsed)
    if on_log:
        on_log(tr("Checking exact outlines, spacing and margins…", "正在校验精确轮廓、间距和边界…"))
    placements, report = valid(res.placements)
    # The qualified current arrangement wins ties; centering must not move it.
    moved = [m for group in (() if preserved else (placements, *groups)) if group and (m := _middle(job, params, group))]
    for _, group in sorted(moved, key=lambda m: m[0]):
        with timings.measure("validation"):
            found = validator.check(job.footprints, group, job.bed.shape, params.spacing, params.margin, job.obstacles, **rules)
        if found.ok:
            placements, report = group, found
            break
    if job.kept and placements:
        report.min_gap = min(report.min_gap, _gap_to_kept(job, placements))
    timings.add("finish", time.perf_counter() - finish_start - pull_elapsed - (timings.seconds.get("validation", 0.0) - checked_before))
    result = JobResult(job, params, placements, report, res.solver_count, time.time() - t0,
                       res.history, res.log, res.area_sets, baseline, res.search, source if preserved else "search",
                       res.elapsed + pull_elapsed)
    prior = continuing if preserved and incumbent == placements else None
    if prior:
        edge = tighten.outer_edge(job, placements, report)
        if prior.get("edge") != edge or not edge <= prior.get("peak", edge) <= edge + tighten.BAND + 1e-9:
            prior = None
    if prior:
        # Stop can skip improve() before it records this round's starting edge.
        result.search["tighten"] = dict(prior, start=edge)
    tighten.improve(result, nester, prior, _middle, timings, on_margin)
    result.elapsed, result.timings = time.time() - t0, timings.record()
    return result


def save(result: JobResult, out_path: str | None = None) -> str:
    p = result.job.project
    if not hasattr(p, "write_nested"):
        raise ValueError("Only file-based jobs can be exported")
    if len(result.job.ids) != 1:
        raise ValueError("Multi-object export requires the live plugin")
    return p.write_nested(result.job.ids[0], result.placements, out_path or nested_path(p.path))


def only_nozzle(result: JobResult) -> str:
    """"left" or "right" if just this one of the nozzles that Orca may pick reaches all parts."""
    bed = result.job.bed
    outlines = (geo.place(result.job.footprints[p.part].at(p.angle), p.angle, p.x, p.y) for p in result.placements)
    if bed.shared is None or all(map(bed.shared.contains, outlines)):
        return ""
    return "left" if bed.shape.centroid.x < bed.shared.centroid.x else "right"


_SUPPORT = .42   # opacity of support around a solid model


def _reserve_stroke(extra: float, colour: str = "currentColor") -> str:
    # SVG paints half of a round stroke outside a path, including inside holes.
    # Paint the true projection on top so the model remains legible.
    if not extra:
        return ""
    return (f' stroke="{colour}" stroke-opacity=".26" stroke-width="{2 * extra}"'
            ' stroke-linejoin="round" paint-order="stroke fill"')


def _preview_base(bed: Bed, obstacles, margin: float, width_px: int, fixed_start=None,
                  extras=(), models=None) -> list[str]:
    x0, y0, x1, y1 = bed.plate.bounds
    pad = 4
    vb = f"{x0 - pad:.1f} {-y1 - pad:.1f} {x1 - x0 + 2 * pad:.1f} {y1 - y0 + 2 * pad:.1f}"
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{vb}" width="{width_px}" '
             f'style="max-width:100%;height:auto">',
             # CSS variables only work in style=, not in SVG presentation attributes
             f'<path d="{geo.to_svg_path(bed.plate)}" style="fill:var(--bed,#2a2f36);stroke:var(--muted,#888)" '
             f'stroke-width="0.6"/>']
    inner = bed.shape.buffer(-margin, join_style="mitre")
    if not inner.is_empty and not inner.equals(bed.plate):
        parts.append(f'<path d="{geo.to_svg_path(inner)}" fill="none" style="stroke:var(--muted,#888)" '
                     f'stroke-width="0.4" stroke-dasharray="2 2"/>')
    for idx, ob in enumerate(obstacles):
        colour = "#89929b" if fixed_start is not None and idx >= fixed_start else "#b0704f"
        stroke = _reserve_stroke(extras[idx], colour) if extras else ""
        opacity = 1 if stroke else .75
        if models and idx in models:
            parts.append(f'<path d="{geo.to_svg_path(ob)}" fill="{colour}" fill-opacity="{_SUPPORT}" fill-rule="evenodd"{stroke}/>')
            ob, stroke = models[idx], ""
        parts.append(f'<path d="{geo.to_svg_path(ob)}" fill="{colour}" fill-opacity="{opacity}" fill-rule="evenodd"{stroke}/>')
    return parts


def original_preview(projections: Projections, cancel: threading.Event) -> str:
    project = projections.project
    bed = project.bed()
    parts = _preview_base(bed, bed.exclude, 0, 480)
    if bed.prime_tower is not None:
        parts.append(f'<path id="tower" d="{geo.to_svg_path(bed.prime_tower)}" fill="#b0704f"/>')
    definitions = {}
    for index, (oid, obj) in enumerate(project.objects.items()):
        parts.append(f'<g data-row="{index}" fill-opacity=".85" fill-rule="evenodd">')
        for i, item in enumerate(obj.items):
            if cancel.is_set():
                from .nesting import Cancelled
                raise Cancelled()
            if not item.printable:
                continue
            shape = projections.local(oid, i)
            if id(shape) not in definitions:
                key = len(definitions)
                definitions[id(shape)] = key
                parts.append(f'<defs><path id="src{key}" d="{geo.to_svg_path(shape)}"/></defs>')
            x, y = item.transform[:2, 3]
            parts.append(f'<use href="#src{definitions[id(shape)]}" transform="translate({x} {-y})"/>')
        parts.append('</g>')
    return "".join(parts) + '<g id="conflicts"/></svg>'


def _conflict_marks(shapes, extras, bed: Bed, obstacles, spacing, margin, models=None):
    """Highlight overlapping reserves, or the short gap if they don't touch."""
    limit = 150
    report = validator.check_shapes(shapes, extras, bed.plate, spacing, margin, obstacles, preview_limit=limit + 1)
    if bed.hull_free is not None:
        report.violations += validator.check_hulls(models or shapes, bed.hull_free)
    marks = []
    grown = {}

    def reserved(i):
        if i not in grown:
            grown[i] = geo.reserved(shapes[i], extras[i])
        return grown[i]

    for violation in report.violations[:limit]:
        i = violation.items[0]
        if violation.kind == "bed":
            other = bed.plate.exterior
            overlap = reserved(i).difference(bed.plate)
        elif violation.kind == "hull":
            other = bed.hull_free
            overlap = (models or shapes)[i].convex_hull.intersection(other)
        elif violation.kind == "obstacle":
            other = obstacles[violation.obstacle]
            overlap = reserved(i).intersection(other)
        else:
            j = violation.items[1]
            other = shapes[j]
            overlap = reserved(i).intersection(reserved(j))
        if overlap.area > 1e-6:
            path = geo.to_svg_path(overlap.simplify(0.04))
            marks.append(f'<path d="{path}" fill-rule="evenodd" stroke-width=".55"/>')
        else:
            (x, y), (u, v) = shortest_line(shapes[i], other).coords
            marks.append(f'<path d="M{x:.2f},{-y:.2f}L{u:.2f},{-v:.2f}" stroke-width="1.2"/>'
                         f'<circle cx="{(x+u)/2:.2f}" cy="{-(y+v)/2:.2f}" r="1.25"/>')
    return f'<g fill="#ff454f" stroke="#ff454f">{"".join(marks)}</g>', len(marks), len(report.violations) > limit


def inspect_plate(projections: Projections, extras: dict[str, float], spacing: float,
                  margin: float, avoid_tower: bool) -> dict:
    project = projections.project
    bed = project.bed()
    shapes, radii = [], []
    for oid, obj in project.objects.items():
        for i, item in enumerate(obj.items):
            if item.printable:
                shapes.append(projections.world(oid, i))
                radii.append(extras.get(oid, 0.0))
    svg, count, more = _conflict_marks(shapes, radii, bed, bed_obstacles(bed, avoid_tower),
                                       spacing, margin)
    return {"svg": svg, "count": count, "more": more}


def _job_preview(job: Job, margin: float, width_px: int) -> list[str]:
    return _preview_base(job.bed, job.obstacles, margin, width_px, job.fixed_start, job.obstacle_clearances,
                         job.fixed_models)


def preview_template(job: Job, params: NestParams) -> str:
    """Send the exact outline just once. Only transforms change during the search."""
    fixed_start = job.fixed_start
    parts = _job_preview(job, params.margin, 480)
    if len(job.obstacles) > fixed_start:
        marks, count, _ = _conflict_marks(job.obstacles[fixed_start:], job.obstacle_clearances[fixed_start:],
                                          job.bed, job.obstacles[:fixed_start], params.spacing, params.margin,
                                          [job.fixed_models.get(i, o) for i, o in enumerate(job.obstacles)][fixed_start:])
        if count:
            parts.append(f'<g id="fixed-conflicts">{marks}</g>')
    parts.append('<defs>')
    for i, fp in enumerate(job.footprints):
        reserve = _reserve_stroke(fp.clearance)
        if not fp.outlines:
            parts.append(f'<path id="part{i or ""}" d="{geo.to_svg_path(fp.exact)}" fill-rule="evenodd"'
                         f' fill-opacity="{1 if fp.clearance else .85}"{reserve}/>')
            continue
        parts.append(f'<path id="model{i}" d="{geo.to_svg_path(fp.exact)}" fill-rule="evenodd" fill-opacity=".9"/>')
        for angle, outline in fp.outlines.items():
            parts.append(f'<g id="part{i or ""}a{angle}"><path d="{geo.to_svg_path(outline)}" fill-rule="evenodd"'
                         f' fill-opacity="{_SUPPORT}"{reserve}/><use href="#model{i}"/></g>')
    parts.append('</defs><g id="copies" fill-opacity=".85" stroke="#000" '
                 'stroke-opacity=".35" stroke-width=".25"/></svg>')
    return "".join(parts)


def preview_svg(result: JobResult, width_px: int = 480) -> str:
    parts = _job_preview(result.job, result.params.margin, width_px)
    for pl in result.placements:
        fp = result.job.footprints[pl.part]
        g = geo.place(fp.exact, pl.angle, pl.x, pl.y)
        stroke = _reserve_stroke(fp.clearance, "#2fa36b") or ' stroke="#000" stroke-opacity="0.35" stroke-width="0.25"'
        parts.append(f'<path d="{geo.to_svg_path(g)}" style="fill:var(--accent,#2fa36b)" fill-opacity="{1 if fp.clearance else .85}" '
                     f'fill-rule="evenodd"{stroke}/>')
    parts.append("</svg>")
    return "".join(parts)
