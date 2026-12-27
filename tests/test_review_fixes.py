"""F01-F07 regressions exercise clicks and the actual page/plugin message chain."""
import re
import threading
import time

import numpy as np

import pytest

from page_window import PageWindow
from test_plugin import plugin_mod  # noqa: F401
from test_plugin_supports import orca  # noqa: F401


def short_search(monkeypatch):
    from orcanest.nesting import Nester
    from orcanest.project3mf import Placement
    monkeypatch.setattr(Nester, "_prefer_improvement", lambda self: None)
    monkeypatch.setattr(Nester, "_search", lambda self: self._improve(
        [Placement(0, 20 + i * 20, 20) for i in range(5)], "test"))


@pytest.mark.parametrize("slice_after", [False, True])
@pytest.mark.parametrize("continue_first", [False, True])
def test_restored_real_page_run_can_apply(plugin_mod, monkeypatch, slice_after, continue_first):
    pkg, reg = plugin_mod
    short_search(monkeypatch)
    with PageWindow(pkg, reg) as first:
        first.action("$('start').click()")
        first.settle()
        assert first.state["haveResult"]
        cap = first.cap
    with PageWindow(pkg, reg, cap) as restored:
        assert restored.state["haveResult"]
        assert restored.session._client_run == restored.state["run"]
        assert any(m["type"] == "restored" and "run" in m for m in restored.sent)
        if continue_first:
            restored.action("$('start').click()")
            restored.settle()
        restored.action("$('applySlice').click()" if slice_after else "$('apply').click()")
        assert not restored.win.open
        apply = [m for m in restored.sent if m["type"] == "apply"][-1]
        assert apply["run"] == restored.session._client_run
    assert len(reg["items"]) == 5 and not reg["errors"]
    assert any(name == "plate_slice" for name, _ in reg["calls"]) is slice_after


def test_restored_real_page_rejects_changed_project(plugin_mod, monkeypatch):
    pkg, reg = plugin_mod
    short_search(monkeypatch)
    with PageWindow(pkg, reg) as first:
        first.action("$('start').click()")
        first.settle()
        cap = first.cap
    with PageWindow(pkg, reg, cap) as restored:
        reg["matrix"][0, 3] += 1
        restored.action("$('apply').click()")
        assert restored.win.open and not restored.state["haveResult"]
        assert restored.state["apply"]["hidden"] and "变化" in restored.state["status"]
    assert len(reg["items"]) == 1


def test_old_page_callbacks_do_not_replace_restored_result(plugin_mod, monkeypatch):
    pkg, reg = plugin_mod
    from orcanest.nesting import Nester
    from orcanest.project3mf import Placement
    calls = []
    def search(solver):
        calls.append(solver.on_layout)
        solver._improve([Placement(0, 20 + 20 * i, 20) for i in range(5)], "test")
    monkeypatch.setattr(Nester, "_prefer_improvement", lambda self: None)
    monkeypatch.setattr(Nester, "_search", search)
    with PageWindow(pkg, reg) as first:
        first.action("$('start').click()")
        first.settle()
        old, cap = first.session, first.cap
    with PageWindow(pkg, reg, cap) as restored:
        before = restored.state["count"]
        calls[0]([Placement(0, 10, 10)] * 99)
        restored.pump()
        assert restored.state["count"] == before and restored.session.result.count == 5
        assert old._updates.closed
        # A restored counter may only be bound once; a later forged binding is inert.
        restored.win.kw["on_message"]({"type": "restored", "run": 999, "recipe": {}, "params": {}})
        assert restored.session._client_run == restored.state["run"]


@pytest.mark.parametrize("improve_first", [False, True])
def test_failed_continue_keeps_rechecked_best_on_real_page(plugin_mod, monkeypatch, improve_first):
    pkg, reg = plugin_mod
    short_search(monkeypatch)
    from orcanest.nesting import Nester
    from orcanest.project3mf import Placement
    with PageWindow(pkg, reg) as page:
        page.action("$('start').click()")
        page.settle()
        def fail(solver):
            if improve_first:
                solver._improve([Placement(0, 20 + 20 * i, 20) for i in range(7)], "before error")
            raise RuntimeError("controlled search failure")
        monkeypatch.setattr(Nester, "_search", fail)
        page.action("$('start').click()")
        page.settle()
        assert page.state["haveResult"] and not page.state["apply"]["hidden"]
        assert "已保留目前最好的布局" in page.state["advice"]
        assert page.session.result.count == (7 if improve_first else 5)
        page.action("$('apply').click()")
        assert not page.win.open
    assert len(reg["items"]) == (7 if improve_first else 5) and not reg["errors"]


