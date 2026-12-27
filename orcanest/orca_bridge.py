"""Read Orca references only on the UI thread. Mutate only through the Script worker."""
from __future__ import annotations

from .i18n import tr

import gettext
import hashlib
import math
import os
import re
import sys
import time
import traceback
from dataclasses import dataclass, field
from functools import cached_property

import numpy as np

from . import clearance, nozzles, tower
from .geometry import rotation_z
from .project3mf import SHRINKAGE, BuildItem, Component, ObjectInfo, Scene, has_support
from .settings import numbers, polygon, truthy

_FEATURES = ("outer_wall_filament_id", "inner_wall_filament_id", "sparse_infill_filament_id",
             "internal_solid_filament_id", "top_surface_filament_id", "bottom_surface_filament_id")
_KEYS = (
    "printable_area", "bed_exclude_area", "enable_wrapping_detection",
    "wrapping_exclude_area", "head_wrap_detect_zone", "enable_prime_tower",
    "print_sequence", "enable_support", "brim_type", "brim_width", "brim_object_gap",
    "raft_layers", "enforce_support_layers", "support_filament", "support_interface_filament", "brim_filament_id",
    "filament_colour", "filament_is_mixed", "filament_mixed_components", "enable_mixed_color_sublayer",
    "timelapse_type", "spiral_mode", *clearance.SKIRT, *nozzles.KEYS, *SHRINKAGE, *_FEATURES,
)


def _changed():
    return tr("The project or printer settings changed. Close and reopen OrcaNest.", "当前工程或打印配置已变化，请关闭后重新启动 OrcaNest。")


class StillRunning(RuntimeError):
    """Orca has not finished the call, so its effect on the project is unknown."""


def command(host, name, *, wait=60, **args):
    deadline = time.monotonic() + wait
    while True:
        try:
            reply = host.tools.call(name, args)
            break
        except Exception as exc:
            # Orca turns a call down if its window stays busy for ten seconds, as with a dense
            # plate, and says when nothing was done yet.
            if "safe to retry" not in str(exc) or time.monotonic() >= deadline:
                raise
            time.sleep(0.2)
    while reply.get("status") in ("running", "blocked_by_dialog"):
        if time.monotonic() >= deadline or reply["status"] == "blocked_by_dialog":
            raise StillRunning(tr(f"{name} is waiting for Orca job {reply['job']}. Check Orca before retrying.", f"{name} 仍在等待 Orca，任务 {reply['job']}。请检查 Orca，不要重复提交。"))
        reply = host.tools.call("app_wait", {"for": "job", "job": reply["job"], "timeout_s": 5})
    return reply


def screen_size(state) -> tuple[float, float]:
    """The screen that Orca is on, without the taskbar, in the units that create_window takes."""
    window = state["window"]
    x, y = (at + length / 2 for at, length in zip(window.get("position", (0, 0)), window["size"]))
    screens = sorted(state["displays"], key=lambda s: not s["primary"])
    screen = next((s for s in screens if s["x"] <= x < s["x"] + s["width"] and s["y"] <= y < s["y"] + s["height"]), screens[0])
    scale = screen["scale"] if state["platform"] == "windows" else 1    # physical pixels only there
    return screen["width"] / scale, screen["height"] / scale


def inventory(host):
    """Group all instances by object, retaining plate membership, IDs and poses."""
    rows = {}
    offset = 0
    while True:
        listing = command(host, "object_list", detail=True, offset=offset, limit=500)
        for plate in [*listing["plates"], {"index": -1, "objects": listing["outside"]}]:
            for row in plate["objects"]:
                obj = rows.setdefault(str(row["id"]), {
                    "index": row["index"], "parts": row["parts"], "instances": {},
                    "filament": row.get("filament", 1), "ranges": row.get("layer_config_ranges", []),
                    "thinnest": (row.get("layer_height_profile") or {}).get("min_height")})     # variable layer height
                for inst in row["instances"]:
                    obj["instances"][inst["index"]] = (plate["index"], inst)
        if "next_offset" not in listing:
            return rows
        offset = listing["next_offset"]


