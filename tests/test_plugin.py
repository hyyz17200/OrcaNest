"""Plugin glue tested against a stub of Orca's embedded ``orca`` module."""

import importlib
import json
import os
import subprocess
import struct
import sys
import threading
import time
import copy
from types import SimpleNamespace as NS
import numpy as np
import types

import pytest
from shapely.geometry import box

from slicer import Slicer, export


class _Win:
    def __init__(self, **kw):
        self.kw, self.posted, self.open = kw, [], True

    def post(self, obj):
        self.posted.append(obj)

    def close(self):
        self.open = False
        self.kw["on_close"]()

    def is_open(self):
        return self.open


def _fake_orca():
    orca = types.ModuleType("orca")
    reg = {"caps": [], "plugins": [], "perms": None, "windows": []}

    class base:
        pass

    class ScriptPluginCapabilityBase:
        def __init__(self, *a, **k):
            pass

        def get_config(self):
            return reg.get("config", "{}")

        def save_config(self, config):
            reg["config"] = config
            return True

    class ExecutionResult:
        @staticmethod
        def success(message="", data=""):
            return ("ok", message)

        skipped = success

    def create_window(**kw):
        w = _Win(**kw)
        reg["windows"].append(w)
        return w

    class _Bundle:
        def full_config_value(self, k):
            return {"printable_area": "0x0,256x0,256x256,0x256", "bed_exclude_area": "0x0",
                    **reg.get("settings", {})}.get(k)

        def current_process_preset(self):
            return NS(config_keys=lambda: list(reg["preset"]), config_value=reg["preset"].get)

        current_printer_preset = current_process_preset

        def current_filament_presets(self):
            return [self.current_process_preset(), None]

    orca.base = base
    orca.script = types.SimpleNamespace(ScriptPluginCapabilityBase=ScriptPluginCapabilityBase)
    orca.ExecutionResult = ExecutionResult
    orca.plugin = lambda cls: reg["plugins"].append(cls) or cls
    orca.register_capability = lambda cls: reg["caps"].append(cls)
    orca.request_permissions = lambda **kw: reg.__setitem__("perms", kw)
    reg.update(calls=[], errors=[], closed=False, plate=0, current=0, origin=[0, 0],
               first_origin=[0, 0], locked=False, other_plates={}, preset={"tree_support_branch_angle": "45"}, exports=[],
               platform="windows", displays=[dict(x=0, y=0, width=3840, height=2100, scale=1.25, primary=True)])
    matrix = np.eye(4)
    matrix[:3, 3] = [100, 100, 5]
    matrix[:2, :2] = [[0, -1], [1, 0]]
    reg["matrix"] = matrix
    v = np.array([[-5., -5, 0], [5, -5, 0], [5, 5, 0], [-5, 5, 0]])
    reg["vertices"] = v
    mesh = NS(vertices=lambda: v, triangles=lambda: np.array([[0, 1, 2], [0, 2, 3]]))
    vol = NS(id=lambda: 64, matrix=lambda: np.eye(4), is_model_part=lambda: True, config_keys=lambda: [],
             facets_count=lambda: 2, mesh=lambda: mesh, type=lambda: "ModelVolumeType.ModelPart")
    inst = NS(id=lambda: 55, matrix=matrix.copy, printable=True, offset=lambda: matrix[:3, 3],
              rotation=lambda: (0, 0, np.pi/2), scaling_factor=lambda: (1, 1, 1), mirror=lambda: (1, 1, 1))
    reg["instances"] = [inst]
    obj = NS(id=lambda: 42, name="square", printable=True, instances=lambda: reg["instances"], volumes=lambda: [vol],
             config_keys=lambda: list(reg.get("overrides", {})), config_value=lambda k: reg["overrides"][k],
             is_fdm_support_painted=lambda: reg.get("painted", False), has_custom_layering=lambda: False,
             is_cut=lambda: reg.get("cut", False))
    model = NS(current_plate_index=lambda: reg["current"], id=lambda: 1, objects=lambda: [obj])
    items = [dict(index=0, id=55, scale=[1,1,1], mirrored=False, printable=True, offset=[100, 100, 5], rotation_deg=[0, 0, 90])]
    reg["items"] = items

    def call(name, args):
        reg["calls"].append((name, args))
        if name == "app_state":
            return dict(tab="prepare", plates={"current": reg["current"]}, printer_technology="FFF",
                        platform=reg["platform"], displays=reg["displays"], window=dict(position=[100, 50], size=[1500, 900]),
                        selection=dict(objects=[0]), project=dict(name="Unsaved", path=reg.get("path", "")),
                        notifications=reg.get("notifications", []))
        if name == "plate_list":
            return {"items": [dict(index=i, name="", current=i == reg["current"], locked=reg["locked"],
                                   origin=reg["origin"] if i else reg["first_origin"], print_sequence=reg.get("sequence", "by layer"),
                                   wipe_tower=[10 + i*50, 200], **reg.get("grouping", {})) for i in range(3)]}
        if name == "view_set":
            assert not reg["windows"][-1].open and args == {"tab": "prepare"}
            return args
        if name == "app_wait":
            return {"satisfied": True}
        if name == "object_list":
            groups = {}
            for item in items:
                owner = reg["other_plates"].get(item["id"], reg["plate"])
                groups.setdefault(owner, []).append(copy.deepcopy(item))
            parts = reg.get("parts", [{"type": "part", "filament": 1}])
            return dict(plates=[dict(index=p, objects=[dict(index=0, id=42, parts=parts, instances=g, **reg.get("row", {}))])
                                for p, g in groups.items()], outside=[])
        assert not reg["windows"][-1].open
        if name in ("undo", "plate_slice"):
            return reg[name](args)
        assert args["object_id"] == 42 and args["object"] == 0
        if name == "object_set_instances" and reg.get("fail") == "count":
            raise RuntimeError("failure")
        if name == "object_set_instances" and args["count"] > len(items):
            if reg.get("cut"):
                raise RuntimeError("A cut object keeps its number of instances.")
            if not all(item["printable"] for item in items):
                raise RuntimeError("Make every instance of the object printable first.")
        reg["history"].append((items, copy.deepcopy(items)))
        if name == "object_set_instances":
            del items[args["count"]:]
            for i in range(len(items), args["count"]):      # at the pose of the last one, wherever it is
                items.append(dict(items[-1], index=i, id=55+i))
                if plate := reg["other_plates"].get(items[-2]["id"]):
                    reg["other_plates"][55+i] = plate
            return {"instances": len(items)}
        assert name == "object_transform"
        i = args["instance"]
        if reg.get("fail") == i:
            if not reg.get("fail_late"):
                reg["history"].pop()
            raise RuntimeError("failure")
        assert args["instance_id"] == items[i]["id"]
        items[i].update(offset=args["position"], rotation_deg=args["rotate"])
        reg["other_plates"].pop(items[i]["id"], None)
        return {"plate": reg["plate"], "offset": args["position"]}

    def undo(args):
        assert args == {"history": "project"}
        if reg["history"] and not reg.get("stuck"):
            store, old = reg["history"].pop()
            store[:] = old
        return {"level": "success"}

    def plate_slice(args):
        assert args["plates"] == reg["plate"]
        return dict(status="done", plates=[dict(index=reg["plate"], outcome="ok", time="1h 2m", filament_g=12.34)])

    def export_3mf_copy(path):
        assert reg["windows"][-1].open
        reg["exports"].append(path)
        if reg.get("fail") == "export":
            raise RuntimeError("disk full")
        export(path, [(o.name, [i.matrix() for i in o.instances()]) for o in model.objects()], reg.get("project"))

    def storage():
        if reg["windows"] and reg["windows"][-1].open:
            raise RuntimeError("plugin.storage() must be called from a plugin callback")
        return reg.get("storage")

    reg.update(history=[], undo=undo, plate_slice=plate_slice, notes=[])
    progress = NS(update=lambda *a: True, close=lambda: reg.update(closed=True))
    orca.host = NS(app_language=lambda: "zh_CN", ui=NS(create_window=create_window, WINDOW_MODAL=1,
                         create_progress_dialog=lambda *args: progress,
                         message=lambda *args, **kw: reg["errors"].append(args[0]),
                         push_notification=lambda *args: reg["notes"].append(args),
                         NotificationLevel=NS(HintNotificationLevel="hint", WarningNotificationLevel="warning",
                                              RegularNotificationLevel="regular")),
                   plugin=NS(storage=storage), plater=lambda: NS(export_3mf_copy=export_3mf_copy),
                   tools=NS(call=call), preset_bundle=lambda: _Bundle(), model=lambda: model)
    return orca, reg


