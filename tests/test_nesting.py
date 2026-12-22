import threading

from shapely.geometry import Polygon, box

from orcanest import geometry as geo
from orcanest import validator
from orcanest.nesting import NestParams, nest
from orcanest.project3mf import Placement
from conftest import star_points


def test_stars_interlock_beyond_convex_hull():
    star = Polygon(star_points())
    bed = box(0, 0, 160, 160)
    params = NestParams(max_count=60, spacing=2.0, margin=3.0, time_limit=15)
    res = nest(star, bed, params)
    rep = validator.check(star, res.placements, bed, 2.0, 3.0)
    assert rep.ok, rep.violations
    # the convex hull (pentagon) of this star cannot exceed this count on the same bed
    hull = nest(star.convex_hull, bed, NestParams(60, 2.0, 3.0, 10, 0)).placements
    assert len(res.placements) > len(hull)


def test_obstacle_respected():
    part = box(-5, -5, 5, 5)
    bed = box(0, 0, 60, 60)
    obstacle = box(20, 20, 40, 40)
    res = nest(part, bed, NestParams(100, 2.0, 3.0, 5), [obstacle])
    assert res.placements
    rep = validator.check(part, res.placements, bed, 2.0, 3.0, [obstacle])
    assert rep.ok, rep.violations


def test_max_count_cap_and_off_origin_part():
    # part far from its local origin: placements must still be exact
    part = box(100, 100, 110, 104)
    bed = box(0, 0, 200, 200)
    res = nest(part, bed, NestParams(max_count=7, time_limit=5))
    assert len(res.placements) == 7
    assert validator.check(part, res.placements, bed, 2.0, 3.0).ok


def test_cancel_returns_best_so_far():
    star = Polygon(star_points(R=12, r=5))
    cancel = threading.Event()
    seen = []

    def progress(n, t, how):
        seen.append(n)
        if n >= 10:
            cancel.set()

    res = nest(star, box(0, 0, 256, 256), NestParams(time_limit=60), on_progress=progress, cancel=cancel)
    assert res.elapsed < 50
    assert len(res.placements) >= 10
    assert any("stopped" in line for line in res.log)


def test_validator_detects_and_legalize_fixes():
    part = box(0, 0, 10, 10)
    bed = box(0, 0, 100, 100)
    pl = [Placement(0, 5, 5), Placement(0, 18, 5), Placement(0, 30, 5), Placement(0, 95, 50)]
    rep = validator.check(part, pl, bed, 2.0, 3.0)
    assert {v.kind for v in rep.violations} == {"bed"}  # only the last one sticks out
    pl[1] = Placement(0, 16.5, 5)  # gap 1.5 mm to the first copy
    rep = validator.check(part, pl, bed, 2.0, 3.0)
    assert {v.kind for v in rep.violations} == {"bed", "spacing"}
    fixed, rep2 = validator.legalize(part, pl, bed, 2.0, 3.0)
    assert rep2.ok and len(fixed) == 2


def test_conflict_removal_rebalances_set_and_zero_spacing():
    a, b = box(0, 0, 12, 10), box(0, 0, 4, 4)
    bed = box(0, 0, 80, 80)
    placements = [Placement(0, 5, 5), Placement(0, 20, 5)] + [
        Placement(0, x, 30, 1) for x in (5, 15, 25, 35)]
    fixed = [box(34, 31, 40, 40)]
    valid, report = validator.legalize((a, b), placements, bed, 0, 0, fixed, (1, 2))
    assert report.ok and report.count == 3
    assert [p.part for p in valid] == [0, 1, 1]


def test_incomplete_candidate_is_never_published():
    from orcanest.nesting import Nester
    updates = []
    solver = Nester((box(0, 0, 5, 5), box(0, 0, 2, 2)), box(0, 0, 100, 100),
                    NestParams(), quantities=(1, 2), on_layout=updates.append)
    a, b = Placement(0, 0, 0), Placement(0, 10, 10, 1)
    solver._improve([a, b, a], "insufficient")
    solver._improve([a, b, a, b, b], "partial")
    assert updates == [[a, b, b]]


def test_cancel_mixed_irregular_on_non_rectangular_bed():
    from orcanest.nesting import Nester
    cancel = threading.Event()
    layouts = []
    parts = (Polygon(star_points(R=14, r=6)), box(-5, -2, 5, 2))
    bed = Polygon([(0, 0), (120, 0), (120, 90), (90, 120), (0, 120)])

    def preview(layout):
        layouts.append(layout)
        cancel.set()

    result = Nester(parts, bed, NestParams(time_limit=4), quantities=(1, 2),
                    cancel=cancel, on_layout=preview).run()
    assert result.placements == layouts[-1]
    assert sorted(p.part for p in result.placements) == [0, 1, 1]
    assert validator.check(parts, result.placements, bed, 2, 3).ok
    assert any("stopped" in entry for entry in result.log)


def test_multiple_kit_types_keep_exact_ratio():
    from orcanest.nesting import Nester
    parts = (Polygon(star_points(R=14, r=6)), box(-5, -2, 5, 2), box(15, 20, 29, 26))
    bed = box(0, 0, 160, 160)
    params = NestParams(max_count=4, rotation_step=90, time_limit=3)
    result = Nester(parts, bed, params, quantities=(1, 2, 4)).run()
    assert [sum(p.part == i for p in result.placements) for i in range(3)] == [4, 8, 16]
    assert validator.check(parts, result.placements, bed, 2, 3).ok
