"""Keep the current layout and only fill the gaps, from Optimize to Undo."""

import copy
import json
import math
from types import SimpleNamespace as NS

import numpy as np
import pytest
from shapely import affinity
from shapely.geometry import box

from slicer import Slicer, drawn
from test_plugin import (_wait, add_model, add_sibling, applied, open_window, opened, plugin_mod, reopened,  # noqa: F401
                         until, wait_closed)

SQUARE = box(-5, -5, 5, 5)


def add_copy(reg, x, y, angle, plate=0):
    """One more square, turned by hand."""
    n, matrix = len(reg["items"]), np.eye(4)
    a = math.radians(angle)
    matrix[:2, :2] = [[math.cos(a), -math.sin(a)], [math.sin(a), math.cos(a)]]
    matrix[:3, 3] = [x, y, 5]
    reg["instances"].append(NS(id=lambda: 55 + n, matrix=matrix.copy, printable=True, offset=lambda: matrix[:3, 3],
                               rotation=lambda: (0, 0, a), scaling_factor=lambda: (1, 1, 1), mirror=lambda: (1, 1, 1)))
    reg["items"].append(dict(reg["items"][0], index=n, id=55 + n, offset=[x, y, 5], rotation_deg=[0, 0, angle]))
    reg["other_plates"][55 + n] = plate


def request(recipe=None, **params):
    return dict(recipe=recipe or {"42": 1}, params={"keep": True, "max_count": 5, "time_limit": 2, **params})


def search(cap, win, req):
    win.posted.clear()
    win.kw["on_message"](dict(type="start", **req))
    if win.posted[-1:] == [{"type": "copy"}]:
        win.kw["on_message"]({"type": "copy"})
    cap.active.session.join()
    return _wait(win, "result")


def writes(reg):
    return [(name, args.get("instance", args.get("count"))) for name, args in reg["calls"]
            if name in ("object_set_instances", "object_transform")]


def close(cap, win):
    win.close()
    wait_closed(cap)


def test_only_adds_and_undoes_it_all(plugin_mod):
    pkg, reg = plugin_mod
    add_copy(reg, 120, 100, 30)
    add_copy(reg, 128, 128, 0)
    add_copy(reg, 60, 60, 45, plate=1)      # the last one is what Orca copies
    clips = add_model(pkg, reg, 7, "clip", 17, 6, [(150, 128), (300, 30)], other_plate=True)
    before = copy.deepcopy((reg["items"], clips))
    cap, win, reg = opened(plugin_mod)
    session = cap.active.session
    session.join()
    req = request()
    result = search(cap, win, req)
    assert result["valid"] and result["count"] == 5 and _wait(win, "preview")["kept"] == 4
    assert win.posted[-1]["text"] == "已完成 · 保留 4 个排版对象 + 新增 5 件"
    kept = [affinity.translate(affinity.rotate(SQUARE, angle, origin=(0, 0)), *xy)
            for angle, xy in ((0, (100, 100)), (30, (120, 100)), (0, (128, 128)))] + [box(150, 128, 167, 134)]
    assert [o.symmetric_difference(k).area for o, k in zip(session.result.job.obstacles, kept)] == pytest.approx([0] * 4, abs=1e-6)
    for x, y, angle, _ in result["poses"]:
        assert all(affinity.translate(affinity.rotate(SQUARE, angle, origin=(0, 0)), x, y).distance(k) >= 2 - .001 for k in kept)
    win.kw["on_message"](dict(type="apply", **req))
    wait_closed(cap)
    assert not reg["errors"] and writes(reg) == [("object_set_instances", 9), *(("object_transform", n) for n in range(4, 9))]
    assert (reg["items"][:4], clips) == before
    for item, (x, y, angle, _) in zip(reg["items"][4:], result["poses"]):
        assert item["offset"] == pytest.approx([x, y, 5]) and item["rotation_deg"] == pytest.approx([0, 0, 90 + angle])
        assert item["id"] not in reg["other_plates"]
    _, text, _, click = reg["notes"].pop()
    assert text == "OrcaNest：已新增 5 件"
    click()
    until(lambda: reg["notes"])
    assert (reg["items"], clips) == before and not reg["errors"] and not reg["history"]


