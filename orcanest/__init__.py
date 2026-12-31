"""OrcaNest - irregular (true-shape) nesting for OrcaSlicer 3MF projects."""

__version__ = "0.12.0"

# Inside OrcaSlicer the embedded interpreter provides the ``orca`` module and
# imports this package to discover the @orca.plugin class. Outside Orca (CLI,
# tests) the core library is used without it.
try:
    import orca as _orca  # noqa: F401
except ImportError:
    _orca = None

if _orca is not None:
    from .plugin import OrcaNestPlugin, OrcaNestScript  # noqa: F401