@dataclass(frozen=True)
class Plate:
    index: int
    name: str
    shift: tuple[float, float]
    tower: tuple[float, float] | None
    sequence: str
    changes: tuple[int, ...] = ()
    # How the filaments are shared out between nozzles. A layout depends on it only through the bed.
    grouping: str = field(default="", compare=False)
    nozzles: tuple[int, ...] = field(default=(), compare=False)     # of every slot, counted from 1
    order: tuple[int, ...] = field(default=(), compare=False)       # of the filaments in a layer, if the user fixed it
    vase: bool | None = field(default=None, compare=False)

    @property
    def label(self):
        return tr(f"Plate {self.index + 1}", f"第 {self.index + 1} 盘") + (f" · {self.name}" if self.name else "")


def current_plate(host):
    # Orca reports the world-space bounding box corner, not the printer's
    # local (0,0). Subtract the first plate's corner for centred beds too.
    plates = command(host, "plate_list", limit=500)["items"]
    first = next(p for p in plates if p["index"] == 0)
    active = next((p for p in plates if p["current"]), None)
    if active is None:
        raise ValueError(tr("Select a plate first.", "请先选择打印盘"))
    if active["locked"]:
        raise ValueError(tr(f"Unlock plate {active['index'] + 1} first.", f"第 {active['index'] + 1} 盘已锁定，请先解锁"))
    x, y = active["origin"]
    x0, y0 = first["origin"]
    tower = active.get("wipe_tower")
    changes = tuple(item["filament"] for item in active.get("layer_gcode", [])
                    if item["type"] == "change_filament" and item.get("filament"))
    fixed = active.get("other_layers_print_sequence") or [{}]       # the first layer has a setting of its own
    return Plate(active["index"], active["name"], (x - x0, y - y0),
                 tuple(tower) if tower else None, active["print_sequence"], changes,
                 active.get("filament_map_mode") or "", tuple(active.get("filament_map") or ()),
                 tuple(fixed[0].get("order", ())), active.get("spiral_mode"))


def _slot(value):
    try:
        return int(value)
    except (ValueError, TypeError):
        return 0


def assigned_filaments(row, settings, overrides, part_overrides):
    """Pre-slice assignments. Slot 0 inherits, and unused sidebar slots never count."""
    used = set()
    for part in row["parts"]:
        if part["type"] not in ("part", "modifier"):
            continue
        slot = _slot(part.get("filament"))
        if part["type"] == "part":
            slot = slot or _slot(row["filament"]) or 1
        used.add(slot)
        used.update(_slot(k) for k, n in part.get("painted", {}).get("mmu", {}).items() if n)
    for values in part_overrides:
        used.update(_slot(values.get(key)) for key in _FEATURES)
    for layer in row["ranges"]:
        used.update(_slot(layer["values"].get(k)) for k in ("extruder", *_FEATURES))
    config = {**settings, **overrides}
    keys = list(_FEATURES)
    if has_support(config):
        keys.extend(("support_filament", "support_interface_filament"))
    for key in keys:
        used.add(_slot(overrides.get(key)) or _slot(settings.get(key)))
    if config.get("brim_type", "no_brim") not in ("no_brim", ""):
        used.add(_slot(config.get("brim_filament_id")))
    return {slot for slot in used if slot > 0}


def mixed_filaments(settings) -> dict[int, set[int]]:
    """Slots that stand for a mix of others. Orca prints with those, never with the slot itself."""
    flags = numbers(settings.get("filament_is_mixed"))
    mixes = str(settings.get("filament_mixed_components") or "").split(";")
    return {slot: {int(n) for n in numbers(mix.strip('"')) if n > 0}
            for slot, (flag, mix) in enumerate(zip(flags, mixes), 1) if flag}


