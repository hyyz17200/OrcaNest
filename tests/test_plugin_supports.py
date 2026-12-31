"""Nesting around real support, from Optimize to Apply, with a stand-in for Orca and its slicer."""

import json
import math

import numpy as np
import pytest
from shapely import affinity
from shapely.geometry import box

from orcanest.geometry import rotation_z
from slicer import Slicer, drawn
from test_plugin import _wait, add_model, open_window, opened, plugin_mod, until, wait_closed  # noqa: F401

SQUARE = box(-5, -5, 5, 5)      # turned by 90 degrees on the plate


def branch(angle):
    """A branch to one side of the part, longer in one of the four directions."""
    a, reach = math.radians(angle), 16 if angle == 180 else 12
    return [[(0, 0), (reach * math.cos(a), reach * math.sin(a))]]


@pytest.fixture
def orca(plugin_mod, tmp_path, monkeypatch):
    pkg, reg = plugin_mod
    reg.update(settings={"enable_support": "1"}, storage=str(tmp_path))
    from orcanest import supports
    reg["slicer"] = Slicer({"square": (SQUARE, branch), "clip": (box(0, 0, 17, 6), branch)})
    monkeypatch.setattr(supports.subprocess, "Popen", reg["slicer"])
    return pkg, reg


def request(recipe=None, **params):
    return dict(recipe=recipe or {"42": 1}, params={"max_count": 6, "time_limit": 2, "spacing": 1, **params})


def start(cap, win, **req):
    """Press Optimize. Returns whether the page was asked to fetch a project copy."""
    win.posted.clear()
    send = win.kw["on_message"]
    send(dict(type="start", **req))
    asked = win.posted[-1:] == [{"type": "copy"}]
    if asked:
        assert not cap.active.session.busy
        send({"type": "copy"})
    cap.active.session.join()
    return asked


def close(cap, win):
    win.close()
    wait_closed(cap)


def apart(session, spacing, turned, scale=1.):
    """Check the layout against what is really printed, not against our own outlines."""
    shapes = []
    for p in session.result.placements:
        name = session.project.objects[session.result.job.ids[p.part]].name
        outline = {"square": SQUARE, "clip": box(0, 0, 17, 6)}[name]
        angle = round(p.angle + turned[name]) % 360
        from shapely import affinity
        shapes.append(affinity.translate(drawn(outline, branch(angle), angle, scale), p.x, p.y))
    for i, a in enumerate(shapes):
        assert all(a.distance(b) >= spacing - .001 for b in shapes[:i])
    return True


def test_from_slice_to_layout_and_back(orca, tmp_path, caplog):
    caplog.set_level("DEBUG", logger="orcanest.solver")
    cap, win, reg = opened(orca)
    session = cap.active.session
    session.join()
    assert _wait(win, "loaded")["objects"][0]["support"] is True
    assert start(cap, win, **request())
    assert len(reg["exports"]) == 1 and len(reg["slicer"].runs) == 1
    assert sorted(round(p[1]) for p in reg["slicer"].runs[0]) == [0, 90, 180, 270]
    assert _wait(win, "extract")["count"] == 4 and not list(tmp_path.iterdir())
    preview, result = _wait(win, "preview"), _wait(win, "result")
    assert preview["turned"] == [True] and all(f'id="parta{a}"' in preview["svg"] for a in (0, 90, 180, 270))
    assert result["valid"] and result["count"] == 6 and result["min_gap"] >= 1
    assert {p[2] for p in result["poses"]} <= {0, 90, 180, 270}
    assert apart(session, 1, {"square": 90})
    lines = [m["line"] for m in win.posted if m["type"] == "log"]
    assert not any(line.startswith("支撑 · square · 投影 100 mm²") for line in lines)
    assert "支撑 · square · 投影 100 mm²" in caplog.text
    win.kw["on_message"](dict(type="apply", **request()))
    wait_closed(cap)
    assert not reg["errors"] and len(reg["items"]) == 6
    # The same support again: neither another count nor the applied layout needs a new slice.
    reg["instances"][:] = reg["instances"][:1]
    del reg["items"][1:]
    reg["items"][0].update(offset=[100, 100, 5], rotation_deg=[0, 0, 90])
    win = open_window(cap, reg)
    cap.active.session.join()
    assert not start(cap, win, **request(max_count=3))
    assert _wait(win, "result")["count"] == 3 and len(reg["slicer"].runs) == 1
    close(cap, win)


