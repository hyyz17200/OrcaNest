"""The count search finishes before any margin probe. All replacements are whole layouts."""

import threading
from types import SimpleNamespace
from dataclasses import replace

import pytest
from shapely.geometry import Point, Polygon, box

from orcanest import geometry, outcome, pipeline, tighten
from orcanest.nesting import SAFETY, Nester, NestParams
from orcanest.project3mf import Bed, Placement
from orcanest.session import parse_params
from test_continuation import Plate, job
from test_plugin import plugin_mod  # noqa: F401
from test_plugin_supports import orca  # noqa: F401


@pytest.fixture
def probe_clock(monkeypatch):
    """Consume simulated time even when a test replaces the whole native trial."""
    from orcanest import nesting
    now = 1000.

    def advance(seconds):
        nonlocal now
        now += seconds

    clock = SimpleNamespace(time=lambda: now, perf_counter=lambda: now)
    for module in (nesting, pipeline, tighten):
        monkeypatch.setattr(module, "time", clock)
    return advance


def pair(x, y=50):
    return [Placement(0, x, y), Placement(0, 100-x, y)]


def test_limit_is_explicit_even_at_host_capacity():
    assert not parse_params({}).explicit_limit
    assert not parse_params({"max_count": ""}).explicit_limit
    assert parse_params({"max_count": 1000}).explicit_limit


@pytest.mark.parametrize("reason", ["empty", "short", "keep", "stop", "expired", "lost"])
def test_no_probe_without_natural_checked_target(monkeypatch, reason):
    prepared = job()
    params = NestParams(2, time_limit=1, explicit_limit=reason != "empty")
    cancel = threading.Event()
    if reason == "keep":
        prepared.kept = 2
    if reason == "short":
        params.max_count = 3
    if reason == "stop":
        cancel.set()
    seen = []

    def search(self):
        if reason == "expired":
            self.checked = pair(20)
            self.deadline = 0
        if reason == "lost":
            self.checked = [Placement(0, 10, 10)] * 2

    monkeypatch.setattr(Nester, "_search", search)
    monkeypatch.setattr(Nester, "_prefer_improvement", lambda self: None)
    monkeypatch.setattr(Nester, "pull_together", lambda *a: [])
    if reason in ("lost", "expired"):
        prepared.project = None
    result = pipeline.run(prepared, params, cancel=cancel, on_margin=lambda *a: seen.append(a),
                          incumbent=pair(20) if reason == "keep" else None)
    assert not seen and "tighten" not in result.search
    if reason == "lost":
        assert result.count == 1


def test_normal_search_and_pull_precede_probe_with_full_budget(monkeypatch):
    events = []

    def search(self):
        events.append(("count", self.deadline-self.t0))
        self._improve(pair(20), "test")

    def pull(self, *args):
        events.append("pull")
        return pair(30)

    def trial(solver, job, target, attempt, seconds):
        solver.deadline = 0
        events.append(("trial", target, seconds))
        assert not solver.cancel.is_set()
        return []

    monkeypatch.setattr(Nester, "_search", search)
    monkeypatch.setattr(Nester, "pull_together", pull)
    monkeypatch.setattr(tighten, "trial", trial)
    result = pipeline.run(replace(job(), project=None), NestParams(2, time_limit=12), on_phase=events.append)
    assert events[:3] == [("count", 12), "pull", "pull"]
    assert result.search["tighten"]["start"] == 26
    assert events[3][0] == "trial" and 26 < events[3][1] <= 27 and events[3][2] <= 2
    assert result.report.min_edge == 41 and result.count == 2


