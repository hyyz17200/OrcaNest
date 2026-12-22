"""UI-independent job controller used by the Orca plugin window.

Every public method returns immediately; work runs on one worker thread and
results are reported through ``post(dict)`` messages.
"""

from __future__ import annotations

from .i18n import count_text, tr

from math import gcd
import threading
from contextvars import copy_context
from copy import deepcopy
import traceback
from dataclasses import dataclass, field, replace
from typing import Callable

from . import clearance, pipeline
from .nesting import Cancelled, NestParams
from .project3mf import Scene

Post = Callable[[dict], None]


_LABELS = {
    "max_count": ("Quantity limit", "数量上限"),
    "spacing": ("Part spacing (mm)", "模型间距 (mm)"),
    "margin": ("Bed margin (mm)", "热床边距 (mm)"),
    "time_limit": ("Time limit (s)", "求解时间上限 (s)"),
    "rotation_step": ("Rotation", "旋转"),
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
    for key in ("max_count", "spacing", "margin", "time_limit", "rotation_step"):
        if key not in values or isinstance(values[key], bool):
            continue
        try:
            value = getattr(parse_params({key: values[key]}), key)
        except (ValueError, OverflowError):
            continue
        if key == "rotation_step" and value not in (0, 90, 180, 360):
            continue
        saved[key] = value
    return saved


@dataclass
class Resume:
    """Page inputs carried over a window that closed to measure the plate."""
    recipe: dict
    params: dict
    reaches: dict = field(default_factory=dict)
    error: str = ""


class Session:
    def __init__(self, post: Post):
        self.post = post
        self.project: Scene | None = None
        self.result: pipeline.JobResult | None = None
        self.projections = None
        self.memory = None
        self.request = None
        self._thread: threading.Thread | None = None
        self._cancel = threading.Event()
        self._inspect_lock = threading.Lock()
        self._inspecting = False
        self._next_inspection = None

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
        with self._inspect_lock:
            self._next_inspection = None

    # -------------------------------------------------------------- actions
    def load(self, project: Scene, path: str, config: dict, temporary: dict, last: Session | None = None,
             resume: Resume | None = None):
        """``last`` is the previous window's session, if it was closed without applying.

        Its result is offered again only while the project, plate and printer
        settings are exactly the same. Nothing else could be applied safely.
        ``resume`` holds the inputs of a window that closed to measure the plate.
        """
        if resume is not None and not (last and last.project and last.project.same_models(project)):
            changed = tr("The project changed while it was measured. Try again.", "实测期间工程有改动，请重新实测")
            resume = Resume({}, {}, error=resume.error or changed)
        if last is not None and last.project is not None and last.project.same_as(project):
            # A result belongs to its project object. Adopt that object with it.
            project = last.project
        else:
            last = None
        self.project = project
        self.projections = pipeline.Projections(project)
        self._spawn(self._load, path, config, temporary, last, resume)

    def discard(self):
        """The page dropped the shown result because an input changed."""
        if not self.busy:
            self.result = self.request = None

    def _load(self, path, config, temporary, last=None, resume=None):
        from ._compat import import_packingsolver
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
        inputs, notes, text = None, [], tr("Project loaded. Ready to optimize.", "已读取当前工程，可开始优化")
        if resume is not None:
            if resume.recipe or resume.params:
                inputs, notes, text = self._measured(resume)
            if last is not None and last.request != inputs:
                last = None
        elif last is not None:
            inputs = last.request
        if inputs:
            self.memory.update(clearance.parse(inputs[1].get("clearances", {}), self.project.objects))
        objects = [dict(o, eligible=o["id"] in self.project.targets)
                   for o in pipeline.list_objects(self.project)]
        divisor = gcd(*(o["instances"] for o in objects if o["eligible"])) or 1
        for o in objects:
            o["quantity"] = o["instances"] // divisor if o["eligible"] else o["instances"]
            oid = o["id"]
            o["printable"] = oid in self.project.object_settings
            o["clearance"] = self.memory.values.get(oid, 0.0)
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
        if inputs:
            self.post({"type": "restore", "recipe": inputs[0], "params": inputs[1], "notes": notes})
        for line in notes:
            self.post({"type": "log", "line": line})
        if last is not None:
            self.result, self.request = last.result, last.request
            self._post_template(self.result.job, self.result.params)
            self._post_result(self.result)
            if resume is None:
                amount = self._amount(self.result)
                text = tr(f"Restored the last result · {amount}", f"已恢复上次结果 · {amount}")
        self.post({"type": "status", "state": "idle", "text": text})
        if resume is not None and resume.error:
            self.post({"type": "notice", "text": resume.error})

    def _measured(self, resume):
        """Merge measured reserves into the page's inputs. Return them with a note per object."""
        clearances = dict(resume.params.get("clearances", {}))
        self.memory.changed_pose -= resume.reaches.keys()
        notes, crowded = [], False
        for oid, reach in resume.reaches.items():
            old, value = clearances.get(oid, 0.0), reach.reserve
            if reach.crowded and value < old:
                value = old  # the brim was cut short, so the smaller value proves nothing
            crowded |= reach.crowded
            clearances[oid] = value
            parts = [f"{label} {mm:.1f}" for label, mm in ((tr("brim", "Brim"), reach.brim), (tr("support", "支撑"), reach.support)) if mm]
            found = " · ".join(parts) or tr("nothing outside the outline", "投影外无 Brim 或支撑")
            notes.append(f"{self.project.objects[oid].name} · {found} · {old:g} → {value:g} mm")
        if crowded:
            notes.append(tr("Parts are too close together, so brims may be cut short. Apply a wider layout and measure again.",
                            "零件挨得太近，Brim 可能被截短。应用更宽松的排版后请再测一次"))
        text = tr("Reserves measured from the slice", "已按切片实测填写预留") if notes else tr("Ready to optimize", "请开始优化")
        return (resume.recipe, {**resume.params, "clearances": clearances}), notes, text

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
        self.request = (recipe, deepcopy(params))
        self.memory.update(extras)
        with self._inspect_lock:
            self._next_inspection = None
        avoid = bool(params.get("avoid_prime_tower", self.project.avoid_prime_tower))
        self._spawn(self._run, recipe, replace(p, max_count=min(limit, p.max_count)), avoid, extras)

    def _run(self, recipe, params: NestParams, avoid_tower: bool, extras: dict[str, float]):
        self.post({"type": "status", "state": "busy", "text": tr("Preparing layout…", "正在准备排版…")})
        job = pipeline.prepare(self.project, recipe, avoid_prime_tower=avoid_tower, projections=self.projections,
                               clearances=extras)
        self._post_template(job, params)

        def progress(placements):
            # A burst can contain the last improvement of a long search. Never
            # discard a new best based on how recently the previous one arrived.
            self.post({"type": "progress", "poses": self._poses(placements)})

        def log(line):
            self.post({"type": "log", "line": line})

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
                   "limit": params.time_limit, "ids": list(job.ids)})

    def _post_result(self, res):
        r = res.report
        self.post({"type": "result", "count": res.count, "sets": res.sets, "solver_count": res.solver_count,
                   "elapsed": round(res.elapsed, 1), "valid": r.ok, "cap": self._cap_note(res),
                   "min_gap": None if r.min_gap == float("inf") else round(r.min_gap, 3),
                   "min_edge": None if r.min_edge == float("inf") else round(r.min_edge, 3),
                   "poses": self._poses(res.placements)})
