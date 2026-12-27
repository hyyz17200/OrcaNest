"""Keep the window log readable while retaining the solver's original debug log."""

import re

from .i18n import tr


# These are descriptive search traces, not warnings or validation decisions.
_DETAILS = (
    "Best so far · ", "当前最佳 ", "Knapsack ", "背包求解 ", "Trying ", "尝试 ",
    "Pulling the parts together · ", "收拢零件 · ", "Limit · ", "数量上限 ",
    "Area upper bound · ", "面积估算上限 ",
)


def visible(line: str) -> str | None:
    """Filter only known technical traces; preserve every unknown warning in full."""
    message = re.sub(r"^\s*\d+(?:\.\d+)?s ", "", line, count=1)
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