@pytest.mark.parametrize("end", ["stop", "timeout", "error", "invalid"])
def test_full_plate_stop_resume_and_exact_rollback(monkeypatch, end, probe_clock):
    # Isolate global trial rollback. The local pass alone can reach 41 here.
    monkeypatch.setattr(tighten.compact, "candidates", lambda *args: ())
    plate = Plate(((20, 50), (80, 50)))
    prepared = job(plate)
    params = NestParams(2, time_limit=5)
    calls, shown = [], []

    def probe(solver, job, target, attempt, seconds):
        probe_clock(.5)
        calls.append(target)
        if len(calls) == 1:
            return pair(37)
        if end == "stop":
            solver.cancel.set()
        if end == "timeout":
            solver.deadline = 0
        if end == "error":
            raise RuntimeError("native failure")
        return pair(49) if end == "invalid" else pair(44)

    monkeypatch.setattr(tighten, "trial", probe)
    monkeypatch.setattr(Nester, "_search", lambda self: pytest.fail("already full"))
    first = pipeline.run(prepared, params, on_margin=lambda p, a, b: shown.append((a, b)))
    assert first.report.min_edge == 33 and first.placements == pair(37)
    assert calls[1] > 33 and shown[-1] == (16, 33)
    assert plate.objects["a"].items[0].transform[0, 3] == 20
    assert params.margin == 3 and first.search["asked"] == {}
    before = first.search["tighten"].copy()
    resumed = []
    monkeypatch.setattr(tighten, "trial", lambda s, j, m, *args: resumed.append(m) or probe_clock(1) or [])
    second = pipeline.run(prepared, params, incumbent=first.placements, search=first.search)
    assert resumed[0] + SAFETY > 33 and second.placements == first.placements
    assert first.search["tighten"] == before


def test_band_uses_peak_and_original_floor():
    best = tighten.Score(20, 900, 3)
    closer = tighten.Score(19.93, 800, 2)
    assert closer.better(best, 20, 18)
    assert not closer.better(best, 20, 20)
    assert not tighten.Score(19.85, 700, 1).better(closer, 20, 18)
    assert tighten.Score(20.2, 1200, 5).better(best, 20, 18)


@pytest.mark.parametrize("plate", [Point(50, 50).buffer(50),
                                   Polygon([(0, 0), (100, 0), (100, 75), (75, 100), (0, 100)])])
def test_true_edge_support_reserve_and_nozzle_reach(plate):
    model = box(-2, -2, 2, 2)
    support = box(-5, -3, 3, 3)
    fp = geometry.simplify_footprint(model, model.area, clearance=1, angles=(0,), outlines={0: support})
    reach = plate.intersection(box(18, 0, 100, 100))
    prepared = pipeline.Job(None, ("a",), (1,), (fp,), Bed(reach, plate=plate))
    poses, params = [Placement(0, 30, 50)], NestParams(1)
    report = outcome.checked_report(prepared, params, poses)
    assert report.min_edge == pytest.approx(6)
    score = tighten.measure(prepared, poses, report)
    assert score.edge == pytest.approx(geometry.place(support, 0, 30, 50).distance(plate.exterior)-1)
    assert score.edge > 20
    untightened = pipeline.run(prepared, replace(params, explicit_limit=False), incumbent=poses)
    assert untightened.report.min_edge == pytest.approx(6)
    assert untightened.outer_edge == pytest.approx(score.edge)
    result = pipeline.run(prepared, replace(params, time_limit=1), incumbent=poses)
    assert result.count == 1 and outcome.verified(prepared, params, result.placements)
    assert result.search["tighten"]["edge"] > score.edge
    assert result.outer_edge == pytest.approx(result.search["tighten"]["edge"])


def test_kit_never_rebalances_or_ignores_obstacles(monkeypatch, probe_clock):
    obstacle = box(45, 40, 55, 60)
    bed = Bed(box(0, 0, 100, 100), prime_tower=obstacle)
    fp = job().footprint
    prepared = pipeline.Job(None, ("a", "b"), (1, 2), (fp, fp), bed, [obstacle], [obstacle], (0.,))
    seed = [Placement(0, 15, 50), Placement(0, 70, 50, 1), Placement(0, 85, 50, 1)]
    bad = [Placement(0, 30, 50), Placement(0, 50, 50, 1), Placement(0, 70, 50, 1)]
    wrong = [Placement(0, 30, 35), Placement(0, 50, 35), Placement(0, 70, 35)]
    monkeypatch.setattr(pipeline, "_middle", lambda *args: None)
    monkeypatch.setattr(tighten, "trial", lambda s, j, m, i, t: probe_clock(20) or (bad if i % 2 else wrong))
    result = pipeline.run(prepared, NestParams(1), incumbent=seed)
    assert result.placements == seed and result.sets == 1
    assert result.search["tighten"]["attempt"] >= 2


