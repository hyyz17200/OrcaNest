"""OrcaSlicer Script capability, also registered by Orca in Speed Dial."""
from __future__ import annotations

from .i18n import chinese, count_text, host_language, is_chinese, tr

import json
import threading
import time
import traceback

import orca

from . import __version__
from ._compat import program, quiet_imports
from .ui_page import page_html


class OrcaNestScript(orca.script.ScriptPluginCapabilityBase):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.active = None
        self.temporary_clearances = {}
        self.outlines = {}  # support outlines, as long as Orca runs
        self.projected = None  # outlines of the parts themselves, just as long
        self.last = None  # session of a window closed without applying
        self.undo = None  # the newest applied layout's undo link

    def get_name(self):
        return "OrcaNest"

    def execute(self):
        language = host_language(orca.host)
        chinese.set(is_chinese(language))
        if self.active is not None:
            return orca.ExecutionResult.skipped(tr("OrcaNest is already open", "OrcaNest 已打开"))
        try:
            self.active = Window(self, language)
            self.active.open()
        except Exception as exc:
            self.active = None
            traceback.print_exc()
            return orca.ExecutionResult.skipped(str(exc))
        # Only a Script worker and threads it starts inherit tool-call permission.
        # A thread started by the WebView's on_message callback cannot write.
        threading.Thread(target=self._finish, args=(self.active,), daemon=True,
                         name="OrcaNest apply").start()
        return orca.ExecutionResult.success("OrcaNest")

    def _finish(self, window):
        chinese.set(window.lang_zh)
        undo = None
        try:
            window.finish()
            if window.plan is not None:
                undo = window.apply()
        except Exception as exc:
            traceback.print_exc()
            orca.host.ui.message(str(exc), "OrcaNest", icon="error")
        finally:
            self.last = None if undo else window.session
            self.active = None
        if undo:
            undo.wait()


class UndoLink:
    """Take the layout back from the link in Orca's notification."""

    def __init__(self, capability, change):
        self.capability = capability
        self.change = change
        self.event = threading.Event()
        self.clicked = False
        if capability.undo is not None:
            capability.undo.event.set()  # only the newest layout can be taken back
        capability.undo = self

    def click(self):
        # This runs on the UI thread, which may not call tools. Wake the worker.
        self.clicked = True
        self.event.set()
        return True

    def notify(self, text, warning=False):
        ui = orca.host.ui
        # A hint stays for five minutes, a warning until it is closed.
        level = ui.NotificationLevel.WarningNotificationLevel if warning else ui.NotificationLevel.HintNotificationLevel
        ui.push_notification(level, text, tr("Undo layout", "撤销排版"), self.click)

    def wait(self):
        self.event.wait()
        cap = self.capability
        if cap.undo is not self or not self.clicked:
            return
        cap.undo = None
        try:
            if cap.active is not None:
                raise RuntimeError(tr("OrcaNest is busy. Undo step by step with Ctrl+Z.", "OrcaNest 正在运行，请用 Ctrl+Z 逐步撤销"))
            from .orca_bridge import undo
            cap.active = self
            try:
                undo(orca.host, self.change)
            finally:
                cap.active = None
            orca.host.ui.push_notification(orca.host.ui.NotificationLevel.RegularNotificationLevel,
                                           tr("OrcaNest: layout undone", "OrcaNest：已撤销排版，恢复到应用前"))
        except Exception as exc:
            traceback.print_exc()
            orca.host.ui.message(str(exc), "OrcaNest", icon="error")


