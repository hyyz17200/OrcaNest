"""Which part of the plate can be printed on a printer with more than one nozzle.

On a Bambu Lab H2D the left nozzle misses a strip along the right edge, and the right nozzle one along
the left edge. A part has to lie where the nozzle that prints it can go.
"""

from __future__ import annotations

from functools import reduce

from shapely.geometry import Polygon

from .settings import first, numbers, polygon

KEYS = ("extruder_printable_area", "master_extruder_id", "filament_printable")


def _entry(value, slot: int, default: int) -> int:
    values = numbers(value, default)
    return int(values[slot - 1] if slot <= len(values) else values[0])


def reach(plate: Polygon, cfg: dict, filaments=()) -> tuple[Polygon, Polygon | None]:
    """Where the parts of a plate that uses these filament slots may lie.

    The second area is what every nozzle reaches, given only while Orca may still pick another nozzle.
    """
    value = cfg.get("extruder_printable_area") or []
    each = [polygon(v) for v in (value.split("#") if isinstance(value, str) else value)]
    if len(each) < 2 or any(area is None for area in each):
        return plate, None      # one nozzle, or all of them reach everything
    each = [plate.intersection(area) for area in each]
    shared = reduce(Polygon.intersection, each)
    if any(area.is_empty or area.geom_type != "Polygon" for area in (*each, shared)):
        return plate, None
    mode = str(first(cfg.get("filament_map_mode")))
    if "Manual" in mode:
        used = {_entry(cfg.get("filament_map"), slot, 1) for slot in filaments}
        if len(used) == 1 and 1 <= min(used) <= len(each):
            return each[min(used) - 1], None
    elif mode == "Auto For Flush" and len(filaments) == 1:
        # Orca prints a single filament with the main nozzle, unless that cannot take it or misses a part.
        takes = _entry(cfg.get("filament_printable"), *filaments, 3)     # a bit for each nozzle
        fit = [n for n in range(1, len(each) + 1) if takes >> (n - 1) & 1]
        if fit:
            main = _entry(cfg.get("master_extruder_id"), 1, 1)
            return each[(main if main in fit else fit[0]) - 1], shared if len(fit) > 1 else None
    return shared, None
