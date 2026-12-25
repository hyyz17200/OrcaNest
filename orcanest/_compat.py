"""Environment shims for running inside OrcaSlicer's embedded Python.

PackingSolver ships a stable-ABI (abi3) extension that links ``python3.dll``.
Orca's embedded CPython only ships ``python312.dll``, so on Windows the
import fails with "DLL load failed". We bundle the official CPython 3.12
``python3.dll`` forwarder (it only forwards to python312.dll) and add it to
the DLL search path - only when the normal import fails.
"""

from __future__ import annotations

import ctypes
import os
import platform
import sys
from contextlib import contextmanager

_dll_handle = None


@contextmanager
def quiet_imports():
    """Import modules without three steps that Orca would ask the user to allow.

    Python writes its bytecode cache through file handles, and Orca cannot see
    which files those are. Shapely wants to know the operating system. On Windows,
    Python also looks up the computer's name for that, network access to Orca, and
    runs a command if the system service that it asks first does not answer.
    """
    write, known = sys.dont_write_bytecode, platform._uname_cache
    sys.dont_write_bytecode = True
    if sys.platform == "win32":
        v = sys.getwindowsversion()
        platform._uname_cache = platform.uname_result(
            "Windows", "", str(v.major), f"{v.major}.{v.minor}.{v.build}", os.environ.get("PROCESSOR_ARCHITECTURE", ""))
    try:
        yield
    finally:
        sys.dont_write_bytecode, platform._uname_cache = write, known


def import_packingsolver():
    global _dll_handle
    try:
        import packingsolver.irregular  # noqa: F401
    except ImportError as e:
        shim = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_dll")
        if (os.name != "nt" or sys.version_info[:2] != (3, 12) or _dll_handle is not None
                or not os.path.isfile(os.path.join(shim, "python3.dll"))):
            raise ImportError(f"PackingSolver could not be loaded: {e}") from e
        _dll_handle = os.add_dll_directory(shim)
        for m in [m for m in sys.modules if m == "packingsolver" or m.startswith("packingsolver.")]:
            del sys.modules[m]
        import packingsolver.irregular  # noqa: F401
    import packingsolver
    return packingsolver


def program() -> str:
    """The running OrcaSlicer. It also slices from the command line."""
    if sys.platform.startswith("linux"):
        # An AppImage is mounted under another path every time.
        return os.environ.get("APPIMAGE") or os.path.realpath("/proc/self/exe")
    return sys.executable


def free_memory() -> int:
    """How many bytes a program can take before the computer has to swap."""
    if os.name == "nt":
        status = (ctypes.c_ulonglong * 8)(64)       # MEMORYSTATUSEX, which starts with its own size
        ctypes.windll.kernel32.GlobalMemoryStatusEx(status)
        return min(status[2], status[4])            # of the RAM, and of RAM and page file together
    # Not known without reading files or running programs, so expect one half of the RAM.
    return os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") // 2