def test_limit_and_sets_count_added_parts_only(plugin_mod):
    pkg, reg = plugin_mod
    for n in range(3):
        add_copy(reg, 20 + 20 * n, 20, 0)
    clips = add_model(pkg, reg, 7, "clip", 17, 6, [(150, 110)])
    before = copy.deepcopy((reg["items"], clips))
    cap, win, reg = opened(plugin_mod)
    cap.active.session.join()
    req = request({"42": 1, "7": 2}, max_count=3)
    result = search(cap, win, req)
    assert (result["sets"], result["count"], _wait(win, "preview")["kept"]) == (3, 9, 5)
    assert win.posted[-1]["text"] == "已完成 · 保留 5 个排版对象 + 新增 3 套，共 9 件"
    win.kw["on_message"](dict(type="apply", **req))
    wait_closed(cap)
    assert not reg["errors"] and (len(reg["items"]), len(clips)) == (4 + 3, 1 + 6)
    assert (reg["items"][:4], clips[:1]) == before


def test_kept_instances_count_towards_the_limit_of_orca(plugin_mod):
    reg = plugin_mod[1]
    for _ in range(996):
        add_sibling(reg, 1)
    cap, win, reg = opened(plugin_mod)
    session = cap.active.session
    session.join()
    assert (session.project.capacity("42"), session.project.capacity("42", keep=True)) == (4, 3)
    result = search(cap, win, request(max_count=""))
    assert result["count"] == 3 and result["hints"].startswith("已新增 3 件") and "1000" in result["hints"]
    close(cap, win)
    for _ in range(3):
        add_sibling(reg, 1)
    win = open_window(cap, reg)
    cap.active.session.join()
    win.kw["on_message"](dict(type="start", **request()))
    assert "1000" in win.posted[-1]["message"]
    close(cap, win)


def test_nothing_added_is_nothing_to_apply(plugin_mod):
    reg = plugin_mod[1]
    reg["settings"] = {"printable_area": "0x0,24x0,24x24,0x24"}
    reg["matrix"][:2, 3] = reg["items"][0]["offset"][:2] = [12, 12]
    cap, win, reg = opened(plugin_mod)
    cap.active.session.join()
    assert search(cap, win, request())["count"] == 0
    win.kw["on_message"](dict(type="apply", **request()))
    assert win.posted[-1]["type"] == "error" and win.open
    close(cap, win)
    assert not writes(reg)


def test_kept_parts_with_conflicts_are_marked_and_do_not_stop_the_search(plugin_mod):
    reg = plugin_mod[1]
    add_copy(reg, 106, 100, 20)     # overlaps the first
    add_copy(reg, 2, 128, 0)        # partly off the bed
    cap, win, reg = opened(plugin_mod)
    cap.active.session.join()
    result = search(cap, win, request())
    assert 'id="fixed-conflicts"' in _wait(win, "preview")["svg"]
    assert result["valid"] and result["count"] == 5 and result["min_gap"] >= 2 - .001 and result["min_edge"] >= 3 - .001
    close(cap, win)


@pytest.mark.parametrize("which, plate, where", [(2, 1, "第 2 盘"), (1, 2, "第 3 盘"), (1, -1, "所有盘之外")])
def test_a_copy_that_does_not_print_is_named_before_the_search(plugin_mod, which, plate, where):
    """Orca adds none while any copy of the object is not printable, wherever it is."""
    reg = plugin_mod[1]
    for n in (1, 2):
        add_copy(reg, 60 * n, 60, 45, plate=plate if n == which else 0)
    reg["instances"][which].printable = reg["items"][which]["printable"] = False
    cap, win, reg = opened(plugin_mod)
    cap.active.session.join()
    win.posted.clear()
    win.kw["on_message"](dict(type="start", **request()))
    assert [m["type"] for m in win.posted] == ["error"] and win.open
    text = win.posted[0]["message"]
    assert "「square」" in text and where in text and "所有副本都可打印" in text
    assert search(cap, win, request(keep=False, max_count=2))["count"] == 2      # nothing new without the option
    close(cap, win)
    with pytest.raises(RuntimeError, match="printable first"):
        plugin_mod[0].plugin.orca.host.tools.call("object_set_instances", {"object_id": 42, "object": 0, "count": 4})


