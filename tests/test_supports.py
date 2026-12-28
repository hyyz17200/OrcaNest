"""Support outlines: rewriting the project copy, reading G-code and telling stacked poses apart."""

import json
import math
import os
import re
import threading
import time
import tracemalloc
from types import SimpleNamespace as NS

import numpy as np
import pytest
import shapely
from shapely import affinity
from shapely.geometry import LineString, MultiLineString, Point, box

from orcanest import geometry as geo
from orcanest import supports
from orcanest._compat import free_memory
from orcanest.i18n import chinese
from orcanest.nesting import Cancelled
from orcanest.project3mf import Bed, parse_transform
from orcanest.supports import Copy, Extractor, Outline, Pose, SliceError
from slicer import BAMBU, OTHER, Slicer, drawn, export

BODY, PIN = box(-10, -5, 20, 5), box(-3, -3, 3, 3)


def branch(angle):
    """Support that turns with the part, and reaches further at 90 degrees."""
    a = math.radians(angle)
    reach = 34 if angle == 90 else 28
    return [[(0, 0), (reach * math.cos(a), reach * math.sin(a))]]


def matrix(angle=0, x=0., y=0., z=5.):
    m = geo.rotation_z(angle)
    m[:3, 3] = x, y, z
    return m


class Project:
    """The part of LiveProject that the extraction uses."""

    def __init__(self, parts, turned=0, copies=1):
        self.parts = parts
        self.plate = NS(index=1)
        self.prints_tower = False
        self.shrinkage = 100., 100.
        self.objects, self.instances = {}, {}
        for n, name in enumerate(parts):
            items = [matrix(turned, 50 + 60 * i, 40 + 50 * n) for i in range(copies)]
            self.objects[str(70 + n)] = NS(name=name, items=[NS(transform=m) for m in items],
                                           components=[NS(path="", objectid=name)])
            self.instances[str(70 + n)] = [matrix(turned, 900, 900), *items]     # the first one is on another plate
        self.faces = 12

    def _mesh(self, path, name):
        return None, range(self.faces)


@pytest.fixture
def lab(tmp_path, monkeypatch):
    def build(parts, bed=256, words=BAMBU, turned=0, settings=None, exclude=(), **kw):
        project = Project(parts, turned, **kw)
        slicer = Slicer(parts, words)
        monkeypatch.setattr(supports.subprocess, "Popen", slicer)
        path = str(tmp_path / supports.COPY)
        export(path, [(o.name, project.instances[oid]) for oid, o in project.objects.items()], settings)
        copy = Copy(path, project, "C:/Orca/orca-slicer.exe", threading.Event())
        area = Bed(box(0, 0, bed, bed) if np.isscalar(bed) else box(0, 0, *bed), list(exclude))

        def extract(poses):
            models = {p: affinity.rotate(parts[project.objects[p.oid].name][0], p.angle + turned, origin=(0, 0)) for p in poses}
            return Extractor(copy, area, models).run()
        return NS(project=project, slicer=slicer, copy=copy, extract=extract, path=path)
    return build


def close(found: Outline, expected, slack=.35):
    """Never smaller than what is printed, and hardly larger."""
    assert found.shape.buffer(1e-3).contains(expected)
    assert expected.buffer(slack).contains(found.shape)
    return True


@pytest.mark.parametrize("words", [BAMBU, OTHER])
def test_stacked_poses_are_told_apart_in_one_slice(lab, words):
    parts = {"body": (BODY, branch), "pin": (PIN, lambda angle: [])}
    job = lab(parts, words=words)
    poses = [Pose(oid, 0, a) for oid in ("70", "71") for a in (0, 90, 180, 270)]
    found = job.extract(poses)
    assert len(job.slicer.runs) == 1 and set(found) == set(poses)
    for pose, outline in found.items():
        shape, support = parts[job.project.objects[pose.oid].name]
        assert not outline.clipped and close(outline, drawn(shape, support(pose.angle), pose.angle))
    # All in the middle of the bed, but no two in the same place.
    spots = np.array([p[2:] for p in job.slicer.runs[0]])
    assert len({tuple(s) for s in spots.round(2)}) == 8 and np.ptp(spots, axis=0).max() < 40


def test_angles_add_to_the_template_and_fixed_instances_keep_theirs(lab):
    job = lab({"body": (BODY, branch)}, turned=30, copies=2)
    found = job.extract([Pose("70", 0, 90), Pose("70", 1)])
    assert sorted(round(p[1]) for p in job.slicer.runs[0]) == [30, 120]
    assert close(found[Pose("70", 1)], drawn(BODY, branch(30), 30))