def _overrides(entity, keys):
    return {k: entity.config_value(k) for k in entity.config_keys() if k in keys}


def signature(host):
    model = host.model()
    bundle = host.preset_bundle()
    config = {key: value for key in _KEYS if (value := bundle.full_config_value(key)) is not None}
    objects = tuple(
        (obj.id(), obj.printable,
         tuple((v.id(), v.is_model_part(), v.facets_count(), v.matrix().tobytes()) for v in obj.volumes()),
         tuple((i.id(), i.printable, i.matrix().tobytes()) for i in obj.instances()),
         _overrides(obj, (*_KEYS, "layer_height")))
        for obj in model.objects())
    return model.id(), config, objects, model.current_plate_index()


def _preset_values(host):
    """Every setting of the presets in use, unsaved edits included."""
    bundle = host.preset_bundle()
    presets = [bundle.current_process_preset(), bundle.current_printer_preset(), *bundle.current_filament_presets()]
    return [{key: preset.config_value(key) for key in preset.config_keys()} for preset in presets if preset]


def _fingerprint(obj, row, presets, *, visible_only=False) -> str | None:
    """Stands for everything that shapes an object's support, apart from its pose.

    None if part of it is hidden from plugins: painted support, or a layer height profile.
    """
    volumes = obj.volumes()
    if not visible_only and (obj.is_fdm_support_painted() or obj.has_custom_layering()
                             or any("PAINT" in str(v.type()).upper() for v in volumes)):
        return None
    digest = hashlib.sha256(repr([presets, row["ranges"], {k: obj.config_value(k) for k in obj.config_keys()}]).encode())
    for volume in volumes:
        mesh = volume.mesh()
        digest.update(repr([str(volume.type()), {k: volume.config_value(k) for k in volume.config_keys()}]).encode())
        for array in (volume.matrix(), mesh.vertices(), mesh.triangles()):
            digest.update(np.ascontiguousarray(array))
    return digest.hexdigest()


