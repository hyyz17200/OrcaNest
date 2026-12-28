"""UI-independent job controller used by the Orca plugin window.

Every public method returns immediately; work runs on one worker thread and
results are reported through ``post(dict)`` messages.
"""

from __future__ import annotations

from .i18n import count_text, object_text, tr

from math import gcd
import os
import logging
import threading
import time
from contextvars import copy_context
from copy import deepcopy
import traceback
from dataclasses import replace
from typing import Callable

from . import __version__, clearance, outcome, pipeline, supports, userlog, validator
from ._compat import import_packingsolver, program, quiet_imports
from .geometry import place
from .nesting import Cancelled, NestParams
from .project3mf import Scene
from .supports import Pose
from .display import Updates
from .timing import Timings

Post = Callable[[dict], None]


_MOST = 1000    # instances of one object that Orca allows, and so the most that a search can use
_LABELS = {
    "max_count": ("Limit", "上限"),
    "spacing": ("Spacing", "间距"),
    "margin": ("Margin", "边距"),
    "time_limit": ("Longest search", "最长用时"),
    "rotation_step": ("Rotate", "旋转"),
}


def _num(params: dict, key: str, default: float, lo: float, hi: float) -> float:
    en, zh = _LABELS[key]
    try:
        v = float(params.get(key, default))
    except (TypeError, ValueError):
        raise ValueError(tr(f"{en}: enter a number.", f"「{zh}」请输入数字"))
    if not (lo <= v <= hi):
        raise ValueError(tr(f"{en} must be between {lo:g} and {hi:g}.", f"「{zh}」必须在 {lo:g} 到 {hi:g} 之间"))
    return v


def error_text(exc: Exception) -> str:
    """Our own errors are written for people. Anything else keeps its type for bug reports."""
    if isinstance(exc, (ValueError, RuntimeError)) and str(exc):
        return str(exc)
    return tr("Unexpected error · ", "发生意外错误 · ") + f"{type(exc).__name__}: {exc}"


def parse_params(params: dict) -> NestParams:
    count = _MOST if params.get("max_count", "") == "" else _num(params, "max_count", _MOST, 1, _MOST)
    if not float(count).is_integer():
        raise ValueError(tr("The limit must be a whole number.", "「上限」必须是整数"))
    p = NestParams(
        max_count=int(count),
        explicit_limit=params.get("max_count", "") != "",
        spacing=_num(params, "spacing", 2.0, 0.0, 50.0),
        margin=_num(params, "margin", 3.0, 0.0, 50.0),
        time_limit=_num(params, "time_limit", 120.0, 1.0, 3600.0),
        rotation_step=_num(params, "rotation_step", 0.0, 0.0, 360.0),
    )
    return p


def preferences(values: dict) -> dict:
    """Keep valid input fields independently, never the plate-specific tower toggle."""
    saved = {}
    if not isinstance(values, dict):
        return saved
    for key in ("max_count", "spacing", "margin", "time_limit"):
        if key not in values or isinstance(values[key], bool):
            continue
        try:
            number = getattr(parse_params({key: values[key]}), key)
        except (ValueError, OverflowError):
            continue
        saved[key] = "" if values[key] == "" else number    # an empty limit is none
    try:
        if float(values["rotation_step"]) in (0, 45, 90, 180, 360):
            saved["rotation_step"] = float(values["rotation_step"])
    except (KeyError, TypeError, ValueError):
        pass
    for key in ("avoid_supports", "hold", "slice"):
        if isinstance(values.get(key), bool):
            saved[key] = values[key]
    return saved