def test_stopped_wait_keeps_best_and_wait_seconds_do_not_count_as_search(plugin_mod, monkeypatch):
    pkg, reg = plugin_mod
    short_search(monkeypatch)
    from orcanest import nesting
    with PageWindow(pkg, reg) as page:
        page.action("$('start').click()")
        page.settle()
        elapsed = page.session.elapsed
        slots = threading.BoundedSemaphore(1)
        slots.acquire()
        monkeypatch.setattr(nesting, "_SOLVER_SLOTS", slots)
        try:
            page.action("$('start').click()")
            deadline = time.monotonic() + 2
            while "等待上轮收尾" not in page.state["status"] and time.monotonic() < deadline:
                page.pump()
                time.sleep(.01)
            assert "等待上轮收尾" in page.state["status"]
            page.action("advance(9500)")
            assert "9 秒" in page.state["status"] and "切片" not in page.state["status"]
            page.action("$('stop').click()")
            page.settle()
            assert page.state["haveResult"] and not page.state["apply"]["hidden"]
            assert page.session.elapsed == elapsed
        finally:
            slots.release()
        page.action("$('applySlice').click()")
        assert not page.win.open
    assert len(reg["items"]) == 5 and not reg["errors"]


@pytest.mark.parametrize("slice_after", [False, True])
def test_reduction_buttons_are_neutral_and_enter_cannot_apply(plugin_mod, monkeypatch, slice_after):
    pkg, reg = plugin_mod
    from test_keep import add_copy
    for i in range(8):
        add_copy(reg, 20 + 20 * i, 40, 90)
    from orcanest.nesting import Nester
    from orcanest.project3mf import Placement
    monkeypatch.setattr(Nester, "_prefer_improvement", lambda self: None)
    monkeypatch.setattr(Nester, "_search", lambda self: self._improve(
        [Placement(0, 20 + 20 * i, 20) for i in range(8)], "fewer"))
    with PageWindow(pkg, reg) as page:
        page.action("$('max_count').value=8;$('max_count').oninput();$('start').click()")
        page.settle()
        assert page.state["count"] == "8 件" and page.state["was"] == "（原 9 件）"
        assert "比原来少 1 件" in page.state["title"] and page.state["wasClass"] == "fewer"
        assert "减件对象" in page.state["title"] and "square" in page.state["title"]
        assert page.state["reduced"]
        assert not page.state["apply"]["primary"] and not page.state["applySlice"]["primary"]
        for target in ("margin", "more", "spacing", "start", "apply", "applySlice"):
            page.action("globalThis.enterPrevented=false;listeners.keydown({key:'Enter',target:$('"+target+"'),"
                        "preventDefault(){globalThis.enterPrevented=true},stopImmediatePropagation(){}})")
            assert page.state["enterPrevented"] == target.startswith("apply") and page.win.open and len(reg["items"]) == 9
        page.action("$('applySlice').click()" if slice_after else "$('apply').click()")
        assert not page.win.open
    assert len(reg["items"]) == 8