class LiveProject(Scene):
    def __init__(self, host, rows, plate: Plate):
        self.stamp = signature(host)
        if self.stamp[3] != plate.index:
            raise ValueError(_changed())
        self.plate = plate
        bundle = host.preset_bundle()
        self.project_settings = {key: value for key in tower.KEYS if (value := bundle.full_config_value(key)) is not None}
        self.project_settings.update(self.stamp[1], print_sequence=plate.sequence,
                                     filament_map_mode=plate.grouping, filament_map=plate.nozzles)
        if plate.vase is not None:
            self.project_settings["spiral_mode"] = plate.vase
        if plate.order:
            self.project_settings.update(toolchange_ordering="cyclic", toolchange_cyclic_order=plate.order)
        if plate.tower is not None:
            self.project_settings["wipe_tower_x"], self.project_settings["wipe_tower_y"] = plate.tower
        else:
            for key in ("wipe_tower_x", "wipe_tower_y"):
                values = str(self.project_settings.get(key, "")).split(",")
                self.project_settings[key] = values[plate.index] if plate.index < len(values) else values[0]
        self.objects = {}
        self.object_settings = {}
        self.meshes = {}
        self.targets = set()
        self.rotations = {}
        self.cut = set()      # objects that Orca still links to the other pieces of a cut
        self.supported = {}   # objects printed with support or raft: their fingerprints
        self.support_inputs = {}  # visible inputs, also when hidden paint prevents sharing
        self.rows = rows
        self.filaments = set(plate.changes)
        layers = []
        presets = None
        for index, obj in enumerate(host.model().objects()):
            oid = str(obj.id())
            row = rows.get(oid)
            instances = obj.instances()
            if not row or row["index"] != index or len(row["instances"]) != len(instances):
                raise ValueError(_changed())
            local = [n for n in range(len(instances)) if row["instances"][n][0] == plate.index]
            if not local:
                continue
            info = ObjectInfo(oid, obj.name or tr(f"Object {index + 1}", f"模型 {index + 1}"), [])
            for n in local:
                inst = instances[n]
                _, data = row["instances"][n]
                if data["id"] != inst.id() or not np.allclose(data["offset"], inst.offset(), rtol=0, atol=1e-6):
                    raise ValueError(_changed())
                transform = inst.matrix().copy()
                transform[:2, 3] -= plate.shift
                info.items.append(BuildItem(oid, transform, "", obj.printable and inst.printable))
            volumes = obj.volumes()
            overrides = self.stamp[2][index][-1]
            if any(item.printable for item in info.items):
                parts = (_overrides(v, _FEATURES) for v in volumes if v.is_model_part() or v.is_modifier())
                self.filaments.update(assigned_filaments(row, self.project_settings, overrides, parts))
                self.object_settings[oid] = {**self.project_settings, **overrides}
                layers += [self.object_settings[oid].get("layer_height"), row["thinnest"],
                           *(layer["values"].get("layer_height") for layer in row["ranges"])]
            for volume in volumes:
                if not volume.is_model_part():
                    continue
                key = str(volume.id())
                mesh = volume.mesh()
                # Orca exports views into native storage. Never carry those views into a solver thread.
                self.meshes[key] = (mesh.vertices().copy(), mesh.triangles().copy())
                info.components.append(Component("", key, volume.matrix().copy()))
            if not info.components:
                continue
            self.objects[oid] = info
            if obj.is_cut():
                self.cut.add(oid)
            if has_support(self.object_settings.get(oid, {})):
                presets = presets or _preset_values(host)
                self.supported[oid] = _fingerprint(obj, row, presets)
                self.support_inputs[oid] = self.supported[oid] or _fingerprint(obj, row, presets, visible_only=True)
            first = instances[local[0]]
            # Orca clones the last global instance when growing the count.
            if all(item.printable for item in info.items) and all(
                    inst.mirror() == first.mirror() and
                    np.allclose(inst.scaling_factor(), first.scaling_factor(), rtol=1e-7)
                    for inst in instances):
                self.targets.add(oid)
                self.rotations[oid] = tuple(map(math.degrees, first.rotation()))
        if not self.targets:
            raise ValueError(tr(f"Add a printable object to {plate.label}. Instances must use the same scale and mirroring.", f"请在{plate.label}放置可打印模型。同一模型的实例需使用相同缩放和镜像。"))
        colours = self.project_settings.get("filament_colour")
        if colours:
            maximum = len(colours.split(";"))
            self.filaments = {slot for slot in self.filaments if 1 <= slot <= maximum}
        mixed = mixed_filaments(self.project_settings)
        if truthy(self.project_settings.get("enable_mixed_color_sublayer")) and not mixed.keys().isdisjoint(self.filaments):
            # Every layer then consists of thinner ones in the colours of the mix, always in the same order.
            self.project_settings["toolchange_ordering"] = "cyclic"
        self.filaments = {n for slot in self.filaments for n in mixed.get(slot) or (slot,)}
        # The purge of a filament change needs the most room in the thinnest layer.
        self.project_settings["layer_height"] = min((float(h) for h in layers if h), default=None)
        bed = self.bed()
        self.avoid_prime_tower = self.prints_tower and bed is not None and bed.prime_tower is not None
        self._unshared = object()

    def same_as(self, other, *, allow_unshared=False) -> bool:
        """Whether a layout computed for one reading of the project still fits the other."""
        # The signature holds mesh IDs and sizes only. The user may have edited
        # a mesh in place since, so compare the vertices too.
        return ((self.stamp, self.plate, self.rows, self.cut, self.supported, self.support_inputs)
                == (other.stamp, other.plate, other.rows, other.cut, other.supported, other.support_inputs)
                and self.bed() == other.bed()
                and (allow_unshared or None not in self.supported.values())
                and self.meshes.keys() == other.meshes.keys()
                and all(np.array_equal(a, b) for key in self.meshes
                        for a, b in zip(self.meshes[key], other.meshes[key])))

    @cached_property
    def instances(self) -> dict[str, list[np.ndarray]]:
        """World matrices of every object in the project, in Orca's order."""
        return {str(oid): [np.frombuffer(matrix).reshape(4, 4) for _, _, matrix in instances]
                for oid, _, _, instances, _ in self.stamp[2]}

    @property
    def prints_tower(self) -> bool:
        """Whether this plate gets a prime tower. Orca then also prints support in the layers of the object."""
        settings = self.project_settings
        return truthy(settings.get("enable_prime_tower")) and (
            len(self.filaments) > 1 and self.plate.sequence != "by object"
            # The nozzle parks on it for every photo of a smooth timelapse, and to look for clumps.
            or truthy(settings.get("timelapse_type"))
            or truthy(settings.get("enable_wrapping_detection")) and polygon(settings.get("wrapping_exclude_area")) is not None)

    def outline_key(self, pose) -> tuple:
        """Two poses with the same key have the same support, in this window or in a later one."""
        matrix = rotation_z(pose.angle) @ self.objects[pose.oid].items[pose.item].transform
        first = self.instances[pose.oid][0][:3, :3]
        turn = matrix[:3, :3] @ np.linalg.inv(first)
        # Tree support takes its grid from the object's first instance. Quarter turns leave it unchanged.
        grid = [] if np.allclose(turn, np.round(turn), rtol=0, atol=1e-4) else first.ravel()
        numbers = np.concatenate([np.round([*matrix[:3, :3].ravel(), *grid], 6), np.round(matrix[2:3, 3], 4)]) + 0.0
        return (self.supported[pose.oid] or (self._unshared, pose.oid), self.prints_tower, self.shrinkage,
                tuple(numbers.tolist()))

    def _mesh(self, path, objectid):
        return self.meshes[objectid]

    def capacity(self, oid, keep=False):
        """How many instances a layout may have here. With ``keep`` those on this plate stay and count as well."""
        return 1000 - len(self.rows[oid]["instances"]) + (0 if keep else len(self.objects[oid].items))

    def fewest(self, oid):
        """How many copies a new layout must have here. Orca removes them from the end of its list, whatever plate they are on."""
        here = [plate == self.plate.index for _, (plate, _) in sorted(self.rows[oid]["instances"].items())]
        while here and here[-1]:
            here.pop()
        return sum(here)

    def check_growth(self, oid):
        """Orca only adds instances to an object if all it has are printable, on every plate, and no cut ties it to others."""
        name, instances = self.objects[oid].name, self.rows[oid]["instances"]
        if oid in self.cut:
            raise ValueError(tr(f"{name} · Orca cannot add copies of this part, because it was cut and is still linked to its other pieces.",
                                f"「{name}」是切割出来的零件，与其他部分仍有关联，Orca 不能新增它的副本。"))
        for n in sorted(instances):
            plate, data = instances[n]
            if not data["printable"]:
                where = tr(f"on plate {plate + 1}", f"在第 {plate + 1} 盘") if plate >= 0 else tr("outside all plates", "在所有盘之外")
                raise ValueError(tr(f"{name} · A copy {where} is not printable. Orca only adds copies when all copies of the part are printable. "
                                    "Make it printable or delete it, then open OrcaNest again.",
                                    f"「{name}」有一个副本不可打印，{where}。所有副本都可打印时，Orca 才能新增。请把它设为可打印或删除，再重新打开 OrcaNest。"))

    def plan(self, host, result):
        """Preflight every object before closing the window or issuing any write."""
        if (not result or not result.report.ok or result.sets < 1
                or result.job.project is not self or not self.targets.issuperset(result.job.ids)):
            raise ValueError(tr("Optimize again and check the layout.", "请重新优化并检查排版"))
        if signature(host) != self.stamp:
            raise ValueError(_changed())
        if not self.same_as(LiveProject(host, self.rows, self.plate), allow_unshared=True):
            raise ValueError(_changed())
        groups = [[] for _ in result.job.ids]
        for placement in result.placements:
            groups[placement.part].append(placement)
        plans = []
        for oid, q, group in zip(result.job.ids, result.job.quantities, groups):
            if len(group) != q * result.sets:
                raise ValueError(tr("Part counts do not match the number of complete sets.", "零件数量与完整套数不符"))
            try:
                plans.append(self._plan_object(oid, group, bool(result.job.kept)))
            except ValueError as exc:
                raise ValueError(f"{self.objects[oid].name} · {exc}") from exc
        return plans

    def _plan_object(self, oid, placements, keep):
        rx, ry, rz = self.rotations[oid]
        z = float(self.objects[oid].items[0].transform[2, 3])
        dx, dy = self.plate.shift
        poses = [([float(p.x + dx), float(p.y + dy), z], [rx, ry, rz + float(p.angle)])
                 for p in placements]
        if not np.isfinite(poses).all():
            raise ValueError(tr("Invalid layout coordinates.", "排版坐标无效"))
        instances = self.rows[oid]["instances"]
        # The instances to move. All others stay as they are, and new ones follow at the end.
        local = [] if keep else sorted(n for n, (plate, _) in instances.items() if plate == self.plate.index)
        total = len(instances) - len(local) + len(poses)
        if total > 1000:
            raise ValueError(tr(f"Orca allows 1000 instances per object. This plate can hold up to {1000 - len(instances) + len(local)}.", f"Orca 每个模型最多 1000 个实例，本盘最多可排 {1000 - len(instances) + len(local)} 个"))
        # Count changes append/remove at the end. Deleting a middle index in
        # 1d4914fc can corrupt the plate membership of later instances.
        if not keep and len(poses) < self.fewest(oid):
            raise ValueError(tr("Reducing the count would affect other plates. Keep the current count, or first select the copies on this plate in Orca and use Set as An Individual Object.", "缩减数量会影响其他盘的实例。请保留本盘现有数量，或先在 Orca 中选中本盘的副本，右键「设置为独立对象」。"))
        indices = local[:len(poses)] + list(range(len(instances), total))
        return oid, poses, self.plate, indices, total


