import threading
from types import SimpleNamespace

import pytest
import shapely
from shapely.geometry import Point, Polygon, box

from orcanest import geometry as geo
from orcanest import nesting, pipeline, validator
from orcanest.nesting import NestParams, nest
from orcanest.project3mf import Bed, Placement
from conftest import star_points


def test_stars_interlock_beyond_convex_hull():
    star = Polygon(star_points())
    bed = box(0, 0, 160, 160)
    params = NestParams(max_count=60, spacing=2.0, margin=3.0, time_limit=5)
    res = nest(star, bed, params)
    rep = validator.check(star, res.placements, bed, 2.0, 3.0)
    assert rep.ok, rep.violations
    # the convex hull (pentagon) of this star cannot exceed this count on the same bed
    hull = nest(star.convex_hull, bed, NestParams(60, 2.0, 3.0, 4, 0)).placements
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


def test_stop_does_not_wait_for_the_solver(monkeypatch):
    seen, late, cancel = [], threading.Event(), threading.Event()
    nester = nesting.Nester(box(0, 0, 9, 9), box(0, 0, 99, 99), NestParams(), cancel=cancel, on_layout=seen.append)
    go_on = threading.Event()

    def optimize(instance, p):
        p.new_solution_callback(SimpleNamespace(solution=1))
        cancel.set()
        go_on.wait(5)       # no solution for a while, as in a hard case
        with pytest.raises(nesting._Stop):
            p.new_solution_callback(SimpleNamespace(solution=2))
        late.set()

    monkeypatch.setattr(nester, "ir", SimpleNamespace(OptimizeParameters=nester.ir.OptimizeParameters, optimize=optimize))
    with pytest.raises(nesting.Cancelled):
        nester._optimize(None, 60, lambda n: nester._improve([Placement(0, 0, 0)] * n, "test"))
    assert not go_on.is_set() and len(nester.best) == 1
    go_on.set()
    assert late.wait(5) and [len(s) for s in seen] == [1]


class SlowSolver:
    """Finds one part more with every question, ignores its time, and has a better layout after ``go_on``."""

    def __init__(self):
        self.go_on, self.runs, self.late = threading.Event(), [], []

    def __call__(self, instance, p):
        self.runs.append(threading.current_thread())
        p.new_solution_callback(SimpleNamespace(solution=len(self.runs)))
        self.go_on.wait(20)
        try:
            p.new_solution_callback(SimpleNamespace(solution=50))
        except nesting._Stop:
            self.late.append("ignored")

    def nester(self, monkeypatch, seconds=60., **kwargs):
        nester = nesting.Nester(box(0, 0, 9, 9), box(0, 0, 99, 99), NestParams(time_limit=seconds), **kwargs)
        monkeypatch.setattr(nester, "ir", SimpleNamespace(OptimizeParameters=nester.ir.OptimizeParameters, optimize=self))
        return nester

    @staticmethod
    def ask(nester):
        nester._optimize(None, .05, lambda n: nester._improve([Placement(0, 0, 0)] * n, "test"))


def test_a_question_that_ignores_its_time_is_given_up(monkeypatch):
    monkeypatch.setattr(nesting, "_PATIENCE", .1)
    slow = SlowSolver()
    nester = slow.nester(monkeypatch, give_up=True)
    started = nesting.time.time()
    slow.ask(nester)
    slow.ask(nester)
    assert nesting.time.time() - started < 2 and len(slow.runs) == 2 and all(run.is_alive() for run in slow.runs)
    slow.go_on.set()
    for run in slow.runs:
        run.join(5)
    assert slow.late == ["ignored"] * 2
    assert len(nester.best) == len(nester.checked) == 2 and [n for _, n in nester.history] == [1, 2]


def test_without_kept_parts_every_question_runs_out(monkeypatch):
    monkeypatch.setattr(nesting, "_PATIENCE", 0)
    slow = SlowSolver()
    nester = slow.nester(monkeypatch)
    threading.Timer(.6, slow.go_on.set).start()
    slow.ask(nester)
    assert len(nester.best) == 50 and not nester.left and not slow.late


