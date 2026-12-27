"""Incumbent safety, independent exploration, continuation and display scheduling."""

import threading
from types import SimpleNamespace as NS

import numpy as np
import pytest
from shapely.geometry import box

from orcanest import outcome, pipeline
from orcanest.nesting import Nester, NestParams
from orcanest.project3mf import Bed, BuildItem, Component, ObjectInfo, Placement, Scene
from test_plugin import plugin_mod  # noqa: F401


class Plate(Scene):
    def __init__(self, positions=((20, 20), (40, 20)), fixed=(), compound=False):
        self.project_settings = {}
        self.objects = {}
        for oid, spots in (("a", positions), ("fixed", fixed)):
            if not spots:
                continue
            components = [Component("", "mesh", np.eye(4)) for _ in range(2 if compound else 1)]
            items = []
            for x, y in spots:
                matrix = np.eye(4)
                matrix[:2, 3] = x, y
                items.append(BuildItem(oid, matrix, ""))
            self.objects[oid] = ObjectInfo(oid, oid, components, {}, items)

    def _mesh(self, *args):
        return (np.array([[-4., -4, 0], [4, -4, 0], [4, 4, 0], [-4, 4, 0]]),
                np.array([[0, 1, 2], [0, 2, 3]]))

    def bed(self):
        return Bed(box(0, 0, 100, 100))


def params(**kw):
    return NestParams(max_count=20, time_limit=.2, **kw)


def job(plate=None, **kw):
    return pipeline.prepare(plate or Plate(), {"a": 1}, **kw)


def quiet_search(monkeypatch, candidate=()):
    monkeypatch.setattr(Nester, "_prefer_improvement", lambda self: None)
    monkeypatch.setattr(Nester, "_search", lambda self: self._improve(list(candidate), "test"))


@pytest.mark.parametrize("candidate", [[], [Placement(0, 70, 70)],
                                         [Placement(0, 70, 70)] * 3])
def test_current_valid_arrangement_wins_ties_and_worse_candidates(monkeypatch, candidate):
    quiet_search(monkeypatch, candidate)
    result = pipeline.run(job(), params())
    assert result.placements == [Placement(0, 20, 20), Placement(0, 40, 20)]
    assert result.baseline.valid and result.baseline.count == 2
    assert result.source == "current" and result.report.ok


def test_equal_previous_result_does_not_displace_current_arrangement(monkeypatch):
    quiet_search(monkeypatch)
    previous = [Placement(0, 20, 50), Placement(0, 40, 50)]
    result = pipeline.run(job(), params(), incumbent=previous)
    assert result.source == "current" and result.placements[0].y == 20


@pytest.mark.parametrize("plate,p", [(Plate(((20, 20), (20, 20))), params()),
                                     (Plate(((1, 1),)), params()),
                                     (Plate(), NestParams(max_count=1, time_limit=.2)),
                                     ])
def test_invalid_original_is_not_legalized_into_a_qualified_baseline(monkeypatch, plate, p):
    quiet_search(monkeypatch)
    result = pipeline.run(job(plate), p)
    assert not result.baseline.valid and result.count == 0
    assert result.baseline.count == len(plate.objects["a"].items)


def test_recipe_requires_the_entire_current_plate_to_match(monkeypatch):
    quiet_search(monkeypatch)
    plate = Plate(fixed=((60, 60),))
    prepared = pipeline.prepare(plate, {"a": 1, "fixed": 2})
    result = pipeline.run(prepared, params())
    assert not result.baseline.valid and result.baseline.count == 3 and result.baseline.sets == 0
    assert result.count == 0


def test_complete_kit_baseline_and_improvement(monkeypatch):
    plate = Plate(((20, 20),), fixed=((40, 20), (60, 20)))
    candidate = [Placement(0, 20, 20), Placement(0, 20, 40),
                 *[Placement(0, x, 60, 1) for x in (20, 40, 60, 80)]]
    quiet_search(monkeypatch, candidate)
    result = pipeline.run(pipeline.prepare(plate, {"a": 1, "fixed": 2}), params())
    assert (result.baseline.count, result.baseline.sets, result.sets, result.count) == (3, 1, 2, 6)
    assert result.report.ok and result.source == "search"