def test_session_full_plate_progress_continue_and_apply(plugin_mod):
    from test_plugin import opened, wait_closed

    cap, win, reg = opened(plugin_mod)
    session = cap.active.session
    session.join()
    send = win.kw["on_message"]
    request = dict(recipe={"42": 1}, params={"max_count": 1, "time_limit": 1})
    for step in range(2):
        send(dict(type="start", run=step, **request))
        session.join()
        final = [m for m in win.posted if m["type"] == "result"][-1]
        progress = [m for m in win.posted if m["type"] == "progress"][-1]
        assert final["margin_change"] == progress["margin_change"] == [95 if not step else 123, 123]
        if not step:
            gain_at = progress["margin_at"]
            assert 0 <= gain_at <= progress["elapsed"]
        else:
            assert progress["margin_at"] == gain_at
        assert final["min_edge"] == 123 and final["poses"] == [[128, 128, 0, 0]]
        assert not reg["history"] and reg["items"][0]["offset"] == [100, 100, 5]
    send(dict(type="apply", run=1, **request))
    wait_closed(cap)
    assert reg["items"][0]["offset"][:2] == [128, 128]


def test_native_feasibility_improves_full_plate_without_moving_fixture():
    prepared = job(Plate(((20, 50), (80, 50))))
    params = NestParams(2, time_limit=1, rotation_step=90)
    result = pipeline.run(prepared, params)
    assert result.report.min_edge > 16 and result.count == 2
    assert result.search["tighten"]["start"] == 16
    assert outcome.verified(prepared, params, result.placements)
    assert prepared.project.objects["a"].items[0].transform[0, 3] == 20


def test_native_support_continuation_preserves_best_and_cached_angles(orca, monkeypatch):
    from orcanest import tighten as live
    from test_plugin_supports import apart, close, opened, request, start

    # The fake host loads a fresh plugin module. Exercise native probes for this test.
    monkeypatch.setattr(live, "trial", tighten.trial)
    orca[1]["painted"] = True
    cap, win, reg = opened(orca)
    session = cap.active.session
    session.join()
    try:
        assert start(cap, win, **request())
        first = session.result
        assert first.count == 6 and first.search["tighten"]["attempt"] > 0
        assert apart(session, 1, {"square": 90})
        assert not start(cap, win, **request(time_limit=1))
        second = session.result
        assert second.count == 6 and second.report.min_edge >= first.report.min_edge
        assert second.search["tighten"]["start"] == first.report.min_edge
        assert apart(session, 1, {"square": 90})
        assert session.debug_runs[-1]["counts"]["support_cache_hits"] == 4
        assert len(reg["slicer"].runs) == 1 and not reg["history"]
    finally:
        close(cap, win)


@pytest.mark.parametrize("ys", [(30,), (10, 25, 40)])
def test_actual_centering_cannot_move_full_bars_at_unchanged_margin(ys):
    class Bars(Plate):
        def _mesh(self, *args):
            vertices, triangles = super()._mesh(*args)
            vertices[:, :2] *= [90 / 8, 10 / 8]
            return vertices, triangles

    prepared = job(Bars([(50, y) for y in ys]))
    params = NestParams(len(ys), 2, 3, 1, 360)
    original = outcome.assess(prepared, params).placements
    assert pipeline._middle(prepared, params, original)[1] != original
    result = pipeline.run(prepared, params)
    assert result.source == "current" and result.report.min_edge == 5
    assert result.placements == original


