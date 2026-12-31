"""Fixed-layout regressions, independent of native solver timing."""

import threading
from dataclasses import replace

import pytest
from shapely.geometry import Point, Polygon, box

from orcanest import compact, geometry, outcome, pipeline, tighten
from orcanest.nesting import NestParams
from orcanest.project3mf import Bed, Placement
from test_continuation import Plate, job
from test_tighten import pair, probe_clock  # noqa: F401


def push(*parts, spacing=1., fixed=(), extras=None):
    shapes = [*parts, *fixed]
    return compact._push(shapes, extras or [0.] * len(shapes), len(parts), spacing, 0, lambda: None, {}, None)


def test_linked_contact_does_not_drag_a_tangent_row():
    a, b, c = [box(x, 0, x+5, 5) for x in (0, 8, 20)]
    assert push(a, b, c, box(10, 6, 25, 11)) == pytest.approx([8, 6, 0, 0])
    assert push(a, b, c, fixed=[box(16, 0, 17, 5)]) == pytest.approx([4, 2, 0])
    assert push(a, b, c, extras=[1., 1., 0.]) == pytest.approx([5, 5, 0])
    assert push(a, b, c, spacing=0) == pytest.approx([10, 7, 0])


def test_first_obstruction_even_when_final_position_would_be_clear():
    # The moving square would fit inside the C and could also clear it entirely.
    c = Polygon([(8, 0), (22, 0), (22, 3), (11, 3), (11, 12), (22, 12), (22, 15), (8, 15)])
    assert push(box(0, 5, 3, 9), box(40, 5, 43, 9), fixed=[c]) == pytest.approx([4, 0])
    assert push(box(13, 5, 16, 9), box(40, 5, 43, 9), fixed=[c]) == pytest.approx([23, 0])
    # Corner-to-corner and vertex-to-sloping-edge contacts.
    assert push(box(0, 0, 2, 2), box(10, 2.6, 12, 6)) == pytest.approx([7.2, 0])
    ramp = Polygon([(6, 0), (16, 0), (16, 10)])
    assert push(box(0, 2, 2, 3), ramp) == pytest.approx([6-2**.5, 0])


def elbows(angles=(), outlines=None):
    g = Polygon([(0, 0), (10, 0), (10, 3), (3, 3), (3, 10), (0, 10)])
    fp = geometry.simplify_footprint(g, g.area, angles=angles, outlines=outlines or {})
    return pipeline.Job(None, ("a",), (1,), (fp,), Bed(box(0, 0, 100, 100)))


def alternatives(prepared, params, seed):
    return list(compact.candidates(prepared, params, seed, pipeline._middle,
                                   lambda p: outcome.checked_report(prepared, params, p), lambda: None))


def test_turn_uses_uncompressed_original_and_noncentral_origin():
    seed = [Placement(0, 30, 45), Placement(0, 60, 45)]
    prepared, params = elbows(), NestParams(2, 1, 3, 10, 90)
    direct, first, last = alternatives(prepared, params, seed)
    assert [[p.angle for p in q] for q in (direct, first, last)] == [[0, 0], [180, 0], [0, 180]]
    reports = [outcome.checked_report(prepared, params, q) for q in (seed, direct, last)]
    assert [(r.min_edge, r.min_gap) for r in reports] == [(30, 20), (39.5, 1), (43, 1)]
    assert seed == [Placement(0, 30, 45), Placement(0, 60, 45)]
    assert alternatives(elbows((0,)), params, seed) == [direct]
    assert alternatives(prepared, replace(params, rotation_step=120), seed) == [direct]
    # The angle-specific support would hit the bed or the other instance in place.
    supported = elbows((0, 180), {0: prepared.footprint.exact, 180: box(-50, -50, 50, 50)})
    assert alternatives(supported, params, seed) == [direct]