def test_mixed_placement_face_is_only_a_warning_for_selected_moving_objects(plugin_mod, monkeypatch):
    pkg, reg = plugin_mod
    from test_keep import add_copy
    # Keep a non-degenerate projection after a quarter turn of the placement face.
    reg["vertices"][2:, 2] = 5
    add_copy(reg, 30, 40, 45)
    add_copy(reg, 60, 40, 0)
    matrix = reg["instances"][-1].matrix()
    matrix[:3, :3] = [[1, 0, 0], [0, 0, -1], [0, 1, 0]]
    reg["instances"][-1].matrix = matrix.copy
    reg["items"][-1]["rotation_deg"] = [90, 0, 0]
    short_search(monkeypatch)
    with PageWindow(pkg, reg) as page:
        assert "square" in page.state["poseWarning"] and "首个副本" in page.state["poseWarning"]
        assert page.state["rows"][0] == dict(id="42", eligible=True, checked=True, disabled=False)
        page.action("rows[0].check.click()")
        assert not page.state["poseWarning"]
        page.action("rows[0].check.click();$('keep').click()")
        assert not page.state["poseWarning"] and page.state["rows"][0]["checked"]
        page.action("$('keep').click();$('start').click()")
        page.settle()
        assert page.state["haveResult"] and "square" in page.state["poseWarning"]
        assert not page.state["apply"]["hidden"]


def test_normal_z_rotations_do_not_warn_about_placement_face(plugin_mod):
    pkg, reg = plugin_mod
    from test_keep import add_copy
    add_copy(reg, 30, 40, 37)
    add_copy(reg, 60, 40, 180)
    with PageWindow(pkg, reg) as page:
        assert not page.state["poseWarning"]


@pytest.mark.parametrize("per_set", [1, 9])
def test_selected_nine_are_kept_despite_three_fixed_conflicts(monkeypatch, per_set):
    from test_continuation import Plate
    from orcanest import pipeline, outcome
    from orcanest.nesting import Nester, NestParams
    from orcanest.project3mf import Placement
    moving = [(20 + i * 20, 30) for i in range(5)] + [(20 + i * 20, 60) for i in range(4)]
    fixed = [(20, 150), (28.9, 150), (60, 150), (68.9, 150), (100, 150), (108.9, 150)]
    fixed += [(10 + i * 20, 200) for i in range(11)]
    class LargePlate(Plate):
        def bed(self):
            from shapely.geometry import box
            return pipeline.Bed(box(0, 0, 256, 256))
    plate = LargePlate(moving, fixed)
    # Plate's model is 8 mm wide, giving exactly three 0.9 mm gaps.
    params = NestParams(max_count=30, spacing=.97, margin=1.77, rotation_step=0, time_limit=.1)
    monkeypatch.setattr(Nester, "_prefer_improvement", lambda self: None)
    monkeypatch.setattr(Nester, "_search", lambda self: None)
    prepared = pipeline.prepare(plate, {"a": per_set})
    result = pipeline.run(prepared, params)
    assert result.baseline.valid and not result.baseline.fixed_valid and result.baseline.fixed_issues == 3
    assert result.count == 9 and result.source == "current" and result.report.ok
    assert result.placements == [Placement(0, x, y) for x, y in moving]
    assert outcome.warnings(result) == [result.baseline.message()["notice"]] == ["3 conflicts among parts that stay. Please check."]
    all_selected = pipeline.run(pipeline.prepare(plate, {"a": 9, "fixed": 17}), params)
    assert not all_selected.baseline.valid and all_selected.count == 0


@pytest.mark.parametrize("hidden", ["paint", "layer_height"])
def test_hidden_inputs_slice_once_per_modal_window_and_stopped_best_can_apply(orca, monkeypatch, hidden):
    pkg, reg = orca
    if hidden == "paint":
        reg["painted"] = True
    else:
        pkg.plugin.orca.host.model().objects()[0].has_custom_layering = lambda: True
    short_search(monkeypatch)
    from orcanest.nesting import Nester
    with PageWindow(pkg, reg) as page:
        project = page.session.project
        for _ in range(3):
            page.action("$('start').click()")
            page.settle()
            assert page.session.result.count == 5 and page.session.project is project
        assert len(reg["exports"]) == len(reg["slicer"].runs) == 1
        entered = threading.Event()
        def wait(solver):
            entered.set()
            solver.cancel.wait(2)
        monkeypatch.setattr(Nester, "_search", wait)
        page.action("$('start').click()")
        assert entered.wait(1)
        page.pump()
        page.action("$('stop').click()")
        page.settle()
        assert page.state["haveResult"] and page.session.project is project
        page.action("$('apply').click()")
        assert not page.win.open
    assert len(reg["exports"]) == 1 and len(reg["items"]) == 5 and not reg["errors"]