def test_a_cut_object_is_refused_before_the_search(plugin_mod):
    reg = plugin_mod[1]
    reg["cut"] = True
    cap, win, reg = opened(plugin_mod)
    cap.active.session.join()
    win.posted.clear()
    win.kw["on_message"](dict(type="start", **request()))
    assert [m["type"] for m in win.posted] == ["error"] and "切割" in win.posted[0]["message"]
    close(cap, win)


def test_smallest_gap_includes_the_kept_parts(plugin_mod):
    reg = plugin_mod[1]
    reg["settings"] = {"printable_area": "0x0,40x0,40x20,0x20"}
    reg["matrix"][:2, 3] = reg["items"][0]["offset"][:2] = [8, 10]
    cap, win, reg = opened(plugin_mod)
    session = cap.active.session
    session.join()
    result = search(cap, win, request(rotation_step=360, clearances={"42": .5}, max_count=1))
    (x, y, _, _), = result["poses"]
    assert result["min_gap"] == pytest.approx(x - 8 - 10 - 2 * .5, abs=2e-3) and result["min_gap"] >= 2 - .001
    session.result.job.kept = 0     # as without the option: a single new part has no gap to another one
    from orcanest import pipeline
    assert pipeline.run(session.result.job, session.result.params).report.min_gap == float("inf")
    close(cap, win)


def test_only_a_layout_with_kept_parts_gives_up_questions(plugin_mod, monkeypatch):
    from orcanest import pipeline
    seen, real = [], pipeline.Nester
    monkeypatch.setattr(pipeline, "Nester", lambda *a, **k: seen.append(k["give_up"]) or real(*a, **k))
    cap, win, reg = opened(plugin_mod)
    cap.active.session.join()
    for keep in (True, False):
        search(cap, win, request(keep=keep))
    assert seen == [True, False]
    close(cap, win)


def branch(angle):
    a = math.radians(angle)
    return [[(0, 0), (14 * math.cos(a), 14 * math.sin(a))]]


def test_kept_angles_and_their_support_take_one_slice(plugin_mod, tmp_path, monkeypatch):
    pkg, reg = plugin_mod
    reg.update(settings={"enable_support": "1"}, storage=str(tmp_path))
    from orcanest import supports
    slicer = Slicer({"square": (SQUARE, branch)})
    monkeypatch.setattr(supports.subprocess, "Popen", slicer)
    poses = [(100, 100, 90), (140, 100, 17), (100, 140, 203), (140, 140, 17)]
    for pose in poses[1:]:
        add_copy(reg, *pose)
    cap, win, reg = opened(plugin_mod)
    session = cap.active.session
    session.join()
    result = search(cap, win, request(spacing=1))
    assert len(slicer.runs) == 1 and sorted(round(p[1]) for p in slicer.runs[0]) == [0, 17, 90, 180, 203, 270]
    assert result["valid"] and result["count"] == 5 and len(session.result.job.obstacles) == 4
    assert {p[2] for p in result["poses"]} <= {0, 90, 180, 270}
    real = [affinity.translate(drawn(SQUARE, branch(a), a), x, y)
            for x, y, a in poses + [(x, y, 90 + a) for x, y, a, _ in result["poses"]]]
    assert all(a.distance(b) >= 1 - .001 for i, a in enumerate(real) if i >= 4 for b in real[:i])
    close(cap, win)


