"""Real outlines of parts together with their support.

Orca generates support for one object at a time, whatever else is on the plate.
A temporary copy of the project can therefore hold every pose that is needed,
stacked at the middle of the bed, and one background slice yields them all.
"""

from __future__ import annotations

from .i18n import tr

import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import numpy as np
import shapely
from shapely import affinity
from shapely.geometry.base import BaseGeometry

from . import geometry as geo
from .nesting import Cancelled
from .project3mf import (MODEL_SETTINGS, PROJECT_SETTINGS, ROOT_MODEL, SHRINKAGE, _parse_config_xml,
                         format_transform, parse_transform)

COPY = "copy.3mf"

_FOLDER = "supports-"
_PITCH = 3.0          # between the centres of stacked poses, so that their walls tell them apart, mm
_MATCH = 1.0          # walls may leave the projected model by this much, mm
_EDGE = 0.5           # support this close to the edge of the bed may have been cut off by it, mm
_POSES = 32           # per slice
_FACES = 10_000_000   # triangles per slice, about 5 GB of memory
_HOLE = 25.0          # smaller holes are of no use to any part, mm2

# None of this changes an object's support. Orca only trims support to make room
# for a brim, so leaving brims out can only make an outline larger.
_SETTINGS = {
    "brim_type": "no_brim", "enable_prime_tower": "0", "print_sequence": "by layer", "skirt_loops": "0",
    "timelapse_type": "0", "reduce_crossing_wall": "0", "enable_arc_fitting": "0", "post_process": [],
    "gcode_label_objects": "1", "exclude_object": "0", "gcode_add_line_number": "0", "gcode_comments": "0",
}


@dataclass(frozen=True)
class Pose:
    """An instance on this plate, turned about Z."""
    oid: str
    item: int = 0
    angle: int = 0


@dataclass(frozen=True)
class Outline:
    """Model and support in world axes, measured from the instance origin."""
    shape: BaseGeometry
    clipped: bool = False   # too large for the bed, so part of the support may be missing


class SliceError(RuntimeError):
    pass


def workspace(storage: str) -> tempfile.TemporaryDirectory:
    """A folder for one extraction. Also clears what a crash may have left behind."""
    for entry in os.scandir(storage):
        if entry.name.startswith(_FOLDER) and entry.is_dir() and time.time() - entry.stat().st_mtime > 86400:
            shutil.rmtree(entry.path, ignore_errors=True)
    return tempfile.TemporaryDirectory(prefix=_FOLDER, dir=storage, ignore_cleanup_errors=True)


# ---------------------------------------------------------------- slicing