@pytest.mark.parametrize("offset", [["0x2"], ["-2.5x-3.5"], ["0x0", "0x22"]])
def test_offset_of_the_nozzle(lab, offset):
    """Orca takes it off every coordinate in the G-code. It is 2 mm on the P1S and the X1C."""
    job = lab({"body": (BODY, branch)}, settings={"extruder_offset": offset})
    assert close(job.extract([Pose("70", 0, 90)])[Pose("70", 0, 90)], drawn(BODY, branch(90), 90))


def test_copy_is_rewritten_for_one_plate(lab):
    job = lab({"body": (BODY, branch), "pin": (PIN, branch)}, turned=20)
    job.project.prints_tower = True
    job.extract([Pose("71", 0, 90)])
    job.extract([Pose("71", 0, 180)])
    files = job.slicer.copies[-1]
    assert files["3D/Objects/mesh.model"] == b"a mesh" and "Metadata/brim_ear_points.txt" not in files
    items = re.findall(r'objectid="(\d+)".*transform="([^"]+)" printable="(\d)"', files["3D/3dmodel.model"].decode())
    # Every object keeps its first instance as a placeholder, in the original order.
    assert [(i, p) for i, _, p in items] == [("2", "0"), ("4", "0"), ("4", "1")]
    placeholder, printed = (parse_transform(items[n][1]) for n in (1, 2))
    assert placeholder[:3, :3] == pytest.approx(matrix(20)[:3, :3]) and placeholder[0, 3] == -9999
    assert printed[:3, :3] == pytest.approx(matrix(200)[:3, :3]) and printed[2, 3] == 5
    settings = json.loads(files["Metadata/project_settings.config"])
    assert settings["different_settings_to_system"] == ["", "", ""] and settings["post_process"] == []
    assert settings["brim_type"] == "no_brim" and settings["enable_support"] == "1"
    assert settings["sparse_infill_density"] == "0%"
    assert settings["independent_support_layer_height"] == "0"
    config = files["Metadata/model_settings.config"].decode()
    assert "brim_type" not in config and "infill" not in config
    assert config.count('key="support_type"') == 2 and "assemble" not in config
    assert config.count("<plate>") == 1 and re.search(r'"plater_id" value="1"', config)
    assert config.count("<model_instance>") == 3 and '"print_sequence" value="by layer"' in config
    command = job.slicer.commands[0]
    assert command[0] == "C:/Orca/orca-slicer.exe" and command[-1] == job.path


def test_copy_of_another_project_is_refused(lab):
    job = lab({"body": (BODY, branch)})
    job.project.instances["70"][0] = matrix(0, 901, 900)
    with pytest.raises(ValueError, match="does not match"):
        Copy(job.path, job.project, "x", threading.Event())


def test_support_cut_by_the_edge_is_sliced_again(lab):
    # Side by side with its support, the part does not fit in the middle of this bed.
    long = lambda angle: [[(0, 0), (45, 0)]]
    job = lab({"body": (BODY, long)}, bed=(60, 30))
    found = job.extract([Pose("70")])[Pose("70")]
    assert len(job.slicer.runs) == 2 and not found.clipped
    assert job.slicer.runs[1][0][2] < job.slicer.runs[0][0][2] - 5
    assert close(found, drawn(BODY, long(0)))
    # On a shorter bed the support cannot be complete.
    job = lab({"body": (BODY, long)}, bed=(50, 30))
    assert job.extract([Pose("70")])[Pose("70")].clipped
    # And here even the part is too long.
    job = lab({"body": (BODY, long)}, bed=(25, 30))
    found = job.extract([Pose("70"), Pose("70", 0, 90)])
    assert found[Pose("70")].clipped and found[Pose("70")].shape.equals(BODY)
    assert not any(p[1] == 0 for run in job.slicer.runs for p in run)


def test_exclusion_areas_are_avoided(lab):
    corner = box(0, 0, 140, 140)
    job = lab({"body": (BODY, branch)}, exclude=[corner])
    found = job.extract([Pose("70")])[Pose("70")]
    x, y = job.slicer.runs[-1][0][2:]
    assert not found.clipped and not affinity.translate(found.shape, x, y).intersects(corner)


