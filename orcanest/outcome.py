"""Original-plate accounting and strict incumbent checks, without deleting parts."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

import numpy as np

from . import geometry as geo, validator
from .project3mf import Placement
from .i18n import count_text, object_text, tr


@dataclass
class Baseline:
    count: int = 0
    sets: int = 0
    valid: bool = False
    fixed_valid: bool = True
    objects: bool = False
    kept_objects: bool = False
    reason: str = "unavailable"
    retained: int = 0
    counts: tuple[int, ...] = ()
    fixed_issues: int = 0
    filling: bool = False
    placements: list[Placement] = field(default_factory=list, repr=False)

    def message(self):
        return {key: getattr(self, key) for key in ("count", "sets", "valid", "fixed_valid", "objects",
                                                   "kept_objects", "reason", "retained", "counts", "fixed_issues")} | {
            "notice": self.notice()}

    def notice(self):
        """What to look at among the parts that stay, or nothing."""
        if self.fixed_valid:
            return ""
        if n := self.fixed_issues:
            return tr(f"{n} conflict{'' if n == 1 else 's'} among parts that stay. Please check.",
                      f"{'保留' if self.filling else '未勾选'}的零件有 {n} 处距离不足，请核对")
        return tr("A part that stays has support at the edge of the bed. Please check.",
                  f"{'保留' if self.filling else '未勾选'}的零件有支撑碰到热床边缘，请核对")


def rules(job):
    return dict(clearances=tuple(fp.clearance for fp in job.footprints),
                obstacle_clearances=job.obstacle_clearances, hull_free=job.bed.hull_free)


def allowed(fp, angle, step):
    angles = fp.angles
    if not angles and step:
        n = max(1, round(360 / step))
        angles = tuple(i * 360 / n for i in range(n))
    return not angles or any(abs((angle - a + 180) % 360 - 180) < 1e-5 for a in angles)


def same_geometry(a, b):
    """Whether continued timing/search history still describes the same constraints."""
    return (a.ids == b.ids and a.quantities == b.quantities and a.kept == b.kept and a.bed == b.bed
            and a.obstacles == b.obstacles and a.obstacle_clearances == b.obstacle_clearances
            and a.fixed_clipped == b.fixed_clipped and a.fixed_models == b.fixed_models
            and all((x.exact, x.clearance, x.angles, x.outlines) == (y.exact, y.clearance, y.angles, y.outlines)
                    for x, y in zip(a.footprints, b.footprints)))


def verified(job, params, placements):
    return checked_report(job, params, placements) is not None


def checked_report(job, params, placements):
    """Accept the entire incumbent or reject it. Never legalize an incumbent."""
    if not placements:
        return None
    counts = [0] * len(job.ids)
    for p in placements:
        if (type(p.part) is not int or not 0 <= p.part < len(counts)
                or not np.isfinite([p.x, p.y, p.angle]).all()
                or not allowed(job.footprints[p.part], p.angle, params.rotation_step)):
            return None
        counts[p.part] += 1
    sets = min(n // q for n, q in zip(counts, job.quantities))
    if not 0 < sets <= params.max_count or counts != [sets * q for q in job.quantities]:
        return None
    report = validator.check(job.footprints, placements, job.bed.shape, params.spacing, params.margin,
                             job.obstacles, **rules(job))
    if not report.ok:
        return None
    # This is the same count/other-plate preflight used before applying. No host writes.
    if hasattr(job.project, "_plan_object"):
        try:
            for i, oid in enumerate(job.ids):
                job.project._plan_object(oid, [p for p in placements if p.part == i], bool(job.kept))
        except ValueError:
            return None
    return report


def fewest_sets(project, recipe):
    """The least sets that Orca can write back, with the part that asks for them and its copies."""
    if not hasattr(project, "fewest"):
        return 0, None, 0
    return max((-(-copies // q), oid, copies) for oid, q in recipe.items() for copies in [project.fewest(oid)])


def fewest_text(project, oid, copies):
    name = project.objects[oid].name
    return tr(f"{name} · This plate has to keep at least {copies} copies. Orca only removes copies from the end of its list, and fewer would remove some outside this plate.",
              f"「{name}」本盘至少要保留 {copies} 件。Orca 只能从列表末尾删除副本，再少就会删到本盘以外的副本。")


def unwritable(result):
    """Why Orca could not write this layout back although it is valid, or nothing."""
    job = result.job
    if job.kept or not result.count:
        return ""
    sets, oid, copies = fewest_sets(job.project, dict(zip(job.ids, job.quantities)))
    if result.sets >= sets:
        return ""
    return tr("This layout cannot be applied. ", "这个布局不能应用。") + fewest_text(job.project, oid, copies) + tr(
        "\nSearch longer, reduce the spacing, or first select the copies on this plate in Orca and use Set as An Individual Object.",
        "\n请延长搜索、减小间距，或先在 Orca 中选中本盘的副本，右键「设置为独立对象」。")


def assess(job, params):
    project, baseline = job.project, Baseline(filling=bool(job.kept))
    if project is None:
        return baseline
    objects = project.objects
    counts = [sum(item.printable for item in objects[oid].items) for oid in job.ids]
    baseline.counts = tuple(counts)
    baseline.count = job.kept or sum(counts)
    baseline.sets = min(n // q for n, q in zip(counts, job.quantities))
    compound = lambda o: sum(o.parts.get(c.objectid, "normal_part") == "normal_part" for c in o.components) > 1
    baseline.objects = any(compound(objects[oid]) for oid in job.ids)
    start = job.fixed_start
    fixed, extras = job.obstacles[start:], job.obstacle_clearances[start:]
    expected = sum(item.printable for oid, o in objects.items() if job.kept or oid not in job.ids for item in o.items)
    baseline.retained = expected
    # A mesh can contain an entire assembly even when it has only one volume.
    # Count retained instances as layout objects without decomposing their bodies.
    baseline.kept_objects = bool(expected)
    fixed_report = validator.check_shapes(
        fixed, list(extras), job.bed.shape, params.spacing, params.margin, job.obstacles[:start],
        job.obstacle_clearances[:start])
    baseline.fixed_issues = len(fixed_report.violations)
    baseline.fixed_issues += max(0, expected - len(fixed))
    if job.bed.hull_free is not None:
        baseline.fixed_issues += len(validator.check_hulls(
            [job.fixed_models.get(i, shape) for i, shape in enumerate(job.obstacles) if i >= start], job.bed.hull_free))
    baseline.fixed_valid = not job.fixed_clipped and len(fixed) == expected and not baseline.fixed_issues
    if job.kept:
        baseline.valid, baseline.reason = baseline.fixed_valid, "ok" if baseline.fixed_valid else "constraints"
        return baseline
    poses, supported_pose = [], True
    for part, oid in enumerate(job.ids):
        first = objects[oid].items[0].transform
        for item in objects[oid].items:
            if not item.printable:
                continue
            relative = item.transform[:3, :3] @ np.linalg.inv(first[:3, :3])
            angle = math.degrees(math.atan2(relative[1, 0], relative[0, 0])) % 360
            expected_pose = geo.rotation_z(angle) @ first
            expected_pose[:2, 3] = item.transform[:2, 3]
            if not np.allclose(expected_pose, item.transform, atol=1e-5, rtol=0):
                supported_pose = False
            poses.append(Placement(angle, *map(float, item.transform[:2, 3]), part))
    baseline.placements = poses
    # Normal search checks selected parts against each other and every obstacle.
    # Problems internal to fixed objects are a separate warning, not a stricter
    # gate on the incumbent than on a newly searched arrangement.
    baseline.valid = supported_pose and verified(job, params, poses)
    baseline.reason = "ok" if baseline.valid else "constraints"
    return baseline


def details(result):
    """Shared final-result accounting for the window, log and command line."""
    b = result.baseline
    if b is None or b.reason == "unavailable":
        return ""
    if not result.count:
        return comparison(result)
    def units(n, objects=False):
        return object_text(n) if objects else count_text(n)
    def amount(n, sets):
        text = units(n, b.objects)
        return tr(f"{sets} complete set{'' if sets == 1 else 's'} · ", f"{sets} 完整套 · ") + text if sum(result.job.quantities) > 1 else text
    keep = bool(result.job.kept)
    original = tr("kept ", "保留 ") + units(b.count, b.kept_objects) if keep else amount(b.count, b.sets)
    delta = result.count if keep else result.count - b.count
    change = (("+" + units(delta, b.objects)) if delta >= 0 else less_text(result))
    if b.valid and b.count:
        scope = tr(" by layout-object count", "，按排版对象数") if keep and b.kept_objects else ""
        change += f" ({100 * delta / b.count:+.1f}%{scope})"
    text = tr(f"Original baseline: {original}", f"优化前基线：{original}")
    if not b.valid:
        text += tr(" (does not meet current constraints)", "（不符合当前约束）")
    text += "\n" + (tr("Qualified additions: ", "合格新增：") if keep else tr("Qualified result: ", "合格结果："))
    text += amount(result.count, result.sets) + tr(f" · Change {change}", f" · 数量变化 {change}")
    if not keep and sum(result.job.quantities) > 1:
        text += " · " + ("+" if result.sets >= b.sets else "") + count_text(result.sets - b.sets, sets=True)
    if not b.valid:
        text += tr("\nCounts only; the original plate is not a qualified comparison.", "\n仅对照数量，原盘不作为合格提升基准")
    if not b.fixed_valid:
        text += (tr("\nThe retained layout does not meet current constraints. Only additions were checked.",
                    "\n保留盘面不符合当前约束；合格仅指新增部分") if keep else
                 tr("\nThe retained layout does not meet current constraints. Qualification covers the movable parts only.",
                    "\n保留盘面不符合当前约束；合格仅指本次排版部分"))
    if not keep and b.retained:
        text += tr("\nAlso kept: ", "\n另保留：") + units(b.retained, b.kept_objects)
    lost = reduction(result)["objects"]
    if lost:
        text += tr("\nFewer copies: ", "\n减件对象：") + tr(", ", "、").join(map(_loss, lost))
    return text


def reduction(result):
    b = result.baseline
    if not b or result.job.kept or not result.count:
        return dict(count=0, sets=0, objects=[], any=False)
    counts = [sum(p.part == i for p in result.placements) for i in range(len(result.job.ids))]
    project_objects = getattr(result.job.project, "objects", {})
    lost = [dict(id=oid, name=getattr(project_objects.get(oid), "name", oid), before=before, after=after)
            for oid, before, after in zip(result.job.ids, b.counts, counts) if before > after]
    count, sets = max(0, b.count - result.count), max(0, b.sets - result.sets)
    return dict(count=count, sets=sets, objects=lost, any=bool(count or sets))


def _loss(entry):
    name = re.sub(r"\.(stl|step|stp|obj|3mf|amf)$", "", entry["name"], flags=re.IGNORECASE) or entry["name"]
    return name + tr(": ", "：") + f"{entry['before']} → {entry['after']}"


def less_text(result):
    lost = reduction(result)
    amount = count_text(lost["count"])
    if lost["sets"] and sum(result.job.quantities) > 1:
        amount = count_text(lost["sets"], sets=True) + "/" + amount
    return tr(f"{amount} fewer than before", f"比原来少 {amount}")


def comparison(result):
    """One concise visible line; the full accounting belongs in the tooltip."""
    b, kit, keep = result.baseline, sum(result.job.quantities) > 1, bool(result.job.kept)
    def units(n, objects=False):
        return object_text(n) if objects else count_text(n)
    def amount(n, sets):
        return (count_text(sets, sets=True) + "/" if kit else "") + units(n, bool(b and b.objects))
    if not b or b.reason == "unavailable":
        return amount(result.count, result.sets) if result.count else tr("No usable layout found", "未找到可用布局")
    original = units(b.count, b.kept_objects) if keep else amount(b.count, b.sets)
    if not result.count:
        return (tr(f"No additions found · {original} kept", f"未找到新增布局 · 保留 {original}") if keep else
                tr(f"No usable layout · originally {original}", f"未找到可用布局 · 原 {original}"))
    if keep:
        text = tr(f"Added {amount(result.count, result.sets)} · kept {original}",
                  f"新增 {amount(result.count, result.sets)} · 保留 {original}")
        delta = result.count
    else:
        delta = result.count - b.count
        change = less_text(result) if delta < 0 else tr("unchanged", "持平") if not delta else "+" + units(delta, b.objects)
        if kit and delta > 0:
            change = "+" + count_text(result.sets - b.sets, sets=True) + "/" + change
        text = amount(result.count, result.sets) + " · " + change + tr(f" · was {original}", f" · 原 {original}")
    if b.valid and b.count:
        scope = tr(" objects", " 对象数") if keep and b.kept_objects else ""
        text += f" ({100 * delta / b.count:+.1f}%{scope})"
    return text


def warnings(result) -> list[str]:
    """For the log. The page shows the first two itself, also while the search runs, and the last one in the tooltip."""
    b, lost, notes = result.baseline, reduction(result)["objects"], []
    if b and b.notice():
        notes.append(b.notice())
    if lost and len(result.job.ids) > 1:
        notes.append(tr("Fewer copies: ", "减件对象：") + tr(", ", "、").join(map(_loss, lost)))
    if b and not b.valid and b.reason != "unavailable" and not result.job.kept:
        notes.append(tr("The layout from before does not fit these settings.", "原来的排列不符合现在的设置"))
    return notes


def pose_text(changes) -> str:
    return changes and tr("All copies will lie like the first one, at the same height: ", "所有副本的朝向和高度会和首个副本一样：") + tr(
        ", ", "、").join(entry["name"] for entry in changes)


def pose_changes(project, recipe, keep=False):
    """Copies that Apply will turn over or lift, because all of them get the face and height of the first."""
    changes = []
    if keep:
        return changes
    for oid in recipe:
        obj = project.objects[oid]
        first, height = obj.items[0].transform[:3, :3], obj.items[0].transform[2, 3]
        different = []
        for i, item in enumerate(obj.items[1:], 2):
            relative = item.transform[:3, :3] @ np.linalg.inv(first)
            angle = math.degrees(math.atan2(relative[1, 0], relative[0, 0]))
            if (abs(item.transform[2, 3] - height) > .01
                    or not np.allclose(geo.rotation_z(angle)[:3, :3] @ first, item.transform[:3, :3], rtol=0, atol=1e-5)):
                different.append(i)
        if different:
            changes.append(dict(id=oid, name=obj.name, instances=different))
    return changes