def test_original_threshold_holds_for_trial_reuse_and_later_compact_ties(monkeypatch, probe_clock):
    prepared = job(Plate(((20, 50), (80, 50))))
    params = NestParams(2)
    monkeypatch.setattr(pipeline, "_middle", lambda *args: None)
    # On this plate the original margin is 16. A smaller bounding box alone
    # must not replace it, even after a real but small improvement to 16.15.
    def candidate(x, width):
        return [Placement(0, x, 50), Placement(0, x + width, 50)]
    borderline = candidate(20.1, 12)
    better = candidate(20.15, 30)
    trials = iter([borderline, better, borderline])
    monkeypatch.setattr(tighten, "trial", lambda *args: probe_clock(20) or next(trials, []))
    shown = []
    result = pipeline.run(prepared, params, incumbent=borderline, search={"tighten": {"peak": 99}},
                          on_margin=lambda poses, *args: shown.append(poses))
    assert shown == [pair(20), better] and result.placements == better
    assert result.search["tighten"]["peak"] == pytest.approx(16.15)


def test_discard_reuses_only_compatible_verified_full_layout(plugin_mod, monkeypatch):
    from test_plugin import opened, wait_closed
    from orcanest import pipeline as live

    cap, win, reg = opened(plugin_mod)
    session = cap.active.session
    session.join()
    send = win.kw["on_message"]
    req = dict(recipe={"42": 1}, params={"max_count": 1, "time_limit": 1})
    try:
        send(dict(type="start", run=0, **req))
        session.join()
        assert session.result.report.min_edge == 123
        send(dict(type="discard", run=0))
        session.discard()
        assert not session.search
        monkeypatch.setattr(live, "_middle", lambda *args: None)
        req["params"]["time_limit"] = 2
        send(dict(type="start", run=1, **req))
        session.join()
        assert session.result.source == "previous" and session.result.report.min_edge == 123
        assert session.result.search["tighten"]["start"] == 123
        send(dict(type="discard", run=1))
        req["params"]["spacing"] = 3
        send(dict(type="start", run=2, **req))
        session.join()
        assert session.result.source == "current" and session.result.report.min_edge == 95
        assert not reg["history"]
    finally:
        win.close()
        wait_closed(cap)


def test_equal_count_invalid_incumbent_is_not_trusted(monkeypatch, probe_clock):
    monkeypatch.setattr(tighten.compact, "candidates", lambda *args: ())
    prepared = job(Plate(((20, 50), (80, 50))))
    monkeypatch.setattr(tighten, "trial", lambda *args: probe_clock(20) or [])
    for poses in [pair(49), [Placement(45, 35, 50), Placement(0, 65, 50)]]:
        result = pipeline.run(prepared, NestParams(2, rotation_step=90), incumbent=poses,
                              search={"tighten": {"edge": 40, "peak": 40}})
        assert result.placements == pair(20) and result.source == "current"
        assert result.search["tighten"]["start"] == 16


def test_locked_search_uses_full_budget_and_resumes_variations(monkeypatch, probe_clock):
    prepared = job(Plate(((20, 50), (80, 50))))
    params = NestParams(2, rotation_step=360, time_limit=61)
    queries = []

    def probe(solver, job, target, attempt, seconds):
        assert solver.params == params and 0 < seconds <= solver._remaining()
        queries.append((attempt, target, seconds, getattr(solver, "_variant", 0)))
        probe_clock(seconds)
        return []

    monkeypatch.setattr(tighten, "trial", probe)
    result = pipeline.run(prepared, params)
    first = result.search["tighten"].copy()
    cut = len(queries)
    assert first["variant"] > 3 and sum(q[2] for q in queries) == 61
    assert {2., 4., 8.} <= {q[2] for q in queries}
    result = pipeline.run(prepared, params, search=result.search, incumbent=result.placements)
    assert queries[cut][3] == first["variant"] + 1
    assert [q[0] for q in queries] == list(range(len(queries)))
    assert len(set(q[1] for q in queries)) == len(queries)
    assert sum(q[2] for q in queries) == 122 and result.placements == pair(45)
    assert result.search["tighten"]["pushes"] == 1
    assert params.margin == 3 and params.spacing == 2


