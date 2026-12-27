"""Capture the host language once per invocation, including its workers."""
from contextvars import ContextVar

chinese = ContextVar("orcanest_chinese", default=False)


def host_language(host) -> str:
    """Orca's language, such as zh_CN. Call from the Script worker: the preference is read with a host tool."""
    try:
        if hasattr(host, "app_language"):
            code = host.app_language()
        else:
            code = host.tools.call("preferences_get", {"keys": ["language"]})["items"][0]["value"]
    except Exception:
        # The GUI may be unavailable. Never keep the window from opening.
        return ""
    return code.strip().replace("-", "_") if isinstance(code, str) else ""


def is_chinese(language: str) -> bool:
    return language.lower().split("_")[0] == "zh"


def tr(en: str, zh: str) -> str:
    return zh if chinese.get() else en


def object_text(n: int) -> str:
    return tr(f"{n} layout object{'' if abs(n) == 1 else 's'}", f"{n} 个排版对象")


def count_text(n: int, *, sets: bool = False) -> str:
    unit = tr("set", "套") if sets else tr("part", "件")
    if not chinese.get() and abs(n) != 1:
        unit += "s"
    return f"{n} {unit}"