def test_no_more_than_two_given_up_runs_are_left_when_a_question_starts(monkeypatch):
    monkeypatch.setattr(nesting, "_PATIENCE", 0)
    slow, cancel = SlowSolver(), threading.Event()
    nester = slow.nester(monkeypatch, give_up=True, cancel=cancel)
    for _ in range(3):
        slow.ask(nester)
    nester.deadline = nesting.time.time() + .3      # the time runs out while waiting
    slow.ask(nester)
    assert nester._remaining() < .05 and len(slow.runs) == 3
    assert nester.pull_together(1, nester.strips[0], 5) == [] and len(slow.runs) == 3
    nester.deadline += 60
    threading.Timer(.3, cancel.set).start()         # so does Stop end it
    started = nesting.time.time()
    with pytest.raises(nesting.Cancelled):
        slow.ask(nester)
    assert nesting.time.time() - started < 2 and len(slow.runs) == 3
    cancel.clear()
    threading.Timer(.3, slow.go_on.set).start()     # or one of them comes to its end
    slow.ask(nester)
    assert len(slow.runs) == 4 and len(slow.late) >= 1


def test_a_new_search_respects_the_shared_limit_of_native_runs(monkeypatch):
    monkeypatch.setattr(nesting, "_PATIENCE", 0)
    slow, cancel = SlowSolver(), threading.Event()
    first = slow.nester(monkeypatch, give_up=True, cancel=cancel)
    for _ in range(3):
        slow.ask(first)
    cancel.set()
    second = slow.nester(monkeypatch, give_up=True, cancel=threading.Event())
    second.deadline = nesting.time.time() + .2
    started = nesting.time.time()
    slow.ask(second)
    assert nesting.time.time() - started < 1 and len(slow.runs) == 3 and not second.best
    slow.go_on.set()
    for run in slow.runs:
        run.join(5)
    second.deadline = nesting.time.time() + 1
    slow.ask(second)
    assert len(slow.runs) == 4 and len(first.checked) == 3 and len(second.checked) == 50
    assert slow.late == ["ignored"] * 3


def test_solver_errors_reach_the_search(monkeypatch):
    nester = nesting.Nester(box(0, 0, 9, 9), box(0, 0, 99, 99), NestParams())

    def optimize(error, p):
        raise error

    monkeypatch.setattr(nester, "ir", SimpleNamespace(OptimizeParameters=nester.ir.OptimizeParameters, optimize=optimize))
    nester._optimize(RuntimeError("bad outline"), 1, None)      # this step is skipped
    assert "solver error: bad outline" in nester.log[-1]
    with pytest.raises(ValueError):
        nester._optimize(ValueError("a mistake of ours"), 1, None)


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
    kinds = [p.part for p in result.placements]
    assert kinds and kinds.count(1) == 2 * kinds.count(0)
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


def test_every_part_keeps_its_own_rotations():
    from orcanest.nesting import Choice, Nester
    bar, hook = box(-20, -4, 20, 4), Polygon([(0, 0), (30, 0), (30, 8), (8, 8), (8, 30), (0, 30)])
    bed = box(0, 0, 150, 150)
    params = NestParams(max_count=3, rotation_step=45, time_limit=3)
    solver = Nester([Choice((bar, hook), ((), (0, 180)))], bed, params, quantities=(1, 1))
    assert [way.name for way in solver.ways] == ["45deg · 0/180"]
    result = solver.run()
    assert validator.check((bar, hook), result.placements, bed, 2, 3).ok
    assert {round(p.angle, 6) for p in result.placements if p.part} <= {0, 180}
    assert {round(p.angle % 45, 6) for p in result.placements if not p.part} == {0}
    # With nothing left to vary, the time is not split between equal searches.
    solver = Nester([Choice((hook,), ((90, 270),))], bed, NestParams(max_count=9, time_limit=3))
    assert [way.name for way in solver.ways] == ["90/270"]
    assert {round(p.angle, 6) for p in solver.run().placements} <= {90, 270}