def test_a_kept_instance_that_moved_takes_the_layout_back(plugin_mod):
    reg = plugin_mod[1]
    add_copy(reg, 120, 100, 30)
    before = copy.deepcopy(reg["items"])
    cap, win, reg = opened(plugin_mod)
    cap.active.session.join()
    search(cap, win, request())
    host = plugin_mod[0].plugin.orca.host
    real = host.tools.call

    def call(name, args):
        reply = real(name, args)
        if name == "object_transform" and args["instance"] == 3:
            reg["items"][1]["offset"] = [121, 100, 5]
        return reply

    host.tools.call = call
    win.kw["on_message"](dict(type="apply", **request()))
    wait_closed(cap)
    assert "保持不动" in reg["errors"][0] and "已恢复" in reg["errors"][0] and reg["items"] == before


def test_switch_belongs_to_the_window_and_its_result(plugin_mod):
    cap, win, reg = opened(plugin_mod)
    cap.active.session.join()
    win.kw["on_message"](dict(type="preferences", params={"keep": True, "spacing": 2.5}))
    search(cap, win, request())
    before = _wait(win, "preview")
    close(cap, win)
    assert "keep" not in json.loads(reg["config"])["params"]
    win, kinds = reopened(cap, reg)
    assert "keep" not in _wait(win, "init")["params"] and _wait(win, "restore")["params"]["keep"] is True
    restored = _wait(win, "preview")
    assert all(restored[k] == v for k, v in before.items() if k not in ("elapsed", "last_improved", "poses", "improved"))
    assert restored["improved"] is cap.active.session.found_better
    assert restored["elapsed"] > 0 and win.posted[-1]["text"] == "已恢复上次结果 · 保留 1 个排版对象 + 新增 5 件"
    win.kw["on_message"](dict(type="apply", **request()))
    wait_closed(cap)
    assert not reg["errors"] and len(reg["items"]) == 6


def test_off_moves_the_instances_on_the_plate(plugin_mod):
    reg = plugin_mod[1]
    add_copy(reg, 120, 100, 30)
    add_copy(reg, 60, 60, 45, plate=1)
    cap, win, reg = opened(plugin_mod)
    cap.active.session.join()
    req = request(keep=False)
    assert search(cap, win, req)["count"] == 5 and _wait(win, "preview")["kept"] == 0
    assert not cap.active.session.result.job.obstacles
    win.kw["on_message"](dict(type="apply", **req))
    wait_closed(cap)
    assert not reg["errors"] and reg["notes"][0][1] == "OrcaNest：已排入 5 件"
    assert writes(reg) == [("object_set_instances", 6), *(("object_transform", n) for n in (0, 1, 3, 4, 5))]


def test_many_kept_parts_become_few_obstacles(monkeypatch):
    """The solver gets stuck on hundreds of them."""
    from orcanest import pipeline
    from orcanest.geometry import rotation_z
    from orcanest.project3mf import BuildItem, Component, ObjectInfo, Scene

    class Plate(Scene):
        project_settings = {"printable_area": ["0x0", "256x0", "256x256", "0x256"]}

        def _mesh(self, path, objectid):
            return np.array([[-6., -6, 0], [6, -6, 0], [6, 6, 0], [-6, 6, 0]]), np.array([[0, 1, 2], [0, 2, 3]])

    plate, items = Plate(), []
    for k in range(14 * 14):
        if k % 14 not in (6, 7) or k // 14 not in (6, 7):       # a gap in the middle, 30 mm wide
            matrix = rotation_z(0)
            matrix[:2, 3] = 12 + 14 * (k % 14), 12 + 14 * (k // 14)
            items.append(BuildItem("1", matrix, ""))
    plate.objects = {"1": ObjectInfo("1", "tile", [Component("", "m", np.eye(4))], {}, items)}
    job = pipeline.prepare(plate, {"1": 1}, keep=True)
    assert job.kept == len(job.obstacles) == 192 and len(job.solver_obstacles) == 2
    assert not any(o.interiors for o in job.solver_obstacles)       # the solver would fill them
    import shapely
    blocked = shapely.union_all(job.solver_obstacles)
    assert all(blocked.buffer(1e-6).contains(o) for o in job.obstacles) and not blocked.intersects(box(90, 90, 116, 116))
    result = pipeline.run(job, pipeline.NestParams(max_count=4, spacing=2, margin=3, time_limit=5))
    assert result.report.ok and result.count == 4
