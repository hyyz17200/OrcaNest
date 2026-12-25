import math
from types import SimpleNamespace as NS

import pytest
from shapely.geometry import Point, box

from orcanest import clearance, geometry, pipeline, validator
from orcanest.nesting import NestParams
from orcanest.project3mf import Placement, Project3MF


@pytest.mark.parametrize("kind,expected", [
    ("outer_only", 5.1), ("outer_and_inner", 5.1), ("inner_only", None),
    ("auto_brim", None), ("no_brim", None), ("brim_ears", None), ("painted", None),
])
def test_estimate_only_explicit_outer_brim(kind, expected):
    assert clearance.brim_estimate(dict(brim_type=kind, brim_width="5", brim_object_gap="0.1")) == expected


@pytest.mark.parametrize("width,gap", [(0, 1), (-1, 0), (5, -1), ("auto", 1), (5, "NaN"), (50, .1)])
def test_estimate_ignores_unusable_dimensions(width, gap):
    assert clearance.brim_estimate(dict(brim_type="outer_only", brim_width=width, brim_object_gap=gap)) is None


SKIRT = dict(skirt_loops="2", skirt_distance="3", skirt_height="1", initial_layer_line_width="0.5", line_width="0.42",
             nozzle_diameter="0.4", draft_shield="disabled", belt_printer="0")


@pytest.mark.parametrize("change, reach", [
    ({}, 4), ({"skirt_distance": "2.1"}, 3.1), ({"skirt_loops": ["1"], "skirt_distance": ["2"]}, 2.5),
    ({"skirt_loops": "0"}, 0), ({"skirt_loops": "0", "draft_shield": "enabled"}, 0), ({"skirt_loops": None}, 0),
    ({"skirt_height": "0"}, 0), ({"skirt_height": "0", "draft_shield": "enabled"}, 4), ({"belt_printer": "1"}, 0),
    ({"initial_layer_line_width": "125%"}, 4), ({"initial_layer_line_width": "150%", "nozzle_diameter": "0.4,0.8"}, 5.4),
    ({"initial_layer_line_width": "0"}, 3.9), ({"initial_layer_line_width": "0", "line_width": "0"}, 3.9),
])
def test_reach_of_the_skirt(change, reach):
    assert clearance.skirt_reach({**SKIRT, **change}) == reach


def test_margin_has_room_for_the_skirt_around_the_brims():
    brim = {**SKIRT, "brim_type": "outer_only", "brim_width": "5", "brim_object_gap": "0.1"}
    project = NS(project_settings=SKIRT, object_settings={"1": brim, "2": SKIRT})
    assert clearance.margin(project, {"2": 1}, {}, 3) == 4
    assert clearance.margin(project, {"1": 1, "2": 1}, {}, 3) == pytest.approx(9.1)
    assert clearance.margin(project, {"1": 1, "2": 1}, {"1": 5.1}, 3) == 4      # the brim already has its room
    assert clearance.margin(project, {"1": 1}, {}, 12) == 12
    assert clearance.margin(NS(project_settings=brim), ["1"], {}, 3) == pytest.approx(9.1)
    assert clearance.margin(NS(project_settings={**brim, "skirt_loops": "0"}), ["1"], {}, 3) == 3


def test_true_outline_and_holes_keep_their_origin():
    shape = box(10, 0, 60, 50).difference(box(20, 10, 50, 40)).difference(box(0, 15, 15, 35))
    empty = geometry.simplify_footprint(shape, 1)
    assert geometry.reserved(shape, 0) is shape
    assert empty.solver.equals(geometry.simplify_footprint(shape, 1, clearance=0).solver)
    fp = geometry.simplify_footprint(shape, 1, clearance=2)
    assert fp.exact is shape and fp.size == (50, 50)
    assert fp.solver.contains(Point(9, 10))
    assert not fp.solver.contains(Point(11, 25))  # notch remains
    assert fp.solver.contains(Point(21, 20)) and not fp.solver.contains(Point(25, 25))
    assert len(fp.solver.interiors) == 1
    assert not geometry.reserved(shape, 16).interiors