@pytest.mark.parametrize("change, again", [("nothing", False), ("preset", True), ("object", True), ("tower", True),
                                           ("moved", False), ("lifted", True)])
def test_what_needs_a_new_slice(orca, change, again):
    cap, win, reg = opened(orca)
    cap.active.session.join()
    reg["settings"].update(enable_prime_tower="1", wipe_tower_x="200", wipe_tower_y="200", filament_colour="#000;#fff")
    close(cap, win)
    win = open_window(cap, reg)
    cap.active.session.join()
    assert start(cap, win, **request())
    close(cap, win)
    if change == "preset":
        reg["preset"]["tree_support_branch_angle"] = "37"
    elif change == "object":
        reg["overrides"] = {"support_type": "normal(auto)"}
    elif change == "tower":     # a second filament turns the tower on, and support follows the object's layers
        reg["parts"] = [dict(type="part", filament=1), dict(type="part", filament=2)]
    elif change == "moved":
        reg["matrix"][0, 3] = reg["items"][0]["offset"][0] = 130
    elif change == "lifted":
        reg["matrix"][2, 3] = reg["items"][0]["offset"][2] = 9
    win = open_window(cap, reg)
    cap.active.session.join()
    assert start(cap, win, **request(max_count=2)) is again
    assert _wait(win, "result")["count"] == 2
    close(cap, win)


def test_hidden_settings_are_only_trusted_within_one_window(orca):
    pkg, reg = orca
    reg["painted"] = True
    cap, win, reg = opened(orca)
    cap.active.session.join()
    assert start(cap, win, **request())
    assert not start(cap, win, **request(max_count=2))
    win.close()
    wait_closed(cap)
    win = open_window(cap, reg)
    cap.active.session.join()
    assert not any(m["type"] == "restore" for m in win.posted)  # the paint may have changed since
    assert start(cap, win, **request())
    close(cap, win)


def test_support_cache_hits_are_debug_data_and_each_round_has_one_timing_line(orca):
    cap, win, reg = opened(orca)
    session = cap.active.session
    session.join()
    assert start(cap, win, **request())
    first = session.debug_runs[-1]
    assert first["counts"]["support_cache_hits"] == 0 and first["counts"]["support_slices"] == 1
    assert "support" in first["seconds"]
    assert not start(cap, win, **request())
    second = session.debug_runs[-1]
    assert second["counts"]["support_requested"] == second["counts"]["support_cache_hits"] == 4
    assert "support" not in second["seconds"] and "support_slices" not in second["counts"]
    lines = [line for m in win.posted if m["type"] == "log" for line in m["line"].splitlines()]
    assert len([line for line in lines if "耗时 ·" in line]) == 1
    assert not any("支撑轮廓 ·" in line and "用时" in line for line in lines)
    close(cap, win)


def test_hidden_support_continue_rechecks_and_keeps_the_qualified_best(orca):
    from orcanest import outcome, tighten

    reg = orca[1]
    reg["painted"] = True
    cap, win, reg = opened(orca)
    session = cap.active.session
    session.join()
    assert start(cap, win, **request())
    first, baseline, improved = session.elapsed, session.baseline, session.last_improved
    before = session.result
    assert before.count == 6
    assert not start(cap, win, **request(time_limit=3))
    after = session.result
    assert after.count == 6 and outcome.verified(after.job, after.params, after.placements)
    assert apart(session, 1, {"square": 90})
    if after.placements == before.placements:
        assert after.source == "previous"
    else:
        # Continue may finish an interrupted half-turn on the same support cache.
        old = tighten.measure(before.job, before.placements, before.report)
        new = tighten.measure(after.job, after.placements, after.report)
        assert after.source == "search" and new.better(old, old.edge, old.edge)
    assert session.baseline is baseline and session.elapsed >= first and session.last_improved == improved
    assert session.debug_runs[-1]["counts"]["support_cache_hits"] == 4
    assert "support_slices" not in session.debug_runs[-1]["counts"]
    close(cap, win)