@pytest.mark.parametrize("step,proved", [(360, True), (90, False), (0, False)])
def test_centered_single_requires_proof_for_every_rotation(monkeypatch, probe_clock, step, proved):
    shape = box(-40, -5, 40, 5)
    fp = geometry.simplify_footprint(shape, shape.area, clearance=1)
    prepared = pipeline.Job(None, ("a",), (1,), (fp,), Bed(box(0, 0, 100, 150)))
    seed = [Placement(0, 50, 75)]
    def probe(solver, job, target, attempt, seconds):
        probe_clock(seconds)
        return []
    monkeypatch.setattr(tighten, "trial", probe)
    result = pipeline.run(prepared, NestParams(1, rotation_step=step, time_limit=40), incumbent=seed)
    assert result.report.min_edge == 9
    assert result.elapsed == (0 if proved else 40)


def test_skirt_margin_and_exception_summary(plugin_mod, monkeypatch):
    from test_plugin import opened, wait_closed
    from orcanest import tighten as live

    plugin_mod[1]["settings"] = dict(skirt_loops="2", skirt_distance="3", skirt_height="1",
                                     initial_layer_line_width="0.5")
    cap, win, reg = opened(plugin_mod)
    session = cap.active.session
    session.join()
    seen = []
    def probe(solver, job, target, attempt, seconds):
        seen.append((solver.params.margin, target))
        raise RuntimeError("trial failure")
    monkeypatch.setattr(live, "trial", probe)
    try:
        win.kw["on_message"](dict(type="start", recipe={"42": 1}, params={"max_count": 2, "margin": 2}))
        session.join()
        assert seen and seen[0][0] == 4 and seen[0][1] > 4
        assert session.result.params.margin == 4 and session.request[1]["margin"] == 2
        assert session.result.count == 2 and session.result.report.min_edge >= 4 and session.can_apply
        logs = [m["line"] for m in win.posted if m["type"] == "log" and "耗时 ·" in m["line"]]
        assert len(logs) == 1 and "边距优化出错" in logs[0]
    finally:
        win.close()
        wait_closed(cap)


def test_trial_cannot_bypass_host_write_preflight(monkeypatch, probe_clock):
    prepared = job(Plate(((20, 50), (80, 50))))
    def reject(oid, poses, keep):
        if poses[0].x > 25:
            raise ValueError("cannot write")
    monkeypatch.setattr(prepared.project, "_plan_object", reject, raising=False)
    monkeypatch.setattr(tighten, "trial", lambda *args: probe_clock(20) or pair(35))
    result = pipeline.run(prepared, NestParams(2))
    assert result.placements == pair(20) and result.source == "current"


def test_tighter_layout_must_still_clear_hull_exclusion(monkeypatch, probe_clock):
    corner = Polygon([(0, 0), (30, 0), (30, 5), (5, 5), (5, 30), (0, 30)])
    zone = box(42, 42, 44, 44)
    bed = Bed(box(0, 0, 100, 100), [zone], hull_free=zone)
    fp = geometry.simplify_footprint(corner, corner.area)
    prepared = pipeline.Job(None, ("a",), (1,), (fp,), bed, [zone], [zone], (0.,))
    original, closer = [Placement(0, 10, 10)], [Placement(0, 35, 35)]
    monkeypatch.setattr(pipeline, "_middle", lambda *args: None)
    monkeypatch.setattr(tighten, "trial", lambda *args: probe_clock(20) or closer)
    assert outcome.verified(replace(prepared, bed=replace(bed, hull_free=None)), NestParams(1), closer)
    result = pipeline.run(prepared, NestParams(1), incumbent=original)
    assert result.placements == original and result.report.ok


