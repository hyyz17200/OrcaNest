import hashlib
import os
import zipfile
import xml.etree.ElementTree as ET

import numpy as np
import pytest
from shapely.geometry import box

from orcanest import geometry as geo
from orcanest import pipeline
from orcanest.nesting import NestParams
from orcanest.project3mf import Placement, Project3MF, nested_path, parse_transform, format_transform


def _sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def test_transform_roundtrip():
    m = parse_transform("0 1 0 -1 0 0 0 0 2 10 20 30")
    assert np.allclose(m @ [1, 0, 0, 1], [10, 21, 30, 1])  # x axis -> +y (row-vector 3MF convention)
    assert np.allclose(parse_transform(format_transform(m)), m)


def test_reads_orca_project(star_a1):
    p = Project3MF(star_a1)
    objs = pipeline.list_objects(p)
    assert objs == [{"id": "2", "name": "star.stl", "instances": 1, "parts": 1}]
    bed = p.bed()
    assert bed.size == (256.0, 256.0)
    v, t = p.world_mesh("2")
    assert v[:, 2].min() == pytest.approx(0, abs=1e-6)


@pytest.mark.parametrize("across, up, filaments, expected", [
    (["99.5%"], ["101%"], {1}, (99.5, 101)),
    ("99.5%,98%", None, {2}, (98, 100)),            # a live project has strings
    ("99.5%,98%", "100%", {1, 2}, (100, 100)),      # Orca switches it off
    (["99.5%", "100%"], ["100%", "100%"], (), (99.5, 100)),
    (None, None, {1}, (100, 100)),
])
def test_shrinkage_in_force(across, up, filaments, expected):
    from orcanest.project3mf import shrinkage
    assert shrinkage({"filament_shrink": across, "filament_shrinkage_compensation_z": up}, filaments) == expected


def test_outlines_have_the_printed_size(star_a1):
    p, q = Project3MF(star_a1), Project3MF(star_a1)
    q.project_settings["filament_shrink"] = ["80%"]
    a, b = (pipeline.prepare(x, "2").footprints[0].exact for x in (p, q))
    # Enlarged about the origin of the instance, not about the middle of the outline.
    assert b.bounds == pytest.approx([1.25 * v for v in a.bounds]) and b.area == pytest.approx(1.5625 * a.area)


def _with_stale_slice(src, dst):
    """Copy of the project that pretends to be sliced (gcode + md5 + pattern json)."""
    with zipfile.ZipFile(src) as z, zipfile.ZipFile(dst, "w") as o:
        for i in z.infolist():
            data = z.read(i.filename)
            if i.filename == "Metadata/model_settings.config":
                data = data.replace(b'<metadata key="gcode_file" value=""/>',
                                    b'<metadata key="gcode_file" value="Metadata/plate_1.gcode"/>'
                                    b'<metadata key="pattern_bbox_file" value="Metadata/plate_1.json"/>')
            o.writestr(i, data)
        o.writestr("Metadata/plate_1.gcode", "G28\n")
        o.writestr("Metadata/plate_1.gcode.md5", "x")
        o.writestr("Metadata/plate_1.json", "{}")


def test_write_nested_copy(star_a1, tmp_path):
    src = tmp_path / "proj.3mf"
    _with_stale_slice(star_a1, src)
    before = _sha(src)
    p = Project3MF(str(src))
    placements = [Placement(0, 40, 40), Placement(180, 100, 60), Placement(37.5, 180, 180)]
    out = p.write_nested("2", placements, nested_path(str(src)))
    assert out.endswith("proj_nested.3mf")
    assert _sha(src) == before, "original project must not change"

    q = Project3MF(out)
    obj = q.objects["2"]
    assert obj.instance_count == 3
    # every instance keeps the template's Z, scale and mesh; XY/rotation as requested
    fp0 = geo.build_footprint(*p.world_mesh("2"), tuple(p.objects["2"].items[0].transform[:2, 3])).exact
    for i, pl in enumerate(placements):
        got = geo.mesh_footprint(*q.world_mesh("2", i))
        want = geo.place(fp0, pl.angle, pl.x, pl.y)
        assert got.symmetric_difference(want).area < 0.05
        assert obj.items[i].transform[2, 3] == pytest.approx(p.objects["2"].items[0].transform[2, 3])

    with zipfile.ZipFile(out) as z:
        names = set(z.namelist())
        assert "Metadata/plate_1.gcode" not in names and "Metadata/plate_1.json" not in names
        assert "Metadata/project_settings.config" in names
        with zipfile.ZipFile(src) as zs:
            for n in ("Metadata/project_settings.config", "3D/Objects/star.stl_1.model"):
                assert z.read(n) == zs.read(n), f"{n} must be copied unchanged"
        root = z.read("3D/3dmodel.model").decode()
        assert root.count("<item ") == 3 and 'p:UUID="' in root and "ns0:" not in root
        ms = ET.fromstring(z.read("Metadata/model_settings.config"))
        plate = ms.find("plate")
        inst = [{m.get("key"): m.get("value") for m in mi.findall("metadata")} for mi in plate.findall("model_instance")]
        assert [d["instance_id"] for d in inst] == ["0", "1", "2"]
        assert len({d["identify_id"] for d in inst}) == 3
        keys = {m.get("key"): m.get("value") for m in plate.findall("metadata")}
        assert keys["gcode_file"] == "" and "pattern_bbox_file" not in keys


