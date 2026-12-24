"""UI-independent job controller used by the Orca plugin window.

Every public method returns immediately; work runs on one worker thread and
results are reported through ``post(dict)`` messages.
"""

from __future__ import annotations

from .i18n import count_text, tr

from math import gcd
import os
import threading
import time
from contextvars import copy_context
from copy import deepcopy
import traceback
from dataclasses import replace
from typing import Callable

from . import clearance, pipeline, supports
from ._compat import import_packingsolver, program, quiet_imports
from .geometry import place
from .nesting import Cancelled, NestParams
from .project3mf import Scene
from .supports import Pose

Post = Callable[[dict], None]


_LABELS = {
    "max_count": ("Quantity limit", "数量上限"),
    "spacing": ("Part spacing (mm)", "模型间距 (mm)"),
    "margin": ("Bed margin (mm)", "热床边距 (mm)"),
    "time_limit": ("Time limit (s)", "求解时间上限 (s)"),
    "rotation_step": ("Rotation", "旋转"),
    "support_rotation": ("Rotation with support", "有支撑件旋转"),
}
_ROTATIONS = {"rotation_step": (0, 45, 90, 180, 360), "support_rotation": (90, 360)}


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
    count = _num(params, "max_count", 60, 1, 1000)
    if not float(count).is_integer():
        raise ValueError(tr("The quantity limit must be a whole number.", "数量上限必须是整数"))
    p = NestParams(
        max_count=int(count),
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
            saved[key] = getattr(parse_params({key: values[key]}), key)
        except (ValueError, OverflowError):
            continue
    for key, choices in _ROTATIONS.items():
        try:
            if float(values[key]) in choices:
                saved[key] = float(values[key])
        except (KeyError, TypeError, ValueError):
            continue
    if isinstance(values.get("avoid_supports"), bool):
        saved["avoid_supports"] = values["avoid_supports"]
    return saved


class Session:
    def __init__(self, post: Post):
        self.post = post
        self.project: Scene | None = None
        self.result: pipeline.JobResult | None = None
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
        self.notes = []         # about support that does not fit on the bed

    # -------------------------------------------------------------- plumbing
    @property
    def busy(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _spawn(self, fn, *args):
        if self.busy:
            self.post({"type": "error", "message": tr("OrcaNest is busy. Wait, or press Stop.", "OrcaNest 正在运算，请稍候或先停止")})
            return
        self._cancel.clear()

        def run():
            try:
                fn(*args)
            except Cancelled:
                self.post({"type": "status", "state": "idle", "text": tr("Stopped", "已停止")})
            except Exception as e:
                traceback.print_exc()
                self.post({"type": "error", "message": error_text(e)})

        self._thread = threading.Thread(target=copy_context().run, args=(run,), name="OrcaNest worker", daemon=True)
        self._thread.start()

    def join(self, timeout: float | None = None):
        if self._thread:
            self._thread.join(timeout)

    def cancel(self):
        self._cancel.set()
        if self.waiting is not None:
            self.waiting = None
            self.post({"type": "status", "state": "idle", "text": tr("Stopped", "已停止")})
        with self._inspect_lock:
            self._next_inspection = None

    # -------------------------------------------------------------- actions
    def load(self, project: Scene, path: str, config: dict, temporary: dict, last: Session | None = None,
             outlines: dict | None = None):
        """``last`` is the previous window's session, if it was closed without applying.

        Its result is offered again only while the project, plate and printer
        settings are exactly the same. Nothing else could be applied safely.
        ``outlines`` keeps support outlines from one window to the next.
        """
        if outlines is not None:
            self.outlines = outlines
        if last is not None and last.project is not None and last.project.same_as(project):
            # A result belongs to its project object. Adopt that object with it.
            project = last.project
        else:
            last = None
        self.project = project
        self.projections = pipeline.Projections(project)
        self._spawn(self._load, path, config, temporary, last)

    def discard(self):
        """The page dropped the shown result because an input changed."""
        if not self.busy:
            self.result = self.request = None

    def _load(self, path, config, temporary, last=None):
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
            if last.busy or not (last.request and last.result and last.result.report.ok and last.result.sets):
                last = None
        objects = [dict(o, eligible=o["id"] in self.project.targets)
                   for o in pipeline.list_objects(self.project)]
        divisor = gcd(*(o["instances"] for o in objects if o["eligible"])) or 1
        for o in objects:
            o["quantity"] = o["instances"] // divisor if o["eligible"] else o["instances"]
            oid = o["id"]
            o["printable"] = oid in self.project.object_settings
            o["support"] = oid in self.project.supported
            o["clearance"] = self.memory.values.get(oid, 0.0)
            o["unsure"] = oid in self.memory.unsure
            o["changed_pose"] = oid in self.memory.changed_pose
            o["brim"] = clearance.brim_estimate(self.project.object_settings.get(oid, {}))
        self.post({"type": "status", "state": "loading", "text": tr("Preparing plate preview…", "正在生成当前盘预览…")})
        self.post({"type": "loaded", "objects": objects, "max_clearance": clearance.MAX_CLEARANCE,
                   "svg": pipeline.original_preview(self.projections, self._cancel),
                   "filaments": sorted(self.project.filaments),
                   "avoid_prime_tower": self.project.avoid_prime_tower,
                   "bed": {"w": round(w, 2), "h": round(h, 2),
                           "prime_tower": bed.prime_tower is not None},
                   "warnings": pipeline.project_warnings(self.project)})
        text = tr("Project loaded. Ready to optimize.", "已读取当前工程，可开始优化")
        if last is not None:
            self.result, self.request, self.notes = last.result, last.request, last.notes
            self.post({"type": "restore", "recipe": self.request[0], "params": self.request[1]})
            self._post_template(self.result.job, self.result.params)
            self._post_result(self.result)
            amount = self._amount(self.result)
            text = tr(f"Restored the last result · {amount}", f"已恢复上次结果 · {amount}")
        self.post({"type": "status", "state": "idle", "text": text})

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
                                              _num(params, "margin", 3, 0, 50),
                                              params.get("avoid_prime_tower", self.project.avoid_prime_tower))
            except Exception as exc:
                traceback.print_exc()
                data = {"error": str(exc)}
            self.post({"type": "inspection", "revision": revision, **data})

    def start(self, recipe: dict, params: dict):
        self.result = self.request = None
        if not isinstance(recipe, dict) or not recipe or not self.project.targets.issuperset(recipe):
            raise ValueError(tr("Select eligible objects on this plate.", "请勾选当前盘可排版的零件"))
        if any(type(q) is not int or not 1 <= q <= 1000 for q in recipe.values()):
            raise ValueError(tr("Enter a whole number from 1 to 1000 per set.", "每套用量必须是 1 到 1000 的整数"))
        p = parse_params(params)
        extras = clearance.parse(params.get("clearances", {}), self.project.objects)
        # JS sorts numeric object keys. Use the same order as the displayed rows.
        recipe = {oid: recipe[oid] for oid in self.project.objects if oid in recipe}
        limit = min(self.project.capacity(oid) // q for oid, q in recipe.items())
        if not limit:
            raise ValueError(tr("Orca allows up to 1000 instances per object.", "实例数量超出 Orca 每个模型 1000 个的上限"))
        # Support is generated anew for every rotation. Quarter turns cover most needs.
        turns = (0, 90, 180, 270) if _num(params, "support_rotation", 90, 0, 360) == 90 else (0,)
        angles = {oid: turns for oid in recipe if oid in self.project.supported}
        avoid_supports = params.get("avoid_supports", True) is not False
        poses = [Pose(oid, 0, angle) for oid in angles for angle in turns]
        poses += [Pose(oid, i) for oid in self.project.supported if oid not in recipe
                  for i, item in enumerate(self.project.objects[oid].items) if item.printable]
        keys = {pose: self.project.outline_key(pose) for pose in poses} if avoid_supports else {}
        self.request = (recipe, deepcopy(params))
        self.memory.update(extras, avoid_supports)
        with self._inspect_lock:
            self._next_inspection = None
        avoid_tower = bool(params.get("avoid_prime_tower", self.project.avoid_prime_tower))
        work = recipe, replace(p, max_count=min(limit, p.max_count)), avoid_tower, extras, angles, keys
        if self.outlines.keys() >= set(keys.values()):
            self._spawn(self._run, *work)
        else:
            # Only the UI thread can export the project, and Orca stands still
            # meanwhile. Let the page say so before it asks for the copy.
            self.waiting = work
            self.post({"type": "copy"})

    def copied(self, storage: str, export: Callable[[str], None]):
        """Go on with the search that waits for a project copy. Call on the UI thread."""
        work, self.waiting = self.waiting, None
        if work is None:
            return  # stopped meanwhile
        folder = supports.workspace(storage)
        try:
            export(os.path.join(folder.name, supports.COPY))
        except BaseException:
            folder.cleanup()
            raise
        self._spawn(self._run, *work, folder)

    def _extract(self, keys: dict, folder: str):
        """Slice the missing poses, each distinct one once."""
        missing = {key: pose for pose, key in keys.items() if key not in self.outlines}
        self.post({"type": "extract", "count": len(missing)})
        started = time.time()
        models = {pose: place(self.projections.local(pose.oid, pose.item), pose.angle, 0, 0)
                  for pose in missing.values()}
        try:
            copy = supports.Copy(os.path.join(folder, supports.COPY), self.project, program(), self._cancel)
            found = supports.Extractor(copy, self.project.bed(), models).run()
        except supports.SliceError as exc:
            raise RuntimeError(str(exc) + tr("\nClear Keep clear of real supports to lay out with reserves only.",
                                             "\n可以取消勾选「避让实际支撑」，只按模型和手填预留排版。")) from exc
        self.outlines.update((key, found[pose]) for key, pose in missing.items())
        self.post({"type": "log", "line": tr(f"Support outlines · {len(missing)} poses · {time.time() - started:.1f} s",
                                             f"支撑轮廓 · {len(missing)} 个朝向 · 用时 {time.time() - started:.1f} 秒")})

    def _clipped(self, recipe, outlines) -> list[str]:
        notes = []
        for pose, outline in outlines.items():
            if outline.clipped:
                name = self.project.objects[pose.oid].name
                notes.append(tr(f"{name} · Turned by {pose.angle}° it does not fit on the bed with its support, so this rotation is not used.",
                                f"「{name}」转 {pose.angle}° 后连同支撑放不进热床，未使用这个方向") if pose.oid in recipe else
                             tr(f"{name} · Its support reaches the edge of the bed. Check it after slicing.",
                                f"「{name}」的支撑碰到了热床边缘，请在切片后核对"))
        return list(dict.fromkeys(notes))

    def _run(self, recipe, params: NestParams, avoid_tower: bool, extras: dict[str, float], angles: dict, keys: dict,
             folder=None):
        self.post({"type": "status", "state": "busy", "text": tr("Preparing layout…", "正在准备排版…")})
        if folder is not None:
            with folder:
                self._extract(keys, folder.name)
            self.post({"type": "status", "state": "busy", "text": tr("Preparing layout…", "正在准备排版…")})
        outlines = {pose: self.outlines[key] for pose, key in keys.items()}
        while len(self.outlines) > 1000:
            self.outlines.pop(next(iter(self.outlines)))
        self.notes = self._clipped(recipe, outlines)
        job = pipeline.prepare(self.project, recipe, avoid_prime_tower=avoid_tower, projections=self.projections,
                               clearances=extras, angles=angles, outlines=outlines)
        self._post_template(job, params)

        def progress(placements):
            # A burst can contain the last improvement of a long search. Never
            # discard a new best based on how recently the previous one arrived.
            self.post({"type": "progress", "poses": self._poses(placements)})

        def log(line):
            self.post({"type": "log", "line": line})

        if (left := self.project.shrinkage[0]) != 100:
            log(tr(f"Shrinkage {left:g}% · Outlines have the size that Orca prints", f"收缩率 {left:g}% · 轮廓已按 Orca 放大后的打印尺寸计算"))
        for oid, fp in zip(job.ids, job.footprints):
            if fp.outlines:
                name, whole = self.project.objects[oid].name, max(g.area for g in fp.outlines.values())
                log(tr(f"Support · {name} · Projection {fp.exact.area:.0f} mm², with support up to {whole:.0f} mm²",
                       f"支撑 · {name} · 投影 {fp.exact.area:.0f} mm²，含支撑最大 {whole:.0f} mm²"))
        for note in self.notes:
            log(note)
        log(tr(f"Per set {' + '.join(map(str, job.quantities))} · Time limit {params.time_limit:g} s", f"每套用量 {' + '.join(map(str, job.quantities))} · 时间上限 {params.time_limit:g} 秒"))
        for oid, value in extras.items():
            if value:
                label = self.project.objects[oid].name
                fixed = "" if oid in recipe else tr(" (fixed)", "（固定）")
                log(tr(f"Extra clearance · {label}{fixed} +{value:g} mm", f"单侧预留 · {label}{fixed} +{value:g} mm"))
        res = pipeline.run(job, params, cancel=self._cancel, on_layout=progress, on_log=log)
        self.result = res
        self._post_result(res)
        status = tr("Stopped", "已停止") if self._cancel.is_set() else tr("Done", "已完成")
        quantity = self._amount(res)
        if note := self._cap_note(res):
            log(note)
        log(tr(f"{status} · Validated {quantity} · {res.elapsed:.1f} s", f"{status} · 校验后 {quantity} · 用时 {res.elapsed:.1f} 秒"))
        self.post({"type": "status", "state": "idle",
                   "text": f"{status} · {quantity}" if res.count else tr(f"{status} · No complete layout found", f"{status} · 未找到完整的可用布局")})

    # -------------------------------------------------------------- messages
    @staticmethod
    def _poses(placements):
        return [[p.x, p.y, p.angle, p.part] for p in placements]

    @staticmethod
    def _amount(res) -> str:
        quantity = count_text(res.count)
        if sum(res.job.quantities) > 1:
            quantity = count_text(res.sets, sets=True) + tr(" · ", "，共 ") + quantity
        return quantity

    def _cap_note(self, res) -> str:
        """Say so when a quantity limit, not the plate, ended the search."""
        limit, per_set = res.params.max_count, sum(res.job.quantities)
        if res.solver_count < limit * per_set or res.area_sets <= limit:
            return ""
        many = per_set > 1
        reached = count_text(limit, sets=many)
        if parse_params(self.request[1]).max_count > limit or limit >= 1000:
            return tr(f"Stopped at {reached}. Orca allows up to 1000 instances per object.",
                      f"已排到 {reached}，达到 Orca 每个模型 1000 个实例的上限")
        room = count_text(res.area_sets, sets=many)
        return tr(f"Stopped at your limit of {reached}. The plate may hold more, up to about {room} by area. "
                  "Raise the limit and optimize again.",
                  f"已达到设定的上限 {reached}，盘上可能还放得下更多（按面积估算最多约 {room}）。可调高上限后重新优化")

    def _post_template(self, job, params: NestParams):
        self.post({"type": "preview", "svg": pipeline.preview_template(job, params),
                   "limit": params.time_limit, "ids": list(job.ids),
                   "turned": [bool(fp.outlines) for fp in job.footprints]})

    def _post_result(self, res):
        r = res.report
        self.post({"type": "result", "count": res.count, "sets": res.sets, "solver_count": res.solver_count,
                   "elapsed": round(res.elapsed, 1), "valid": r.ok,
                   "cap": "\n".join(filter(None, [*self.notes, self._cap_note(res)])),
                   "min_gap": None if r.min_gap == float("inf") else round(r.min_gap, 3),
                   "min_edge": None if r.min_edge == float("inf") else round(r.min_edge, 3),
                   "poses": self._poses(res.placements)})