class Copy:
    """A project copy exported by Orca, rewritten in place for every slice."""

    def __init__(self, path: str, project, exe: str, cancel):
        self.path, self.project, self.exe, self.cancel = path, project, exe, cancel
        self.folder = os.path.dirname(path)
        with zipfile.ZipFile(path) as z:
            self.root = z.read(ROOT_MODEL).decode("utf-8")
            self.config = z.read(MODEL_SETTINGS)
            self.settings = json.loads(z.read(PROJECT_SETTINGS))
        self._match_objects()

    def _match_objects(self):
        """Items follow the order of objects and instances in Orca. Their IDs are new."""
        groups = {}
        for raw in re.findall(r"<item\b[^>]*>", self.root):
            groups.setdefault(re.search(r'\bobjectid="([^"]+)"', raw)[1], []).append(
                parse_transform(re.search(r'\btransform="([^"]+)"', raw)[1]))
        instances = self.project.instances
        if len(groups) != len(instances) or any(
                len(found) != len(known) or not np.allclose(found, known, rtol=1e-6, atol=1e-4)
                for found, known in zip(groups.values(), instances.values())):
            raise ValueError(tr("The exported project copy does not match the project. Try again.",
                                "导出的工程副本与当前工程不一致，请重试"))
        self.ids = dict(zip(instances, groups))
        self.first = {xml_id: found[0] for xml_id, found in groups.items()}

    def matrix(self, pose: Pose) -> np.ndarray:
        return geo.rotation_z(pose.angle) @ self.project.objects[pose.oid].items[pose.item].transform

    def _write(self, spots: dict[Pose, tuple[float, float]]):
        items, instances, counts = [], [], Counter()

        def add(xml_id, matrix, xy, printable):
            matrix = matrix.copy()
            matrix[:2, 3] = xy
            items.append(f'<item objectid="{xml_id}" p:UUID="{len(items) + 1:08x}-b1ec-4553-aec9-835e5b724bb4" '
                         f'transform="{format_transform(matrix)}" printable="{printable}"/>')
            instances.append((xml_id, counts[xml_id]))
            counts[xml_id] += 1

        # Some files in the copy refer to objects by the order of their first item, and
        # tree support takes its grid from the first instance. Keep both, off the bed.
        for xml_id, matrix in self.first.items():
            add(xml_id, matrix, (-9999, -9999), 0)
        for pose, xy in spots.items():
            add(self.ids[pose.oid], self.matrix(pose), xy, 1)
        root = re.sub(r"(<build\b[^>]*>).*?(</build>)",
                      lambda m: "\n  ".join([m[1], *items]) + "\n " + m[2], self.root, count=1, flags=re.DOTALL)
        new = {ROOT_MODEL: root.encode("utf-8"), MODEL_SETTINGS: self._model_settings(instances),
               PROJECT_SETTINGS: json.dumps(self._project_settings(), ensure_ascii=False).encode("utf-8")}
        with zipfile.ZipFile(self.path, "a", zipfile.ZIP_DEFLATED) as z:
            # Append the new entries and forget the old ones. The meshes stay compressed as they are.
            gone = {*new, "Metadata/custom_gcode_per_layer.xml", "Metadata/brim_ear_points.txt"}
            z.filelist[:] = [info for info in z.filelist if info.filename not in gone]
            for name in gone:
                z.NameToInfo.pop(name, None)
            for name, data in new.items():
                z.writestr(name, data)

    def _model_settings(self, instances) -> bytes:
        root = _parse_config_xml(self.config)
        for obj in root.findall("object"):
            for entry in obj.findall("metadata"):
                if entry.get("key") in _SETTINGS:
                    obj.remove(entry)
        for assembly in root.findall("assemble"):
            root.remove(assembly)
        for plate in root.findall("plate"):
            entries = {entry.get("key"): entry for entry in plate.findall("metadata")}
            if entries["plater_id"].get("value") != str(self.project.plate.index + 1):
                root.remove(plate)
                continue
            entries["plater_id"].set("value", "1")
            if "print_sequence" in entries:
                entries["print_sequence"].set("value", "by layer")
            for old in plate.findall("model_instance"):
                plate.remove(old)
            for n, (xml_id, index) in enumerate(instances):
                new = ET.SubElement(plate, "model_instance")
                for key, value in (("object_id", xml_id), ("instance_id", index), ("identify_id", 1000 + n)):
                    ET.SubElement(new, "metadata", key=key, value=str(value))
        ET.indent(root)
        return b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="utf-8")

    def _project_settings(self) -> dict:
        settings = {**self.settings, **_SETTINGS}
        # The command line swaps values that are not listed as changed for those of
        # the system preset. With nothing listed at all it keeps every stored value.
        settings["different_settings_to_system"] = ["" for _ in settings.get("different_settings_to_system", [])]
        if self.project.prints_tower:
            settings["independent_support_layer_height"] = "0"
        # Orca subtracts the offset of the nozzle, 2 mm on an X1C, from all coordinates in the G-code.
        if isinstance(offsets := settings.get("extruder_offset"), list):
            settings["extruder_offset"] = ["0x0" for _ in offsets]
        # The poses may print with fewer filaments than the plate, which alone can change what is in force.
        for key, percentage in zip(SHRINKAGE, self.project.shrinkage):
            if key in settings:
                settings[key] = [f"{percentage:g}%" for _ in settings[key]]
        return settings

    def slice(self, spots: dict[Pose, tuple[float, float]]) -> bytes:
        """G-code of these poses alone, with their origins at the given spots."""
        self._write(spots)
        data, result = os.path.join(self.folder, "data"), os.path.join(self.folder, "plate_1.gcode")
        os.makedirs(data, exist_ok=True)
        if os.path.exists(result):
            os.remove(result)
        log = os.path.join(self.folder, "log.txt")
        command = [self.exe, "--datadir", data, "--allow-newer-file", "--no-check",
                   "--slice", "1", "--outputdir", self.folder, self.path]
        flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 0
        with open(log, "wb") as out:
            # Orca compares the declared permission with ``executable`` character by character.
            process = subprocess.Popen(command, executable=self.exe, cwd=self.folder, stdin=subprocess.DEVNULL,
                                       stdout=out, stderr=subprocess.STDOUT, creationflags=flags)
            while process.poll() is None:
                if self.cancel.wait(0.1):
                    process.kill()
                    process.wait()
                    raise Cancelled()
        if process.returncode or not os.path.exists(result):
            raise SliceError(_reason(log) or f"OrcaSlicer {process.returncode}")
        with open(result, "rb") as file:
            return file.read()