@pytest.mark.parametrize("mode", ["exception", "expired", "stop", "invalid", "tie"])
def test_local_failure_keeps_last_checked_best_and_searches(monkeypatch, probe_clock, mode):
    prepared = job(Plate(((20, 50), (80, 50))))
    attempts = []
    calls = []

    def local(job, params, original, middle, check, tick, progress):
        calls.append(original)
        yield pair(35)
        if mode == "exception":
            raise ValueError("geometry")
        if mode == "expired":
            probe_clock(2)
            tick()
        if mode == "stop":
            cancel.set()
        if mode == "tie":
            yield [Placement(0, 34.95, 50), Placement(0, 50, 50)]
        else:
            yield pair(49) if mode == "invalid" else pair(40)

    def trial(s, j, m, i, seconds):
        attempts.append(i)
        probe_clock(seconds)
        return []

    cancel = threading.Event()
    monkeypatch.setattr(compact, "candidates", local)
    monkeypatch.setattr(tighten, "trial", trial)
    result = pipeline.run(prepared, NestParams(2, time_limit=20), cancel=cancel)
    assert calls == [pair(20)] and result.placements == pair(35)
    assert result.report.min_edge == 31 and result.margin_failed == (mode == "exception")
    assert bool(attempts) == (mode != "stop")
    assert result.elapsed == (0 if mode == "stop" else 20)


@pytest.mark.parametrize("bed", [Point(50, 50).buffer(50), box(0, 0, 100, 100).difference(box(0, 0, .01, .01))])
def test_non_rectangle_never_pushes(monkeypatch, probe_clock, bed):
    prepared = replace(job(), project=None, bed=Bed(bed))
    monkeypatch.setattr(compact, "candidates", lambda *a: pytest.fail("not rectangular"))
    monkeypatch.setattr(tighten, "trial", lambda *a: probe_clock(2) or [])
    result = pipeline.run(prepared, NestParams(2, time_limit=2), incumbent=pair(20))
    assert result.search["tighten"]["attempt"] == 1


def test_global_gain_triggers_once_and_local_winner_never_recurses(monkeypatch, probe_clock):
    calls = []

    def candidates(job, params, original, *args):
        calls.append(original)
        if original == pair(20):
            yield pair(33)
        if original == pair(30):
            yield pair(35)

    def trial(s, j, m, i, seconds):
        probe_clock(seconds)
        return pair(30)

    monkeypatch.setattr(compact, "candidates", candidates)
    monkeypatch.setattr(tighten, "trial", trial)
    prepared = job(Plate(((20, 50), (80, 50))))
    result = pipeline.run(prepared, NestParams(2, time_limit=20))
    assert calls == [pair(20), pair(30)]
    assert result.placements == pair(35) and result.search["tighten"]["attempt"] > 2
    assert prepared.project.objects["a"].items[0].transform[0, 3] == 20


def test_zero_gap_and_tolerance_cannot_jump_past_a_contact():
    a = box(0, 0, 5, 5)
    b = box(40, 0, 45, 5)
    assert push(a, b, spacing=0, fixed=[box(5, 0, 7, 5)]) == pytest.approx([0, 0])
    assert push(a, b, fixed=[box(5.9995, 0, 7, 5)]) == pytest.approx([0, 0])


@pytest.mark.parametrize("gain", [.099, .100, .101])
def test_local_original_threshold(monkeypatch, probe_clock, gain):
    plate = job(Plate(((20, 50), (80, 50))))
    monkeypatch.setattr(compact, "candidates", lambda *a: [pair(20 + gain)])
    monkeypatch.setattr(tighten, "trial", lambda *a: probe_clock(60) or [])
    result = pipeline.run(plate, NestParams(2, time_limit=60))
    assert result.placements == (pair(20 + gain) if gain > .1 else pair(20))