def test_refuses_to_overwrite_original(star_a1, tmp_path):
    src = tmp_path / "p.3mf"
    src.write_bytes(open(star_a1, "rb").read())
    p = Project3MF(str(src))
    with pytest.raises(ValueError):
        p.write_nested("2", [Placement(0, 50, 50)], str(src))


def test_end_to_end_pipeline(star_a1, tmp_path):
    src = tmp_path / "e2e.3mf"
    src.write_bytes(open(star_a1, "rb").read())
    p = Project3MF(str(src))
    job = pipeline.prepare(p, "2")
    res = pipeline.run(job, NestParams(time_limit=10))
    assert res.report.ok and res.count >= 34
    out = pipeline.save(res)
    q = Project3MF(out)
    assert q.objects["2"].instance_count == res.count
    # re-check the written file independently from the solver's numbers
    shapes = [geo.mesh_footprint(*q.world_mesh("2", i)) for i in range(res.count)]
    bed = box(0, 0, 256, 256).buffer(-3 + 1e-3)
    assert all(bed.contains(s) for s in shapes)
    gaps = [shapes[i].distance(shapes[j]) for i in range(len(shapes)) for j in range(i)]
    assert min(gaps) >= 2.0 - 1e-3
    assert "<svg" in pipeline.preview_svg(res)


def test_undeclared_prefix_in_model_settings(star_a1, tmp_path):
    """Orca writes <slic3rpe:shape> (emboss text) without xmlns; must survive byte-exact."""
    src = tmp_path / "emboss.3mf"
    with zipfile.ZipFile(star_a1) as z, zipfile.ZipFile(src, "w") as o:
        for i in z.infolist():
            data = z.read(i.filename)
            if i.filename == "Metadata/model_settings.config":
                data = data.replace(b"<mesh_stat ", b'<slic3rpe:shape scale="0.1" depth="0.4"/>\n      <mesh_stat ')
            o.writestr(i, data)
    p = Project3MF(str(src))
    out = p.write_nested("2", [Placement(0, 60, 60), Placement(90, 150, 150)], str(tmp_path / "e_nested.3mf"))
    with zipfile.ZipFile(out) as z:
        text = z.read("Metadata/model_settings.config").decode()
    assert '<slic3rpe:shape scale="0.1" depth="0.4"' in text and "ns0" not in text
    assert Project3MF(out).objects["2"].instance_count == 2


def test_prime_tower_is_moved_back_onto_the_bed():
    from orcanest.project3mf import bed_from_config
    cfg = {"printable_area": ["0x0", "256x0", "256x256", "0x256"], "enable_prime_tower": "1",
           "wipe_tower_x": ["165"], "wipe_tower_y": ["250"], "prime_tower_width": "35", "wipe_tower_wall_type": "rectangle",
           "bed_exclude_area": ["0x0", "18x0", "18x28", "0x28"],
           "enable_wrapping_detection": "1", "wrapping_exclude_area": ["153x256", "216x256", "216x235", "153x235"]}
    bed = bed_from_config(cfg)
    x0, y0, x1, y1 = bed.prime_tower.bounds
    assert (165 - x0, x1 - 200) == pytest.approx((3.45, 3.45), abs=.01) and y1 == pytest.approx(255) and 10 < y1 - y0 < 28
    assert len(bed.exclude) == 2     # bed exclude area + wrapping zone (detection on)
    assert bed.hull_free is bed.exclude[1] and bed.hull_free.equals(box(153, 235, 216, 256))
    cfg["enable_prime_tower"] = "0"
    cfg["enable_wrapping_detection"] = "0"
    bed = bed_from_config(cfg)
    assert bed.prime_tower is None and len(bed.exclude) == 1 and bed.hull_free is None


def test_tower_follows_the_height_of_the_print(star_a1):
    p = Project3MF(star_a1)
    p.project_settings.update(enable_prime_tower="1", wipe_tower_x=["165"], wipe_tower_y=["160"])
    tall, item = p.bed().prime_tower, p.objects["2"].items[0]
    assert p.height == pytest.approx(float(np.ptp(p.world_mesh("2")[0][:, 2])))
    del p.height
    item.transform[2, :3] *= 30
    assert p.bed().prime_tower.area > tall.area
    del p.height
    item.printable = False
    assert p.bed().prime_tower and p.height == 0


def test_tower_is_an_obstacle_unless_opted_out(star_a1):
    p = Project3MF(star_a1)
    p.project_settings.update({"enable_prime_tower": "1", "wipe_tower_x": ["165"], "wipe_tower_y": ["221"],
                               "prime_tower_width": "35"})
    with_tower = pipeline.prepare(p, "2")
    without = pipeline.prepare(p, "2", avoid_prime_tower=False)
    assert len(with_tower.obstacles) == len(without.obstacles) + 1