def _reason(log: str) -> str:
    """The last error in the slicer's log, without its time stamp."""
    with open(log, encoding="utf-8", errors="replace") as file:
        errors = [line.split("[error]", 1)[1].strip() for line in file if "[error]" in line]
    return errors[-1] if errors else ""


# ----------------------------------------------------------------- G-code

# Features, object labels and line widths. Bambu printers write "; FEATURE: Support",
# others ";TYPE:Support". Bambu's "stop printing object, unique label id" comes after
# the next object's label and must not end it, so the pattern leaves it out.
_MARK = re.compile(rb"\n;(?:( FEATURE: | ?TYPE:)| ?((?:stop )?)printing object | ?(?:LINE_)?WIDTH: ?)([^\r\n]*)")
_MOVE = re.compile(rb"\nG([0-3]) X(-?[\d.]+) Y(-?[\d.]+)(?: Z-?[\d.]+)?( E[\d.]+)?")
_WALLS = 300    # the longest outer walls say where an object is


def read_gcode(data: bytes) -> tuple[dict, dict]:
    """Support paths (x0, y0, x1, y1, width) and outer wall points, by object label."""
    support, walls = {}, {}
    # Orca only writes a feature or a width when it changes. Both carry over to the next label.
    label, feature, width = None, b"", 0.0
    marks = list(_MARK.finditer(data))
    for mark, end in zip(marks, [m.start() for m in marks[1:]] + [len(data)]):
        tag, stop, value = mark.groups()
        if tag:
            feature = value
        elif stop is None:
            width = float(value)
        else:
            label = None if stop else value
        if feature.startswith(b"Support"):
            support.setdefault(label, []).append((mark.start(), end, width))
        elif feature in (b"Outer wall", b"Overhang wall") and label is not None:
            walls.setdefault(label, []).append((mark.start(), end, width))
    paths = {key: _paths(data, sections) for key, sections in support.items()}
    # Custom G-code between two objects may extrude as well, but only a little.
    if len(paths.pop(None, ())) > sum(map(len, paths.values())):
        raise SliceError(tr("The support paths carry no object labels.", "支撑路径没有零件标签"))
    points = {}
    for key, sections in walls.items():
        longest = sorted(sections, key=lambda section: section[0] - section[1])[:_WALLS]
        if len(found := _paths(data, longest)):
            points[key] = found[:, 2:4]
    return paths, points


def _paths(data: bytes, sections) -> np.ndarray:
    out = [np.empty((0, 5))]
    for start, end, width in sections:
        moves = _MOVE.findall(data, start, end)
        if not moves:
            continue
        code, x, y, extruded = zip(*moves)
        if b"2" in code or b"3" in code:
            raise SliceError(tr("The sliced paths contain arcs.", "切片路径中含有圆弧"))
        points = np.empty((len(moves) + 1, 2))
        points[0] = _position(data, start)
        points[1:, 0] = np.fromiter(map(float, x), float, len(x))
        points[1:, 1] = np.fromiter(map(float, y), float, len(y))
        drawn = np.fromiter(map(bool, extruded), bool, len(extruded))
        out.append(np.c_[points[:-1][drawn], points[1:][drawn], np.full(drawn.sum(), width)])
    return np.vstack(out)


def _position(data: bytes, end: int) -> tuple[float, float]:
    """Where the last move before ``end`` went."""
    while (end := data.rfind(b"\nG", 0, end)) >= 0:
        if move := _MOVE.match(data, end):
            return float(move[2]), float(move[3])
    return 0.0, 0.0


