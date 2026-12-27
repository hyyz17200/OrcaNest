"""Keep the window log readable while retaining the solver's original debug log."""

import re

from .i18n import tr


# These are descriptive search traces, not warnings or validation decisions.
_DETAILS = (
    "Best so far · ", "当前最佳 ", "Knapsack ", "背包求解 ", "Trying ", "尝试 ",
    "Pulling the parts together · ", "收拢零件 · ", "Limit · ", "数量上限 ",
    "Area upper bound · ", "面积估算上限 ",
)


def _message(line: str) -> str:
    return re.sub(r"^\s*\d+(?:\.\d+)?s ", "", line, count=1)


class Repeats:
    """The solver can give the same warning again and again. Show it once, and in the end how often it came."""

    def __init__(self):
        self.seen = {}

    def first(self, line: str) -> bool:
        message = _message(line)
        if not message.startswith(("solver error: ", "instance error: ", "preview error: ")):
            return True
        # Coordinates and other numbers differ from one time to the next.
        entry = self.seen.setdefault(re.sub(r"-?\d+(?:\.\d+)?(?:e[+-]?\d+)?", "#", message), [visible(line), 0])
        entry[1] += 1
        return entry[1] == 1

    def summary(self) -> list[str]:
        short = lambda text: text if len(text) <= 80 else text[:80] + "…"
        return [tr(f"Came {n} times: ", f"共出现 {n} 次：") + short(text.splitlines()[0])
                for text, n in self.seen.values() if n > 1]


def visible(line: str) -> str | None:
    """Filter only known technical traces; preserve every unknown warning in full."""
    message = _message(line)
    errors = {
        "solver error: ": tr("Solver warning: ", "求解器警告："),
        "instance error: ": tr("Geometry warning: ", "几何警告："),
        "preview error: ": tr("Preview error: ", "预览错误："),
    }
    for prefix, label in errors.items():
        if message.startswith(prefix):
            return label + message[len(prefix):]
    if message in ("Checking exact outlines, spacing and margins…", "正在校验精确轮廓、间距和边界…"):
        return tr("Checking layout…", "正在校验布局…")
    if (message.startswith(_DETAILS)
            or message in ("stopped by user", "用户已停止求解")
            or re.match(r"(?:\d+ parts? found, .* pass the exact check|找到 \d+ 件，精确校验后保留)", message)):
        return None
    return line