@pytest.mark.parametrize("alter", ["angle", "z", "tilt"])
def test_current_pose_must_fit_allowed_rotation_and_template(monkeypatch, alter):
    quiet_search(monkeypatch)
    plate = Plate()
    transform = plate.objects["a"].items[1].transform
    if alter == "angle":
        from orcanest.geometry import rotation_z
        transform[:3, :3] = rotation_z(45)[:3, :3]
    elif alter == "z":
        transform[2, 3] = 2
    else:
        transform[1:3, 1:3] = [[0, -1], [1, 0]]
    result = pipeline.run(job(plate), params(rotation_step=90))
    assert not result.baseline.valid and result.count == 0


def test_incumbent_is_rechecked_against_new_spacing_and_not_trimmed(monkeypatch):
    quiet_search(monkeypatch)
    previous = [Placement(0, 20, 50), Placement(0, 28.1, 50), Placement(0, 60, 50)]
    result = pipeline.run(job(), params(spacing=2), incumbent=previous)
    assert result.count == 2 and result.source == "current"


def test_count_preflight_applies_to_incumbents(monkeypatch):
    plate = Plate()
    def preflight(oid, poses, keep):
        raise ValueError("would remove an instance on another plate")
    plate._plan_object = preflight
    prepared = job(plate)
    assert not outcome.assess(prepared, params()).valid
    assert not outcome.verified(prepared, params(), [Placement(0, 20, 20)])


def test_keeping_compound_objects_does_not_invent_component_counts(monkeypatch):
    quiet_search(monkeypatch, [Placement(0, 70, 70)])
    result = pipeline.run(job(Plate(compound=True), keep=True), params())
    assert result.job.kept == result.baseline.count == 2
    assert result.baseline.kept_objects and result.count == 1


def test_conflicts_between_kept_objects_are_explicit(monkeypatch):
    quiet_search(monkeypatch, [Placement(0, 70, 70)])
    result = pipeline.run(job(Plate(((20, 20), (20, 20))), keep=True), params())
    assert result.report.ok and result.count == 1
    assert not result.baseline.fixed_valid and not result.baseline.valid


def test_fallback_does_not_filter_independent_candidates_before_validation():
    seen, displayed = [], []
    solver = Nester(box(0, 0, 4, 4), box(0, 0, 100, 100), params(),
                    incumbent=[Placement(0, 10, 10)] * 3,
                    check=lambda poses: seen.append(len(poses)) or poses,
                    on_layout=lambda poses: displayed.append(len(poses)))
    assert not solver.best
    for n in (1, 2, 4):
        solver._improve([Placement(0, 10, 10)] * n, "independent")
    assert seen == [1, 2, 4] and displayed == [4]


def test_preference_tries_larger_layouts_and_returns_to_independent_path(monkeypatch):
    solver = Nester(box(0, 0, 4, 4), box(0, 0, 100, 100), params(),
                    incumbent=[Placement(0, 10, 10)] * 3)
    asked, independent = [], []
    monkeypatch.setattr(solver, "_on_bed", lambda n, seconds: asked.append(n) or False)
    monkeypatch.setattr(solver, "_search", lambda: independent.append(len(solver.best)))
    result = solver.run()
    assert asked and all(n > 3 for n in asked) and len(set(asked)) == 2
    assert independent == [0] and len(result.placements) == 3


def test_continuation_preserves_question_history_and_varies_attempts(monkeypatch):
    first = Nester(box(0, 0, 4, 4), box(0, 0, 100, 100), params())
    monkeypatch.setattr(first, "_optimize", lambda *a: None)
    first.bed_fits(4, first.ways[0], .05)
    state = {"asked": first.asked, "round": 1}
    second = Nester(box(0, 0, 4, 4), box(0, 0, 100, 100), params(), search=state)
    seen = []
    monkeypatch.setattr(second, "_builder", lambda *a, **kw: seen.append((kw["turn"], kw["more"])))
    monkeypatch.setattr(second, "_optimize", lambda *a: None)
    second.bed_fits(4, second.ways[0], .05)
    assert seen == [(90, 0)]
    assert len(first.asked[next(iter(first.asked))]) == 1  # continuation owns its history


class ClockTimers:
    def __init__(self):
        self.now, self.timers = 0.0, []

    def timer(self, delay, fn, args=()):
        timer = NS(at=self.now + delay, fn=lambda: fn(*args), cancelled=False)
        timer.start = lambda: self.timers.append(timer)
        timer.cancel = lambda: setattr(timer, "cancelled", True)
        return timer

    def advance(self, seconds):
        self.now += seconds
        due = [t for t in self.timers if not t.cancelled and t.at <= self.now]
        for timer in due:
            timer.cancelled = True
            timer.fn()