@pytest.fixture
def plugin_mod(monkeypatch):
    orca, reg = _fake_orca()
    monkeypatch.setitem(sys.modules, "orca", orca)
    for m in [m for m in sys.modules if m.startswith("orcanest")]:
        monkeypatch.delitem(sys.modules, m)
    pkg = importlib.import_module("orcanest")
    # Most tests reach their limit at once. Do not spend seconds on a tighter group in each of them.
    importlib.import_module("orcanest.nesting").Nester.pull_together = lambda *args: []
    # Host glue tests model no further layout found. Native fixed-count probes run in test_tighten.
    def no_more_time(solver, *args):
        solver.deadline = 0
        return []
    monkeypatch.setattr(importlib.import_module("orcanest.tighten"), "trial", no_more_time)
    yield pkg, reg
    for m in [m for m in sys.modules if m.startswith("orcanest")]:
        sys.modules.pop(m, None)


def _wait(win, kind, timeout=60):
    t = time.time()
    while time.time() - t < timeout:
        for m in win.posted:
            if m["type"] == kind:
                return m
            if m["type"] == "error":
                raise AssertionError(m["message"])
        time.sleep(0.05)
    raise AssertionError(f"no {kind} message; got {[m['type'] for m in win.posted]}")


def opened(plugin_mod):
    pkg, reg = plugin_mod
    assert pkg.OrcaNestPlugin in reg["plugins"]
    pkg.OrcaNestPlugin().register_capabilities()
    assert reg["perms"] == {"threading": True, "tools": True, "process": [pkg._compat.program()]}
    assert reg["caps"] == [pkg.OrcaNestScript]
    cap = pkg.OrcaNestScript()
    return cap, open_window(cap, reg), reg


def open_window(cap, reg):
    cap.execute()
    win = reg["windows"][-1]
    assert win.kw["style"] == 1
    win.kw["on_message"]({"type": "ready", "width": win.kw["width"] - 14, "height": win.kw["height"] - 37})
    return win


def solved(plugin_mod):
    cap, win, reg = opened(plugin_mod)
    session = cap.active.session
    assert _wait(win, "loaded")["objects"][0]["eligible"]
    session.join()
    win.kw["on_message"]({"type": "start", "recipe": {"42": 1},
                          "params": {"max_count": 12, "time_limit": 2}})
    vertices = reg["vertices"].copy()
    reg["vertices"][:] = 0  # after the fresh preflight, solver must own a copy
    result = _wait(win, "result")
    session.join()
    reg["vertices"][:] = vertices
    assert "<svg" in _wait(win, "preview")["svg"]
    assert result["count"] == len(result["poses"]) == 12 and result["valid"]
    return cap, win, reg


def wait_closed(cap):
    for _ in range(200):
        if cap.active is None:
            return
        time.sleep(.01)
    pytest.fail("worker did not exit")


def test_orca_without_host_tools_is_refused(plugin_mod, monkeypatch):
    """Orca 2.5 can install the plugin from Orca Cloud but has no tools to call."""
    pkg, reg = plugin_mod
    monkeypatch.delattr(sys.modules["orca"].host, "tools")
    with pytest.raises(RuntimeError, match="2.6 or later"):
        pkg.OrcaNestPlugin().register_capabilities()
    assert reg["perms"] is None and not reg["caps"]


def test_plugin_registration_and_flow(plugin_mod):
    cap, win, reg = solved(plugin_mod)
    places = cap.active.session.result.placements
    win.kw["on_message"]({"type": "apply", "recipe": {"42": 1}, "params": {"max_count": 12, "time_limit": 2}})
    wait_closed(cap)
    assert not reg["errors"] and reg["closed"]
    assert len(reg["items"]) == 12
    for inst, p in zip(reg["items"], places):
        assert inst["offset"] == pytest.approx([p.x, p.y, 5])
        assert inst["rotation_deg"] == pytest.approx([0, 0, 90+p.angle])