def test_fresh_hidden_support_geometry_starts_a_new_baseline(orca, monkeypatch):
    reg = orca[1]
    reg["painted"] = True
    cap, win, reg = opened(orca)
    session = cap.active.session
    session.join()
    assert start(cap, win, **request())
    before = session.baseline
    reg["slicer"].parts["square"] = (SQUARE, lambda angle: [[(0, 0), (55, 0)]])
    from orcanest.nesting import Nester
    monkeypatch.setattr(Nester, "_prefer_improvement", lambda self: None)
    monkeypatch.setattr(Nester, "_search", lambda self: None)
    close(cap, win)
    win = open_window(cap, reg)
    cap.active.session.join()
    session = cap.active.session
    assert start(cap, win, **request())
    assert session.baseline is not before and session.baseline.count == before.count
    assert session.result.report.ok
    close(cap, win)


def test_stop_before_and_during_the_slice(orca, tmp_path):
    cap, win, reg = opened(orca)
    session = cap.active.session
    session.join()
    send = win.kw["on_message"]
    send(dict(type="start", **request()))
    send({"type": "cancel"})
    assert win.posted[-1] == dict(type="status", state="idle", continuable=True, text="已停止")
    send({"type": "copy"})      # was on its way already
    assert not reg["exports"] and not session.busy
    reg["slicer"].hang = True
    send(dict(type="start", **request()))
    send({"type": "copy"})
    until(lambda: reg["slicer"].runs)
    assert list(tmp_path.iterdir()) and session.busy
    send({"type": "cancel"})
    session.join()
    assert reg["slicer"].killed and win.posted[-1]["text"] == "已停止" and not list(tmp_path.iterdir())
    # Closing the window ends the slicer as well.
    reg["slicer"].killed = False
    send(dict(type="start", **request()))
    send({"type": "copy"})
    until(lambda: len(reg["slicer"].runs) == 2)
    win.close()
    session.join()
    wait_closed(cap)
    assert reg["slicer"].killed and not list(tmp_path.iterdir())


def test_failures_are_explained_and_leave_nothing_behind(orca, tmp_path):
    cap, win, reg = opened(orca)
    session = cap.active.session
    session.join()
    send = win.kw["on_message"]
    reg["fail"] = "export"
    send(dict(type="start", **request()))
    send({"type": "copy"})
    assert win.posted[-1] == dict(type="error", message="disk full", retain=False) and not list(tmp_path.iterdir())
    del reg["fail"]
    reg["slicer"].fails = lambda printed: any(round(p[1]) == 180 for p in printed)
    send(dict(type="start", **request()))
    send({"type": "copy"})
    session.join()
    message = win.posted[-1]["message"]
    assert "「square」90°" in message and "the mesh is broken" in message and "避让支撑" in message
    assert session.result is None and not list(tmp_path.iterdir())
    # The way out works without a slice. Quarter turns stay.
    runs = len(reg["slicer"].runs)
    assert not start(cap, win, **request(avoid_supports=False))
    assert _wait(win, "result")["count"] == 6 and len(reg["slicer"].runs) == runs
    assert _wait(win, "preview")["turned"] == [False] and session.result.job.footprints[0].angles == (0, 90, 180, 270)
    close(cap, win)


def test_only_directions_that_are_allowed_are_sliced(orca):
    cap, win, reg = opened(orca)
    session = cap.active.session
    session.join()
    assert start(cap, win, **request(hold=True))
    assert [round(p[1]) for p in reg["slicer"].runs[0]] == [90]
    assert {p[2] for p in _wait(win, "result")["poses"]} == {0}
    # The others are fetched once they are needed.
    assert not start(cap, win, **request(rotation_step="360"))
    assert start(cap, win, **request(rotation_step="180"))
    assert _wait(win, "extract")["count"] == 1 and session.result.job.footprints[0].angles == (0, 180)
    assert start(cap, win, **request(rotation_step="45"))
    assert _wait(win, "extract")["count"] == 2 and session.result.job.footprints[0].angles == (0, 90, 180, 270)
    close(cap, win)