def test_failing_pose_is_named(lab):
    parts = {f"p{n}": (affinity.scale(PIN, 1 + n, 1), branch) for n in range(3)}
    job = lab(parts)
    job.slicer.fails = lambda printed: any(p[0] == "p1" and round(p[1]) == 180 for p in printed)
    poses = [Pose(oid, 0, a) for oid in job.project.objects for a in (0, 90, 180, 270)]
    with pytest.raises(SliceError, match=r"p1 at 180°. the mesh is broken"):
        job.extract(poses)
    assert len(job.slicer.runs[-1]) == 1
    job.slicer.fails = lambda printed: len(printed) > 5     # too much at once is no failure
    assert set(job.extract(poses)) == set(poses)


def test_pose_without_recognisable_walls_is_never_taken_for_unsupported(lab):
    job = lab({"body": (BODY, branch)})
    job.slicer.parts = {"body": (affinity.translate(BODY, 7, 0), branch)}
    with pytest.raises(SliceError, match="body at 90°"):
        job.extract([Pose("70", 0, 90)])
    assert len(job.slicer.runs) == 2    # once more on its own before giving up


@pytest.mark.parametrize("name, value", [("_FACES", 40), ("free_memory", lambda: 40 * 700 / .6)])
def test_large_projects_are_split(lab, monkeypatch, name, value):
    job = lab({"body": (BODY, branch), "pin": (PIN, branch)})
    poses = [Pose(oid, 0, a) for oid in job.project.objects for a in (0, 90, 180, 270)]
    monkeypatch.setattr(supports, name, value)      # twelve triangles per pose
    assert set(job.extract(poses)) == set(poses)
    assert [len(run) for run in job.slicer.runs] == [3, 3, 2] and job.copy.slices == 3


@pytest.mark.parametrize("need, runs", [(1, [8]), (2.5, [8, 4, 2, 2, 2, 2]), (12, [8, 4, 2, *[1] * 8])])
def test_poses_are_split_when_memory_runs_short(lab, monkeypatch, need, runs):
    """Few triangles can take a lot as well. It shows only while slicing, and a single pose must do anyway."""
    job = lab({"body": (BODY, branch), "pin": (PIN, branch)})
    monkeypatch.setattr(supports, "free_memory", lambda: (16 - need * job.slicer.busy) * 2 ** 30)
    poses = [Pose(oid, 0, a) for oid in job.project.objects for a in (0, 90, 180, 270)]
    assert set(job.extract(poses)) == set(poses)
    assert [len(run) for run in job.slicer.runs] == runs


def test_free_memory():
    assert 2 ** 26 < free_memory() < 2 ** 46


def test_stop_ends_the_slicer(lab):
    job = lab({"body": (BODY, branch)})
    job.slicer.hang = True
    threading.Timer(.2, job.copy.cancel.set).start()
    with pytest.raises(Cancelled):
        job.extract([Pose("70")])
    assert job.slicer.killed


def test_small_part_inside_a_larger_outline():
    big, small = box(-20, -20, 20, 20), box(-3, -3, 3, 3)
    models = {Pose("1"): big, Pose("2"): small}
    walls = {b"a": np.array(small.exterior.coords) * .9, b"b": np.array(big.exterior.coords) * .9}
    assert supports.identify(walls, models) == {Pose("1"): b"b", Pose("2"): b"a"}
    # Two equal outlines in the same place cannot be told apart.
    assert supports.identify(walls, {Pose("1"): big, Pose("3"): big}) == {}


GCODE = """M83
G1 X10 Y10 F9000
; printing object a id:0 copy 0
; start printing object, unique label id: 1
; FEATURE: Outer wall
; LINE_WIDTH: 0.4
G1 X20 Y10 E1
; stop printing object a id:0 copy 0
; printing object b id:1 copy 0
; stop printing object, unique label id: 1
G1 X30 Y10 E1
; FEATURE: Support
G1 X30 Y20 F9000
G1 E-.8 F1800
G1 X40 Y20 E1
G1 X41 Y20 E-.2
; LINE_WIDTH: 0.6
G1 X50 Y20 Z.4 E1
; stop printing object b id:1 copy 0
"""


def test_gcode_state_and_moves():
    paths, walls = supports.read_gcode(GCODE.encode())
    assert walls[b"a id:0 copy 0"].tolist() == [[20, 10]]
    assert walls[b"b id:1 copy 0"].tolist() == [[30, 10]]       # Bambu's late stop does not end it
    assert list(paths) == [b"b id:1 copy 0"]
    assert paths[b"b id:1 copy 0"].tolist() == [[30, 20, 40, 20, .4], [41, 20, 50, 20, .6]]