def test_hidden_inputs_are_not_shared_across_windows_and_new_poses_are_sliced(orca, monkeypatch):
    pkg, reg = orca
    reg["painted"] = True
    short_search(monkeypatch)
    with PageWindow(pkg, reg) as page:
        page.action("$('hold').checked=true;$('hold').oninput();$('start').click()")
        page.settle()
        page.action("$('hold').checked=false;$('rotation_step').value=180;$('rotation_step').oninput();$('start').click()")
        page.settle()
        page.action("$('rotation_step').value=0;$('rotation_step').oninput();$('start').click()")
        page.settle()
        assert list(map(len, reg["slicer"].runs)) == [1, 1, 2]
        page.action("$('start').click()")
        page.settle()
        assert len(reg["slicer"].runs) == 3
        cap = page.cap
    with PageWindow(pkg, reg, cap) as fresh:
        assert not fresh.state["haveResult"] and not fresh.state["keep"]
        fresh.action("$('start').click()")
        fresh.settle()
        assert len(reg["exports"]) == len(reg["slicer"].runs) == 4


def test_visible_support_change_in_hidden_object_invalidates_the_result(orca, monkeypatch):
    pkg, reg = orca
    reg["painted"] = True
    short_search(monkeypatch)
    with PageWindow(pkg, reg) as page:
        page.action("$('start').click()")
        page.settle()
        reg["preset"]["tree_support_branch_angle"] = "60"
        page.action("$('start').click()")
        page.settle()
        assert not page.state["haveResult"] and page.state["apply"]["hidden"]
        assert "变化" in page.state["status"] and len(reg["exports"]) == 1


@pytest.mark.parametrize("language", ["zh_CN", "en_US"])
def test_zero_result_is_not_reported_as_a_qualified_deletion(plugin_mod, monkeypatch, language):
    pkg, reg = plugin_mod
    pkg.plugin.orca.host.app_language = lambda: language
    from test_keep import add_copy
    for i in range(8):
        add_copy(reg, 20 + 20 * i, 40, 90)
    from orcanest.nesting import Nester
    monkeypatch.setattr(Nester, "_prefer_improvement", lambda self: None)
    monkeypatch.setattr(Nester, "_search", lambda self: None)
    with PageWindow(pkg, reg) as page:
        page.action("$('max_count').value=8;$('max_count').oninput();$('start').click()")
        page.settle()
        assert not page.state["haveResult"] and page.state["apply"]["hidden"]
        assert ("未找到可用布局" if language == "zh_CN" else "No usable layout") in page.state["count"]
        assert not any(word in page.state["count"] + page.state["title"] for word in ("合格结果", "净增加 -", "fewer", "比原来少"))
        assert "\n" not in page.state["count"] + page.state["status"]
    assert len(reg["items"]) == 9


@pytest.mark.parametrize("language", ["zh_CN", "en_US"])
def test_reduced_kit_shows_sets_and_total_with_neutral_apply_buttons(plugin_mod, monkeypatch, language):
    pkg, reg = plugin_mod
    pkg.plugin.orca.host.app_language = lambda: language
    from test_keep import add_copy
    from test_plugin import add_model
    add_copy(reg, 40, 100, 90)
    add_model(pkg, reg, 7, "clip", 6, 4, [(30, 60), (45, 60), (60, 60), (75, 60)])
    from orcanest.nesting import Nester
    from orcanest.project3mf import Placement
    monkeypatch.setattr(Nester, "_prefer_improvement", lambda self: None)
    monkeypatch.setattr(Nester, "_search", lambda self: self._improve(
        [Placement(0, 20, 20), Placement(0, 40, 20, 1), Placement(0, 60, 20, 1)], "kit"))
    with PageWindow(pkg, reg) as page:
        page.action("$('max_count').value=1;$('max_count').oninput();$('start').click()")
        page.settle()
        assert page.session.result.count == 3 and page.session.result.sets == 1
        assert page.state["count"] == ("1 套" if language == "zh_CN" else "1 set")
        assert page.state["was"] == ("（原 2 套）" if language == "zh_CN" else "(was 2)")
        assert ("比原来少 1 套/3 件" if language == "zh_CN" else "1 set/3 parts fewer") in page.state["title"]
        assert all(re.search(name + "[:：] ?" + change, page.state["title"] + page.state["warning"])
                   for name, change in (("clip", "4 → 2"), ("square", "2 → 1")))
        assert not page.state["apply"]["primary"] and not page.state["applySlice"]["primary"]
        assert "\n" not in page.state["count"] + page.state["status"]