def rotation_matrix(degrees):
    # Orca may return another Euler representation at a pole or across +/-180.
    x, y, z = np.deg2rad(degrees)
    sx, sy, sz = np.sin([x, y, z])
    cx, cy, cz = np.cos([x, y, z])
    return np.array([[cz*cy, cz*sy*sx - sz*cx, cz*sy*cx + sz*sx],
                     [sz*cy, sz*sy*sx + cz*cx, sz*sy*cx - cz*sx],
                     [-sy, cy*sx, cy*cx]])


def _verify_object(row, before, plan):
    oid, poses, selected, indices, total = plan
    actual = row["instances"]
    if len(actual) != total or any(actual.get(n) != entry for n, entry in before.items() if n < total and n not in indices):
        raise RuntimeError(tr("The instance count or instances that stay changed unexpectedly.", "实例数量或保持不动的实例回读与原工程不符"))
    base = before[0][1]     # all instances share scale and mirroring
    for n, (position, rotation) in zip(indices, poses):
        plate, data = actual[n]
        if (plate != selected.index or data["mirrored"] != base["mirrored"] or not data["printable"]
                or not np.allclose(data["offset"], position, atol=1e-4, rtol=0)
                or not np.allclose(data["scale"], base["scale"], rtol=1e-6)
                or not np.allclose(rotation_matrix(data["rotation_deg"]), rotation_matrix(rotation),
                                   rtol=0, atol=1e-6)):
            raise RuntimeError(tr(f"Verification failed for object {oid}, instance {n+1}.", f"模型 {oid} 实例 {n+1} 回读校验失败"))