def test_gcode_that_cannot_be_read_is_refused():
    with pytest.raises(SliceError, match="arcs"):
        supports.read_gcode(GCODE.replace("G1 X40", "G2 X40").encode())
    with pytest.raises(SliceError, match="labels"):
        supports.read_gcode(re.sub(r"; .*printing object .*\n", "", GCODE).encode())


def test_outline_contains_model_and_support():
    rng = np.random.default_rng(7)
    model = Point(0, 0).buffer(30, quad_segs=64).difference(Point(4, 0).buffer(20, quad_segs=64))
    start = rng.uniform(-45, 45, (60, 2))
    paths = np.c_[start, start + rng.normal(0, 9, (60, 2)), rng.choice([.42, .8], 60)]
    shape = supports.outline(model, paths)
    lines = shapely.union_all([LineString([p[:2], p[2:4]]).buffer(p[4] / 2) for p in paths])
    assert shape.buffer(3e-3).contains(model.union(lines)) and geo.vertex_count(shape) <= 1000
    # What it has on top are narrow gaps, small holes and up to 0.2 mm around the edges.
    closed = model.union(lines.buffer(.2 + 1.3).buffer(-1.3)).buffer(.55).buffer(-.55)
    assert geo.drop_useless_holes(closed.buffer(.2), 25).contains(shape)


@pytest.mark.parametrize("angle", [0, 30])
def test_outline_of_many_layers_takes_little_memory(angle):
    """0.7.1 took 100 s and 2 GB for a large part with lines like these."""
    lines = affinity.rotate(MultiLineString([[(0, y), (60, y)] for y in np.arange(0, 60, 2.5)]), angle, origin=(0, 0))
    layer = [[*line.coords[0], *line.coords[1], .42] for line in lines.geoms]
    tracemalloc.start()
    shape = supports.outline(Point(0, 0).buffer(5), np.tile(layer, (400, 1)))
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert peak < 30e6 and geo.vertex_count(shape) <= 1000
    area = lines.convex_hull        # the lines are too close together for any part to fit in between
    assert shape.contains(area.buffer(-1)) and area.union(Point(0, 0).buffer(5)).buffer(.6).contains(shape)


def test_threads_that_draw_outlines_keep_the_language(monkeypatch):
    pose, union = Pose("a", 0, 0), shapely.union_all
    paths, wall = np.array([[0, 0, 30, 0, .4], [0, 5, 30, 5, .4]]), np.array([[1., 1], [19, 19]])
    monkeypatch.setattr(supports, "read_gcode", lambda data: ({"a": paths}, {"a": wall}))
    monkeypatch.setattr(shapely, "union_all", lambda polys, grid_size=None: union(polys).intersection(box(0, 0, 5, 5)))
    extractor = Extractor(NS(slice=lambda spots: b""), Bed(box(0, 0, 100, 100)), {pose: box(0, 0, 20, 20)})
    token = chinese.set(True)
    try:
        with pytest.raises(ValueError, match="无法算出零件的轮廓"):
            extractor._slice({pose: (0, 0)})
    finally:
        chinese.reset(token)


def test_outline_closes_slits_but_keeps_useful_holes():
    model = box(0, 0, 40, 40).difference(box(5, 5, 20, 20)).difference(box(30, 30, 33, 33))
    lines = np.array([[42, y, 60, y, .4] for y in np.arange(0, 20, .8)])
    shape = supports.outline(model, lines)
    hole, = (h for p in geo.polygons(shape) for h in p.interiors)
    assert 222 < shapely.Polygon(hole).area <= 225
    # Lines 0.4 mm apart become one area. The 1.8 mm gap to the part stays.
    assert shape.contains(box(43, 1, 59, 18)) and not shape.intersects(box(40.7, 5, 41.2, 10))
    assert supports.outline(model, np.empty((0, 5))) is model


def test_workspace_clears_leftovers_only(tmp_path):
    old, new, other = (tmp_path / name for name in ("supports-old", "supports-new", "notes"))
    for folder in (old, new, other):
        folder.mkdir()
        (folder / "x").write_text("x")
    os.utime(old, (time.time() - 90000,) * 2)
    os.utime(other, (time.time() - 90000,) * 2)
    with supports.workspace(str(tmp_path)) as folder:
        assert os.path.isdir(folder)
        assert not old.exists() and new.exists() and other.exists()
    assert not os.path.exists(folder)