@pytest.mark.parametrize("fixed", [((120, 120),), ((60, 60), (60, 60))])
def test_fixed_bounds_and_fixed_overlap_warn_without_losing_selected_floor(monkeypatch, fixed):
    from test_continuation import Plate
    from orcanest import pipeline
    from orcanest.nesting import Nester, NestParams
    monkeypatch.setattr(Nester, "_prefer_improvement", lambda self: None)
    monkeypatch.setattr(Nester, "_search", lambda self: None)
    result = pipeline.run(pipeline.prepare(Plate(fixed=fixed), {"a": 1}), NestParams(max_count=10, time_limit=.1))
    assert result.count == 2 and result.baseline.valid and not result.baseline.fixed_valid
    assert result.baseline.fixed_issues and result.source == "current"


def test_selected_to_fixed_collision_still_rejects_the_entire_incumbent(monkeypatch):
    from test_continuation import Plate
    from orcanest import pipeline
    from orcanest.nesting import Nester, NestParams
    monkeypatch.setattr(Nester, "_prefer_improvement", lambda self: None)
    monkeypatch.setattr(Nester, "_search", lambda self: None)
    result = pipeline.run(pipeline.prepare(Plate(fixed=((20, 20),)), {"a": 1}), NestParams(max_count=10,time_limit=.1))
    assert not result.baseline.valid and not result.count


def test_slice_completion_switches_to_timed_prepare_and_wait_without_extra_timing_logs(orca, monkeypatch):
    pkg, reg = orca
    short_search(monkeypatch)
    from orcanest import nesting, pipeline
    prepare, proceed = threading.Event(), threading.Event()
    actual = pipeline.prepare
    def gated(*args, **kwargs):
        prepare.set()
        assert proceed.wait(3)
        return actual(*args, **kwargs)
    monkeypatch.setattr(pipeline, "prepare", gated)
    with PageWindow(pkg, reg) as page:
        slots = threading.BoundedSemaphore(1)
        slots.acquire()
        monkeypatch.setattr(nesting, "_SOLVER_SLOTS", slots)
        try:
            page.action("$('start').click()")
            assert prepare.wait(2)
            page.pump()
            page.action("advance(2000)")
            assert "准备排版 · 2 秒" == page.state["status"]
            assert "切片" not in page.state["status"]
            proceed.set()
            deadline = time.monotonic() + 2
            while "等待上轮收尾" not in page.state["status"] and time.monotonic() < deadline:
                page.pump()
                time.sleep(.01)
            page.action("advance(3500)")
            assert page.state["status"] == "等待上轮收尾 · 3 秒"
            time.sleep(.12)
        finally:
            proceed.set()
            slots.release()
        page.settle()
        assert page.state["haveResult"]
        phases = [m["phase"] for m in page.win.posted if m.get("phase")]
        assert phases == ["prepare", "prepare", "wait", "finish"]
        lines = [line for message in page.win.posted if message["type"] == "log" for line in message["line"].splitlines()]
        summaries = [line for line in lines if "耗时 ·" in line]
        assert len(summaries) == 1 and "等待" in summaries[0]
        assert page.session.debug_runs[-1]["seconds"]["wait"] >= .1


def test_the_log_starts_with_the_version_also_with_supports(orca, monkeypatch):
    from orcanest import __version__
    pkg, reg = orca
    short_search(monkeypatch)
    with PageWindow(pkg, reg) as page:
        page.action("$('start').click()")
        page.settle()
        assert page.state["haveResult"]
        lines = [line for entry in page.state["logs"] for line in entry.splitlines()]
        assert lines[0].startswith(f"OrcaNest {__version__} · 开始搜索") and lines[1] == "正在准备支撑轮廓…"
