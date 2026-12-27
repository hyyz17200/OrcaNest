"""Original-plate accounting and strict incumbent checks, without deleting parts."""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from . import geometry as geo, validator
from .project3mf import Placement
from .i18n import count_text, tr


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
    placements: list[Placement] = field(default_factory=list, repr=False)

    def message(self):
        return {key: getattr(self, key) for key in ("count", "sets", "valid", "fixed_valid", "objects",
                                                   "kept_objects", "reason", "retained", "counts", "fixed_issues")}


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
    """Accept the entire incumbent or reject it. Never legalize an incumbent."""
    if not placements:
        return False
    counts = [0] * len(job.ids)
    for p in placements:
        if (type(p.part) is not int or not 0 <= p.part < len(counts)
                or not np.isfinite([p.x, p.y, p.angle]).all()
                or not allowed(job.footprints[p.part], p.angle, params.rotation_step)):
            return False
        counts[p.part] += 1
    sets = min(n // q for n, q in zip(counts, job.quantities))
    if not 0 < sets <= params.max_count or counts != [sets * q for q in job.quantities]:
        return False
    if not validator.check(job.footprints, placements, job.bed.shape, params.spacing, params.margin,
                           job.obstacles, **rules(job)).ok:
        return False
    # This is the same count/other-plate preflight used before applying. No host writes.
    if hasattr(job.project, "_plan_object"):
        try:
            for i, oid in enumerate(job.ids):
                job.project._plan_object(oid, [p for p in placements if p.part == i], bool(job.kept))
        except ValueError:
            return False
    return True


def assess(job, params):
    project, baseline = job.project, Baseline()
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
        return tr(f"{n} layout objects", f"{n} 个排版对象") if objects else count_text(n)
    def amount(n, sets):
        text = units(n, b.objects)
        return tr(f"{sets} complete sets · ", f"{sets} 完整套 · ") + text if sum(result.job.quantities) > 1 else text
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
        text += tr(f" · {result.sets - b.sets:+d} sets", f" · {result.sets - b.sets:+d} 套")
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
        text += tr("\nFewer copies: ", "\n减件对象：") + ", ".join(f"{o['name']} -{o['count']}" for o in lost)
    return text


def reduction(result):
    b = result.baseline
    if not b or result.job.kept or not result.count:
        return dict(count=0, sets=0, objects=[], any=False)
    counts = [sum(p.part == i for p in result.placements) for i in range(len(result.job.ids))]
    project_objects = getattr(result.job.project, "objects", {})
    lost = [dict(id=oid, name=getattr(project_objects.get(oid), "name", oid), count=before - after)
            for oid, before, after in zip(result.job.ids, b.counts, counts) if before > after]
    count, sets = max(0, b.count - result.count), max(0, b.sets - result.sets)
    return dict(count=count, sets=sets, objects=lost, any=bool(count or lost))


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
        return tr(f"{n} layout objects", f"{n} 个排版对象") if objects else count_text(n)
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
            change = f"+{result.sets - b.sets} " + tr("sets/", "套/") + change
        text = amount(result.count, result.sets) + " · " + change + tr(f" · was {original}", f" · 原 {original}")
    if b.valid and b.count:
        scope = tr(" objects", " 对象数") if keep and b.kept_objects else ""
        text += f" ({100 * delta / b.count:+.1f}%{scope})"
    return text


def warning(result, *, include_reduction=True):
    b, notes = result.baseline, []
    if b and not b.fixed_valid:
        issues = str(b.fixed_issues) if b.fixed_issues else ""
        notes.append(tr(f"Fixed objects need checking ({issues or 'support/edge'})",
                        f"{'保留' if result.job.kept else '未选固定'}对象有{issues}处问题，需核对" if issues else "固定对象的支撑或边界需核对"))
    if b and not b.valid:
        notes.append(tr("Original layout fails current constraints", "原布局不符合当前约束"))
    lost = reduction(result)
    if lost["any"] and (include_reduction or not lost["count"] or (
            sum(result.job.quantities) > 1 and not lost["sets"])):
        notes.append(less_text(result) if lost["count"] else tr("Some objects will have fewer copies", "部分对象将减件"))
    return " · ".join(notes)


def pose_changes(project, recipe, keep=False):
    """Warn about normalization of the placement face, excluding ordinary Z turns."""
    changes = []
    if keep:
        return changes
    for oid in recipe:
        obj = project.objects[oid]
        first = obj.items[0].transform[:3, :3]
        different = []
        for i, item in enumerate(obj.items[1:], 2):
            relative = item.transform[:3, :3] @ np.linalg.inv(first)
            angle = math.degrees(math.atan2(relative[1, 0], relative[0, 0]))
            if not np.allclose(geo.rotation_z(angle)[:3, :3] @ first, item.transform[:3, :3], rtol=0, atol=1e-5):
                different.append(i)
        if different:
            changes.append(dict(id=oid, name=obj.name, instances=different))
    return changes