def test_early_stop_on_continue_logs_only_current_edge(plugin_mod, monkeypatch):
    from orcanest.nesting import Nester as LiveNester
    from test_plugin import opened, wait_closed

    cap, win, reg = opened(plugin_mod)
    session = cap.active.session
    session.join()
    request = dict(type="start", recipe={"42": 1}, params={"max_count": 1, "time_limit": 2})
    try:
        win.kw["on_message"](request)
        session.join()
        first = session.result
        prior = first.search["tighten"]
        assert (prior["start"], prior["edge"]) == (95, 123)
        prior["peak"] = 123.05
        run = LiveNester.run

        def stop_after_count(solver):
            result = run(solver)
            solver.cancel.set()
            return result

        monkeypatch.setattr(LiveNester, "run", stop_after_count)
        win.posted.clear()
        win.kw["on_message"](request)
        session.join()
        assert session.result.placements == first.placements and session.can_apply
        assert session.result.search["tighten"] == dict(prior, start=123)
        assert prior["start"] == 95 and not reg["history"]
        summary = [m["line"] for m in win.posted if m["type"] == "log"][-1]
        assert "已停止" in summary and "最小边距 123.00 mm" in summary and "→" not in summary
        assert next(m for m in win.posted if m["type"] == "result")["margin_change"] == [123, 123]
    finally:
        win.close()
        wait_closed(cap)


def test_host_capacity_is_not_the_requested_limit(plugin_mod, monkeypatch):
    from test_plugin import opened, wait_closed

    cap, win, reg = opened(plugin_mod)
    session = cap.active.session
    session.join()
    monkeypatch.setattr(session.project, "capacity", lambda oid, keep: 1)
    try:
        win.kw["on_message"](dict(type="start", recipe={"42": 1}, params={"max_count": 2, "time_limit": 2}))
        session.join()
        result = session.result
        assert result.count == result.params.max_count == 1 and not result.params.explicit_limit
        assert "tighten" not in result.search and result.source == "current"
        assert any(m.get("phase") == "finish" for m in win.posted)
        assert not any(m.get("margin_change") for m in win.posted)
    finally:
        win.close()
        wait_closed(cap)


def test_locked_probes_change_the_native_problem_without_relaxing_rules(monkeypatch, probe_clock):
    prepared = job(Plate(((20, 50), (80, 50))))
    params = NestParams(2, rotation_step=360, time_limit=120)
    calls = []

    def build(self, objective, shape, way, copies, *, turn, more):
        assert copies == 2 and self.params.spacing == 2 and self.params.margin >= params.margin
        assert turn in (0, 90, 180, 270) and way.rotations == [(0., 0., False)]
        calls.append((str(objective), self.params.margin, more))

    monkeypatch.setattr(Nester, "_builder", build)
    monkeypatch.setattr(Nester, "_optimize", lambda s, i, budget, cb: probe_clock(budget))
    result = pipeline.run(prepared, params)
    assert result.elapsed == 120 and params.spacing == 2
    assert len(set(calls)) == len(calls)
    assert len({q[0] for q in calls}) == 2
    assert min(q[2] for q in calls) == 0 and max(q[2] for q in calls) > .04


def test_support_bound_accounts_for_all_allowed_outlines():
    small, large = box(-5, -5, 5, 5), box(-40, -5, 40, 5)
    fp = geometry.simplify_footprint(small, small.area, clearance=2, angles=(0, 90),
                                     outlines={0: large, 90: small})
    prepared = pipeline.Job(None, ("a",), (1,), (fp,), Bed(Point(50, 50).buffer(50)))
    assert tighten.edge_limit(prepared, NestParams(1)) == 43


def test_cancel_long_margin_trial_ignores_late_callback(monkeypatch):
    from orcanest import nesting
    from test_nesting import SlowSolver

    slow = SlowSolver()
    solver = slow.nester(monkeypatch)
    solver._margin_probe = solver._probing = True
    result = []
    def optimize():
        with pytest.raises(nesting.Cancelled):
            solver._optimize(None, 8, lambda n: result.append(n))
    worker = threading.Thread(target=optimize)
    try:
        worker.start()
        for _ in range(200):
            if result:
                break
            threading.Event().wait(.005)
        assert result == [1]
        solver.cancel.set()
        worker.join(.1)
        assert not worker.is_alive() and slow.runs[0].is_alive()
    finally:
        slow.go_on.set()
        for t in slow.runs:
            t.join(2)
    assert result == [1] and slow.late == ["ignored"]