def test_layout_is_checked_with_the_outline_of_the_chosen_rotation():
    part = box(-5, -5, 5, 5)
    # Support to the right at 0 degrees, and also below at 90 degrees, in the frame of the part.
    outlines = {0: part.union(box(5, -1, 12, 1)), 90: part.union(box(5, -1, 12, 1)).union(box(-1, -9, 1, -5))}
    fp = geo.simplify_footprint(part, 1, clearance=1, angles=(0, 90), outlines=outlines)
    assert all(fp.solver.buffer(.01).contains(geo.reserved(o, 1)) for o in outlines.values())
    assert fp.at(0.0) is outlines[0] and fp.at(89.99999999) is outlines[90] and fp.at(359.9999999) is outlines[0]
    assert geo.simplify_footprint(part, 1).at(37) is part
    bed = box(0, 0, 100, 100)
    # The second part's extra support points to the right once it is turned by 90 degrees.
    for x, gap in ((40, 10), (31, 1)):
        layout = [Placement(90, 20, 20), Placement(0, x + 4, 20)]
        report = validator.check(fp, layout, bed, 2, 0)
        assert report.min_gap == gap and report.ok == (gap >= 2)
        assert validator.check(part, layout, bed, 2, 0).min_gap == gap + 4
    # Turned back, only the edge below the part counts.
    assert validator.check(fp, [Placement(0, 10, 6)], bed, 2, 0).min_edge == 1
    assert not validator.check(fp, [Placement(90, 10, 6), Placement(0, 60, 60)], bed, 2, 2).ok


def test_long_runs_leave_enough_memory(monkeypatch):
    nester = nesting.Nester(box(0, 0, 9, 9), box(0, 0, 99, 99), NestParams(time_limit=3600))
    limits = []
    monkeypatch.setattr(nester, "ir", SimpleNamespace(OptimizeParameters=nester.ir.OptimizeParameters,
                                                      optimize=lambda instance, p: limits.append(p.time_limit)))
    for free, budget in ((30e9, 1000), (3e9, 1000), (3e9, 40)):
        monkeypatch.setattr(nesting, "free_memory", lambda: free)
        nester._optimize(None, budget, None)
    assert limits == [1000, 150, 40]


def test_solver_threads_keep_the_language():
    from orcanest.i18n import chinese
    token = chinese.set(True)
    try:
        log = nest(box(0, 0, 10, 10), box(0, 0, 60, 60), NestParams(max_count=4, time_limit=2)).log
    finally:
        chinese.reset(token)
    assert any("当前最佳 4 件" in line for line in log) and not any("Best so far" in line for line in log)


def test_fewer_rotations_are_tried_where_support_differs_a_lot():
    from orcanest import pipeline
    from orcanest.nesting import Nester
    part = box(-5, -5, 5, 5)
    # Four arms in the frame of the part, each printed in one rotation only.
    arms = {0: box(5, -5, 25, 5), 90: box(-5, 5, 5, 15), 180: box(-25, -5, -5, 5), 270: box(-5, -15, 5, -5)}
    fp = geo.simplify_footprint(part, 1, clearance=.5, angles=(0, 90, 180, 270), outlines={a: part.union(o) for a, o in arms.items()})
    single, pair = fp.narrower = geo.narrower(fp, 1)
    assert single.angles in ((90,), (270,)) and pair.angles == (90, 270) and pair.clearance == .5
    assert single.solver.area < pair.solver.area < .6 * fp.solver.area
    choices = pipeline._choices([geo.simplify_footprint(part, 1), fp])
    assert [c.name for c in choices] == ["0/90/180/270", str(single.angles[0]), "90/270"]
    solver = Nester(choices, box(0, 0, 200, 200), NestParams(), quantities=(1, 1))
    assert [way.name for way in solver.ways] == [f"90deg · {single.angles[0]}", "90deg · 90/270", "90deg · 0/90/180/270"]
    # Asked again, all parts are turned by an angle that leaves every part its rotations.
    assert [way.turn for way in solver.ways] == [0, 180, 90]
    assert [way.name.split(" · ")[0] for way in solver.strips] == ["0/180"] * 3 + ["90deg"] * 3
    # The usual case: all directions need about the same space.
    even = {a: part.union(arms[0]).union(box(0, 5, 1 + a / 900, 6)) for a in arms}
    assert geo.narrower(geo.simplify_footprint(part, 1, angles=tuple(arms), outlines=even), 1) == ()
    assert geo.narrower(single, 1) == ()