def test_delivery_independent_of_global_ties(monkeypatch, probe_clock):
    plate = job(Plate(((20, 50), (80, 50))))
    monkeypatch.setattr(pipeline, "_middle", lambda *a: None)

    def layout(x, end):
        return [Placement(0, x, 50), Placement(0, end, 50)]

    monkeypatch.setattr(compact, "candidates", lambda *a: [layout(24, 40)])
    trials = iter([layout(23, 34), layout(24.08, 60), layout(24.17, 64)])
    monkeypatch.setattr(tighten, "trial", lambda *a: probe_clock(a[-1]) or next(trials, []))
    shown = []
    result = pipeline.run(plate, NestParams(2, time_limit=40), on_margin=lambda p, a, b: shown.append(b))
    assert shown == pytest.approx([16, 20, 20.17])
    assert result.placements == layout(24.17, 64)


@pytest.mark.parametrize("late", [False, True])
def test_continue_unfinished_push_once(monkeypatch, probe_clock, late):
    plate = job(Plate(((20, 50), (80, 50))))
    cancel = threading.Event()
    original = compact.candidates
    calls = []

    def candidates(*args):
        calls.append(args[2])
        if len(calls) == 1:
            if late:
                probe_clock(60)
            else:
                cancel.set()
            args[-2]()
        yield from original(*args)

    monkeypatch.setattr(compact, "candidates", candidates)
    monkeypatch.setattr(tighten, "trial", lambda *a: probe_clock(a[-1]) or [])
    prev = {}
    for x in (20, 45, 45):
        r = pipeline.run(plate, NestParams(2, time_limit=60), cancel=cancel, **prev)
        assert r.placements == pair(x)
        cancel.clear()
        prev = dict(search=r.search, incumbent=r.placements)
    assert calls == [pair(20), pair(20)]


def test_continue_keeps_uncompressed_search(monkeypatch, probe_clock):
    plate = job(Plate(((20, 50), (80, 50))))
    monkeypatch.setattr(compact, "candidates", lambda j, p, seed, *a: [pair(33 if seed == pair(20) else 38)])
    monkeypatch.setattr(tighten, "trial", lambda *a: probe_clock(a[-1]) or [])
    first = pipeline.run(plate, NestParams(2, time_limit=30))
    assert first.placements == pair(33)
    targets = []

    def trial(s, j, target, i, seconds):
        targets.append(target)
        probe_clock(seconds)
        return pair(30)

    monkeypatch.setattr(tighten, "trial", trial)
    second = pipeline.run(plate, NestParams(2, time_limit=90), incumbent=first.placements, search=first.search)
    assert targets[0] < 17
    assert second.placements == pair(38)


def test_both_directions_keep_fixed_obstacles_on_both_axes(monkeypatch):
    obstacle = box(44, 42, 56, 58)
    prepared = replace(job(), project=None, obstacles=[obstacle], obstacle_clearances=(0.,))
    params = NestParams(2, 2, 3, 60, 360)
    original = compact._push
    seen = []

    def observe(shapes, extras, count, spacing, axis, tick, cache, turned, direction):
        assert shapes[-1] is obstacle
        seen.append((direction, axis))
        return original(shapes, extras, count, spacing, axis, tick, cache, turned, direction)

    monkeypatch.setattr(compact, "_push", observe)
    alternatives(prepared, params, pair(20))
    assert seen == [(1, 0), (1, 1), (-1, 0), (-1, 1)]


def test_reverse_vertex_hits_sloping_edge():
    slope = Polygon([(0, 0), (10, 0), (0, 10)])
    assert push(slope, box(12, 4, 18, 6)) == pytest.approx([6 - 2**.5, 0])


def test_locked_angle_is_skipped_before_support_lookup():
    prepared = elbows((0,), {0: box(0, 0, 10, 10)})
    assert compact._turn(prepared.footprint, Placement(0, 30, 45), box(30, 45, 40, 55), 90) is None


def test_turn_requires_in_place_check_before_push(monkeypatch):
    prepared = elbows()
    calls = []
    monkeypatch.setattr(compact, "_push", lambda *args: calls.append(args[7]) or [0., 0.])
    list(compact.candidates(prepared, NestParams(2), pair(20), pipeline._middle, lambda q: None, lambda: None))
    assert calls == [None] * 4