class Session:
    def __init__(self, post: Post):
        self.post = post
        self.project: Scene | None = None
        self.result: pipeline.JobResult | None = None
        self._candidate = None   # a proposal only; never displayed/applied without revalidation
        self._fallback = None
        self.projections = None
        self.memory = None
        self.request = None
        self.outlines = {}      # by LiveProject.outline_key
        self.waiting = None     # a search that needs a copy of the project first
        self._thread: threading.Thread | None = None
        self._cancel = threading.Event()
        self._inspect_lock = threading.Lock()
        self._inspecting = False
        self._next_inspection = None
        self.notes = []         # shown below the result
        self.hints = []         # only in the tooltip and the log
        self.elapsed = 0.0      # active search time only, across continuations
        self.last_improved = 0.0
        self.best_count = 0
        self.found_better = False  # presentation only: a genuine gain beyond the initial qualified seed
        self.baseline = None
        self.search = {}
        self.attempted = False
        self.read_seconds = 0.0
        self.debug_runs = []
        self._updates = None
        self._timings = None
        self._client_run = None
        self._restoring = False
        self._checkpoint = None
        self._clock_state = None
        self._working = False
        self._state_lock = threading.RLock()

    # -------------------------------------------------------------- plumbing
    @property
    def busy(self) -> bool:
        return self._working

    @property
    def can_apply(self):
        return bool(self.request and self._usable(self.result) and self.result.job.project is self.project)

    @staticmethod
    def _usable(res):
        return bool(res and res.count and res.report.ok and not outcome.unwritable(res))

    def bind_restored(self, run, recipe, params):
        """Bind the new page's counter only to this window's restored request."""
        if not self._restoring or self._client_run is not None:
            return
        if type(run) is not int or run < 0 or not self.can_apply or not self.matches(recipe, params):
            raise ValueError(tr("Restored layout settings changed. Optimize again.", "恢复结果的设置已变化，请重新优化"))
        self._client_run, self._restoring = run, False

    def _spawn(self, fn, *args, fresh=True):
        if self.busy:
            self.post({"type": "error", "message": tr("OrcaNest is busy. Wait, or press Stop.", "OrcaNest 正在运算，请稍候或先停止")})
            return
        if fresh:
            self._cancel = threading.Event()
        self._working = True

        def run():
            final = None
            recover = False
            try:
                final = fn(*args)
            except Cancelled:
                recover = fn == self._run
                final = {"type": "status", "state": "idle", "continuable": self.attempted, "text": tr("Stopped", "已停止")}
            except Exception as e:
                traceback.print_exc()
                recover = fn == self._run
                final = {"type": "error", "message": error_text(e)}
            finally:
                if fn == self._run and self._updates:
                    self._updates.close()
                if recover:
                    self._recover_result()
                    if self.can_apply:
                        self._post_result(self.result)
                    summary = self._timings.summary() if self._timings else ""
                    if summary:
                        self._emit({"type": "log", "line": summary})
                    if self._timings:
                        self.debug_runs.append(self._timings.debug())
                        del self.debug_runs[:-20]
                if final and final["type"] == "error":
                    final["retain"] = self.can_apply
                with self._state_lock:
                    self._working = False
                    if final is not None:
                        self._emit(final)

        self._thread = threading.Thread(target=copy_context().run, args=(run,), name="OrcaNest worker", daemon=True)
        self._thread.start()

    def join(self, timeout: float | None = None):
        if self._thread:
            self._thread.join(timeout)

    def cancel(self):
        self._cancel.set()
        if self.waiting is not None:
            self.waiting = None
            self._emit({"type": "status", "state": "idle", "continuable": self.attempted, "text": tr("Stopped", "已停止")})
        with self._inspect_lock:
            self._next_inspection = None

    def _emit(self, payload):
        if self._client_run is not None:
            payload = {**payload, "run": self._client_run}
        self.post(payload)

    def matches(self, recipe, params):
        """Search duration and apply preference do not change a qualified layout."""
        if (self.request is None or not isinstance(recipe, dict) or not recipe
                or any(type(q) is not int or not 1 <= q <= _MOST for q in recipe.values())):
            return False
        def key(recipe, values):
            p = vars(parse_params(values)).copy()
            p.pop("time_limit")
            return (recipe, p, values.get("keep") is True, values.get("hold") is True,
                    values.get("avoid_supports", True) is not False,
                    bool(values.get("avoid_prime_tower", self.project.avoid_prime_tower)),
                    clearance.parse(values.get("clearances", {}), self.project.objects))
        try:
            return key(recipe, params) == key(*self.request)
        except (ValueError, TypeError):
            return False

    # -------------------------------------------------------------- actions
    def load(self, project: Scene, path: str, config: dict, temporary: dict, last: Session | None = None,
             outlines: dict | None = None, projected: pipeline.SharedOutlines | None = None):
        """``last`` is the previous window's session, if it was closed without applying.

        Its result is offered again only while the project, plate and printer
        settings are exactly the same. Nothing else could be applied safely.
        ``outlines`` keeps support outlines from one window to the next, ``projected`` those of the parts.
        """
        if outlines is not None:
            self.outlines = outlines
        if last is not None and last.project is not None and last.project.same_as(project):
            # A result belongs to its project object. Adopt that object with it.
            project = last.project
        else:
            last = None
        self.project = project
        self.projections = pipeline.Projections(project, projected)
        self._spawn(self._load, path, config, temporary, last)

    def discard(self):
        """The page dropped the shown result because an input changed."""
        if not self.busy:
            self._restoring = False
            if self._usable(self.result):
                self._candidate = self.result
            self.result = self.request = None
            self.baseline = None
            self.search = {}
            self.elapsed = self.last_improved = 0.0
            self.best_count = 0
            self.found_better = False

    def _load(self, path, config, temporary, last=None):
        read_start = time.perf_counter()
        with quiet_imports():
            import_packingsolver()
        bed = self.project.bed()
        if bed is None:
            raise ValueError(tr("Cannot read the printer bed size.", "无法读取当前打印机热床尺寸"))
        w, h = bed.size
        self.memory = clearance.Memory(self.project, path, config, temporary)
        if last is not None:
            # Closing a window mid-search cancels it. Let it validate its best layout.
            last.join(10)
            if last.busy or not last.can_apply:
                last = None
        objects = [dict(o, eligible=o["id"] in self.project.targets)
                   for o in pipeline.list_objects(self.project)]
        divisor = gcd(*(o["instances"] for o in objects if o["eligible"])) or 1
        pose_changes = {entry["id"]: entry for entry in outcome.pose_changes(self.project, self.project.targets)}
        for o in objects:
            o["quantity"] = o["instances"] // divisor if o["eligible"] else o["instances"]
            oid = o["id"]
            o["printable"] = oid in self.project.object_settings
            o["support"] = oid in self.project.supported
            o["clearance"] = self.memory.values.get(oid, 0.0)
            o["unsure"] = oid in self.memory.unsure
            o["changed_pose"] = oid in self.memory.changed_pose
            o["brim"] = clearance.brim_estimate(self.project.object_settings.get(oid, {}))
            o["mixed_pose"] = pose_changes.get(oid)
        self.post({"type": "status", "state": "loading", "text": tr("Preparing plate preview…", "正在生成当前盘预览…")})
        self.post({"type": "loaded", "objects": objects, "max_clearance": clearance.MAX_CLEARANCE,
                   "svg": pipeline.original_preview(self.projections, self._cancel),
                   "filaments": sorted(self.project.filaments),
                   "avoid_prime_tower": self.project.avoid_prime_tower,
                   "bed": {"w": round(w, 2), "h": round(h, 2),
                           "prime_tower": bed.prime_tower is not None},
                   "warnings": pipeline.project_warnings(self.project)})
        text = tr("Current plate", "当前盘")
        if last is not None:
            self.result, self.request, self.notes, self.hints = last.result, last.request, last.notes, last.hints
            self._candidate = self.result
            for key in ("elapsed", "last_improved", "best_count", "found_better", "baseline", "search", "attempted"):
                setattr(self, key, getattr(last, key))
            self._restoring = True
            self.post({"type": "restore", "recipe": self.request[0], "params": self.request[1]})
            self._post_template(self.result.job, self.result.params)
            self._post_result(self.result)
            amount = self._amount(self.result)
            text = tr(f"Restored the last result · {amount}", f"已恢复上次结果 · {amount}")
        self.read_seconds += time.perf_counter() - read_start
        return {"type": "status", "state": "idle", "text": text}

    def inspect(self, revision: int, params: dict):
        """Coalesce edits on a separate reader. A preview never blocks Optimize."""
        with self._inspect_lock:
            self._next_inspection = (revision, params)
            if self._inspecting:
                return
            self._inspecting = True
        threading.Thread(target=copy_context().run, args=(self._inspect,), daemon=True,
                         name="OrcaNest clearance preview").start()

    def _inspect(self):
        while True:
            with self._inspect_lock:
                if self._next_inspection is None:
                    self._inspecting = False
                    return
                revision, params = self._next_inspection
                self._next_inspection = None
            try:
                extras = clearance.parse(params.get("clearances", {}), self.project.objects)
                data = pipeline.inspect_plate(self.projections, extras,
                                              _num(params, "spacing", 2, 0, 50),
                                              max(_num(params, "margin", 3, 0, 50),
                                                  clearance.skirt_reach(self.project.project_settings)),
                                              params.get("avoid_prime_tower", self.project.avoid_prime_tower))
            except Exception as exc:
                traceback.print_exc()
                data = {"error": str(exc)}
            self.post({"type": "inspection", "revision": revision, **data})

    def start(self, recipe: dict, params: dict, run=None):
        with self._state_lock:
            if self.busy or self.waiting is not None:
                raise RuntimeError(tr("OrcaNest is busy. Wait, or press Stop.", "OrcaNest 正在运算，请稍候或先停止"))
            self._start(recipe, params, run)

    def _start(self, recipe, params, run):
        if not isinstance(recipe, dict) or not recipe or not self.project.targets.issuperset(recipe):
            raise ValueError(tr("Select eligible objects on this plate.", "请勾选当前盘可排版的零件"))
        if any(type(q) is not int or not 1 <= q <= _MOST for q in recipe.values()):
            raise ValueError(tr("Enter a whole number from 1 to 1000 per set.", "每套用量必须是 1 到 1000 的整数"))
        p = parse_params(params)
        extras = clearance.parse(params.get("clearances", {}), self.project.objects)
        # JS sorts numeric object keys. Use the same order as the displayed rows.
        recipe = {oid: recipe[oid] for oid in self.project.objects if oid in recipe}
        p.margin = clearance.margin(self.project, recipe, extras, p.margin)
        keep = params.get("keep") is True      # all parts on the plate stay, and the recipe is added to them
        if keep:
            for oid in recipe:
                self.project.check_growth(oid)
        limit = min(self.project.capacity(oid, keep) // q for oid, q in recipe.items())
        if not limit:
            raise ValueError(tr("Orca allows up to 1000 instances per object.", "实例数量超出 Orca 每个模型 1000 个的上限"))
        if not keep:
            self._check_fewest(recipe, limit, p.max_count)
        # Support is generated anew for every rotation. Quarter turns cover most needs.
        step = 360 if params.get("hold") is True else p.rotation_step
        turns = {180: (0, 180), 360: (0,)}.get(step, (0, 90, 180, 270))
        angles = {oid: turns for oid in recipe if oid in self.project.supported}
        avoid_supports = params.get("avoid_supports", True) is not False
        poses = [Pose(oid, 0, angle) for oid in angles for angle in turns]
        poses += [Pose(oid, i) for oid in self.project.supported if keep or oid not in recipe
                  for i, item in enumerate(self.project.objects[oid].items) if item.printable]
        keys = {pose: self.project.outline_key(pose) for pose in poses} if avoid_supports else {}
        continuing = self.matches(recipe, params)
        self._fallback = self.result if self._usable(self.result) else self._candidate
        if not continuing:
            self.result = None
            self.elapsed = self.last_improved = 0.0
            self.best_count = 0
            self.found_better = False
            self.baseline, self.search = None, {}
        self.attempted = True
        self._restoring = False
        self._checkpoint = self._clock_state = None
        self._client_run = run
        self._cancel = threading.Event()
        self._timings = Timings()
        self._timings.add("read", self.read_seconds)
        self.read_seconds = 0.0
        self._timings.counts.update(support_requested=len(keys), support_cache_hits=sum(key in self.outlines for key in keys.values()))
        self.request = (recipe, deepcopy(params))
        self.memory.update(extras, avoid_supports)
        with self._inspect_lock:
            self._next_inspection = None
        avoid_tower = bool(params.get("avoid_prime_tower", self.project.avoid_prime_tower))
        effective = replace(p, max_count=min(limit, p.max_count),
                            explicit_limit=p.explicit_limit and not keep and p.max_count <= limit)
        work = recipe, effective, avoid_tower, extras, angles, keys, keep
        if self.outlines.keys() >= set(keys.values()):
            self._spawn(self._run, *work, fresh=False)
        else:
            # Only the UI thread can export the project, and Orca stands still
            # meanwhile. Let the page say so before it asks for the copy.
            self.waiting = work
            self._emit({"type": "copy"})

    def _check_fewest(self, recipe, possible, wanted):
        """Refuse a search whose every result Orca could not write back."""
        sets, oid, copies = outcome.fewest_sets(self.project, recipe)
        if min(possible, wanted) >= sets:
            return
        kit = sum(recipe.values()) > 1
        if possible >= sets:
            advice = tr(f"Raise the limit to at least {count_text(sets, sets=True) if kit else sets}, or first",
                        f"请把上限提高到至少 {count_text(sets, sets=kit)}，或先")
        else:
            advice = tr(f"Orca's limit of 1000 instances per object only leaves room for {count_text(possible, sets=True)}. First",
                        f"受 Orca 每个模型 1000 个实例的限制，最多只能排 {possible} 套。请先")
        raise ValueError(outcome.fewest_text(self.project, oid, copies) + "\n" + advice + tr(
            " select the copies on this plate in Orca and use Set as An Individual Object.", "在 Orca 中选中本盘的副本，右键「设置为独立对象」。"))

    def copied(self, storage: str, export: Callable[[str], None]):
        """Go on with the search that waits for a project copy. Call on the UI thread."""
        work, self.waiting = self.waiting, None
        if work is None:
            return  # stopped meanwhile
        folder = supports.workspace(storage)
        try:
            with self._timings.measure("copy"):
                export(os.path.join(folder.name, supports.COPY))
        except BaseException:
            folder.cleanup()
            raise
        self._spawn(self._run, *work, folder, fresh=False)

    def _extract(self, keys: dict, folder: str):
        """Slice the missing poses, each distinct one once."""
        missing = {key: pose for pose, key in keys.items() if key not in self.outlines}
        self._emit({"type": "extract", "count": len(missing)})
        models = {pose: place(self.projections.local(pose.oid, pose.item), pose.angle, 0, 0)
                  for pose in missing.values()}
        try:
            copy = supports.Copy(os.path.join(folder, supports.COPY), self.project, program(), self._cancel)
            found = supports.Extractor(copy, self.project.bed(), models).run()
        except supports.SliceError as exc:
            raise RuntimeError(str(exc) + tr("\nClear Advanced > Keep clear of supports to go without.",
                                             "\n可以取消勾选「高级」里的「避让支撑」再排版。")) from exc
        self.outlines.update((key, found[pose]) for key, pose in missing.items())
        self._timings.counts["support_slices"] = copy.slices

    def _clipped(self, angles, outlines, keep) -> list[str]:
        """Parts to look at, because their support reaches the edge of the bed."""
        return list(dict.fromkeys(
            tr(f"{name} · Its support reaches the edge of the bed. Check it after slicing.",
               f"「{name}」的支撑碰到了热床边缘，请在切片后核对")
            for pose, outline in outlines.items()
            if outline.clipped and pose.angle == 0 and (keep or pose.oid not in angles)
            for name in [self.project.objects[pose.oid].name]))

    def _unused(self, angles, outlines) -> list[str]:
        """Rotations left out. Nothing for the user to do."""
        return list(dict.fromkeys(
            tr(f"{name} · Turned by {pose.angle}° it does not fit on the bed with its support, so this rotation is not used.",
               f"「{name}」转 {pose.angle}° 后连同支撑放不进热床，未使用这个方向")
            for pose, outline in outlines.items()
            if outline.clipped and pose.item == 0 and pose.angle in angles.get(pose.oid, ())
            for name in [self.project.objects[pose.oid].name]))

    def _run(self, recipe, params: NestParams, avoid_tower: bool, extras: dict[str, float], angles: dict, keys: dict,
             keep: bool, folder=None):
        client_run = self._client_run
        def emit(payload):
            self.post({**payload, "run": client_run} if client_run is not None else payload)
        updates = self._updates = Updates(emit)
        timing, cancel = self._timings, self._cancel
        emit({"type": "log", "line": f"OrcaNest {__version__} · " + tr(
            f"{'Continuing' if self.elapsed else 'Search started'} · up to {params.time_limit:g} s",
            f"{'继续搜索' if self.elapsed else '开始搜索'} · 本轮最多 {params.time_limit:g} 秒")})
        prepare_start = time.perf_counter()
        self._phase("prepare")
        if folder is not None:
            with timing.measure("support"), folder:
                self._extract(keys, folder.name)
            self._phase("prepare")
        outlines = {pose: self.outlines[key] for pose, key in keys.items()}
        while len(self.outlines) > 1000:
            self.outlines.pop(next(iter(self.outlines)))
        self.notes, self.hints = self._clipped(angles, outlines, keep), self._unused(angles, outlines)
        if params.margin > (chosen := parse_params(self.request[1]).margin):
            self.hints.append(tr(f"Margin {params.margin:g} mm instead of {chosen:g} mm, to keep the skirt on the bed.",
                                 f"边距按 {params.margin:g} mm 计算，否则裙边会超出热床"))
        job = pipeline.prepare(self.project, recipe, avoid_prime_tower=avoid_tower, projections=self.projections,
                               clearances=extras, angles=angles, outlines=outlines, keep=keep)
        if self.result and not outcome.same_geometry(job, self.result.job):
            self.result = None
            self.elapsed = self.last_improved = 0.0
            self.best_count = 0
            self.found_better = False
            self.baseline, self.search = None, {}
        timing.add("prepare", time.perf_counter() - prepare_start - timing.seconds.get("support", 0.0))
        previous, elapsed = self.result, self.elapsed
        proposal = self._fallback
        incumbent = (proposal.placements if proposal and proposal.job.ids == job.ids
                     and bool(proposal.job.kept) == bool(job.kept) else None)
        solve_clock = [None]
        initial_count = [self.best_count]

        def ready(seed, baseline, clock):
            self.baseline = baseline
            initial_count[0] = max(self.best_count, len(seed))
            self._post_template(job, params, seed)
            solve_clock[0] = clock
            self._clock_state = elapsed, clock

        prior_margin = self.search.get("tighten", {})
        margin_peak = margin_at = None

        def progress(placements, start=None, edge=None):
            nonlocal margin_peak, margin_at
            # A burst can contain the last improvement of a long search. Never
            # discard a new best based on how recently the previous one arrived.
            with updates.lock:
                if updates.closed:
                    return
                now = elapsed + solve_clock[0]()
                if len(placements) > max(initial_count[0], self.best_count):
                    self.found_better = True
                if len(placements) > self.best_count:
                    self.best_count, self.last_improved = len(placements), now
                if edge is not None:
                    # A compact tie, or recovery to a previously displayed
                    # margin, is not a new improvement. Timestamp before batching.
                    if margin_peak is None:
                        margin_peak = round(start, 2)
                        if prior_margin.get("edge") == start:
                            margin_at = prior_margin.get("gain_at")
                            margin_peak = max(margin_peak, prior_margin.get("display_peak", margin_peak))
                    if round(edge, 2) > margin_peak:
                        margin_peak, margin_at = round(edge, 2), now
                self._checkpoint = job, params, list(placements), self.baseline
                updates.queue({"type": "progress", "poses": self._poses(placements),
                               "margin_at": margin_at, "margin_change": [start, edge] if edge is not None else None,
                               "elapsed": now, "last_improved": self.last_improved, "improved": self.found_better})

        repeats = userlog.Repeats()

        def log(line, *, detail=False, warning=False):
            logging.getLogger("orcanest.solver").debug("%s", line)
            text = None if detail else line if warning else userlog.visible(line) if repeats.first(line) else None
            if text is not None:
                updates.queue({"type": "log", "line": text})

        if (left := self.project.shrinkage[0]) != 100:
            log(tr(f"Shrinkage {left:g}% · Outlines have the size that Orca prints", f"收缩率 {left:g}% · 轮廓已按 Orca 放大后的打印尺寸计算"), detail=True)
        for oid, fp in zip(job.ids, job.footprints):
            if fp.outlines:
                name, whole = self.project.objects[oid].name, max(g.area for g in fp.outlines.values())
                log(tr(f"Support · {name} · Projection {fp.exact.area:.0f} mm², with support up to {whole:.0f} mm²",
                       f"支撑 · {name} · 投影 {fp.exact.area:.0f} mm²，含支撑最大 {whole:.0f} mm²"), detail=True)
        if job.bed.shape != job.bed.plate:
            x0, y0, x1, y1 = job.bed.shape.bounds
            log(tr(f"Nozzle reach · X {x0:g} to {x1:g}, Y {y0:g} to {y1:g} mm", f"喷嘴可达范围 · X {x0:g}–{x1:g}，Y {y0:g}–{y1:g} mm"), detail=True)
        changes = outcome.pose_changes(self.project, recipe, keep)
        for note in filter(None, (*pipeline.project_warnings(self.project), outcome.pose_text(changes), *self.notes, *self.hints)):
            log(note, warning=True)
        log(f"OrcaNest {__version__} · " + tr(f"Per set {' + '.join(map(str, job.quantities))} · Longest search {params.time_limit:g} s",
                                               f"每套 {' + '.join(map(str, job.quantities))} · 最长用时 {params.time_limit:g} 秒"), detail=True)
        for oid, value in extras.items():
            if value:
                label = self.project.objects[oid].name
                fixed = "" if oid in recipe else tr(" (fixed)", "（固定）")
                log(tr(f"Extra clearance · {label}{fixed} +{value:g} mm", f"单侧预留 · {label}{fixed} +{value:g} mm"), detail=True)
        try:
            res = pipeline.run(job, params, cancel=cancel, on_layout=progress, on_log=log,
                               incumbent=incumbent, proposal=proposal, search=self.search,
                               baseline=self.baseline, timings=timing, on_ready=ready, wait_for_solver=True,
                               on_phase=self._phase, on_margin=progress)
        finally:
            for line in repeats.summary():
                updates.queue({"type": "log", "line": line})
        self._clock_state = None
        self.search = res.search
        if margin_at is not None and "tighten" in self.search:
            self.search["tighten"].update(gain_at=margin_at, display_peak=margin_peak)
        self.elapsed = elapsed + res.solve_elapsed
        if previous:
            best = previous.count
            history = list(previous.history)
            for seconds, count in res.history:
                if count > best:
                    history.append((elapsed + seconds, count))
                    best = count
            res.history = history
        res.elapsed = self.elapsed
        self.result = res
        if self._usable(res):
            self._candidate = res
        updates.close()
        self._post_result(res)
        status = tr("Stopped", "已停止") if cancel.is_set() else tr("Done", "已完成")
        quantity = self._amount(res)
        if res.solver_count and not res.count:
            self._emit({"type": "log", "line": tr("Layouts were found, but none of them passed the exact check.",
                                                  "找到过布局，但都没有通过精确校验")})
        for note in filter(None, (outcome.unwritable(res), *outcome.warnings(res), self._nozzle_note(res), self._cap_note(res))):
            self._emit({"type": "log", "line": note})
        if not res.count:
            quantity = tr("No additions", "未找到新增布局") if job.kept else tr("No usable layout", "未找到可用布局")
        detail = ""
        if res.margin_failed:
            detail = tr(" · Margin search failed, kept checked layout", " · 边距优化出错，已保留合格布局")
        elif margin := res.search.get("tighten"):
            start, edge = margin["start"], margin["edge"]
            value = f"{edge:.2f}" if f"{start:.2f}" == f"{edge:.2f}" else f"{start:.2f} → {edge:.2f}"
            detail = tr(f" · Min. margin {value} mm", f" · 最小边距 {value} mm")
        self._emit({"type": "log", "line": f"{status} · {quantity} · " + timing.summary() + detail})
        res.timings = timing.debug()
        self.debug_runs.append(res.timings)
        del self.debug_runs[:-20]
        return {"type": "status", "state": "idle", "continuable": True,
                "text": f"{status} · {quantity}" if res.count else tr(f"{status} · No complete layout found", f"{status} · 未找到完整的可用布局")}

    def _phase(self, phase):
        text = {"prepare": tr("Preparing layout", "准备排版"),
                "wait": tr("Waiting for previous solver calls", "等待上轮收尾"),
                "finish": tr("Finishing layout", "排版收尾")}[phase]
        self._emit({"type": "status", "state": "busy", "phase": phase, "text": text})

    def _recover_result(self):
        """An aborted continuation may expose only a wholly rechecked checkpoint."""
        if self._clock_state:
            base, clock = self._clock_state
            self.elapsed = base + clock()
            self._clock_state = None
        candidates = []
        if self.result:
            candidates.append((self.result.job, self.result.params, self.result.placements, self.result.baseline))
        if self._checkpoint:
            candidates.append(self._checkpoint)
        for job, params, poses, baseline in sorted(candidates, key=lambda entry: -len(entry[2])):
            try:
                if job.project is not self.project or not outcome.verified(job, params, poses):
                    continue
                report = validator.check(job.footprints, poses, job.bed.shape, params.spacing, params.margin,
                                         job.obstacles, **outcome.rules(job))
                history = list(self.result.history) if self.result else []
                if not history or len(poses) > history[-1][1]:
                    history.append((self.last_improved, len(poses)))
                self.result = pipeline.JobResult(job, params, list(poses), report, 0, self.elapsed, history,
                                                 baseline=baseline, search=self.search, source="recovered")
                self._candidate = self.result
                self.best_count = self.result.count
                return
            except Exception:
                traceback.print_exc()
        self.result = None

    # -------------------------------------------------------------- messages
    @staticmethod
    def _poses(placements):
        return [[p.x, p.y, p.angle, p.part] for p in placements]

    @staticmethod
    def _amount(res) -> str:
        quantity = (object_text(res.count)
                    if res.baseline and res.baseline.objects else count_text(res.count))
        if sum(res.job.quantities) > 1:
            quantity = count_text(res.sets, sets=True) + tr(" · ", "，共 ") + quantity
        if kept := res.job.kept:
            before = object_text(kept) if res.baseline and res.baseline.kept_objects else count_text(kept)
            quantity = tr(f"{before} kept + {quantity} added", f"保留 {before} + 新增 {quantity}")
        return quantity

    @staticmethod
    def _nozzle_note(res) -> str:
        """Say so when the layout takes the choice of the nozzle away from Orca."""
        side = pipeline.only_nozzle(res)
        return side and tr(f"Only the {side} nozzle reaches all parts of this layout.",
                           f"只有{'左' if side == 'left' else '右'}喷嘴能打到全部零件")

    def _cap_note(self, res) -> str:
        """Say so when Orca's limit, not the plate or the user's own limit, ended the search."""
        limit, per_set = res.params.max_count, sum(res.job.quantities)
        if (res.solver_count < limit * per_set or res.area_sets <= limit
                or parse_params(self.request[1]).max_count == limit < _MOST):
            return ""
        reached = count_text(limit, sets=per_set > 1)
        return tr(f"Stopped {'after adding' if res.job.kept else 'at'} {reached}. Orca allows up to 1000 instances per object.",
                  f"已{'新增' if res.job.kept else '排到'} {reached}，达到 Orca 每个模型 1000 个实例的上限")

    def _post_template(self, job, params: NestParams, seed=None):
        with (self._timings or Timings()).measure("preview"):
            svg = pipeline.preview_template(job, params)
        self._emit({"type": "preview", "svg": svg, "poses": self._poses(seed or []),
                    "baseline": self.baseline.message() if self.baseline else None,
                    "elapsed": self.elapsed, "last_improved": self.last_improved, "improved": self.found_better,
                    "limit": params.time_limit, "ids": list(job.ids), "kept": job.kept,
                    "turned": [bool(fp.outlines) for fp in job.footprints]})

    def _post_result(self, res):
        r, blocked = res.report, outcome.unwritable(res)
        margin = res.search.get("tighten")
        edge = res.outer_edge
        self._emit({"type": "result", "count": res.count, "sets": res.sets, "solver_count": res.solver_count,
                   "elapsed": round(res.elapsed, 1), "valid": r.ok, "blocked": bool(blocked),
                   "baseline": res.baseline.message() if res.baseline else None,
                   "comparison": outcome.comparison(res),
                   "details": outcome.details(res),
                   "reduction": outcome.reduction(res), "stopped": self._cancel.is_set(),
                   "last_improved": self.last_improved, "improved": self.found_better,
                   "cap": "\n".join(filter(None, [blocked, *self.notes, self._nozzle_note(res)])),
                   "hints": "\n".join(filter(None, [*self.hints, self._cap_note(res)])),
                   "margin_change": [margin["start"], edge] if margin else None,
                   "min_gap": None if r.min_gap == float("inf") else round(r.min_gap, 3),
                   "min_edge": None if edge == float("inf") else round(edge, 3),
                   "poses": self._poses(res.placements)})