def test_display_batches_all_logs_and_only_the_latest_validated_preview(monkeypatch):
    from orcanest import display
    clock, shown, checked = ClockTimers(), [], []
    monkeypatch.setattr(display.time, "monotonic", lambda: clock.now)
    monkeypatch.setattr(display.threading, "Timer", clock.timer)
    updates = display.Updates(shown.append)
    solver = Nester(box(0, 0, 1, 1), box(0, 0, 100, 100), params(),
                    check=lambda poses: checked.append(len(poses)) or poses,
                    on_layout=lambda poses: updates.queue({"type": "progress", "count": len(poses)}))
    for n in range(1, 41):
        solver._improve([Placement(0, 10, 10)] * n, "test")
        updates.queue({"type": "log", "line": str(n)})
    assert checked == list(range(1, 41)) and not shown
    clock.advance(1)
    assert shown == [{"type": "progress", "count": 40}, {"type": "log", "line": "\n".join(map(str, range(1, 41)))}]
    updates.queue({"type": "progress", "count": 41})
    clock.advance(.9)
    assert len(shown) == 2
    updates.close()
    assert shown[-1]["count"] == 41
    updates.queue({"type": "progress", "count": 99})
    clock.advance(10)
    assert len(shown) == 3


def test_continue_accumulates_active_time_keeps_baseline_and_ignores_equal_results(plugin_mod, monkeypatch):
    from test_plugin import opened, wait_closed
    from orcanest.nesting import Nester as LiveNester
    cap, win, reg = opened(plugin_mod)
    session = cap.active.session
    session.join()
    attempts = []
    def search(solver):
        attempts.append(solver.params.time_limit)
        solver._improve([Placement(0, 20 + 15 * i, 20) for i in range(5 if len(attempts) == 1 else 3)], "test")
        threading.Event().wait(.03)
    monkeypatch.setattr(LiveNester, "_search", search)
    monkeypatch.setattr(LiveNester, "_prefer_improvement", lambda self: None)
    req = {"recipe": {"42": 1}, "params": {"max_count": 10, "time_limit": 1}}
    win.kw["on_message"]({"type": "start", **req})
    session.join()
    first, improvement = session.elapsed, session.last_improved
    baseline = session.baseline
    assert session.result.count == 5 and first > 0
    req["params"]["time_limit"] = 3
    assert session.matches(**req)
    win.kw["on_message"]({"type": "start", **req})
    session.join()
    assert attempts == [1, 3] and session.elapsed > first
    assert session.result.count == 5 and session.baseline is baseline
    assert session.last_improved == improvement
    assert len(session.debug_runs) == 2
    assert all("solve" in data["seconds"] and "validation" in data["seconds"] for data in session.debug_runs)
    win.close()
    wait_closed(cap)


def test_whole_search_deadline_rejects_late_native_results(monkeypatch):
    from orcanest import nesting
    from test_nesting import SlowSolver
    slow = SlowSolver()
    monkeypatch.setattr(nesting, "_PATIENCE", .01)
    solver = slow.nester(monkeypatch, seconds=.15)
    slow.ask(solver)
    assert len(solver.checked) == 1 and solver.left
    slow.go_on.set()
    for thread in slow.runs:
        thread.join(2)
    assert slow.late == ["ignored"] and len(solver.checked) == 1


@pytest.mark.parametrize("change", ["mesh", "moved", "plate", "settings"])
def test_live_model_or_plate_change_cannot_reuse_a_result(plugin_mod, monkeypatch, change):
    from test_plugin import opened, wait_closed
    from orcanest.nesting import Nester as LiveNester
    cap, win, reg = opened(plugin_mod)
    session = cap.active.session
    session.join()
    monkeypatch.setattr(LiveNester, "_prefer_improvement", lambda self: None)
    monkeypatch.setattr(LiveNester, "_search", lambda self: None)
    request = dict(recipe={"42": 1}, params={"max_count": 10, "time_limit": 1})
    send = win.kw["on_message"]
    send(dict(type="start", **request))
    session.join()
    assert session.result.count == 1
    if change == "mesh":
        reg["vertices"][0, 0] -= 2
    elif change == "moved":
        reg["matrix"][0, 3] += 1
    elif change == "plate":
        reg["current"] = 1
    else:
        reg["settings"] = {"nozzle_diameter": "0.6"}
    send(dict(type="start", **request))
    assert win.posted[-1]["type"] == "error" and "已变化" in win.posted[-1]["message"]
    assert session.result is None and session.request is None
    assert not session.busy
    win.close()
    wait_closed(cap)