def pretend(monkeypatch, nester, fits):
    """No solver: ``fits`` copies fit, however one asks. Every question takes all of its time. Returns the questions."""
    clock, asked = [nester.t0], []
    monkeypatch.setattr(nesting, "time", SimpleNamespace(time=lambda: clock[0]))

    def ask(where, n, seconds):
        asked.append((where, n, round(seconds, 1)))
        clock[0] += seconds
        if n <= fits and n > len(nester.best):
            nester._improve([Placement(0, 0, 0)] * n, where)
        return n <= fits

    monkeypatch.setattr(nester, "bed_fits", lambda n, way, seconds: ask("bed", n, seconds))
    monkeypatch.setattr(nester, "strip_fits", lambda n, axis, way, seconds: ask(f"{axis} {way.name}", n, seconds))
    monkeypatch.setattr(nester, "knapsack", lambda seconds, way: asked.append((way.name, 0, round(seconds, 1))))
    return asked


def test_search_starts_in_the_middle_and_then_asks_for_one_more(monkeypatch):
    part, bed = box(0, 0, 18, 18), box(0, 0, 200, 200)
    nester = nesting.Nester(part, bed, NestParams(max_count=1000, time_limit=60))
    asked = pretend(monkeypatch, nester, 80)
    assert nester.upper == 96 and len(nester.run().placements) == 80
    start = [n for where, n, _ in asked[:asked.index(("0/180", 0, .5))]]
    assert start == [52, 67, 77, 84, 80, 82, 81]
    assert [a[0] for a in asked if not a[1]] == ["0/180", "90deg", "free"]
    # Twice as long after every no, with strips from the second one on.
    assert asked[len(start) + 3:] == [("bed", 81, 1), ("bed", 81, 2), ("x 0/180", 81, 2), ("bed", 81, 4), ("y 0/180", 81, 4),
                                      ("bed", 81, 8), ("x 90deg", 81, 8), ("bed", 81, 16), ("y 90deg", 81, 8)]


def test_the_check_does_not_steer_the_search(monkeypatch):
    """It always rejects one part here. The same questions follow, and only what passed is shown."""
    questions, shown = [], []
    for check in (None, lambda placements: placements[:-1]):
        nester = nesting.Nester(box(0, 0, 18, 18), box(0, 0, 200, 200), NestParams(max_count=1000, time_limit=60),
                                on_layout=lambda placements: shown.append(len(placements)), check=check)
        questions.append(pretend(monkeypatch, nester, 80))
        res = nester.run()
    assert questions[0] == questions[1] and len(questions[0]) > 10
    assert (len(res.placements), res.solver_count) == (79, 80)
    half = len(shown) // 2
    assert shown[half:] == [n - 1 for n in shown[:half]] == [n for _, n in res.history]


def test_a_larger_layout_that_fails_the_check_does_not_replace_a_good_one():
    nester = nesting.Nester(box(0, 0, 9, 9), box(0, 0, 99, 99), NestParams(),
                            check=lambda placements: placements if len(placements) < 6 else placements[:3])
    layout = [Placement(0, 0, 0)] * 6
    nester._improve(layout[:5], "first")
    nester._improve(layout, "with conflicts")
    assert len(nester.checked) == 5 and nester.sets == 6 and [n for _, n in nester.history] == [5]


def test_many_parts_try_the_knapsack_early(monkeypatch):
    nester = nesting.Nester(box(0, 0, 18, 18), box(0, 0, 306, 306), NestParams(max_count=1000, time_limit=60))
    asked = pretend(monkeypatch, nester, 200)
    nester.run()
    assert [n for _, n, _ in asked[:3]] == [125, 0, 160] and asked[1][0] == "0/180"
    assert [a[0] for a in asked if not a[1]] == ["0/180", "90deg", "free"]


def test_knapsack_gets_the_time_that_it_needs():
    disc = Point(0, 0).buffer(7.5, quad_segs=16)
    def times(part, limit):
        nester = nesting.Nester(part, box(0, 0, 256, 256), NestParams(max_count=1000, time_limit=limit))
        nester.t0, nester.deadline = nesting.time.time(), nesting.time.time() + limit
        return [round(nester._filling_time(way), 1) for way in nester.fillings]
    # Measured: the first layout with 64 points comes after 2 s, after 6 s with four directions.
    half, quarter, free = times(disc, 120)
    assert 2.5 < half < 5 and 6 < quarter <= 10 and free == 0
    assert times(disc, 2) == [0, 0, 0]          # nothing would come of it
    assert times(box(0, 0, 18, 18), 120) == [.5, .8, 1]