@dataclass(frozen=True)
class Change:
    """An applied layout, with what is needed to take it back."""
    before: dict
    after: dict
    writes: int     # each one is a single step in Orca's undo history
    count: int      # parts placed


def _revert(host, before, writes, unsure=False, step=lambda done: None) -> bool:
    """Undo our own writes only, then compare the project with the original."""
    for done in range(writes):
        command(host, "undo", history="project")
        step(done + 1)
    if inventory(host) == before:
        return True
    if not unsure:
        return False
    # The write that failed may have reached the undo history as well.
    command(host, "undo", history="project")
    return inventory(host) == before


def wait_for_main_window(host):
    # on_close may run before wx exits ShowModal. Do not mutate behind a modal.
    if not command(host, "app_wait", **{"for": "no_dialog", "timeout_s": 5})["satisfied"]:
        raise RuntimeError(tr("A dialog is still open. Close it and try again.", "仍有对话框打开，请关闭后重试"))


def apply(host, original, plans) -> Change:
    """One shared preflight, then sequential writes. Never retry a mutation."""
    selected = plans[0][2]
    count = sum(len(plan[1]) for plan in plans)
    writes = completed = 0
    writing = False
    progress = host.ui.create_progress_dialog("OrcaNest", tr("Checking project…", "正在核对当前工程…"), count + 1)
    try:
        if current_plate(host) != selected or inventory(host) != original:
            raise RuntimeError(_changed())
        expected = original.copy()
        for plan in plans:
            oid, poses, _, indices, total = plan
            row = original[oid]
            before = row["instances"]
            target = dict(object=row["index"], object_id=int(oid))
            if len(before) != total:
                writing = True
                command(host, "object_set_instances", **target, count=total)
                writes, writing = writes + 1, False
                snapshot = inventory(host)
                row = snapshot[oid]
                if snapshot != {**expected, oid: row}:
                    raise RuntimeError(_changed())
            if row["index"] != target["object"] or set(row["instances"]) != set(range(total)):
                raise RuntimeError(tr("Orca returned an unexpected instance count or object index.", "Orca 返回的实例数量或对象索引不符"))
            if any(row["instances"][n][1]["id"] != before[n][1]["id"]
                   for n in range(min(total, len(before)))):
                raise RuntimeError(_changed())
            for n, (position, rotation) in zip(indices, poses):
                inst = row["instances"][n][1]
                writing = True
                reply = command(host, "object_transform", **target, instance=n, instance_id=inst["id"],
                                position=position, rotate=rotation, mode="absolute", drop_to_bed=False)
                writes, writing = writes + 1, False
                if reply["plate"] != selected.index or not np.allclose(reply["offset"], position, atol=1e-4, rtol=0):
                    raise RuntimeError(tr(f"Instance {n+1} does not match the preview.", f"实例 {n+1} 的实际位置与预览不符"))
                completed += 1
                progress.update(completed, tr(f"Applying layout · {completed}/{count}", f"正在应用排版 · {completed}/{count}"))
            snapshot = inventory(host)
            actual = snapshot[oid]
            expected[oid] = actual
            if (snapshot != expected or actual["index"] != row["index"]
                    or any(actual["instances"][n][1]["id"] != row["instances"][n][1]["id"] for n in indices)):
                raise RuntimeError(_changed())
            _verify_object(actual, before, plan)
        return Change(original, expected, writes, count)
    except Exception as exc:
        if not writes and not writing:
            raise
        restored = False
        # Never undo while Orca may still be carrying out the last call.
        if not isinstance(exc, StillRunning):
            progress.update(completed, tr("Restoring the project…", "应用失败，正在恢复工程…"))
            try:
                restored = _revert(host, original, writes, writing)
            except Exception:
                traceback.print_exc()
        if restored:
            raise RuntimeError(tr(f"{exc}\nThe layout was not applied. The project is back to how it was.",
                                  f"{exc}\n排版未应用，工程已恢复到应用前的状态。")) from exc
        raise RuntimeError(tr(f"{exc}\nChecked {completed}/{count} positions. The project may have changed. Check it and undo as needed before saving over the original.", f"{exc}\n已核对 {completed}/{count} 个位置。工程可能已部分修改，请检查并按需多次撤销，勿直接覆盖原文件。")) from exc
    finally:
        progress.close()