def test_local_budget_is_shared_across_improvements(monkeypatch, probe_clock):
    calls = []

    def candidates(*args):
        calls.append(args[2])
        probe_clock(.5)
        args[-2]()
        return []

    def trial(s, j, target, i, seconds):
        probe_clock(seconds)
        return pair(min(40, 21+i))

    monkeypatch.setattr(compact, "candidates", candidates)
    monkeypatch.setattr(tighten, "trial", trial)
    r = pipeline.run(job(Plate(((20, 50), (80, 50)))), NestParams(2, time_limit=20))
    assert len(calls) == 2 and r.search["tighten"]["push_seconds"] == 1
    assert r.elapsed == 20


def test_turn_allowance_cannot_consume_later_direct_push(monkeypatch, probe_clock):
    plate = job(Plate(((20, 50), (80, 50))))
    direct = []

    def candidates(j, p, poses, middle, check, tick, progress):
        direct.append(poses)
        progress.step = 2
        tick()
        probe_clock(.3)
        tick()
        pytest.fail("turns exhausted their share")

    def trial(s, j, target, i, seconds):
        probe_clock(seconds)
        return pair(30)

    monkeypatch.setattr(compact, "candidates", candidates)
    monkeypatch.setattr(tighten, "trial", trial)
    r = pipeline.run(plate, NestParams(2, time_limit=20))
    assert direct == [pair(20), pair(30)] and r.placements == pair(30)


def test_resume_only_unfinished_direction(monkeypatch, probe_clock):
    cancel = threading.Event()
    plate = job(Plate(((20, 50), (80, 50))))
    params = NestParams(2, rotation_step=360, time_limit=60)
    real = compact._push
    directions = []

    def stop(*args):
        if args[4] == 0:
            directions.append(args[-1])
            if len(directions) == 2:
                cancel.set()
                args[5]()
        return real(*args)

    monkeypatch.setattr(compact, "_push", stop)
    monkeypatch.setattr(tighten, "trial", lambda *a: probe_clock(a[-1]) or [])
    first = pipeline.run(plate, params, cancel=cancel)
    second = pipeline.run(plate, params, incumbent=first.placements, search=first.search)
    assert directions == [1, -1, -1]
    assert second.placements == first.placements == pair(45)


@pytest.mark.parametrize("invalid", [None, [(0, 50, 50, 0)] * 2])
def test_invalid_global_history_rechecks_delivered_layout(monkeypatch, probe_clock, invalid):
    plate = job(Plate(((20, 50), (80, 50))))
    params = NestParams(2, time_limit=60)
    monkeypatch.setattr(tighten, "trial", lambda *a: probe_clock(a[-1]) or [])
    first = pipeline.run(plate, params)
    first.search["tighten"]["global"]["poses"] = invalid
    second = pipeline.run(plate, params, incumbent=first.placements, search=first.search)
    assert not second.margin_failed and second.placements == pair(45)
    assert second.search["tighten"]["global"]["peak"] == 41


@pytest.mark.parametrize("during_check", [False, True])
def test_repeated_stop_does_not_consume_direction(monkeypatch, probe_clock, during_check):
    plate = job(Plate(((20, 50), (80, 50))))
    params = NestParams(2, time_limit=60, rotation_step=360)
    cancel = threading.Event()
    check = outcome.checked_report
    real = compact._push
    directions = []
    stopping = True

    def checked(j, p, q):
        report = check(j, p, q)
        if stopping and during_check and q == pair(45):
            cancel.set()
        return report

    def push_one(*args):
        if args[4] == 0:
            directions.append(args[-1])
            if stopping and not during_check:
                cancel.set()
        return real(*args)

    monkeypatch.setattr(compact, "_push", push_one)
    monkeypatch.setattr(outcome, "checked_report", checked)
    monkeypatch.setattr(tighten, "trial", lambda *a: probe_clock(a[-1]) or [])
    prev = {}
    for stopping in (True, True, False):
        cancel.clear()
        r = pipeline.run(plate, params, cancel=cancel, **prev)
        prev = dict(incumbent=r.placements, search=r.search)
    assert directions == [1, 1, 1, -1]
    assert r.placements == pair(45)