def test_loading_asks_the_user_nothing(tmp_path):
    """Orca would ask about files opened by handle, the computer's name as network access, and other programs."""
    code = """
import platform, sys
from orcanest._compat import import_packingsolver, quiet_imports
asked = []
sys.addaudithook(lambda event, args: asked.append((event, args)) if event.startswith(("socket", "subprocess"))
                 or event == "open" and isinstance(args[0], int) else None)
def no_answer(*args):       # Windows has a service for questions about the system. It may be off or too slow.
    raise OSError
platform._wmi_query = no_answer
with quiet_imports():
    from orcanest import orca_bridge, session
    import_packingsolver()
assert "shapely" in sys.modules and not asked, asked
assert platform.node() and not sys.dont_write_bytecode
"""
    env = {**os.environ, "PYTHONPYCACHEPREFIX": str(tmp_path)}      # as after a fresh installation
    env.pop("PYTHONDONTWRITEBYTECODE", None)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    done = subprocess.run([sys.executable, "-c", code], env=env, cwd=root, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_live_burst_before_stop_and_final_validation(plugin_mod, monkeypatch, caplog):
    caplog.set_level("DEBUG", logger="orcanest.solver")
    cap, win, reg = opened(plugin_mod)
    session = cap.active.session
    session.join()
    from orcanest.nesting import Nester
    from orcanest.project3mf import Placement

    waiting = threading.Event()

    def burst(solver):
        layout = [Placement(90, 12 + i % 10 * 20, 12 + i // 10 * 20) for i in range(70)]
        solver._improve(layout[:1], "first")
        solver._improve(layout[:15], "better")
        solver._improve(layout + [layout[-1]], "best with one overlap")
        waiting.set()
        solver.cancel.wait(5)

    monkeypatch.setattr(Nester, "_search", burst)
    send = win.kw["on_message"]
    send({"type": "start", "recipe": {"42": 1}, "params": {"max_count": 100}})
    try:
        assert waiting.wait(3)
        assert session.busy and session.result is None
        until(lambda: any(m["type"] == "progress" for m in win.posted))
        assert not any(m["type"] == "log" and "当前最佳" in m["line"] for m in win.posted)
        assert "当前最佳" in caplog.text
        preview = _wait(win, "preview")
        assert 'id="part"' in preview["svg"] and 'id="copies"' in preview["svg"]
        snapshots = [m["poses"] for m in win.posted if m["type"] == "progress"]
        assert [len(p) for p in snapshots] == [70]       # display is batched after every exact check
        assert not any("精确校验后保留 70 件" in m["line"] for m in win.posted if m["type"] == "log")
        assert "精确校验后保留 70 件" in caplog.text
        assert len(reg["items"]) == 1
    finally:
        send({"type": "cancel"})
        session.join()
    result = _wait(win, "result")
    assert result["valid"] and result["solver_count"] == 71
    assert len(result["poses"]) == result["count"] == 70
    # The same layout, moved to the middle in one piece.
    assert np.array(result["poses"]) - snapshots[-1] == pytest.approx(np.tile([26, 56, 0, 0], (70, 1)))
    win.close()
    wait_closed(cap)


def test_bad_params_reported(plugin_mod):
    cap, win, reg = opened(plugin_mod)
    cap.active.session.join()
    win.kw["on_message"]({"type": "start", "recipe": {"42": 1}, "params": {"spacing": "-1"}})
    assert win.posted[-1]["message"] == "「间距」必须在 0 到 50 之间"
    win.kw["on_message"]({"type": "start", "recipe": {"42": 1}, "params": {"margin": ""}})
    assert win.posted[-1]["message"] == "「边距」请输入数字"
    win.close()
    wait_closed(cap)
    assert all(not name.startswith("object_t") for name, _ in reg["calls"])


def test_changed_model_blocks_apply(plugin_mod):
    cap, win, reg = solved(plugin_mod)
    reg["matrix"][0, 3] += 1
    win.kw["on_message"]({"type": "apply", "recipe": {"42": 1}, "params": {"max_count": 12, "time_limit": 2}})
    assert win.posted[-1]["type"] == "error"
    win.close()
    wait_closed(cap)
    assert len(reg["items"]) == 1


def test_change_during_modal_handoff(plugin_mod):
    cap, win, reg = solved(plugin_mod)
    reg["items"][0]["id"] += 1
    win.kw["on_message"]({"type": "apply", "recipe": {"42": 1}, "params": {"max_count": 12, "time_limit": 2}})
    wait_closed(cap)
    assert reg["closed"] and reg["errors"] and len(reg["items"]) == 1


def test_partial_failure_stops_and_unlocks(plugin_mod):
    cap, win, reg = solved(plugin_mod)
    reg.update(fail=3, stuck=True)
    win.kw["on_message"]({"type": "apply", "recipe": {"42": 1}, "params": {"max_count": 12, "time_limit": 2}})
    wait_closed(cap)
    assert reg["closed"] and "3/12" in reg["errors"][0]
    assert sum(name == "object_transform" for name, _ in reg["calls"]) == 4
    assert not reg["notes"]


@pytest.mark.parametrize("late", [False, True])
def test_failed_apply_is_rolled_back_without_touching_earlier_history(plugin_mod, late):
    cap, win, reg = solved(plugin_mod)
    before = copy.deepcopy(reg["items"])
    user = (reg["items"], [dict(before[0], offset=[1, 2, 3])])  # an edit the user made earlier
    reg["history"].append(user)
    reg.update(fail=3, fail_late=late)
    win.kw["on_message"](dict(type="apply", **REQUEST))
    wait_closed(cap)
    assert "已恢复" in reg["errors"][0] and reg["closed"]
    assert reg["items"] == before and reg["history"] == [user]
    # Nothing changed in the end, so the layout is still on offer.
    del reg["fail"]
    win, kinds = reopened(cap, reg)
    assert "restore" in kinds and "result" in kinds
    win.kw["on_message"](dict(type="apply", **REQUEST))
    wait_closed(cap)
    assert len(reg["items"]) == 12


def test_unfinished_call_is_not_rolled_back(plugin_mod):
    cap, win, reg = solved(plugin_mod)
    host = sys.modules["orca"].host
    real = host.tools.call

    def call(name, args):
        if name == "object_transform" and args["instance"] == 2:
            return dict(status="blocked_by_dialog", job="j9")
        return real(name, args)

    host.tools.call = call
    win.kw["on_message"](dict(type="apply", **REQUEST))
    wait_closed(cap)
    assert "j9" in reg["errors"][0] and "2/12" in reg["errors"][0]
    assert not any(name == "undo" for name, _ in reg["calls"])


BUSY = "The UI thread is busy and did not run the call; it was not run, so it is safe to retry"


def test_calls_that_orca_was_too_busy_for_are_repeated(plugin_mod):
    cap, win, reg = solved(plugin_mod)
    host = sys.modules["orca"].host
    real, refused = host.tools.call, []

    def call(name, args):
        step = name, args.get("instance")
        if args.get("instance", 3) == 3 and step not in refused:
            refused.append(step)
            raise RuntimeError(BUSY)
        return real(name, args)

    host.tools.call = call
    win.kw["on_message"](dict(type="apply", **REQUEST, slice=True))
    wait_closed(cap)
    assert {"object_set_instances", "object_transform", "plate_slice"} <= {name for name, _ in refused}
    assert not reg["errors"] and len(reg["items"]) == 12
    assert sum(name == "object_transform" for name, _ in reg["calls"]) == 12
    level, text, *_ = reg["notes"][0]
    assert level == "hint" and "1h 2m" in text


def test_only_calls_that_did_nothing_are_repeated(plugin_mod):
    from orcanest.orca_bridge import command
    calls = []

    def host(message):
        def call(name, args):
            calls.append(name)
            raise RuntimeError(message)
        return NS(tools=NS(call=call))

    with pytest.raises(RuntimeError, match="safe to retry"):
        command(host(BUSY), "app_state", wait=.5)
    assert 2 <= len(calls) <= 4
    calls.clear()
    with pytest.raises(RuntimeError, match="already ran"):
        command(host("Part of this call already ran, but the UI thread then did not run its next step"), "app_state")
    assert len(calls) == 1


def applied(plugin_mod, **extra):
    cap, win, reg = solved(plugin_mod)
    before = copy.deepcopy(reg["items"])
    win.kw["on_message"](dict(type="apply", **REQUEST, **extra))
    wait_closed(cap)
    assert not reg["errors"] and len(reg["items"]) == 12
    return cap, reg, before


def until(check):
    for _ in range(300):
        if check():
            return
        time.sleep(.01)
    pytest.fail("timed out")


def test_undo_link_takes_the_whole_layout_back(plugin_mod):
    cap, reg, before = applied(plugin_mod)
    level, text, link, click = reg["notes"].pop()
    assert (level, link) == ("hint", "撤销排版") and "12 件" in text
    assert click() is True
    until(lambda: reg["notes"])
    assert reg["items"] == before and not reg["errors"] and not reg["history"]
    assert "已撤销" in reg["notes"][0][1]
    count = len(reg["calls"])
    click()  # a second click does nothing
    time.sleep(.05)
    assert len(reg["calls"]) == count


def test_undo_link_refuses_after_later_edits(plugin_mod):
    cap, reg, before = applied(plugin_mod)
    reg["items"][5]["offset"] = [1, 1, 5]
    reg["notes"][0][3]()
    until(lambda: reg["errors"])
    assert "Ctrl+Z" in reg["errors"][0] and len(reg["items"]) == 12
    assert not any(name == "undo" for name, _ in reg["calls"])
    assert cap.active is None


def test_apply_and_slice_reports_statistics(plugin_mod):
    cap, reg, before = applied(plugin_mod, slice=True)
    level, text, *_ = reg["notes"][0]
    assert level == "hint" and "1h 2m" in text and "12.3 g" in text
    names = [name for name, _ in reg["calls"]]
    assert names.index("plate_slice") > len(names) - 1 - names[::-1].index("object_transform")


CLOSE = "%1% is too close to others, and collisions may be caused."
TOWER = "Prime tower is too close to others, and collisions may be caused.\n"


def catalogue(messages):
    """A compiled translation file as Orca ships them."""
    pairs = sorted((k.encode(), v.encode()) for k, v in {"": "Content-Type: text/plain; charset=UTF-8\n", **messages}.items())
    at, tables, data = 28 + 16 * len(pairs), [], b""
    for column in zip(*pairs):
        for text in column:
            tables += [len(text), at + len(data)]
            data += text + b"\0"
    return struct.pack(f"<7I{len(tables)}I", 0x950412de, 0, len(pairs), 28, 28 + 8 * len(pairs), 0, 0, *tables) + data


@pytest.mark.parametrize("language, folder", [("zh_CN", "zh_CN"), ("de_DE", "de"), ("en_US", None)])
@pytest.mark.parametrize("extra, reported", [
    ([], False),                                                        # only the hulls
    (["Warning:\nsquare has floating regions Jump to [square]"], True),  # and a real warning
    ([TOWER], True),                                                    # Orca puts this one into the same message
])
def test_only_the_convex_hull_warning_is_expected(plugin_mod, monkeypatch, tmp_path, language, folder, extra, reported):
    # Every interlocked layout has it. Notifications have a type, but its numbers differ between nightlies.
    texts = {CLOSE: CLOSE, TOWER: TOWER}
    if folder:
        texts = {CLOSE: "%1%离其它对象太近，可能会发生碰撞。", TOWER: "擦拭塔离其他对象太近，可能会发生碰撞。\n"}
        path = tmp_path / "resources" / "i18n" / folder / "OrcaSlicer.mo"
        path.parent.mkdir(parents=True)
        path.write_bytes(catalogue(texts))
    monkeypatch.setattr(sys, "executable", str(tmp_path / "orca-slicer.exe"))
    sys.modules["orca"].host.app_language = lambda: language
    lines = [texts[CLOSE].replace("%1%", name) for name in ("square", "clip v2.stl", "square")]
    tower = "".join(texts[TOWER] for text in extra if text == TOWER)
    notes = ["WARNING:\n" + "\n".join(lines) + tower + " Jump to [square]", *(text for text in extra if text != TOWER)]
    plugin_mod[1]["plate_slice"] = lambda args: dict(
        status="done", plates=[dict(index=0, outcome="ok", time="5m", filament_g=1)],
        notifications=[dict(level="warning", text=text) for text in notes])
    cap, reg, before = applied(plugin_mod, slice=True)
    level, text, *_ = reg["notes"][0]
    assert "5m" in text and level == ("warning" if reported else "hint")
    assert ("警告" in text or "warnings" in text) == reported


@pytest.mark.parametrize("reply, expected", [
    (dict(status="done", plates=[dict(index=0, outcome="cancelled")]), "切片已取消"),
    (dict(status="done", plates=[dict(index=0, outcome="error", error="boom")]), "boom"),
    (dict(status="superseded", plates=[]), "superseded"),
    (dict(status="done", plates=[dict(index=0, outcome="ok", time="5m", filament_g=1)],
          notifications=[dict(level="warning", text="Conflicts of G-code paths")]), "警告"),
])
def test_slice_problems_keep_layout_and_undo_link(plugin_mod, reply, expected):
    plugin_mod[1]["plate_slice"] = lambda args: reply
    cap, reg, before = applied(plugin_mod, slice=True)
    level, text, _, click = reg["notes"].pop()
    assert level == "warning" and expected in text
    click()
    until(lambda: reg["items"] == before)


def test_off_plate_not_target(plugin_mod):
    plugin_mod[1]["plate"] = 1
    cap, win, reg = opened(plugin_mod)
    assert "第 1 盘" in win.posted[-1]["message"]
    win.close()
    wait_closed(cap)


@pytest.mark.parametrize("plate, shift", [(1, (307.2, 0)), (2, (0, -307.2)), (2, (307.2, -307.2))])
def test_plate_local_geometry_and_world_positions(plugin_mod, plate, shift):
    reg = plugin_mod[1]
    reg.update(plate=plate, current=plate, first_origin=[-128, -128],
               origin=[s - 128 for s in shift])
    reg["matrix"][:2, 3] += shift
    reg["items"][0]["offset"] = reg["matrix"][:3, 3].tolist()
    cap, win, reg = solved(plugin_mod)
    assert win.kw["title"] == f"OrcaNest · Unsaved · 第 {plate+1} 盘"
    project = cap.active.session.project
    assert project.project_settings["wipe_tower_x"] == 10 + plate * 50
    assert project.objects["42"].items[0].transform[:2, 3] == pytest.approx([100, 100])
    places = cap.active.session.result.placements
    win.kw["on_message"]({"type": "apply", "recipe": {"42": 1}, "params": {"max_count": 12, "time_limit": 2}})
    wait_closed(cap)
    assert not reg["errors"]
    for inst, point in zip(reg["items"], places):
        assert inst["offset"] == pytest.approx([point.x + shift[0], point.y + shift[1], 5])


@pytest.mark.parametrize("key,value", [("locked", True), ("current", 1), ("first_origin", [50, 0])])
def test_changed_plate_blocks_write(plugin_mod, key, value):
    reg = plugin_mod[1]
    reg.update(plate=2, current=2)
    cap, win, reg = solved(plugin_mod)
    reg[key] = value
    win.kw["on_message"]({"type": "apply", "recipe": {"42": 1}, "params": {"max_count": 12, "time_limit": 2}})
    # A switched plate is detected before closing the preview. Locks and
    # origins can only be read by the worker once the modal has closed.
    if key == "current":
        assert "已变化" in _wait(win, "error")["message"]
        win.close()
    wait_closed(cap)
    if key != "current":
        assert reg["errors"] and reg["closed"]
    assert not any(name in ("object_transform", "object_set_instances") for name, _ in reg["calls"])


def add_sibling(reg, plate):
    n = len(reg["items"])
    sibling = copy.copy(reg["instances"][0])
    sibling.id = lambda: 55 + n
    reg["instances"].append(sibling)
    reg["items"].append(dict(reg["items"][0], id=55+n, index=n))
    reg["other_plates"][55+n] = plate


def test_only_local_instances_are_moved(plugin_mod):
    reg = plugin_mod[1]
    reg.update(plate=1, current=1)
    add_sibling(reg, 1)
    add_sibling(reg, 2)
    reg["other_plates"][55] = 0
    old = copy.deepcopy(reg["items"])
    cap, win, reg = solved(plugin_mod)
    assert _wait(win, "loaded")["objects"][0]["instances"] == 1
    win.kw["on_message"]({"type": "apply", "recipe": {"42": 1}, "params": {"max_count": 12, "time_limit": 2}})
    wait_closed(cap)
    assert not reg["errors"]
    assert len(reg["items"]) == 14
    assert all(reg["items"][i] == old[i] for i in [0, 2])
    assert [a["instance"] for name, a in reg["calls"] if name == "object_transform"] == [1, *range(3, 14)]


def test_shrink_never_deletes_another_plates_instance(plugin_mod):
    """The last check before writing, whatever the window has let through."""
    reg = plugin_mod[1]
    for _ in range(11):
        add_sibling(reg, 0)
    add_sibling(reg, 1)
    cap, win, reg = solved(plugin_mod)
    session = cap.active.session
    session.result.placements.pop()
    with pytest.raises(ValueError, match="其他盘"):
        session.project.plan(sys.modules["orca"].host, session.result)
    assert len(reg["items"]) == 13
    win.close()
    wait_closed(cap)


def test_preferences_survive_close_without_solving_and_ignore_tower(plugin_mod):
    cap, win, reg = opened(plugin_mod)
    cap.active.session.join()
    settings = dict(max_count="", spacing=2.3, margin=4, time_limit=25, rotation_step=45, hold=True, avoid_supports=False,
                    slice=False)
    win.kw["on_message"]({"type": "preferences", "params": dict(settings, avoid_prime_tower=True, object=42)})
    win.kw["on_message"]({"type": "preferences", "params": {"spacing": "", "rotation_step": 57, "hold": 1,
                                                            "avoid_supports": "no"}})
    win.close()
    wait_closed(cap)
    assert json.loads(reg["config"]) == {"params": settings}
    win = open_window(cap, reg)
    cap.active.session.join()
    assert _wait(win, "init")["params"] == settings
    win.close()
    wait_closed(cap)


def test_preferences_use_valid_fields_only(plugin_mod):
    pkg, reg = plugin_mod
    reg["config"] = json.dumps({"params": {"margin": -5, "spacing": 2.5, "time_limit": "NaN",
                                         "max_count": 5.6, "rotation_step": 123, "avoid_prime_tower": True},
                                "other": 17})
    cap, win, reg = opened(plugin_mod)
    cap.active.session.join()
    assert _wait(win, "init")["params"] == {"spacing": 2.5}
    win.kw["on_message"]({"type": "preferences", "params": {"time_limit": 50}})
    win.close()
    wait_closed(cap)
    assert json.loads(reg["config"]) == {"params": {"spacing": 2.5, "time_limit": 50}, "other": 17}


def screen(width, height, scale=1, x=0, primary=True):
    return dict(x=x, y=0, width=width, height=height, scale=scale, primary=primary)


@pytest.mark.parametrize("platform, displays, expected", [
    ("windows", [screen(3840, 2100, 1.25)], (1320, 1000)),
    ("windows", [screen(1920, 1040)], (1152, 832)),
    ("windows", [screen(1366, 728)], (920, 600)),
    ("windows", [screen(1080, 1880)], (1080, 1000)),    # upright
    ("macos", [screen(1512, 944, 2)], (1075, 755)),     # already in the units of the window
    ("windows", [screen(1366, 728, x=-1366), screen(1920, 1040, primary=False)], (1152, 832)),      # where Orca is
    ("windows", [screen(800, 600, x=5000, primary=False), screen(1920, 1040, x=9000)], (1152, 832)),
    ("windows", [], (920, 600)),
])
def test_window_fits_the_screen_that_orca_is_on(plugin_mod, platform, displays, expected):
    plugin_mod[1].update(platform=platform, displays=displays)
    cap, win, reg = opened(plugin_mod)
    assert (win.kw["width"], win.kw["height"]) == expected
    cap.active.session.join()
    win.close()
    wait_closed(cap)
    assert "config" not in reg      # Only a size that the user chose is kept.


def test_size_and_column_width_are_remembered(plugin_mod):
    cap, win, reg = opened(plugin_mod)
    win.kw["on_message"]({"type": "size", "width": 1486, "height": 1163})
    win.kw["on_message"]({"type": "column", "width": 410})
    cap.active.session.join()
    win.close()
    wait_closed(cap)
    chosen = {"view": {"size": [1500, 1200], "column": 410}}
    assert json.loads(reg["config"]) == chosen
    for display, expected in ((screen(1366, 728), (1366, 728)), (screen(3840, 2100), (1500, 1200))):
        reg["displays"] = [display]
        win = open_window(cap, reg)
        assert (win.kw["width"], win.kw["height"]) == expected and _wait(win, "init")["column"] == 410
        cap.active.session.join()
        win.close()
        wait_closed(cap)
        assert json.loads(reg["config"]) == chosen


@pytest.mark.parametrize("sliced", [True, False])
def test_the_last_way_to_apply_is_remembered(plugin_mod, sliced):
    cap, reg, _ = applied(plugin_mod, slice=sliced)
    assert json.loads(reg["config"])["params"]["slice"] is sliced


def test_an_empty_limit_is_none(plugin_mod):
    cap, win, reg = opened(plugin_mod)
    session = cap.active.session
    session.join()
    win.kw["on_message"](dict(type="start", recipe={"42": 1}, params={"max_count": "", "time_limit": 1}))
    session.join()
    assert _wait(win, "result")["count"] >= 400     # 20 x 20, and sometimes one more
    win.close()
    wait_closed(cap)
    assert json.loads(reg["config"])["params"]["max_count"] == ""


@pytest.mark.parametrize("enabled, parts, settings, overrides, expected", [
    (True, [1], {}, {}, False),
    (True, [2, 2], {}, {}, False),
    (True, [1, 2], {}, {}, True),
    (False, [1, 2], {}, {}, False),
    (True, [1, 5], {}, {}, False),
    (True, [1], {"enable_support": "0", "support_filament": "2"}, {}, False),
    (True, [1], {"enable_support": "1", "support_interface_filament": "2"}, {}, True),
    (True, [1], {"enable_support": "1", "support_filament": "2"}, {"enable_support": "0"}, False),
    (True, [2], {}, {"outer_wall_filament_id": "1"}, True),
    (True, [1], {"brim_type": "no_brim", "brim_filament_id": "2"}, {}, False),
    (True, [1, 2], {"print_sequence": "by object"}, {}, False),
    (True, [1], {"timelapse_type": "1"}, {}, True),                             # smooth
    (False, [1], {"timelapse_type": "1"}, {}, False),
    (True, [1], {"enable_wrapping_detection": "1", "wrapping_exclude_area": "145x310,256x310,256x326"}, {}, True),
    (True, [1], {"enable_wrapping_detection": "1"}, {}, False),                 # not on this printer
])
def test_tower_uses_print_assignments(plugin_mod, enabled, parts, settings, overrides, expected):
    reg = plugin_mod[1]
    reg["settings"] = dict(settings, enable_prime_tower=str(int(enabled)), filament_colour="#000000;#ffffff")
    reg["sequence"] = settings.get("print_sequence", "by layer")
    reg["parts"] = [dict(type="part", filament=slot) for slot in parts]
    reg["overrides"] = overrides
    cap, win, reg = opened(plugin_mod)
    cap.active.session.join()
    loaded = _wait(win, "loaded")
    assert loaded["avoid_prime_tower"] is expected
    assert loaded["bed"]["prime_tower"] is enabled
    win.close()
    wait_closed(cap)


@pytest.mark.parametrize("change", [
    dict(parts=[dict(type="part", filament=slot) for slot in (1, 2, 3)]),
    dict(settings={"layer_height": "0.1"}),
    dict(overrides={"layer_height": "0.1"}),
    dict(row={"layer_config_ranges": [{"min_z": 0, "max_z": 1, "values": {"layer_height": "0.1"}}]}),
    dict(row={"layer_height_profile": {"points": 9, "min_height": 0.1, "max_height": 0.3}}),
    dict(grouping={"other_layers_print_sequence": [{"from": 2, "order": [2, 1, 3]}]}),
    dict(settings={"toolchange_ordering": "cyclic"}),
    dict(vertices=[[-5, -5, 0], [5, -5, 0], [5, 5, 200], [-5, 5, 0]]),
])
@pytest.mark.parametrize("tower", [True, False])
def test_tower_has_room_for_the_plate(plugin_mod, change, tower):
    """More filaments, a fixed order of them, thinner layers or a taller print make it larger. A result found
    before is then not offered again."""
    reg = plugin_mod[1]
    reg["settings"] = dict(enable_prime_tower=str(int(tower)), layer_height="0.2", filament_colour="#000;#fff;#f00")
    reg["parts"] = [dict(type="part", filament=slot) for slot in (1, 2)]
    cap, win, reg = solved(plugin_mod)
    before = cap.active.session.project.bed()
    win.close()
    wait_closed(cap)
    change = dict(change)
    vertices = change.pop("vertices", SQUARE)
    reg.update(change, settings={**reg["settings"], **change.get("settings", {})})
    win, kinds = reopened(cap, reg, vertices)
    after = cap.active.session.project.bed()
    if tower:
        assert after.prime_tower.area > before.prime_tower.area * 1.1 and "restore" not in kinds
    else:
        assert after == before and ("restore" in kinds) == (not change.keys().isdisjoint({"settings", "grouping"}))
    win.close()
    wait_closed(cap)


TWO_NOZZLES = {"printable_area": "0x0,70x0,70x42,0x42", "master_extruder_id": "2",
               "extruder_printable_area": "0x0,58x0,58x42,0x42#12x0,70x0,70x42,12x42"}
AUTOMATIC = dict(filament_map_mode="Auto For Flush", filament_map=[1])


@pytest.mark.parametrize("grouping, x, note", [
    (AUTOMATIC, (15, 61), "只有右喷嘴能打到全部零件"),
    (dict(filament_map_mode="Manual", filament_map=[1]), (9, 55), ""),
])
def test_parts_lie_where_the_nozzle_reaches(plugin_mod, grouping, x, note, caplog):
    caplog.set_level("DEBUG", logger="orcanest.solver")
    reg = plugin_mod[1]
    reg.update(settings=TWO_NOZZLES, grouping=grouping)
    cap, win, reg = solved(plugin_mod)      # four columns, too wide for the area that both nozzles reach
    loaded = _wait(win, "loaded")
    assert loaded["bed"]["w"] == 70 and loaded["svg"].count("stroke-dasharray") == 1
    shapes = [box(px - 5, py - 5, px + 5, py + 5).bounds for px, py, *_ in _wait(win, "result")["poses"]]
    assert (min(s[0] for s in shapes), max(s[2] for s in shapes)) == pytest.approx(x, abs=.1)
    assert _wait(win, "result")["cap"] == note
    log = [m["line"] for m in win.posted if m["type"] == "log"]
    assert (note in log) == bool(note) and not any("喷嘴可达范围" in line for line in log)
    assert "喷嘴可达范围" in caplog.text
    # Another grouping does not make the layout stale, as long as the area stays the same.
    before, kinds = cap.active.session.project, {}
    win.close()
    wait_closed(cap)
    for change in dict(filament_map=grouping["filament_map"] + [2]), dict(filament_map_mode="Manual", filament_map=[1, 2]):
        reg["grouping"] = {**grouping, **change}
        win, kinds = reopened(cap, reg)
        same = cap.active.session.project is before
        assert same == ("restore" in kinds) == (change.get("filament_map_mode") in (None, grouping["filament_map_mode"]))
        win.close()
        wait_closed(cap)


def test_fixed_part_beyond_the_main_nozzle(plugin_mod):
    """Orca prints one filament with one nozzle. The left one has to print this part, so all others stay in its reach."""
    pkg, reg = plugin_mod
    reg.update(settings=TWO_NOZZLES, grouping=AUTOMATIC)
    add_model(pkg, reg, 92, "fixed", 4, 30, [(4, 5)])
    cap, win, reg = opened(plugin_mod)
    session = cap.active.session
    session.join()
    params = {"max_count": 12, "time_limit": 2, "spacing": 1, "margin": 2}
    win.kw["on_message"](dict(type="inspect", revision=1, params=params))
    assert _wait(win, "inspection")["svg"].count("<path") == 1      # the other part, off the plate. This one is fine
    win.kw["on_message"](dict(type="start", recipe={"42": 1}, params=params))
    session.join()
    result = _wait(win, "result")
    assert result["valid"] and result["count"] == 9 and result["cap"] == ""
    assert all(14 + 5 <= x <= 56 - 5 for x, *_ in result["poses"])
    assert session.result.job.obstacles[0].bounds == pytest.approx((4, 5, 8, 35))
    win.close()
    wait_closed(cap)


def test_margin_grows_with_the_skirt(plugin_mod):
    pkg, reg = plugin_mod
    reg["settings"] = dict(skirt_loops="2", skirt_distance="3", skirt_height="1", initial_layer_line_width="0.5")
    add_model(pkg, reg, 7, "near the edge", 8, 6, [(3.5, 97)])
    cap, win, reg = solved(plugin_mod)
    note, session = "边距按 4 mm 计算，否则裙边会超出热床", cap.active.session
    assert _wait(win, "result")["hints"] == note and note in [line for m in win.posted if m["type"] == "log" for line in m["line"].splitlines()]
    limit = _wait(win, "preview")["svg"].split('fill="none"')[0].rsplit('d="', 1)[1]       # the dashed line
    assert session.result.params.margin == 4 and "252" in limit and "253" not in limit
    win.kw["on_message"](dict(type="inspect", revision=1, params={"margin": 3}))
    assert _wait(win, "inspection")["count"] == 1
    win.posted.clear()
    win.kw["on_message"]({"type": "start", "recipe": {"42": 1}, "params": {"max_count": 2, "time_limit": 1, "margin": 5}})
    session.join()
    assert _wait(win, "result")["hints"] == "" and session.result.params.margin == 5
    win.close()
    wait_closed(cap)


def test_painting_counts_and_helpers_do_not(plugin_mod):
    reg = plugin_mod[1]
    reg["settings"] = dict(enable_prime_tower="1")
    reg["parts"] = [dict(type="part", filament=1, painted={"mmu": {"2": 15}}),
                    dict(type="support_blocker", filament=3), dict(type="negative", filament=4)]
    cap, win, reg = opened(plugin_mod)
    cap.active.session.join()
    assert _wait(win, "loaded")["filaments"] == [1, 2]
    assert _wait(win, "loaded")["avoid_prime_tower"]
    win.close()
    wait_closed(cap)


@pytest.mark.parametrize("everywhere, plate, sequence, warned", [
    ("1", {}, "by layer", True),
    ("1", {"spiral_mode": False}, "by layer", False),
    ("0", {"spiral_mode": True}, "by layer", True),
    ("1", {"spiral_mode": True}, "by object", False),
])
def test_vase_mode_prints_one_part(plugin_mod, everywhere, plate, sequence, warned):
    reg = plugin_mod[1]
    reg.update(settings={"spiral_mode": everywhere}, grouping=plate, sequence=sequence)
    cap, win, reg = opened(plugin_mod)
    cap.active.session.join()
    assert any("旋转花瓶" in text for text in _wait(win, "loaded")["warnings"]) == warned
    win.close()
    wait_closed(cap)


def test_mixed_filament_prints_with_the_others(plugin_mod):
    """A slot that mixes two filaments needs the prime tower, and a larger one if it splits the layers."""
    reg = plugin_mod[1]
    reg["settings"] = dict(enable_prime_tower="1", layer_height="0.2", filament_colour="#000;#fff;#888",
                           filament_is_mixed="0,0,1", filament_mixed_components=";;1,2")
    reg["parts"] = [dict(type="part", filament=3)]
    cap, win, reg = opened(plugin_mod)
    cap.active.session.join()
    loaded, whole = _wait(win, "loaded"), cap.active.session.project.bed().prime_tower
    assert loaded["filaments"] == [1, 2] and loaded["avoid_prime_tower"]
    win.close()
    wait_closed(cap)
    reg["settings"]["enable_mixed_color_sublayer"] = "1"
    win, _ = reopened(cap, reg)
    assert cap.active.session.project.bed().prime_tower.area > whole.area * 1.1
    win.close()
    wait_closed(cap)


def add_model(pkg, reg, oid, name, width, height, positions, other_plate=False, overrides=None):
    """Add a distinct template, stable IDs and a separate instance list to fake Orca."""
    host = pkg.plugin.orca.host
    model = host.model()
    objects = model.objects()
    idx = len(objects)
    original_call = host.tools.call
    instances, items = [], []
    for i, (x, y) in enumerate(positions):
        uid = oid * 1000 + i
        matrix = np.eye(4)
        matrix[:3, 3] = [x, y, 9]
        instances.append(NS(id=lambda n=uid: n, matrix=matrix.copy, printable=True,
                            offset=lambda m=matrix: m[:3, 3], rotation=lambda: (0, 0, 0),
                            scaling_factor=lambda: (1, 1, 1), mirror=lambda: (1, 1, 1)))
        items.append(dict(index=i, id=uid, scale=[1, 1, 1], mirrored=False, printable=True,
                          offset=[x, y, 9], rotation_deg=[0, 0, 0]))
    mesh = NS(vertices=lambda: np.array([[0., 0, 0], [width, 0, 0], [width, height, 0], [0, height, 0]]),
              triangles=lambda: np.array([[0, 1, 2], [0, 2, 3]]))
    vol = NS(id=lambda: 1000+oid, matrix=lambda: np.eye(4), is_model_part=lambda: True, config_keys=lambda: [],
             facets_count=lambda: 2, mesh=lambda: mesh, type=lambda: "ModelVolumeType.ModelPart")
    objects.append(NS(id=lambda: oid, name=name, printable=True, instances=lambda: instances,
                      volumes=lambda: [vol], config_keys=lambda: list(overrides or {}), config_value=lambda k: overrides[k],
                      is_fdm_support_painted=lambda: False, has_custom_layering=lambda: False, is_cut=lambda: False))
    model.objects = lambda: objects

    def call(action, args):
        if action == "object_list":
            data = original_call(action, args)
            for i, item in enumerate(items):
                plate = 1 if other_plate and i == len(positions)-1 else 0
                data["plates"].append(dict(index=plate, objects=[dict(index=idx, id=oid, parts=[],
                                                                     instances=[copy.deepcopy(item)])]))
            return data
        if args.get("object_id") != oid:
            return original_call(action, args)
        assert args["object"] == idx and not reg["windows"][-1].open
        reg["history"].append((items, copy.deepcopy(items)))
        reg["calls"].append((action, args))
        if action == "object_set_instances":
            del items[args["count"]:]
            items.extend(dict(items[0], index=i, id=oid*1000+i) for i in range(len(items), args["count"]))
            return {}
        assert action == "object_transform"
        item = items[args["instance"]]
        assert item["id"] == args["instance_id"]
        item.update(offset=args["position"], rotation_deg=args["rotate"])
        return dict(plate=0, offset=args["position"])

    host.tools.call = call
    return items


def test_full_kit_and_fixed_model(plugin_mod):
    pkg, reg = plugin_mod
    clips = add_model(pkg, reg, 7, "clip", 17, 6, [(5, 60), (5, 75)])
    lids = add_model(pkg, reg, 91, "lid", 18, 22, [(150, 110)])
    fixed = add_model(pkg, reg, 92, "fixed", 40, 40, [(5, 5)])
    before = copy.deepcopy(fixed)
    cap, win, reg = opened(plugin_mod)
    session = cap.active.session
    session.join()
    loaded = _wait(win, "loaded")
    assert [o["instances"] for o in loaded["objects"]] == [1, 2, 1, 1]
    assert loaded["svg"].count("<use ") == 5
    request = dict(recipe={"7": 2, "42": 1, "91": 1}, params={"max_count": 5, "time_limit": 3})
    win.kw["on_message"](dict(type="start", **request))
    session.join()
    result = _wait(win, "result")
    assert result["valid"] and result["sets"] == 5 and result["count"] == 20
    assert _wait(win, "preview")["ids"] == ["42", "7", "91"]
    for msg in win.posted:
        if msg["type"] in ("progress", "result"):
            counts = [sum(p[3] == i for p in msg["poses"]) for i in range(3)]
            assert counts == [counts[0], 2*counts[0], counts[0]] and counts[0] > 0
    job = session.result.job
    assert len(job.obstacles) == 1
    assert job.obstacles[0].bounds == pytest.approx((5, 5, 45, 45))
    win.kw["on_message"](dict(type="apply", **request))
    wait_closed(cap)
    assert not reg["errors"] and fixed == before
    assert [len(reg["items"]), len(clips), len(lids)] == [5, 10, 5]
    for index, items in enumerate([reg["items"], clips, lids]):
        for item, pose in zip(items, [p for p in result["poses"] if p[3] == index]):
            assert item["offset"] == pytest.approx([pose[0], pose[1], 9 if index else 5])
            assert item["rotation_deg"][2] == pytest.approx(pose[2] + (0 if index else 90))


def test_reserves_for_selected_and_fixed_objects(plugin_mod):
    pkg, reg = plugin_mod
    add_model(pkg, reg, 7, "clip", 17, 6, [(5, 60), (5, 75)])
    fixed = add_model(pkg, reg, 92, "fixed", 40, 40, [(10, 10)])
    before = copy.deepcopy(fixed)
    reg["settings"] = dict(brim_type="outer_only", brim_width="5", brim_object_gap="0.1")
    reg["overrides"] = dict(brim_width="2")
    cap, win, reg = opened(plugin_mod)
    session = cap.active.session
    session.join()
    assert [r["brim"] for r in _wait(win, "loaded")["objects"]] == [2.1, 5.1, 5.1]
    send = win.kw["on_message"]
    params = dict(clearances={"7": 1, "92": 6, "42": 3}, max_count=3, time_limit=3)
    recipe = {"7": 2, "42": 1}
    send(dict(type="start", recipe=recipe, params=params))
    session.join()
    assert _wait(win, "result")["sets"] == 3
    svg = _wait(win, "preview")["svg"]
    assert all(f'stroke-width="{w}.0"' in svg for w in (2, 6, 12))
    job = session.result.job
    assert job.obstacle_clearances == (6,)
    assert [fp.clearance for fp in job.footprints] == [3, 1]
    assert job.obstacles[0].bounds == pytest.approx((10, 10, 50, 50))
    assert job.solver_obstacles[0].bounds[0] <= 4.001
    from orcanest.geometry import place
    shapes = [(place(job.footprints[p.part].exact, p.angle, p.x, p.y),
               job.footprints[p.part].clearance) for p in session.result.placements]
    for i, (s, r) in enumerate(shapes):
        assert s.distance(job.obstacles[0]) >= 6 + r + 2 - .001
        assert s.distance(job.bed.shape.exterior) >= 3 + r - .001
        assert all(s.distance(t) >= r + q + 2 - .001 for t, q in shapes[:i])
    # A fixed object's change must invalidate Apply as well.
    altered = copy.deepcopy(params)
    altered["clearances"]["92"] = 7
    send(dict(type="apply", recipe=recipe, params=altered))
    assert "重新优化" in win.posted[-1]["message"] and win.open
    send(dict(type="apply", recipe=recipe, params=params))
    wait_closed(cap)
    assert fixed == before and not reg["errors"]


def test_preview_spacing_overlap_margin_and_tower_without_running_solver(plugin_mod):
    pkg, reg = plugin_mod
    add_model(pkg, reg, 7, "clip", 8, 6, [(111, 97)])  # gap to square = 6
    reg["settings"] = dict(enable_prime_tower="1", prime_tower_width="25", wipe_tower_wall_type="rectangle")
    add_model(pkg, reg, 9, "near tower", 5, 5, [(40, 205)])
    cap, win, reg = opened(plugin_mod)
    session = cap.active.session
    session.join()
    assert _wait(win, "loaded")["objects"][0]["clearance"] == 0

    def inspect(revision, extras, tower=False, margin=3):
        params = dict(clearances=extras, spacing=2, margin=margin, avoid_prime_tower=tower)
        win.kw["on_message"](dict(type="inspect", revision=revision, params=params))
        result = _wait(win, "inspection")
        win.posted.remove(result)
        assert result["revision"] == revision and not session.busy and session.result is None
        return result

    assert inspect(1, {"42": 2, "7": 2})["count"] == 0
    gap = inspect(2, {"42": 3, "7": 2})
    assert gap["count"] == 1 and "<circle" in gap["svg"]
    overlap = inspect(3, {"42": 5, "7": 2})
    assert overlap["count"] == 1 and 'fill-rule="evenodd"' in overlap["svg"]
    assert inspect(4, {"9": 1}, tower=True)["count"] == 1
    assert inspect(5, {"9": 1}, tower=False)["count"] == 0
    assert inspect(6, {"9": 1}, margin=40)["count"] == 1
    assert not any(m["type"] == "preview" for m in win.posted)
    win.close()
    wait_closed(cap)


def test_reserve_rejects_invalid_input_and_unknown_ids(plugin_mod):
    cap, win, reg = opened(plugin_mod)
    cap.active.session.join()
    for values in ([], None, {"7": 1}, *({"42": x} for x in (-1, True, 51, "1", None, float("nan"), float("inf")))):
        win.kw["on_message"](dict(type="start", recipe={"42": 1}, params={"clearances": values}))
        assert "预留" in win.posted[-1]["message"] and cap.active.session.result is None
    win.close()
    wait_closed(cap)
    assert not reg.get("config")


def test_saved_clearance_scoped_by_path_plate_mesh_and_pose(plugin_mod, tmp_path):
    pkg, reg = plugin_mod
    path = str(tmp_path / "one.3mf")
    reg["path"] = path
    reg["config"] = json.dumps({"other": 12})
    cap, win, reg = opened(plugin_mod)
    cap.active.session.join()
    win.kw["on_message"](dict(type="preferences", params={"clearances": {"42": 3.5}}))
    win.close()
    wait_closed(cap)
    assert path not in reg["config"] and json.loads(reg["config"])["other"] == 12

    def reopen(value, changed=False, reset=False):
        cap = pkg.OrcaNestScript()
        win = open_window(cap, reg)
        cap.active.session.join()
        obj = _wait(win, "loaded")["objects"][0]
        assert obj["clearance"] == value and obj["changed_pose"] is changed
        if reset:
            win.kw["on_message"](dict(type="preferences", params={"clearances": {"42": 0}}))
        win.close()
        wait_closed(cap)

    reg["path"] = str(tmp_path / "two.3mf")
    reopen(0)
    reg.update(path=path, plate=1, current=1)
    reopen(0)
    reg.update(plate=0, current=0)
    reg["vertices"][0, 0] = -7
    reopen(0)
    reg["vertices"][0, 0] = -5
    reg["matrix"][:2, :2] = np.eye(2)
    reg["matrix"][0, 3] = reg["items"][0]["offset"][0] = 101
    reopen(3.5)
    reg["matrix"][0, 0] = 2
    reopen(3.5, changed=True, reset=True)
    reopen(0)
    assert json.loads(reg["config"]) == {"other": 12}


def test_unsaved_reserves_persist_only_within_live_project(plugin_mod):
    pkg, reg = plugin_mod
    cap, win, reg = opened(plugin_mod)
    cap.active.session.join()
    win.kw["on_message"](dict(type="preferences", params={"clearances": {"42": 4.5}}))
    win.close()
    wait_closed(cap)
    assert not reg.get("config")
    for mid, expected in [(1, 4.5), (2, 0)]:
        pkg.plugin.orca.host.model().id = lambda: mid
        win = open_window(cap, reg)
        cap.active.session.join()
        assert _wait(win, "loaded")["objects"][0]["clearance"] == expected
        win.close()
        wait_closed(cap)


def test_same_name_and_geometry_keep_separate_live_values(plugin_mod, tmp_path):
    pkg, reg = plugin_mod
    reg["path"] = str(tmp_path / "pair.3mf")
    add_model(pkg, reg, 7, "clip", 9, 3, [(20, 25)])
    add_model(pkg, reg, 8, "clip", 9, 3, [(20, 35)])
    cap, win, reg = opened(plugin_mod)
    cap.active.session.join()
    win.kw["on_message"](dict(type="preferences", params={"clearances": {"7": 2, "8": 5}}))
    win.close()
    wait_closed(cap)
    assert not reg.get("config")
    win = open_window(cap, reg)
    cap.active.session.join()
    assert [o["clearance"] for o in _wait(win, "loaded")["objects"]] == [0, 2, 5]
    win.close()
    wait_closed(cap)


def test_rapid_edits_coalesced_while_checking(plugin_mod, monkeypatch):
    cap, win, reg = opened(plugin_mod)
    session = cap.active.session
    session.join()
    from orcanest import pipeline

    entered, release, done = threading.Event(), threading.Event(), threading.Event()
    seen = []

    def inspect(projections, extras, *args):
        seen.append(extras["42"])
        entered.set()
        assert release.wait(3)
        if len(seen) == 2:
            done.set()
        return {"svg": "", "count": 0, "more": False}

    monkeypatch.setattr(pipeline, "inspect_plate", inspect)
    try:
        for revision in (1, 2, 3):
            session.inspect(revision, {"clearances": {"42": revision}})
            assert entered.wait(3) and not session.busy
        release.set()
        assert done.wait(3) and seen == [1, 3]
    finally:
        release.set()
        win.close()
        wait_closed(cap)


def test_fixed_conflicts_survive_optimization_preview(plugin_mod):
    pkg, reg = plugin_mod
    add_model(pkg, reg, 7, "clip", 9, 3, [(20, 25), (20, 35)])
    cap, win, reg = opened(plugin_mod)
    session = cap.active.session
    session.join()
    win.kw["on_message"](dict(type="start", recipe={"42": 1},
                              params={"clearances": {"7": 4}, "max_count": 1, "time_limit": 1}))
    session.join()
    assert 'id="fixed-conflicts"' in _wait(win, "preview")["svg"]
    assert _wait(win, "result")["count"] == 1
    win.close()
    wait_closed(cap)


def test_last_object_blocks_all_writes(plugin_mod):
    pkg, reg = plugin_mod
    add_model(pkg, reg, 7, "clip", 12, 6, [(5, 60), (5, 75), (5, 90), (300, 30)], other_plate=True)
    cap, win, reg = opened(plugin_mod)
    session = cap.active.session
    session.join()
    request = dict(recipe={"7": 1, "42": 1}, params={"max_count": 3, "time_limit": 2})
    win.kw["on_message"](dict(type="start", **request))
    session.join()
    assert _wait(win, "result")["sets"] == 3
    # The window never offers a layout with too few clips, so take one set away behind its back.
    for part in 0, 1:
        session.result.placements.remove(next(p for p in session.result.placements if p.part == part))
    win.kw["on_message"](dict(type="apply", **request))
    assert "其他盘" in _wait(win, "error")["message"]
    assert win.open and not any(a in ("object_set_instances", "object_transform") for a, _ in reg["calls"])
    win.close()
    wait_closed(cap)


def test_batch_without_reduction_and_stale_input(plugin_mod):
    cap, win, reg = opened(plugin_mod)
    session = cap.active.session
    session.join()
    send = win.kw["on_message"]
    for bad in ({}, {"42": 0}, {"42": True}, {"42": 1.5}, {"42": 1001}, {"99": 1}):
        send(dict(type="start", recipe=bad, params={}))
        assert win.posted[-1]["type"] == "error"
    params = {"max_count": 3, "time_limit": 2}
    send(dict(type="start", recipe={"42": 10}, params=params))
    session.join()
    assert session.result.sets == 3 and session.result.count == 30
    for recipe, changed in [({"42": 1}, params), ({"42": 10}, dict(params, margin=4))]:
        send(dict(type="apply", recipe=recipe, params=changed))
        assert win.open and "重新优化" in win.posted[-1]["message"]
    win.close()
    wait_closed(cap)


def test_other_plates_reduce_available_sets(plugin_mod):
    reg = plugin_mod[1]
    add_sibling(reg, 1)
    cap, win, reg = opened(plugin_mod)
    session = cap.active.session
    session.join()
    # 999 available slots allow only one 500-piece batch. The geometry
    # need not fit to test the effective search limit.
    win.kw["on_message"](dict(type="start", recipe={"42": 500}, params={"max_count": 10, "time_limit": 1}))
    session.join()
    assert session.result.params.max_count == 1
    assert session.result.count == 0
    win.close()
    wait_closed(cap)


def test_mixed_shrink_and_grow(plugin_mod):
    pkg, reg = plugin_mod
    clips = add_model(pkg, reg, 7, "clip", 12, 6, [(5, 60), (5, 75), (5, 90)])
    cap, win, reg = opened(plugin_mod)
    session = cap.active.session
    session.join()
    request = dict(recipe={"42": 2, "7": 1}, params={"max_count": 2, "time_limit": 2})
    win.kw["on_message"](dict(type="start", **request))
    session.join()
    assert _wait(win, "result")["sets"] == 2
    win.kw["on_message"](dict(type="apply", **request))
    wait_closed(cap)
    assert not reg["errors"] and len(reg["items"]) == 4 and len(clips) == 2


@pytest.mark.parametrize("counts,expected", [
    ([12, 24, 12], [1, 2, 1]), ([6, 9], [2, 3]), ([7], [1]), ([5, 7], [5, 7])
])
def test_initial_recipe_is_reduced_only_on_load(plugin_mod, counts, expected):
    pkg, reg = plugin_mod
    for _ in range(counts[0]-1):
        add_sibling(reg, 0)
    for i, count in enumerate(counts[1:]):
        add_model(pkg, reg, 7+i, "clip", 8, 6, [(10, 5+j*8) for j in range(count)])
    cap, win, reg = opened(plugin_mod)
    cap.active.session.join()
    objects = _wait(win, "loaded")["objects"]
    assert [o["instances"] for o in objects] == counts
    assert [o["quantity"] for o in objects] == expected
    win.close()
    wait_closed(cap)


@pytest.mark.parametrize("language,zh", [
    ("zh_CN", True), ("zh-TW", True), ("zh", True), ("zh_Hans_CN", True),
    ("en_US", False), ("fr_FR", False), ("", False), (None, False),
    ("missing", False), ("error", False), ("preference:zh_CN", True), ("preference:en_US", False)
])
def test_window_language_and_worker_messages(plugin_mod, language, zh):
    import re
    pkg, reg = plugin_mod
    host = pkg.plugin.orca.host
    if language in ("missing", None) or language.startswith("preference:"):
        del host.app_language
        if language and language != "missing":
            real, value = host.tools.call, language.split(":")[1]
            host.tools.call = lambda name, args: (dict(items=[dict(key="language", value=value)])
                                                  if name == "preferences_get" else real(name, args))
    else:
        def language_code():
            if language == "error":
                raise RuntimeError("GUI unavailable")
            return language
        host.app_language = language_code
    reg["sequence"] = "by object"
    cap, win, reg = solved(plugin_mod)
    html = win.kw["html"]
    assert "[hidden]{display:none!important}" in html    # rows set a display of their own
    assert ("开始优化" if zh else "Optimize") in html and "[[" not in html
    if not zh:
        assert not re.search(r"[一-鿿]", html + json.dumps(win.posted, ensure_ascii=False))
    assert ("逐件打印" if zh else "prints by object") in _wait(win, "loaded")["warnings"][0]
    summary = [m["line"] for m in win.posted if m["type"] == "log"][-1]
    assert ("已完成 · 12 件 · 耗时 ·" if zh else "Done · 12 parts · Time ·") in summary
    win.kw["on_message"](dict(type="apply", recipe={}, params={}))
    assert ("重新优化" if zh else "Optimize again") in win.posted[-1]["message"]
    win.close()
    wait_closed(cap)


REQUEST = {"recipe": {"42": 1}, "params": {"max_count": 12, "time_limit": 2}}


SQUARE = [[-5, -5, 0], [5, -5, 0], [5, 5, 0], [-5, 5, 0]]


def reopened(cap, reg, vertices=SQUARE):
    reg["vertices"][:] = vertices  # solved() clears the host's mesh
    win = open_window(cap, reg)
    cap.active.session.join()
    assert _wait(win, "loaded")
    return win, [m["type"] for m in win.posted]


def test_closed_result_is_restored_and_can_be_applied(plugin_mod):
    cap, win, reg = solved(plugin_mod)
    before = _wait(win, "result")
    win.close()
    wait_closed(cap)
    win, kinds = reopened(cap, reg)
    assert kinds.index("loaded") < kinds.index("restore") < kinds.index("preview") < kinds.index("result")
    restored = _wait(win, "restore")
    assert (restored["recipe"], restored["params"]) == (REQUEST["recipe"], REQUEST["params"])
    assert _wait(win, "result") == before
    assert win.posted[-1]["text"] == "已恢复上次结果 · 12 件"
    win.kw["on_message"](dict(type="apply", **REQUEST))
    wait_closed(cap)
    assert not reg["errors"] and len(reg["items"]) == 12
    assert cap.last is None


@pytest.mark.parametrize("change", ["moved", "plate", "settings", "row", "mesh", "discarded"])
def test_stale_result_is_not_restored(plugin_mod, change):
    cap, win, reg = solved(plugin_mod)
    if change == "discarded":
        win.kw["on_message"]({"type": "discard"})
    win.close()
    wait_closed(cap)
    if change == "moved":
        reg["matrix"][0, 3] = reg["items"][0]["offset"][0] = 101
    elif change == "plate":
        reg.update(plate=1, current=1)
    elif change == "settings":
        reg["settings"] = {"enable_support": "1"}
    elif change == "row":
        reg["parts"] = [{"type": "part", "filament": 2}]
    vertices = np.array(SQUARE) * 1.1 if change == "mesh" else SQUARE
    win, kinds = reopened(cap, reg, vertices)
    assert "restore" not in kinds and "result" not in kinds
    assert cap.active.session.result is None
    win.close()
    wait_closed(cap)


def test_a_stopped_search_stays_stopped(plugin_mod, monkeypatch):
    """Its solver may still be running when the next search starts."""
    cap, win, reg = opened(plugin_mod)
    session = cap.active.session
    session.join()
    from orcanest.nesting import Nester
    events = []

    def search(solver):
        events.append(solver.cancel)
        solver.cancel.wait(.3)

    monkeypatch.setattr(Nester, "_search", search)
    send = win.kw["on_message"]
    for k in range(2):
        send(dict(type="start", **REQUEST))
        while len(events) == k:
            time.sleep(.01)
        send({"type": "cancel"})
        session.join()
    assert len(events) == 2 and all(e.is_set() for e in events)
    send(dict(type="start", **REQUEST))
    session.join()
    assert [e.is_set() for e in events] == [True, True, False]
    win.close()
    wait_closed(cap)


def test_closing_during_search_keeps_the_best_layout(plugin_mod, monkeypatch):
    cap, win, reg = opened(plugin_mod)
    cap.active.session.join()
    from orcanest.nesting import Nester
    from orcanest.project3mf import Placement
    found = threading.Event()

    def search(solver):
        solver._improve([Placement(0, 20 + 20 * i, 20) for i in range(5)], "first")
        found.set()
        solver.cancel.wait(5)

    monkeypatch.setattr(Nester, "_search", search)
    win.kw["on_message"](dict(type="start", **REQUEST))
    assert found.wait(3)
    win.close()
    wait_closed(cap)
    win, _ = reopened(cap, reg)
    assert _wait(win, "result")["count"] == 5
    win.close()
    wait_closed(cap)


def test_note_when_the_limit_of_orca_ended_the_search(plugin_mod):
    cap, win, reg = solved(plugin_mod)
    assert _wait(win, "result")["hints"] == ""    # the user knows about their own limit
    session = cap.active.session
    res = session.result
    for params, sets, area, expected in (
            ({"max_count": 40}, 12, 50, "已排到 12 件"), ({"max_count": ""}, 12, 50, "已排到 12 件"), ({}, 1000, 2000, "已排到 1000 件"),
            ({"max_count": ""}, 12, 12, ""), ({"max_count": 40}, 11, 50, "")):
        session.request = session.request[0], params
        res.params.max_count, res.solver_count, res.area_sets = max(sets, 12), sets, area
        note = session._cap_note(res)
        assert note.startswith(expected) and bool(note) == bool(expected) and ("1000" in note) == bool(expected)
    win.close()
    wait_closed(cap)


def test_unexpected_errors_keep_their_type(plugin_mod):
    from orcanest.i18n import chinese
    from orcanest.session import error_text
    token = chinese.set(True)
    try:
        assert error_text(ValueError("请检查")) == "请检查"
        assert error_text(KeyError("x")) == "发生意外错误 · KeyError: 'x'"
    finally:
        chinese.reset(token)