def test_mixed_plate_with_fixed_support(orca):
    pkg, reg = orca
    reg["settings"] = {}
    add_model(pkg, reg, 7, "clip", 17, 6, [(100, 60)], overrides={"enable_support": "1"})
    add_model(pkg, reg, 9, "plain", 20, 8, [(20, 20)])
    cap, win, reg = opened(orca)
    session = cap.active.session
    session.join()
    assert [o["support"] for o in _wait(win, "loaded")["objects"]] == [False, True, False]
    # The supported part stays where it is. Only its own direction is needed.
    assert start(cap, win, **request({"42": 1, "9": 1}, max_count=3))
    assert [p[:1] for p in reg["slicer"].runs[0]] == [("clip",)]
    job = session.result.job
    fixed, = job.obstacles
    from shapely import affinity
    assert fixed.buffer(.01).contains(affinity.translate(drawn(box(0, 0, 17, 6), branch(0)), 100, 60))
    assert job.fixed_models[0].area == pytest.approx(102) and job.footprints[0].angles == ()
    assert _wait(win, "result")["sets"] == 3
    # Now it takes part, next to parts that turn freely.
    assert start(cap, win, **request({"42": 1, "7": 1}, max_count=2))
    result = _wait(win, "result")
    assert result["valid"] and result["sets"] == 2 and _wait(win, "extract")["count"] == 3
    assert [fp.angles for fp in session.result.job.footprints] == [(), (0, 90, 180, 270)]
    assert {p[2] for p in result["poses"] if p[3] == 1} <= {0, 90, 180, 270}
    close(cap, win)


@pytest.mark.parametrize("second, left", [(1, 94), (2, 100)])
def test_prints_enlarged_to_make_up_for_shrinkage(orca, second, left, caplog):
    caplog.set_level("DEBUG", logger="orcanest.solver")
    pkg, reg = orca
    # Filaments that disagree switch it off, even though the part that is sliced needs only one of them.
    reg["settings"] = {"filament_shrink": "94%,100%", "filament_colour": "#000;#fff"}
    reg["project"] = {"filament_shrink": ["94%", "100%"]}
    reg["parts"] = [dict(type="part", filament=second)]
    add_model(pkg, reg, 7, "clip", 17, 6, [(100, 60)], overrides={"enable_support": "1"})
    cap, win, reg = opened(orca)
    session = cap.active.session
    session.join()
    assert start(cap, win, **request({"7": 1}, max_count=8))
    copy = json.loads(reg["slicer"].copies[0]["Metadata/project_settings.config"])
    assert copy["filament_shrink"] == [f"{left}%"] * 2
    assert _wait(win, "result")["count"] == 8 and apart(session, 1, {"clip": 0}, 100 / left)
    assert session.result.job.obstacles[0].area == pytest.approx(100 * (100 / left) ** 2)
    assert not any("收缩率 94%" in m["line"] for m in win.posted if m["type"] == "log")
    assert ("收缩率 94%" in caplog.text) is (left != 100)
    close(cap, win)


def test_directions_that_do_not_fit_are_left_out(orca):
    pkg, reg = orca
    reg["settings"].update(printable_area="0x0,60x0,60x24,0x24")
    reg["matrix"][:2, 3] = reg["items"][0]["offset"][:2] = [20, 12]
    long = lambda angle: [[(0, 0), (30 * math.cos(math.radians(angle)), 30 * math.sin(math.radians(angle)))]]
    reg["slicer"].parts["square"] = SQUARE, long
    cap, win, reg = opened(orca)
    session = cap.active.session
    session.join()
    start(cap, win, **request(max_count=1, margin=1))
    result = _wait(win, "result")
    # Turned by 90 degrees on the plate, so 90 and 270 lie along the bed.
    assert session.result.job.footprints[0].angles == (90, 270) and result["count"] == 1
    assert "0° 后连同支撑放不进热床" in result["hints"] and "180°" in result["hints"] and result["cap"] == ""
    start(cap, win, **request(hold=True, margin=1))
    assert win.posted[-1]["message"] == "「square」连同支撑放不进热床"
    close(cap, win)


def saved(reg):
    entry, = json.loads(reg["config"])["clearances"].values()
    return entry