def test_long_searches_keep_questions_short(monkeypatch):
    nester = nesting.Nester(box(0, 0, 18, 18), Polygon([(0, 0), (206, 0), (206, 100), (100, 206), (0, 206)]),
                            NestParams(max_count=1000, time_limit=600))
    asked = pretend(monkeypatch, nester, 50)
    nester.run()
    assert max(seconds for *_, seconds in asked) == nesting.LONGEST
    assert not any(where[0] in "xy" for where, *_ in asked)     # strips cannot be cut from this bed
    # A solver that gives up at once is not asked for ten minutes.
    nester = nesting.Nester(box(0, 0, 18, 18), box(0, 0, 206, 206), NestParams(max_count=1000, time_limit=600))
    monkeypatch.setattr(nesting, "time", SimpleNamespace(time=lambda: nester.t0))
    monkeypatch.setattr(nester, "_optimize", lambda *a: None)
    nester.run()
    assert len(nester.log) < 40


def test_repeated_question_gives_the_real_angles(monkeypatch):
    bed, obstacle = box(0, 0, 120, 75), box(50, 0, 60, 12)
    hook = Polygon([(3, 0), (33, 0), (33, 8), (11, 8), (11, 25), (3, 25)])
    for angles in ((), (0,), (90, 270), (0, 90, 180, 270)):
        nester = nesting.Nester([nesting.Choice((hook,), (angles,))], bed, NestParams(), [obstacle])
        way = nester.ways[0]
        assert way.turn == {(): 90, (0,): 0, (90, 270): 180}.get(angles, 90)
        for _ in range(4):
            nester.best = []
            assert nester.bed_fits(4, way, 3)
            assert {round(p.angle) % 360 for p in nester.best} <= set(angles or (0, 90, 180, 270))
            report = validator.check(hook, nester.best, bed, 2, 3, [obstacle])
            assert report.ok and report.count == 4, report.violations


def test_no_question_is_asked_twice(monkeypatch):
    part, seen = box(0, 0, 60, 10), []
    for angles in ((), (0,), (90, 270)):
        nester = nesting.Nester([nesting.Choice((part,), (angles,))], box(0, 0, 100, 100), NestParams())
        monkeypatch.setattr(nester, "_builder", lambda *a, turn, more: seen.append((turn, round(more, 6))))
        monkeypatch.setattr(nester, "_optimize", lambda *a: None)
        seen.clear()
        for _ in range(9):
            nester.bed_fits(4, nester.ways[0], 1)
        assert len(set(seen)) == 9 and max(more for _, more in seen) < .001
        # With more time the solver gets further on the same way.
        nester.bed_fits(4, nester.ways[0], 2)
        assert seen[-1][1] == 0


def test_parts_that_lie_askew_are_put_upright():
    askew, bed = geo.place(ANGLE, 17, 0, 0), box(0, 0, 160, 160)
    solver = nesting.Nester((askew, ANGLE), bed, NestParams(time_limit=3), quantities=(2, 1))
    assert [angle % 180 for angle in solver.upright] == pytest.approx([163, 0])
    result = solver.run()
    assert {round((p.angle + (0 if p.part else 17)) % 90, 6) % 90 for p in result.placements} == {0}
    assert validator.check((askew, ANGLE), result.placements, bed, 2, 3).ok
    # Not where the user or the supports allow certain rotations only.
    assert nesting.Nester(askew, bed, NestParams(rotation_step=90)).upright == [0]
    assert nesting.Nester([nesting.Choice((askew,), ((0, 90),))], bed, NestParams()).upright == [0]


def test_round_bed():
    bed = shapely.Point(100, 100).buffer(100)
    res = nest(ANGLE, bed, NestParams(time_limit=4))
    assert validator.check(ANGLE, res.placements, bed, 2, 3).ok
    assert len(res.placements) >= 27


ANGLE = Polygon([(0, 0), (40, 0), (40, 10), (10, 10), (10, 30), (0, 30)])