def test_turn_cursor_reaches_last_part_after_misses(monkeypatch, probe_clock):
    plate = job(Plate(((15, 50), (35, 50), (55, 50), (85, 50))))
    tried = []

    def slow_turn(fp, p, shape, step):
        tried.append(p.x)
        probe_clock(.21)
        return None

    monkeypatch.setattr(compact, "_turn", slow_turn)
    monkeypatch.setattr(tighten, "trial", lambda *a: probe_clock(a[-1]) or [])
    result = pipeline.run(plate, NestParams(4, time_limit=120))
    assert tried == [15, 35, 55, 85]
    assert result.elapsed == pytest.approx(120)


@pytest.mark.parametrize("shape", [Point(50, 50).buffer(50),
                                   box(0, 0, 100, 100).difference(box(0, 0, 5, 5))])
def test_nonrectangular_delivery_rejects_large_loss(monkeypatch, probe_clock, shape):
    plate = replace(job(), project=None, bed=Bed(shape))
    monkeypatch.setattr(pipeline, "_middle", lambda *a: None)
    monkeypatch.setattr(tighten, "trial", lambda *a: probe_clock(a[-1]) or pair(10))
    result = pipeline.run(plate, NestParams(2, time_limit=30), incumbent=pair(30))
    assert result.placements == pair(30)


def compare_contacts(a, b):
    for vertices, edges, sign in ((a, b, -1), (b, a, 1)):
        # Small batches bypass the dense filter without changing the ray test.
        x, y = vertices[:2]
        assert len(x) * len(edges[0]) > 16384 > 32 * len(edges[0])
        expected = min(compact._contact((x[i:i+32], y[i:i+32]), edges, 1., sign, lambda: None)
                       for i in range(0, len(x), 32))
        assert compact._contact(vertices, edges, 1., sign, lambda: None) == pytest.approx(expected)


def test_dense_filter_matches_unfiltered_contacts():
    from shapely.affinity import translate

    disk = Point(0, 0).buffer(5, quad_segs=80)
    a = compact._segments(disk, 0)
    for offset in (0, 1.7, 5.5, 9.9):
        compare_contacts(a, compact._segments(translate(disk, 15, offset), 0))


def test_queue_lower_bound_keeps_nearest_blocker():
    for gap in (.1, .6, 1.2, 2.):
        for x in (6, 8, 9):
            assert push(box(0, 0, 4, 4), box(x, 0, x+4, 4), spacing=gap) == pytest.approx([x-4-gap, 0])
    # A fixed obstacle stops the moving piece before the opposite group edge.
    assert push(box(0, 0, 4, 4), box(6, 10, 9.5, 14), fixed=[box(10, 0, 14, 4)]) == pytest.approx([5, 0])


def test_timeout_is_bounded_even_across_continue(monkeypatch, probe_clock):
    plate = job(Plate(((20, 50), (80, 50))))
    calls = []

    def stall(*args):
        calls.append(args[-1].step)
        probe_clock(2.1)
        args[-2]()
        return []

    monkeypatch.setattr(compact, "candidates", stall)
    monkeypatch.setattr(tighten, "trial", lambda *a: probe_clock(a[-1]) or [])
    prev = {}
    for _ in range(4):
        r = pipeline.run(plate, NestParams(2, time_limit=120), **prev)
        prev = dict(incumbent=r.placements, search=r.search)
    assert calls == [0, 0]


def test_dense_slanted_edges_match_unfiltered():
    from shapely import segmentize
    from shapely.affinity import translate

    a = compact._segments(Point(0, 0).buffer(4, quad_segs=50), 0)
    wedge = Polygon([(0, 0), (7, 10), (10, -6)])
    for y in (-2, 0, 1, 3, 5):
        b = compact._segments(translate(segmentize(wedge, .15), 9, y), 0)
        compare_contacts(a, b)