def test_reserves_from_before_are_asked_about_once(orca, tmp_path):
    pkg, reg = orca
    reg["path"] = str(tmp_path / "kit.3mf")

    def reopen(value, unsure):
        win = open_window(cap, reg)
        cap.active.session.join()
        obj, = _wait(win, "loaded")["objects"]
        assert (obj["clearance"], obj["unsure"]) == (value, unsure)
        return win, win.kw["on_message"]

    cap, win, reg = opened(orca)
    cap.active.session.join()
    send = win.kw["on_message"]
    send(dict(type="preferences", params={"clearances": {"42": 8.1}}))
    close(cap, win)
    config = json.loads(reg["config"])
    for entry in config["clearances"].values():
        del entry["besides_support"]    # as 0.5 saved it
    reg["config"] = json.dumps(config)
    win, send = reopen(8.1, True)
    # Without real support it still serves its purpose, so the question stays open.
    start(cap, win, **request(avoid_supports=False, clearances={"42": 8.1}))
    close(cap, win)
    assert saved(reg)["besides_support"] is False
    win, send = reopen(8.1, True)
    send(dict(type="preferences", params={"avoid_supports": True}))
    send(dict(type="preferences", params={"clearances": {"42": 8.1}}))      # Keep
    close(cap, win)
    win, send = reopen(8.1, False)
    send(dict(type="preferences", params={"avoid_supports": False}))
    send(dict(type="preferences", params={"clearances": {"42": 8.1}}))      # unchanged
    close(cap, win)
    win, send = reopen(8.1, False)
    send(dict(type="preferences", params={"clearances": {"42": 12}}))       # may be meant for the support
    close(cap, win)
    win, send = reopen(12, True)
    send(dict(type="preferences", params={"avoid_supports": True}))
    send(dict(type="preferences", params={"clearances": {"42": 0}}))        # Clear
    close(cap, win)
    assert "clearances" not in json.loads(reg["config"])
    win, send = reopen(0, False)
    close(cap, win)


BAR = box(-100, -10, 100, 10)


def bar(orca):
    """The square as a bar of 200 mm, without a turn. ``pose`` changes the matrix that Orca gives."""
    pkg, reg = orca
    reg["vertices"][:, :2] = [[-100, -10], [100, -10], [100, 10], [-100, 10]]
    reg["instances"][0].rotation = lambda: (0, 0, 0)
    reg["items"][0]["rotation_deg"] = [0, 0, 0]

    def pose(linear):
        reg["matrix"][:3, :3] = linear
        scale = float(np.linalg.norm(linear[:, 0]))
        reg["instances"][0].scaling_factor = lambda: (scale,) * 3
        reg["items"][0]["scale"] = [scale] * 3
        reg["slicer"].parts["square"] = affinity.scale(BAR, scale, scale, origin=(0, 0)), lambda angle: [[(0, 0), (5, 0)]]

    pose(np.eye(3))
    return reg, pose


def test_a_slightly_larger_part_gets_its_own_outline(orca):
    """4 µm on each side. With the outline from before, the exact check took 2.996 mm for 3 mm."""
    from orcanest import validator
    from orcanest.project3mf import Placement
    reg, pose = bar(orca)
    cap, win, reg = opened(orca)
    for scale in 1, 1.00004:
        pose(np.eye(3) * scale)
        close(cap, win)
        win = open_window(cap, reg)
        session = cap.active.session
        session.join()
        assert start(cap, win, **request(max_count=1, hold=True)), "sliced for every size"
        job = session.result.job
        # Its left edge is 3 mm from the edge of the bed at 100 %, so 2.996 mm at 100.004 %.
        report = validator.check(job.footprints, [Placement(0, 103, 100)], job.bed.shape, 1, 3)
        assert report.ok is (scale == 1) and report.min_edge == pytest.approx(3 - 100 * (scale - 1), abs=1e-6)
    close(cap, win)


def test_noise_and_quarter_turns_need_no_new_slice(orca):
    reg, pose = bar(orca)
    cap, win, reg = opened(orca)
    cap.active.session.join()
    assert start(cap, win, **request(max_count=1))
    noise = np.random.default_rng(1)
    for angle in 0, 90, 180, 270:
        for size in 0, 1e-9:
            close(cap, win)
            pose(rotation_z(angle)[:3, :3] + noise.uniform(-size, size, (3, 3)))
            win = open_window(cap, reg)
            cap.active.session.join()
            assert not start(cap, win, **request(max_count=1)), (angle, size)
    assert len(reg["slicer"].runs) == 1
    close(cap, win)
