"""Environment shims for running inside OrcaSlicer's embedded Python.

PackingSolver ships a stable-ABI (abi3) extension that links ``python3.dll``.
Orca's embedded CPython only ships ``python312.dll``, so on Windows the
import fails with "DLL load failed". We bundle the official CPython 3.12
``python3.dll`` forwarder (it only forwards to python312.dll) and add it to
the DLL search path - only when the normal import fails.
"""

from __future__ import annotations

import os
import sys

_dll_handle = None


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
