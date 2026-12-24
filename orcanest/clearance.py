"""One-sided reserves in millimetres, keyed by the object's ID on the plate."""

from __future__ import annotations

import hashlib
import math
import os
from collections import Counter

import numpy as np

from .i18n import tr
from .settings import first, numbers, truthy

MAX_CLEARANCE = 50.0
SKIRT = ("skirt_loops", "skirt_distance", "skirt_height", "draft_shield", "initial_layer_line_width", "line_width",
         "nozzle_diameter", "belt_printer")


def parse(values, objects) -> dict[str, float]:
    if not isinstance(values, dict) or not values.keys() <= objects.keys():
        raise ValueError(tr("Invalid object for extra clearance.", "额外预留对应的零件无效"))
    result = {}
    for oid, value in values.items():
        if type(value) not in (int, float) or not 0 <= value <= MAX_CLEARANCE:
            raise ValueError(tr(f"Extra clearance must be 0–{MAX_CLEARANCE:g} mm.",
                                f"额外预留必须在 0–{MAX_CLEARANCE:g} mm 之间"))
        result[oid] = float(value)
    return result


def brim_estimate(settings: dict) -> float | None:
    """Only an explicit outer brim has a usable nominal width."""
    if settings.get("brim_type") not in ("outer_only", "outer_and_inner"):
        return None
    try:
        width = float(settings["brim_width"])
        gap = float(settings["brim_object_gap"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if width > 0 and gap >= 0 and width + gap <= MAX_CLEARANCE:
        return round(width + gap, 6)
    return None


def skirt_reach(settings: dict) -> float:
    """How far the skirt goes beyond the parts and their brims."""
    def number(key):
        return numbers(settings.get(key), 0.0)[0]

    def width(key):     # in millimetres, or as a share of the nozzle
        return number(key) * (nozzle / 100 if "%" in str(settings.get(key)) else 1)

    nozzle = max(numbers(settings.get("nozzle_diameter"), 0.4))
    printed = number("skirt_height") > 0 or first(settings.get("draft_shield")) == "enabled"
    if number("skirt_loops") < 1 or not printed or truthy(settings.get("belt_printer")):
        return 0.0
    line = width("initial_layer_line_width") or width("line_width") or 1.125 * nozzle
    return math.ceil(round((number("skirt_distance") + number("skirt_loops") * line) * 10, 6)) / 10


def margin(project, recipe, extras: dict[str, float], chosen: float) -> float:
    """The chosen margin, or what the skirt needs. Orca refuses a layout whose skirt leaves the bed."""
    reach = skirt_reach(project.project_settings)
    if not reach:
        return chosen
    settings = getattr(project, "object_settings", {})
    brims = [(brim_estimate(settings.get(oid, project.project_settings)) or 0.0) - extras.get(oid, 0.0) for oid in recipe]
    return max(chosen, reach + max(0.0, max(brims)))


def _identity(project, obj) -> str:
    # IDs may be reassigned on reloading a 3MF. A name alone is also ambiguous.
    digest = hashlib.sha256(obj.name.encode("utf-8"))
    for component in obj.components:
        vertices, triangles = project.meshes[component.objectid]
        for array in (vertices, triangles, component.transform):
            digest.update(str(array.shape).encode())
            digest.update(np.ascontiguousarray(array).view(np.uint8))
    return digest.hexdigest()


def _pose(obj) -> list:
    # Ignore translation, copy count and rotations about Z introduced by nesting.
    # The Gram matrix, transformed Z row and handedness retain tilt/scale/mirror.
    poses = set()
    for item in obj.items:
        if item.printable:
            m = item.transform[:3, :3]
            poses.add(tuple(np.round(np.r_[(m.T @ m).ravel(), m[2], np.sign(np.linalg.det(m))], 6).tolist()))
    return [list(p) for p in sorted(poses)]


class Memory:
    """Persist unambiguous saved objects. Keep untitled and duplicate objects session-local.

    ``unsure`` lists supported objects whose reserve may be meant to cover their support:
    it was saved before 0.6, or entered while real support was not kept clear.
    """

    def __init__(self, project, path: str, config: dict, temporary: dict):
        saved = config.get("clearances")
        self.saved = saved.copy() if isinstance(saved, dict) else {}
        self.keys = {}
        self.values = {}
        self.changed_pose = set()
        self.supported = project.supported
        self.unsure = set()
        plate = project.plate.index
        identities = {oid: _identity(project, obj) for oid, obj in project.objects.items()}
        counts = Counter(identities.values())
        for oid, identity in identities.items():
            if path and os.path.isabs(path) and counts[identity] == 1:
                key = hashlib.sha256(f"{os.path.normcase(os.path.normpath(path))}\0{plate}\0{identity}".encode()).hexdigest()
                store = self.saved
            else:
                key = (project.stamp[0], plate, oid, identity)
                store = temporary
            pose = _pose(project.objects[oid])
            self.keys[oid] = (store, key, pose)
            entry = store.get(key)
            if not isinstance(entry, dict):
                continue
            try:
                value = parse({oid: entry.get("mm")}, project.objects)[oid]
            except ValueError:
                continue
            self.values[oid] = value
            if entry.get("pose") != pose:
                self.changed_pose.add(oid)
            if value and oid in self.supported and not entry.get("besides_support"):
                self.unsure.add(oid)

    def update(self, values: dict[str, float], besides_support: bool = True):
        """``besides_support`` tells that real support is kept clear on top of these values."""
        for oid, value in values.items():
            if besides_support:
                self.unsure.discard(oid)
            elif oid in self.supported and value != self.values.get(oid, 0.0):
                self.unsure.add(oid)
            store, key, pose = self.keys[oid]
            store.pop(key, None)
            if value:
                store[key] = {"mm": value, "pose": pose, "besides_support": oid not in self.unsure}
            self.values[oid] = value
            # Keep the plugin's preference file bounded across projects.
            while len(store) > 1000:
                store.pop(next(iter(store)))