def cover(paths: np.ndarray) -> BaseGeometry:
    """The area under the support paths, never smaller than what is printed.

    Support repeats on every layer. Sample the paths, keep each cell once, join
    the cells of a row and grow those lines: far fewer shapes than one per path.
    """
    dx, dy, step, gap = 0.05, 0.1, 0.1, 6
    shapes = []
    widths = np.ceil(paths[:, 4] * 20 - 1e-6) / 20
    for width in np.unique(widths):
        s = paths[widths == width]
        n = np.maximum(1, np.ceil(np.hypot(s[:, 2] - s[:, 0], s[:, 3] - s[:, 1]) / step)).astype(int)
        path = np.repeat(np.arange(len(s)), n + 1)
        t = ((np.arange(len(path)) - np.repeat(np.cumsum(n + 1) - (n + 1), n + 1)) / n[path])[:, None]
        cells = np.floor((s[path, :2] * (1 - t) + s[path, 2:4] * t) / (dx, dy)).astype(np.int64)
        low = cells.min(axis=0)
        cells -= low
        span = int(cells[:, 0].max()) + gap + 2     # lines never run on into the next row
        keys = np.unique(cells[:, 1] * span + cells[:, 0])
        first = np.flatnonzero(np.diff(keys, prepend=-2 * gap) > gap)
        last = np.append(first[1:], len(keys)) - 1
        x0, x1 = keys[first] % span + low[0], keys[last] % span + low[0] + 1
        y = (keys[first] // span + low[1] + 0.5) * dy
        lines = shapely.linestrings(np.stack([np.c_[x0 * dx, y], np.c_[x1 * dx, y]], axis=1))
        # Paths are at most half a step and half a row away from these lines. Round
        # ends are drawn as octagons, which have to contain the circle.
        radius = (width / 2 + np.hypot(step, dy) / 2) / np.cos(np.pi / 8)
        shapes += [shapely.buffer(shapely.multilinestrings(lines[k:k + 100]), radius, quad_segs=2)
                   for k in range(0, len(lines), 100)]
    return geo._union(shapes)


def outline(model: BaseGeometry, paths: np.ndarray) -> BaseGeometry:
    """Model and support as one shape, without slits and holes that no part could use."""
    if not len(paths):
        return model
    shape = geo._union([model, cover(paths)])
    # Closing slits with coarse arcs blunts sharp corners a little. Put them back.
    shape = geo._union([shape, shape.buffer(0.5, quad_segs=2).buffer(-0.5, quad_segs=2)])
    return geo.conservative_simplify(geo.drop_useless_holes(shape, _HOLE), max_vertices=1000, tol=0.02)


# ------------------------------------------------------------- extraction

def identify(walls: dict, models: dict[Pose, BaseGeometry]) -> dict[Pose, object]:
    """Tell stacked poses apart. Walls stay within the projection of their own model."""
    fits = {}
    for label, points in walls.items():
        low, high = points.min(axis=0), points.max(axis=0)
        fits[label] = set()
        for pose, model in models.items():
            x0, y0, x1, y1 = model.bounds
            if (x0 <= low[0] and y0 <= low[1] and x1 >= high[0] and y1 >= high[1]
                    and shapely.contains_xy(model, points[:, 0], points[:, 1]).all()):
                fits[label].add(pose)
    found = {}
    # A small part may also fit into the outline of a larger one, which can only be the larger one itself.
    while label := next((key for key, poses in fits.items() if len(poses) == 1), None):
        pose, = fits.pop(label)
        found[pose] = label
        for poses in fits.values():
            poses.discard(pose)
    return found


class Extractor:
    def __init__(self, copy: Copy, bed, models: dict[Pose, BaseGeometry]):
        """``models`` holds the projection of every pose in world axes, measured from its origin."""
        self.copy, self.models = copy, models
        free = bed.shape.difference(geo._union(bed.exclude)) if bed.exclude else bed.shape
        self.free = free.buffer(-_EDGE)
        x0, y0, x1, y1 = bed.shape.bounds
        self.middle = (x0 + x1) / 2, (y0 + y1) / 2
        n = int(max(x1 - x0, y1 - y0) / 2 / _PITCH)
        self.shifts = sorted(((i * _PITCH, j * _PITCH) for i in range(-n, n + 1) for j in range(-n, n + 1)),
                             key=lambda shift: (math.hypot(*shift), shift))

    def _spot(self, shape, taken=()):
        """Put a shape on the free part of the bed, as near to the middle as possible."""
        hull = shape.convex_hull
        x0, y0, x1, y1 = hull.bounds
        left, bottom, right, top = self.free.bounds
        for shift in self.shifts:
            x, y = self.middle[0] + shift[0] - (x0 + x1) / 2, self.middle[1] + shift[1] - (y0 + y1) / 2
            if (shift not in taken and left <= x0 + x and x1 + x <= right and bottom <= y0 + y and y1 + y <= top
                    and self.free.contains(affinity.translate(hull, x, y))):
                return shift, (x, y)
        return None, None

    def _slice(self, spots) -> dict[Pose, BaseGeometry]:
        """Outlines of all poses that can be told apart in one slice."""
        support, walls = read_gcode(self.copy.slice(spots))
        grown = {pose: affinity.translate(self.models[pose].buffer(_MATCH), *xy) for pose, xy in spots.items()}
        shapely.prepare(list(grown.values()))
        labels = identify(walls, grown)

        def shape(pose):
            paths = support.get(labels[pose], np.empty((0, 5)))
            return outline(self.models[pose], paths - (*spots[pose], *spots[pose], 0))

        with ThreadPoolExecutor(geo._THREADS) as pool:
            return dict(zip(labels, pool.map(shape, labels)))

    def _inside(self, shape, xy) -> bool:
        return self.free.contains(affinity.translate(shape, *xy))

    def _alone(self, pose, known) -> Outline:
        """Slice one pose, moved so that the support seen so far stays clear of the edge."""
        for _ in range(3):
            xy = self._spot(known)[1]
            if xy is None:
                break
            found = self._slice({pose: xy}).get(pose)
            if found is None:
                raise SliceError(tr("Its paths are not where they should be.", "切片路径与零件位置对不上"))
            if self._inside(found, xy):
                return Outline(found)
            known = found
        return Outline(known, True)

    def run(self) -> dict[Pose, Outline]:
        project = self.copy.project
        faces = {oid: sum(len(project._mesh(c.path, c.objectid)[1]) for c in project.objects[oid].components)
                 for oid in {pose.oid for pose in self.models}}

        def size(pose):
            x0, y0, x1, y1 = self.models[pose].bounds
            return max(x1 - x0, y1 - y0)

        result, alone = {}, {}
        groups = [sorted(self.models, key=size, reverse=True)]   # large parts need the middle most
        while groups:
            group, spots, taken, total = groups.pop(), {}, set(), 0
            for pose in group:
                total += faces[pose.oid]
                if spots and (len(spots) == _POSES or total > _FACES):
                    break
                shift, xy = self._spot(self.models[pose], taken)
                if xy is not None:
                    spots[pose] = xy
                    taken.add(shift)
                elif self._spot(self.models[pose])[1] is None:
                    result[pose] = Outline(self.models[pose], True)
            if rest := [pose for pose in group if pose not in spots and pose not in result]:
                groups.append(rest)
            if not spots:
                continue
            try:
                found = self._slice(spots)
            except SliceError as exc:
                poses = list(spots)
                if len(poses) == 1:
                    raise self._named(poses[0], exc) from exc
                half = len(poses) // 2      # find the pose that fails
                groups += [poses[half:], poses[:half]]
                continue
            for pose, xy in spots.items():
                if pose in found and self._inside(found[pose], xy):
                    result[pose] = Outline(found[pose])
                else:
                    alone[pose] = found.get(pose, self.models[pose])
        for pose, known in alone.items():
            try:
                result[pose] = self._alone(pose, known)
            except SliceError as exc:
                raise self._named(pose, exc) from exc
        return result

    def _named(self, pose, exc) -> SliceError:
        name = self.copy.project.objects[pose.oid].name
        return SliceError(tr(f"Could not get the support outline of {name} at {pose.angle}°. {exc}",
                             f"无法提取「{name}」{pose.angle}° 的支撑轮廓：{exc}"))