def test_exact_clearance_for_mixed_and_identical_neighbours():
    part = box(0, 0, 10, 10)
    bed = box(0, 0, 200, 200)
    places = [Placement(0, x, 8, i) for x, i in [(3, 0), (15, 0), (32, 1), (54, 1), (74, 2)]]
    def check():
        return validator.check((part, part, part), places, bed, 2, 3, clearances=(0, 5, 3))
    rep = check()
    assert rep.ok and rep.min_gap == 2 and rep.min_edge == 3
    places[3].x -= .01
    rep = check()
    assert [(v.kind, v.items) for v in rep.violations] == [("spacing", (2, 3))]
    assert rep.min_gap == pytest.approx(1.99)
    places[3].x += .01
    places[2].y -= .01
    assert [v.kind for v in check().violations] == ["bed"]


def test_clearance_nearest_pair_and_corner_are_measured_on_actual_outlines():
    part = box(0, 0, 10, 10)
    bed = box(0, 0, 300, 300)
    places = [Placement(0, 20, 20), Placement(0, 34, 20),
              Placement(0, 70, 20, 1), Placement(0, 93, 20, 1)]
    result = validator.check((part, part), places, bed, 2, 3, clearances=(0, 5))
    assert result.ok and result.min_gap == 3
    # A polygonal approximation of the two arcs could miss this shortfall.
    dx = (100 - .005) * math.cos(.118)
    dy = (100 - .005) * math.sin(.118)
    places = [Placement(0, 70, 70), Placement(0, 80 + dx, 80 + dy)]
    result = validator.check(part, places, bed, 0, 0, clearances=(50,))
    assert not result.ok and result.min_gap == pytest.approx(-.005)


def test_obstacles_and_balancing_after_clearance_violation():
    part = box(0, 0, 10, 10)
    bed = box(0, 0, 200, 200)
    places = [Placement(0, x, 30, i) for x, i in [(5, 0), (25, 1), (45, 0), (65, 1)]]
    for reserve in (0, 4):
        fixed = box(80 + reserve, 30, 100, 60)
        opts = dict(clearances=(0, 3), obstacle_clearances=(reserve,))
        assert validator.check((part, part), places, bed, 2, 3, [fixed], **opts).ok
        places[-1].x += .01
        rep = validator.check((part, part), places, bed, 2, 3, [fixed], **opts)
        assert [v.kind for v in rep.violations] == ["obstacle"]
        valid, rep = validator.legalize((part, part), places, bed, 2, 3, [fixed], (1, 1), **opts)
        assert rep.ok and valid == places[:2]
        places[-1].x -= .01


def test_file_projection_roundtrip_with_reserve_and_exclusions(star_a1, tmp_path):
    project = Project3MF(star_a1)
    project.project_settings.update(enable_prime_tower="1", wipe_tower_x=["30"], wipe_tower_y=["30"],
                                    prime_tower_width="25", bed_exclude_area=["0x0", "18x0", "18x28", "0x28"])
    job = pipeline.prepare(project, "2", clearances={"2": 5.1})
    assert job.obstacle_clearances == (0, 0)
    result = pipeline.run(job, NestParams(max_count=5, time_limit=3))
    assert result.report.ok and result.count == 5
    assert 'stroke-width="10.2"' in pipeline.preview_svg(result)
    output = pipeline.save(result, str(tmp_path / "star_nested.3mf"))
    readback = Project3MF(output)
    shapes = [geometry.mesh_footprint(*readback.world_mesh("2", i)) for i in range(result.count)]
    for i, s in enumerate(shapes):
        assert s.area == pytest.approx(job.footprint.area, abs=.01)
        assert s.distance(job.bed.shape.exterior) >= 8.1 - .001
        assert all(s.distance(ob) >= 7.1 - .001 for ob in job.obstacles)
        assert all(s.distance(t) >= 12.2 - .001 for t in shapes[:i])


def test_only_near_obstacles_count_and_all_of_them():
    """The index that finds them must allow for the room of the part and of the obstacle."""
    part, bed = box(40, 40, 50, 50), box(0, 0, 100, 100)
    walls = [box(0, 0, 2, 100), box(53, 40, 55, 50), box(56, 40, 57, 50), box(40, 58, 50, 60), box(45, 45, 46, 46)]
    report = validator.check_shapes([part], [1.0], bed, 2, 3, walls, (0, 0, 5, 0, 0))
    assert [(v.kind, v.obstacle, v.value) for v in report.violations] == [("obstacle", 2, 0), ("obstacle", 4, -1)]
