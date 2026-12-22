"""OrcaSlicer nightly Script capability, also registered by Orca in Speed Dial."""
from __future__ import annotations

from .i18n import chinese, count_text, host_is_chinese, tr

import json
import threading
import traceback

import orca

from . import __version__
from .ui_page import page_html


class OrcaNestScript(orca.script.ScriptPluginCapabilityBase):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.active = None
        self.temporary_clearances = {}
        self.last = None  # session of a window closed without applying
        self.undo = None  # the newest applied layout's undo link

    def get_name(self):
        return "OrcaNest"

    def execute(self):
        chinese.set(host_is_chinese(orca.host))
        if self.active is not None:
            return orca.ExecutionResult.skipped(tr("OrcaNest is already open", "OrcaNest 已打开"))
        try:
            self.active = Window(self)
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
            while window.measuring is not None:
                resume = window.measure()
                window = self.active = Window(self, window.session, resume)
                window.open()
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
    def __init__(self, capability, last=None, resume=None):
        from .session import Session
        self.lang_zh = chinese.get()
        self.capability = capability
        self.config = {}
        self.saved = {}
        self.params = {}
        self.session = Session(self.post)
        self.closed = threading.Event()
        self.last = last or capability.last
        self.resume = resume    # inputs to restore after measuring
        self.plan = None
        self.slice = False
        self.measuring = None
        self.win = None

    def open(self):
        from .orca_bridge import inventory, command, current_plate
        state = command(orca.host, "app_state")
        if state["printer_technology"] != "FFF":
            raise ValueError(tr("Open an FFF project to use OrcaNest.", "请在 FFF 工程中运行 OrcaNest"))
        self.plate = current_plate(orca.host)
        self.rows = inventory(orca.host)
        if not self.rows:
            raise ValueError(tr("Add a model first.", "请先添加模型"))
        self.name = state["project"]["name"] or tr("Untitled project", "未命名工程")
        self.path = state["project"].get("path") or ""
        self.win = orca.host.ui.create_window(
            html=page_html(self.lang_zh), title=f"OrcaNest {__version__}", width=1040, height=735,
            style=orca.host.ui.WINDOW_MODAL, on_message=self.on_message, on_close=self.on_close)

    def on_close(self, *args):
        self.session.cancel()
        self.closed.set()

    def post(self, payload):
        if not self.closed.is_set():
            self.win.post(payload)

    def on_message(self, msg):
        chinese.set(self.lang_zh)
        try:
            from .session import preferences
            if isinstance(msg, str):
                msg = json.loads(msg)
            kind = msg.get("type")
            if self.closed.is_set() or self.plan is not None or self.measuring is not None:
                return
            if kind == "ready" and self.session.project is None:
                from .orca_bridge import LiveProject
                project = LiveProject(orca.host, self.rows, self.plate)
                config = json.loads(self.capability.get_config())
                self.config = config if isinstance(config, dict) else {}
                self.saved = preferences(self.config.get("params"))
                self.params = self.saved.copy()
                self.post({"type": "init", "name": self.name, "plate": self.plate.label,
                           "params": self.params.copy()})
                self.session.load(project, self.path, self.config, self.capability.temporary_clearances,
                                  self.last, self.resume)
                self.last = self.capability.last = None
            elif kind == "preferences":
                self.params.update(preferences(msg.get("params")))
                if self.session.memory and "clearances" in msg.get("params", {}):
                    from .clearance import parse
                    self.session.memory.update(parse(msg["params"]["clearances"], self.session.project.objects))
            elif kind == "inspect" and self.session.memory:
                self.session.inspect(msg["revision"], msg["params"])
            elif kind == "start" and not self.session.busy:
                self.params.update(preferences(msg["params"]))
                self.session.start(msg["recipe"], msg["params"])
            elif kind == "discard":
                self.session.discard()
            elif kind == "cancel":
                self.session.cancel()
            elif kind == "apply" and not self.session.busy:
                if self.session.request != (msg["recipe"], msg["params"]):
                    raise ValueError(tr("Layout settings changed. Optimize again.", "排版设置已变化，请重新优化"))
                self.slice = msg.get("slice") is True
                self.plan = self.session.project.plan(orca.host, self.session.result)
                self.win.close()
            elif kind == "measure" and self.session.memory and not self.session.busy:
                from .orca_bridge import has_scripts
                if has_scripts(orca.host):
                    self.post({"type": "notice", "text": tr(
                        "Measuring exports G-code, which would run this process preset's post-processing scripts. "
                        "Enter the reserves manually, or clear the scripts first.",
                        "实测需要导出 G-code，会触发当前工艺里的后处理脚本。请手动填写预留，或先清空脚本")})
                    return
                self.params.update(preferences(msg["params"]))
                self.measuring = (msg["recipe"], msg["params"])
                self.win.close()
        except Exception as exc:
            traceback.print_exc()
            self.post({"type": "error", "message": str(exc)})

    def finish(self):
        while not self.closed.wait(0.25):
            if not self.win.is_open():
                self.on_close()
        # Persist once even when the user closes the preview without running a job.
        memory = self.session.memory
        if self.params != self.saved or (memory and memory.saved != self.config.get("clearances", {})):
            try:
                config = self.config.copy()
                if self.params != self.saved:
                    config["params"] = self.params
                if memory:
                    if memory.saved:
                        config["clearances"] = memory.saved
                    else:
                        config.pop("clearances", None)
                if not self.capability.save_config(json.dumps(config)):
                    raise RuntimeError(tr("Orca could not save plugin settings.", "Orca 无法写入插件配置"))
            except Exception as exc:
                traceback.print_exc()
                orca.host.ui.message(tr(f"Settings were not saved. {exc}", f"排版参数未保存：{exc}"), "OrcaNest", icon="warning")

    def apply(self) -> UndoLink:
        from .orca_bridge import apply, slice_plate, wait_for_main_window
        wait_for_main_window(orca.host)
        change = apply(orca.host, self.rows, self.plan)
        link = UndoLink(self.capability, change)
        text = tr(f"OrcaNest: applied {count_text(change.count)}", f"OrcaNest：已排入 {count_text(change.count)}")
        warning = False
        if self.slice:
            # The layout is in place whatever becomes of the slice.
            try:
                stats = slice_plate(orca.host, self.plate)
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

    def measure(self):
        """Slice and read the plate while the window is closed. Return the inputs to restore."""
        from .orca_bridge import measure_plate
        from .session import Resume, error_text
        recipe, params = self.measuring
        try:
            return Resume(recipe, params, measure_plate(orca.host, self.rows, self.plate, self.session.projections))
        except Exception as exc:
            traceback.print_exc()
            return Resume(recipe, params, error=error_text(exc))


@orca.plugin
class OrcaNestPlugin(orca.base):
    def register_capabilities(self):
        orca.request_permissions(threading=True, tools=True)
        orca.register_capability(OrcaNestScript)