def test_locked_search_rotates_the_frame_and_restores_real_positions():
    shape = Polygon([(0, 0), (24, 0), (24, 6), (6, 6), (6, 24), (0, 24)])
    fp = geometry.simplify_footprint(shape, shape.area)
    obstacle = box(240, 15, 270, 55)
    bed = Bed(box(200, -20, 320, 90))
    prepared = pipeline.Job(None, ("a",), (1,), (fp,), bed, [obstacle], [obstacle], (0.,))
    params = NestParams(3, rotation_step=360, time_limit=8)
    solver = Nester(pipeline._choices(prepared.footprints), bed.shape, params, [obstacle])
    for variant in range(1, 5):
        solver._variant = variant
        poses = tighten.trial(solver, prepared, 6., variant, 1.)
        assert len(poses) == 3 and all(p.angle == 0 for p in poses)
        assert outcome.verified(prepared, params, poses)
        assert solver.obstacles == [obstacle] and solver.bed == bed.shape


def bar(x):
    shape = box(-120, -5, 120, 5)
    fp = geometry.simplify_footprint(shape, shape.area)
    return pipeline.Job(None, ("a",), (1,), (fp,), Bed(box(0, 0, 256, 256))), [Placement(0, x, 60)]


@pytest.mark.parametrize("x,original,seconds", [
    (128.05, True, 0),      # at most 0.05 mm more, which may never replace the user's plate
    (128.2, True, 20),      # 0.2 mm more would replace it
    (128.05, False, 20),    # the threshold is only for the user's plate
])
def test_original_plate_ends_only_when_its_threshold_is_out_of_reach(monkeypatch, probe_clock, x, original, seconds):
    prepared, seed = bar(x)
    if original:
        monkeypatch.setattr(outcome, "assess", lambda *args: outcome.Baseline(1, 1, True, placements=seed))
    monkeypatch.setattr(pipeline, "_middle", lambda *args: None)
    monkeypatch.setattr(tighten, "trial", lambda s, j, m, i, budget: probe_clock(budget) or [])
    result = pipeline.run(prepared, NestParams(1, rotation_step=360, time_limit=20), incumbent=seed)
    assert result.source == ("current" if original else "previous")
    assert result.elapsed == seconds and result.placements == seed


def test_probes_at_the_bound_still_differ_in_their_gap(monkeypatch, probe_clock):
    prepared, seed = bar(128.01)
    calls = []
    monkeypatch.setattr(pipeline, "_middle", lambda *args: None)
    monkeypatch.setattr(Nester, "_builder", lambda self, *args, turn, more: calls.append((self.params.margin, more)))
    monkeypatch.setattr(Nester, "_optimize", lambda self, i, budget, cb: probe_clock(budget))
    pipeline.run(prepared, NestParams(1, rotation_step=360, time_limit=120), incumbent=seed)
    gaps = [more for margin, more in calls if margin == pytest.approx(8)]
    assert len(gaps) > 5 and len(set(gaps)) == len(gaps) and max(gaps) < .06


def test_continue_remembers_that_the_short_sequence_has_ended(monkeypatch, probe_clock):
    prepared = job(Plate(((20, 50), (80, 50))))
    variants = []

    def probe(solver, job, target, attempt, seconds):
        variants.append(getattr(solver, "_variant", 0))
        probe_clock(seconds)
        return []

    monkeypatch.setattr(tighten, "trial", probe)
    pipeline.run(prepared, NestParams(2, rotation_step=360, time_limit=60))
    short = variants.count(0)
    variants.clear()
    # Each short question takes 2 s, so this round ends together with them.
    params = NestParams(2, rotation_step=360, time_limit=2 * short)
    first = pipeline.run(prepared, params)
    assert variants == [0] * short
    pipeline.run(prepared, params, incumbent=first.placements, search=first.search)
    assert variants[short] == 1