def test_duration_change_can_apply_the_existing_result(plugin_mod, monkeypatch):
    from test_plugin import opened, wait_closed
    from orcanest.nesting import Nester as LiveNester
    cap, win, reg = opened(plugin_mod)
    session = cap.active.session
    session.join()
    monkeypatch.setattr(LiveNester, "_prefer_improvement", lambda self: None)
    monkeypatch.setattr(LiveNester, "_search", lambda self: None)
    send = win.kw["on_message"]
    send(dict(type="start", recipe={"42": 1}, params={"time_limit": 1}))
    session.join()
    send(dict(type="apply", recipe={"42": 1}, params={"time_limit": 8}))
    wait_closed(cap)
    assert not reg["errors"] and len(reg["items"]) == 1


def test_repeated_start_during_work_cannot_clear_the_incumbent(plugin_mod, monkeypatch):
    from test_plugin import opened, wait_closed
    from orcanest.nesting import Nester as LiveNester
    cap, win, reg = opened(plugin_mod)
    session = cap.active.session
    session.join()
    inside = threading.Event()
    def search(solver):
        inside.set()
        solver.cancel.wait(2)
    monkeypatch.setattr(LiveNester, "_prefer_improvement", lambda self: None)
    monkeypatch.setattr(LiveNester, "_search", search)
    session.start({"42": 1}, {"time_limit": 1})
    assert inside.wait(1)
    before, cancel = session.request, session._cancel
    with pytest.raises(RuntimeError, match="busy|运算"):
        session.start({"42": 1}, {"time_limit": 2})
    assert session.request == before and session._cancel is cancel
    session.cancel()
    session.join()
    assert session.result.count == 1 and cancel.is_set()
    win.close()
    wait_closed(cap)


def test_each_round_has_one_short_timing_summary_and_detailed_measurements(plugin_mod, monkeypatch):
    from test_plugin import opened, wait_closed
    from orcanest.nesting import Nester as LiveNester
    cap, win, reg = opened(plugin_mod)
    session = cap.active.session
    session.join()
    monkeypatch.setattr(LiveNester, "_prefer_improvement", lambda self: None)
    monkeypatch.setattr(LiveNester, "_search", lambda self: None)
    for i in range(2):
        win.posted.clear()
        win.kw["on_message"](dict(type="start", recipe={"42": 1}, params={"time_limit": 1}))
        session.join()
        lines = [line for message in win.posted if message["type"] == "log" for line in message["line"].splitlines()]
        summaries = [line for line in lines if "耗时 ·" in line]
        assert len(summaries) == 1 and len(summaries[0]) < 110
        assert not any("阶段耗时" in line or "首次合格耗时" in line for line in lines)
        detail = session.debug_runs[-1]
        assert {"read", "prepare", "solver_setup", "solve", "validation", "preview", "finish"} <= detail["seconds"].keys()
        assert {"first_valid", "best_valid"} <= detail["milestones"].keys()
        assert all(n >= 0 for n in detail["seconds"].values())
    win.close()
    wait_closed(cap)


def test_compound_accounting_and_zero_baseline_text():
    from orcanest.i18n import chinese
    b = outcome.Baseline(count=2, valid=True, fixed_valid=True, kept_objects=True, reason="ok")
    result = NS(baseline=b, count=3, sets=3, job=NS(kept=2, ids=("a",), quantities=(1,)))
    token = chinese.set(True)
    try:
        text = outcome.comparison(result)
        assert "保留 2 个排版对象" in text and "新增 3 件" in text and "5 件" not in text
        assert "对象数" in text
        b.count = 0
        assert "%" not in outcome.comparison(result)
        b.count, b.valid = 2, False
        assert "%" not in outcome.comparison(result) and outcome.warnings(result) == []
    finally:
        chinese.reset(token)


def test_waiting_for_a_native_slot_does_not_spend_the_next_search_budget(monkeypatch):
    from orcanest import nesting, pipeline as live_pipeline
    slots = threading.BoundedSemaphore(1)
    slots.acquire()
    monkeypatch.setattr(nesting, "_SOLVER_SLOTS", slots)
    monkeypatch.setattr(nesting.Nester, "_prefer_improvement", lambda self: None)
    monkeypatch.setattr(nesting.Nester, "_search", lambda self: None)
    release = threading.Timer(.15, slots.release)
    release.start()
    try:
        result = live_pipeline.run(live_pipeline.prepare(Plate(), {"a": 1}), params(), wait_for_solver=True)
        assert result.timings["seconds"]["wait"] >= .1
        assert result.solve_elapsed < .1
        assert slots.acquire(blocking=False)  # unused reservation was returned
        slots.release()
    finally:
        release.join(2)