def undo(host, change: Change):
    """Take a whole layout back, unless the project was edited after it."""
    wait_for_main_window(host)
    if inventory(host) != change.after:
        raise RuntimeError(tr("The project changed after the layout was applied. Undo step by step with Ctrl+Z.",
                              "应用排版后工程又有改动，请用 Ctrl+Z 逐步撤销"))
    progress = host.ui.create_progress_dialog("OrcaNest", tr("Undoing layout…", "正在撤销排版…"), change.writes + 1)
    try:
        def step(done):
            progress.update(done, tr(f"Undoing layout · {done}/{change.writes}", f"正在撤销排版 · {done}/{change.writes}"))
        if not _revert(host, change.before, change.writes, step=step):
            raise RuntimeError(tr("The project does not fully match its state before the layout. Check it, or use Redo to go forward again.",
                                  "撤销后的工程与排版前不完全一致，请检查，也可用重做恢复"))
    finally:
        progress.close()
    show_tab(host, "prepare")


def show_tab(host, tab):
    """Slicing switches Orca to Preview. Going back is a courtesy, never a failure."""
    try:
        command(host, "view_set", tab=tab)
    except Exception:
        traceback.print_exc()


def _hull_warning(language):
    """Recognise Orca's warning that parts are too close to each other.

    It compares convex hulls, so any interlocked layout has it. Conflicting toolpaths
    are reported separately. The numbers of the notification types change between
    nightlies, so go by the text, as Orca translates it. Any other text counts.
    """
    translate = str
    try:
        for name in (language, language.split("_")[0]):
            path = os.path.join(os.path.dirname(sys.executable), "resources", "i18n", name, "OrcaSlicer.mo")
            if os.path.isfile(path):
                with open(path, "rb") as file:
                    translate = gettext.GNUTranslations(file).gettext
                break
    except Exception:
        traceback.print_exc()
    before, after = map(re.escape, translate("%1% is too close to others, and collisions may be caused.").split("%1%"))
    tower = re.escape(translate("Prime tower is too close to others, and collisions may be caused.\n").strip())
    # A heading, then a line per part. A link to the first part ends the last line.
    return re.compile(rf"[^\n]*(\n(?!.*{tower}){before}.+{after}.*)+").fullmatch


def slice_plate(host, plate: Plate, language: str) -> dict:
    """Slice one plate and return its statistics and Orca's warnings."""
    # Slicing a full plate takes minutes. Orca shows its own progress and Cancel.
    reply = command(host, "plate_slice", wait=7200, plates=plate.index, timeout_s=7200)
    result = next((p for p in reply.get("plates", []) if p["index"] == plate.index), {})
    outcome = result.get("outcome")
    if outcome == "cancelled":
        raise RuntimeError(tr("Slicing was cancelled.", "切片已取消"))
    if outcome != "ok" or reply.get("status") != "done":
        detail = result.get("error") or outcome or reply.get("status")
        raise RuntimeError(tr(f"Slicing did not finish. {detail}", f"切片未完成：{detail}"))
    expected = _hull_warning(language)
    warnings = [n for n in reply.get("notifications", [])
                if not expected(n["text"]) and not n["text"].startswith("OrcaNest")]
    return {**result, "warnings": len(warnings)}