def solve(part, bed, params, obstacles=(), clearance=0.0, **kwargs):
    """Run the whole job. Returns the result, the outlines as placed, and what was logged."""
    fp = geo.simplify_footprint(part, part.area, clearance=clearance)
    job = pipeline.Job(None, ("1",), (1,), (fp,), Bed(bed), list(obstacles), list(obstacles), (0.0,) * len(obstacles))
    log = []
    res = pipeline.run(job, params, on_log=kwargs.pop("on_log", log.append), **kwargs)
    assert res.report.ok, res.report.violations
    return res, [geo.place(part, p.angle, p.x, p.y) for p in res.placements], log


def middle(shapes):
    x0, y0, x1, y1 = shapely.union_all(shapes).bounds
    return (x0 + x1) / 2, (y0 + y1) / 2


def test_limited_quantity_is_pulled_together_in_the_middle():
    res, shapes, log = solve(ANGLE, box(0, 0, 300, 200), NestParams(max_count=6, time_limit=4), clearance=1.5)
    x0, y0, x1, y1 = shapely.union_all(shapes).bounds
    assert res.count == 6 and middle(shapes) == pytest.approx((150, 100), abs=.1)
    # The group has the proportions of the bed, and a third of its size.
    assert x1 - x0 < 110 and y1 - y0 < 75 and res.report.min_gap >= 2
    assert sum("Pulling" in line for line in log) == 2


def test_full_plate_is_centred_without_another_search():
    block = box(0, 0, 90, 80)
    res, shapes, log = solve(block, Polygon([(0, 0), (120, 0), (150, 30), (150, 120), (0, 120)]), NestParams(max_count=9, time_limit=1))
    assert res.count == 1 and middle(shapes) == pytest.approx((75, 60))
    assert not any("Pulling" in line for line in log)


def test_convex_hulls_stay_out_of_the_clumping_area():
    """Orca refuses them there, while other excluded areas are for the parts themselves."""
    zone, bed = box(60, 80, 100, 100), box(0, 0, 160, 100)
    near = [Placement(0, 48, 68), Placement(90, 145, 50)]       # one leg on each side of its corner, and one far away
    fp = geo.simplify_footprint(ANGLE, ANGLE.area, angles=(0, 90), outlines={a: ANGLE.buffer(1) for a in (0, 90)})
    assert validator.check(fp, near, bed, 0, 1, [zone]).ok
    report = validator.check(fp, near, bed, 0, 1, [zone], hull_free=zone)
    assert [(v.kind, v.items) for v in report.violations] == [("hull", (0,))]
    assert validator.legalize(fp, near, bed, 0, 1, [zone], hull_free=zone)[0] == near[1:]
    shapes = [geo.place(ANGLE, p.angle, p.x, p.y) for p in near]
    marks, count, _ = pipeline._conflict_marks(shapes, [0, 0], Bed(bed, [zone], hull_free=zone), [zone], 0, 1)
    assert count == 1 and "<path" in marks
    assert pipeline._conflict_marks(shapes, [0, 0], Bed(bed, [zone]), [zone], 0, 1)[1] == 0


def test_group_moves_only_as_far_as_the_obstacles_allow():
    tower = box(80, 80, 120, 120)
    res, shapes, _ = solve(ANGLE, box(0, 0, 200, 200), NestParams(max_count=4, spacing=2, margin=3, time_limit=3), [tower])
    gap = shapely.union_all(shapes).distance(tower)
    assert 2 <= gap < 4     # as near to the middle as it gets
    # Two rooms with a wall between them. No place for both parts in one piece, so they stay where they are.
    wall = box(45, 0, 55, 40)
    res, shapes, _ = solve(box(0, 0, 30, 30), box(0, 0, 100, 40), NestParams(max_count=2, spacing=2, margin=3, time_limit=3), [wall])
    left, right = sorted(shapes, key=lambda s: s.centroid.x)
    assert left.distance(wall) >= 2 and left.bounds[2] < 45 and right.bounds[0] > 55


def test_stop_while_pulling_together_keeps_the_layout():
    cancel = threading.Event()
    log = []

    def note(line):
        log.append(line)
        if "Pulling" in line:
            cancel.set()

    res, shapes, _ = solve(ANGLE, box(0, 0, 200, 200), NestParams(max_count=5, time_limit=60), cancel=cancel, on_log=note)
    assert res.count == 5 and middle(shapes) == pytest.approx((100, 100), abs=.1) and res.elapsed < 10