def test_solver_setup_failure_returns_its_native_slot(monkeypatch):
    from orcanest import nesting
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(nesting, "_SOLVER_SLOTS", slots)
    solver = nesting.Nester(box(0, 0, 4, 4), box(0, 0, 100, 100), params())
    def fail():
        raise ValueError("parameter creation failed")
    monkeypatch.setattr(solver, "ir", NS(OptimizeParameters=fail))
    with pytest.raises(ValueError, match="parameter creation"):
        solver._optimize(None, .1, lambda output: None)
    assert slots.acquire(blocking=False)
    slots.release()


def test_a_late_previous_callback_cannot_touch_current_score_or_preview(plugin_mod, monkeypatch):
    from test_plugin import opened, wait_closed
    from orcanest.nesting import Nester as LiveNester
    cap, win, reg = opened(plugin_mod)
    session = cap.active.session
    session.join()
    callbacks = []
    def search(solver):
        callbacks.append(solver.on_layout)
        solver._improve([Placement(0, 20 + 15 * i, 20) for i in range(2)], "test")
    monkeypatch.setattr(LiveNester, "_prefer_improvement", lambda self: None)
    monkeypatch.setattr(LiveNester, "_search", search)
    for run in (1, 2):
        win.kw["on_message"](dict(type="start", run=run, recipe={"42": 1}, params={"time_limit": 1}))
        session.join()
    before = session.best_count, session.last_improved, len(win.posted)
    callbacks[0]([Placement(0, 20, 20)] * 99)
    assert (session.best_count, session.last_improved, len(win.posted)) == before
    assert session.result.count == 2
    win.close()
    wait_closed(cap)


def test_old_control_messages_cannot_cancel_discard_or_apply_a_new_round(plugin_mod, monkeypatch):
    from test_plugin import opened, wait_closed
    from orcanest.nesting import Nester as LiveNester
    cap, win, reg = opened(plugin_mod)
    session = cap.active.session
    session.join()
    entered, attempts = threading.Event(), []
    def search(solver):
        attempts.append(solver)
        if len(attempts) == 2:
            entered.set()
            solver.cancel.wait(2)
    monkeypatch.setattr(LiveNester, "_prefer_improvement", lambda self: None)
    monkeypatch.setattr(LiveNester, "_search", search)
    send = win.kw["on_message"]
    req = dict(recipe={"42": 1}, params={"time_limit": 1})
    send(dict(type="start", run=1, **req))
    session.join()
    send(dict(type="start", run=2, **req))
    assert entered.wait(1)
    send(dict(type="cancel", run=1))
    assert not session._cancel.is_set()
    session.cancel()
    session.join()
    result = session.result
    send(dict(type="discard", run=1))
    send(dict(type="apply", run=1, **req))
    send(dict(type="start", run=1, **req))
    assert win.open and session.result is result and len(attempts) == 2
    assert not any(name in ("object_transform", "object_set_instances") for name, _ in reg["calls"])
    win.close()
    wait_closed(cap)


def test_changed_constraints_recheck_the_last_result_whole_before_reusing_it(plugin_mod, monkeypatch):
    from test_plugin import opened, wait_closed
    from orcanest.nesting import Nester as LiveNester
    cap, win, reg = opened(plugin_mod)
    session = cap.active.session
    session.join()
    monkeypatch.setattr(LiveNester, "_prefer_improvement", lambda self: None)
    monkeypatch.setattr(LiveNester, "_search", lambda self: self._improve(
        [Placement(0, 20 + 15 * i, 20) for i in range(5)], "test"))
    send = win.kw["on_message"]
    send(dict(type="start", recipe={"42": 1}, params={"time_limit": 1, "max_count": 10}))
    session.join()
    old = session.result
    assert old.count == 5
    monkeypatch.setattr(LiveNester, "_search", lambda self: None)
    for spacing, expected in ((3, 5), (6, 1)):
        send(dict(type="discard"))
        assert session.result is None and session.request is None
        send(dict(type="start", recipe={"42": 1}, params={"time_limit": 1, "max_count": 10, "spacing": spacing}))
        session.join()
        assert session.result.count == expected and session.result.report.ok
        assert session.baseline is not old.baseline and session.baseline.count == 1
    assert old.count == 5
    win.close()
    wait_closed(cap)