def test_long_probes_never_give_back_margin_for_a_smaller_box(monkeypatch, probe_clock):
    prepared = job(Plate(((20, 50), (80, 50))))
    best = [Placement(0, 21, 50), Placement(0, 51, 50)]
    compact = [Placement(0, 20.95, 50), Placement(0, 32.95, 50)]
    variants = []

    def probe(solver, job, target, attempt, seconds):
        variants.append(getattr(solver, "_variant", 0))
        probe_clock(seconds)
        return compact if variants[-1] else best

    monkeypatch.setattr(pipeline, "_middle", lambda *args: None)
    monkeypatch.setattr(tighten, "trial", probe)
    result = pipeline.run(prepared, NestParams(2, rotation_step=360, time_limit=60))
    assert variants[0] == 0 and variants[-1] > 0
    assert result.placements == best and result.report.min_edge == 17


@pytest.fixture
def busy_slot(monkeypatch):
    from orcanest import nesting
    slots = threading.BoundedSemaphore(1)
    slots.acquire()
    monkeypatch.setattr(nesting, "_SOLVER_SLOTS", slots)
    return slots


def test_waiting_for_a_slot_does_not_spend_the_margin_budget(monkeypatch, busy_slot):
    prepared, left, events = job(Plate(((20, 50), (80, 50)))), [], []

    def probe(solver, job, target, attempt, seconds):
        left.append(solver._remaining())
        solver.cancel.set()
        return []

    monkeypatch.setattr(tighten, "trial", probe)
    release = threading.Timer(.3, busy_slot.release)
    release.start()
    result = pipeline.run(prepared, NestParams(2, time_limit=5), wait_for_solver=True,
                          on_phase=events.append, on_ready=lambda *args: events.append("ready"))
    release.join(2)
    assert events[:2] == ["wait", "ready"] and left[0] > 4.8
    assert result.timings["seconds"]["wait"] >= .2 and result.solve_elapsed < .2
    assert busy_slot.acquire(blocking=False)    # the reservation was returned


def test_stop_ends_the_wait_for_a_slot_at_once(monkeypatch, busy_slot):
    from time import perf_counter
    from orcanest.nesting import Cancelled

    cancel, stopped = threading.Event(), []
    monkeypatch.setattr(tighten, "trial", lambda *args: pytest.fail("no slot"))

    def stop():
        stopped.append(perf_counter())
        cancel.set()

    timer = threading.Timer(.2, stop)
    timer.start()
    with pytest.raises(Cancelled):
        pipeline.run(job(Plate(((20, 50), (80, 50)))), NestParams(2, time_limit=5), cancel=cancel, wait_for_solver=True,
                     on_ready=lambda *args: pytest.fail("the clock must not start"))
    assert perf_counter() - stopped[0] < .15


def test_a_plate_at_its_bound_does_not_wait_for_a_slot(monkeypatch, busy_slot):
    prepared, seed = bar(128)
    result = pipeline.run(prepared, NestParams(1, rotation_step=360, time_limit=5), incumbent=seed, wait_for_solver=True,
                          on_phase=lambda phase: phase != "wait" or pytest.fail("nothing to wait for"))
    assert result.report.min_edge == 8 and result.elapsed < 1


def test_stop_while_waiting_keeps_the_result_and_the_search_position(plugin_mod, monkeypatch):
    from orcanest import nesting
    from test_plugin import opened, wait_closed

    cap, win, reg = opened(plugin_mod)
    session = cap.active.session
    session.join()
    send, request = win.kw["on_message"], dict(type="start", recipe={"42": 2}, params={"max_count": 1, "time_limit": 1})
    try:
        send(request)
        session.join()
        first, elapsed = session.result, session.elapsed
        assert first.search["tighten"]["edge"] == first.outer_edge
        slots = threading.BoundedSemaphore(1)
        slots.acquire()
        monkeypatch.setattr(nesting, "_SOLVER_SLOTS", slots)
        waiting, post = threading.Event(), session._phase
        monkeypatch.setattr(session, "_phase", lambda phase: post(phase) or phase == "wait" and waiting.set())
        send(request)
        assert waiting.wait(2)
        session.cancel()
        session.join(2)
        assert not session.busy and session.can_apply and session.elapsed == elapsed
        assert session.result.placements == first.placements
        assert session.search["tighten"] == first.search["tighten"]
    finally:
        win.close()
        wait_closed(cap)