class Window:
    def __init__(self, capability, language):
        with quiet_imports():
            from . import orca_bridge  # noqa: F401, for the methods below
            from .pipeline import SharedOutlines
            from .session import Session
        if capability.projected is None:
            capability.projected = SharedOutlines()
        self.language = language
        self.lang_zh = chinese.get()
        self.capability = capability
        self.config = {}
        self.params = {}
        self.view = {}      # the size, column width and open sections that the user chose
        self.session = Session(self.post)
        self.closed = threading.Event()
        self.last = capability.last
        self.plan = None
        self.slice = False
        self.win = None

    def open(self):
        started = time.perf_counter()
        from .orca_bridge import command, current_plate, inventory
        from .session import preferences
        state = command(orca.host, "app_state")
        if state["printer_technology"] != "FFF":
            raise ValueError(tr("Open an FFF project to use OrcaNest.", "请在 FFF 工程中运行 OrcaNest"))
        self.plate = current_plate(orca.host)
        self.rows = inventory(orca.host)
        if not self.rows:
            raise ValueError(tr("Add a model first.", "请先添加模型"))
        self.path = state["project"].get("path") or ""
        self.storage = orca.host.plugin.storage()   # not available to window callbacks
        config = json.loads(self.capability.get_config())
        self.config = config if isinstance(config, dict) else {}
        self.params = preferences(self.config.get("params"))
        view = self.config.get("view")
        self.view = view.copy() if isinstance(view, dict) else {}
        self.size = self._size(state)
        name = state["project"]["name"] or tr("Untitled project", "未命名工程")
        self.win = orca.host.ui.create_window(
            html=page_html(self.lang_zh), title=f"OrcaNest · {name} · {self.plate.label}",
            width=self.size[0], height=self.size[1],
            style=orca.host.ui.WINDOW_MODAL, on_message=self.on_message, on_close=self.on_close)
        self.session.read_seconds += time.perf_counter() - started

    def _check_current(self):
        from .orca_bridge import LiveProject, _changed, signature
        started = time.perf_counter()
        old = self.session.project
        # WebView callbacks may read native model APIs but may not call host
        # tools. Keep plate/inventory tool checks in the authorized apply worker.
        if signature(orca.host) != old.stamp:
            self.session.discard()
            raise ValueError(_changed())
        current = LiveProject(orca.host, self.rows, self.plate)
        if not old.same_as(current, allow_unshared=True):
            self.session.discard()
            raise ValueError(_changed())
        # Keep this modal window's project identity and private support keys.
        # Cross-window reuse of hidden inputs remains forbidden by same_as().
        self.session.read_seconds += time.perf_counter() - started

    def _size(self, state) -> tuple[int, int]:
        """The size the user gave the window last, or one that shows the whole bed beside the controls."""
        from .orca_bridge import screen_size
        try:
            most = screen_size(state)
        except (KeyError, IndexError):
            most = 1280, 720
        height = min(max(.8 * most[1], 600), 1000)
        size = self.view.get("size") or (height + 320, height)
        return tuple(int(min(wanted, limit)) for wanted, limit in zip(size, most))

    def on_close(self, *args):
        self.closed.set()
        self.session.cancel()

    def post(self, payload):
        if not self.closed.is_set():
            self.win.post(payload)

    def on_message(self, msg):
        chinese.set(self.lang_zh)
        kind = None
        try:
            from .session import preferences
            if isinstance(msg, str):
                msg = json.loads(msg)
            kind = msg.get("type")
            if self.closed.is_set() or self.plan is not None:
                return
            if kind in ("copy", "cancel", "discard", "apply") and msg.get("run") != self.session._client_run:
                if kind == "apply" and msg.get("run") is not None:
                    # The page drops this answer if it has moved on to another run since.
                    self.post({"type": "error", "run": msg["run"], "retain": False, "message": tr(
                        "This layout was not applied, because it no longer matches the window. Optimize again.",
                        "这个布局和窗口的状态对不上，没有应用。请重新优化")})
                return
            if (kind == "start" and msg.get("run") is not None and self.session._client_run is not None
                    and msg["run"] <= self.session._client_run):
                return
            if kind == "ready" and self.session.project is None:
                started = time.perf_counter()
                self.frame = self.size[0] - msg["width"], self.size[1] - msg["height"]
                from .orca_bridge import LiveProject
                project = LiveProject(orca.host, self.rows, self.plate)
                self.session.read_seconds += time.perf_counter() - started
                self.post({"type": "init", "params": self.params.copy(), "column": self.view.get("column", 0),
                           "advanced": self.view.get("advanced") is True, "log": self.view.get("log") is True})
                self.session.load(project, self.path, self.config, self.capability.temporary_clearances,
                                  self.last, self.capability.outlines, self.capability.projected)
                self.last = self.capability.last = None
            elif kind == "preferences":
                self.params.update(preferences(msg.get("params")))
                if self.session.memory and "clearances" in msg.get("params", {}):
                    from .clearance import parse
                    self.session.memory.update(parse(msg["params"]["clearances"], self.session.project.objects),
                                               self.params.get("avoid_supports", True))
            elif kind == "size":
                self.view["size"] = [msg["width"] + self.frame[0], msg["height"] + self.frame[1]]
            elif kind == "column":
                self.view["column"] = msg["width"]
            elif kind == "sections":
                self.view.update({key: msg.get(key) is True for key in ("advanced", "log")})
            elif kind == "inspect" and self.session.memory:
                self.session.inspect(msg["revision"], msg["params"])
            elif kind == "restored":
                self.session.bind_restored(msg.get("run"), msg["recipe"], msg["params"])
            elif kind == "start" and not self.session.busy:
                self._check_current()
                self.params.update(preferences(msg["params"]))
                self.session.start(msg["recipe"], msg["params"], msg.get("run"))
            elif kind == "copy":
                if msg.get("run") == self.session._client_run:
                    self.session.copied(self.storage, orca.host.plater().export_3mf_copy)
            elif kind == "discard":
                self.session.discard()
            elif kind == "cancel":
                if msg.get("run") == self.session._client_run:
                    self.session.cancel()
            elif kind == "apply" and not self.session.busy:
                if not self.session.matches(msg["recipe"], msg["params"]):
                    raise ValueError(tr("Layout settings changed. Optimize again.", "排版设置已变化，请重新优化"))
                self.slice = msg.get("slice") is True
                try:
                    self.plan = self.session.project.plan(orca.host, self.session.result)
                except Exception:
                    self.session.discard()
                    raise
                self.params["slice"] = self.slice
                self.win.close()
        except Exception as exc:
            traceback.print_exc()
            self.post({"type": "error", "message": str(exc), "retain": self.session.can_apply})

    def finish(self):
        while not self.closed.wait(0.25):
            if not self.win.is_open():
                self.on_close()
        # Persist once even when the user closes the preview without running a job.
        config = {**self.config, "params": self.params, "view": self.view}
        if self.session.memory:
            config["clearances"] = self.session.memory.saved
        config = {k: v for k, v in config.items() if v or k not in ("params", "view", "clearances")}
        if config != self.config:
            try:
                if not self.capability.save_config(json.dumps(config)):
                    raise RuntimeError(tr("Orca could not save plugin settings.", "Orca 无法写入插件配置"))
            except Exception as exc:
                traceback.print_exc()
                orca.host.ui.message(tr(f"Settings were not saved. {exc}", f"排版参数未保存：{exc}"), "OrcaNest", icon="warning")

    def apply(self) -> UndoLink:
        from .orca_bridge import apply, slice_plate, wait_for_main_window
        wait_for_main_window(orca.host)
        started = time.perf_counter()
        change = apply(orca.host, self.rows, self.plan)
        if self.session._timings:
            self.session._timings.add("apply", time.perf_counter() - started)
            self.session.debug_runs.append(self.session._timings.debug())
        link = UndoLink(self.capability, change)
        text = (tr(f"OrcaNest: added {count_text(change.count)}", f"OrcaNest：已新增 {count_text(change.count)}") if self.session.result.job.kept
                else tr(f"OrcaNest: applied {count_text(change.count)}", f"OrcaNest：已排入 {count_text(change.count)}"))
        warning = False
        if self.slice:
            # The layout is in place whatever becomes of the slice.
            try:
                stats = slice_plate(orca.host, self.plate, self.language)
                if "time" in stats:
                    text += tr(f"\nSliced · {stats['time']} · {stats['filament_g']:.1f} g",
                               f"\n切片完成 · {stats['time']} · {stats['filament_g']:.1f} g")
                if stats["warnings"]:
                    warning = True
                    text += tr("\nOrca reported warnings. Check them before printing.", "\nOrca 有警告提示，打印前请查看")
            except Exception as exc:
                traceback.print_exc()
                warning = True
                text += f"\n{exc}"
        link.notify(text, warning)
        return link


@orca.plugin
class OrcaNestPlugin(orca.base):
    def register_capabilities(self):
        if not hasattr(orca.host, "tools"):
            # Orca 2.5 runs plugins but has no host tools. It shows this instead of loading the plugin.
            # Its language is not known here.
            raise RuntimeError("OrcaNest needs OrcaSlicer 2.6 or later. 需要 OrcaSlicer 2.6 或更新版本。")
        # Orca itself is started in the background to slice a copy of the project.
        orca.request_permissions(threading=True, tools=True, process=[program()])
        orca.register_capability(OrcaNestScript)
