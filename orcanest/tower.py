"""The prime tower. Orca tells plugins where it stands, but not how large it gets.

Its size follows from the filaments, the layer height and the height of the print. On Bambu Lab
printers every filament wipes in whole rows of its own. Elsewhere every change pushes the old
filament out and purges the new one. Most profiles then make the area square, and let ribs
stick out at its corners. Checked against the G-code of 36 plates for 15 printers.
"""

from __future__ import annotations

from math import ceil, hypot, pi, radians, sqrt, tan

import numpy as np
from shapely.affinity import rotate, scale, translate
from shapely.geometry import Point, Polygon, box

from .settings import first, numbers, truthy

KEYS = (
    "wipe_tower_x", "wipe_tower_y", "wipe_tower_rotation_angle", "wipe_tower_type", "wipe_tower_filament",
    "wrapping_detection_layers",
    "prime_tower_width", "prime_tower_brim_width", "prime_tower_line_width", "prime_tower_infill_gap",
    "wipe_tower_wall_type", "wipe_tower_rib_width", "wipe_tower_extra_rib_length", "wipe_tower_fillet_wall",
    "wipe_tower_cone_angle", "wipe_tower_extra_spacing", "wipe_tower_extra_flow", "prime_volume", "prime_volume_mode",
    "printer_model", "nozzle_diameter", "handle_hotend_as_extruder", "single_extruder_multi_material",
    "layer_height", "initial_layer_print_height", "purge_in_prime_tower", "flush_volumes_matrix", "flush_multiplier",
    "enable_filament_ramming", "filament_ramming_parameters", "filament_multitool_ramming",
    "filament_multitool_ramming_volume", "filament_diameter", "filament_prime_volume", "filament_change_length",
    "filament_adhesiveness_category", "filament_minimal_purge_on_wipe_tower", "filament_is_support", "filament_soluble",
    "toolchange_ordering", "toolchange_cyclic_order",
)


def outline(cfg: dict, filaments=(), height: float = 0.0) -> Polygon | None:
    """The tower and its brim, for a print of this height. Without filament slots, all of them count."""
    if not truthy(cfg.get("enable_prime_tower")):
        return None
    try:
        x, y = (float(first(cfg.get(key))) for key in ("wipe_tower_x", "wipe_tower_y"))
    except (TypeError, ValueError):
        return None
    slots = sorted(filaments) or list(range(1, len(numbers(cfg.get("filament_diameter"))) + 1))
    extra = int(_number(cfg, "wipe_tower_filament"))
    if len(slots) > 1 and extra > 0:
        slots = sorted({*slots, extra})
    smooth, clumping = truthy(cfg.get("timelapse_type")), truthy(cfg.get("enable_wrapping_detection"))

    bambu = str(first(cfg.get("printer_model"))).startswith("Bambu Lab") or first(cfg.get("wipe_tower_type")) == "type1"
    line = bambu and _number(cfg, "prime_tower_line_width") or 1.25 * _number(cfg, "nozzle_diameter", .4)
    bottom = _number(cfg, "initial_layer_print_height") or .2
    layer = min(_number(cfg, "layer_height") or bottom, bottom)
    if len(slots) == 1 and not smooth:
        if clumping:    # The tower ends with the last check.
            height = min(height, _number(cfg, "wrapping_detection_layers", 20) * bottom)
        else:           # Orca prints no tower for one filament. If it does all the same, there is a second one.
            slots *= 2
    width = _number(cfg, "prime_tower_width", 60)
    # The taller the print, the deeper the tower, so that it does not fall over.
    firm = float(np.interp(height, (5, 100, 250, 350), (5, 20, 40, 60)))

    if len(slots) == 1:
        # Nothing is purged. The nozzle only parks on the tower for a photo or a check.
        size = 10 if bambu and clumping and not smooth else firm
        purge = lambda width: size
    else:
        size = None
        purge = (_rows_per_filament if bambu else _rows_per_change)(cfg, slots, layer, line, width)
    wall = first(cfg.get("wipe_tower_wall_type")) or "rib"
    tip = 1.0
    if wall == "rib":
        width = size or ceil(sqrt(purge(width) * width) / line) * line
        depth = purge(width)
        diagonal = hypot(width, depth)
        ribs = max(diagonal, firm * sqrt(2) if depth < firm else 0) + _number(cfg, "wipe_tower_extra_rib_length")
        thick = min(_number(cfg, "wipe_tower_rib_width", 8), min(width, depth) / 2)
        out = (max(ribs - diagonal, 0) + thick) / sqrt(8)
        body = box(0, 0, *[max(width, depth) + 2 * out] * 2)
        if not truthy(cfg.get("wipe_tower_fillet_wall", "1")):
            tip = sqrt(2)       # The brim runs to a point around ribs that are not rounded.
    else:
        depth = max(purge(width), firm + line) if bambu else purge(width)
        body = box(0, 0, width, depth)
        if wall == "cone" and not bambu:
            body = body.union(_cone(width, depth, height, _number(cfg, "wipe_tower_cone_angle", 30)))

    brim = _number(cfg, "prime_tower_brim_width", 3)
    if brim < 0:
        brim = min(.08 * height, 8)
    loop = line - bottom * (1 - pi / 4)
    brim = round(brim / loop) * loop + line / 2
    body = body.buffer(brim * tip, join_style="mitre")
    return translate(rotate(body, _number(cfg, "wipe_tower_rotation_angle"), origin=(0, 0)), x, y)


def _fixed_order(cfg) -> bool:
    """Whether every layer prints its filaments in the same order. Otherwise it starts with the last one of
    the layer below, which saves a change."""
    return first(cfg.get("toolchange_ordering")) == "cyclic"


def _number(cfg, key, default=0.0) -> float:
    return numbers(cfg.get(key, default), default)[0]


def _each(cfg, key, slots, default=0.0) -> list[float]:
    """A setting of every filament in use. If the profiles list several variants, the largest value stands for all."""
    values = numbers(cfg.get(key, default), default)
    known = len(values) == len(numbers(cfg.get("filament_diameter")))
    return [values[n - 1] if known and n <= len(values) else max(values) for n in slots]


def _flow(line, layer) -> float:
    """Cross-section of a printed line, a rectangle with round ends."""
    return layer * (line - layer * (1 - pi / 4))


def _rows_per_filament(cfg, slots, layer, line, _):
    """The purge area of a Bambu Lab printer: its depth for a given width."""
    row = _number(cfg, "prime_tower_infill_gap", 150) / 100 * line
    volumes = _each(cfg, "filament_prime_volume", slots, 45)
    if first(cfg.get("prime_volume_mode")) == "Saving":
        volumes = [15] * len(slots)
    materials = len(set(_each(cfg, "filament_adhesiveness_category", slots)))
    # Changing the nozzle, or the whole hotend, pushes out some more of the filament.
    nozzle = _number(cfg, "nozzle_diameter", .4)
    changes = len(slots) - 1 if truthy(cfg.get("handle_hotend_as_extruder")) else len(numbers(cfg.get("nozzle_diameter"))) - 1
    pushed = changes * max(length * pi * d * d / 4 for length, d in zip(
        _each(cfg, "filament_change_length", slots, 10), _each(cfg, "filament_diameter", slots, 1.75)))
    wide = {.2: .5, .4: 1, .6: 1.2, .8: 1.4}.get(nozzle, 2.5 * nozzle)

    def depth(width):
        rows = [ceil(volume / _flow(line, layer) / (width - 2 * line)) for volume in volumes]
        # Materials that do not stick together lie apart.
        total = (sum(rows) - (min(rows) if materials == 1 and not _fixed_order(cfg) else 0)) * row
        return line + total + ceil(pushed / _flow(wide, layer) / (width - wide - line)) * (wide + row - line)
    return depth


def _rows_per_change(cfg, slots, layer, line, planned):
    """The purge area of other printers: its depth for a given width."""
    spacing, flow = (_number(cfg, "wipe_tower_extra_" + key, 100) / 100 for key in ("spacing", "flow"))
    single = truthy(cfg.get("single_extruder_multi_material"))
    least = max(_each(cfg, "filament_minimal_purge_on_wipe_tower", slots, 15))
    volumes = [max(_number(cfg, "prime_volume", 45), least)] * (len(slots) - 1 + _fixed_order(cfg))
    if single and truthy(cfg.get("purge_in_prime_tower")):
        volumes = [max(volume, least) for volume in _flushed(cfg, slots)]
    pushed, wide, step = 0, 2 * line, 1
    if single and truthy(cfg.get("enable_filament_ramming")):
        # Two percentages, then the speeds of the pushing for a quarter of a second each.
        found = [float(v) for v in str(first(cfg.get("filament_ramming_parameters"))).split("|")[0].split()]
        pushed, wide, step = sum(found[2:]) / 4, line * found[0] / 100, found[1] / 100
    elif not single and any(_each(cfg, "filament_multitool_ramming", slots)):
        pushed = max(_each(cfg, "filament_multitool_ramming_volume", slots))

    def depth(width):
        def rows(volume, line):
            return int(volume / _flow(line, layer) / (width - 3 * line)) + 1
        ram = rows(pushed, wide) * wide * step * spacing if pushed else 0
        return line + sum(ram + rows(volume / flow, line) * line * flow * spacing for volume in volumes)

    if not any(_each(cfg, "filament_is_support", slots) + _each(cfg, "filament_soluble", slots)):
        # One filament prints the walls of the tower as well, which counts as purging.
        volumes[0] = max(least, volumes[0] - 2 * (planned + depth(planned)) * _flow(line, layer))
    return depth


def _flushed(cfg, slots) -> list[float]:
    """The volumes of the changes in the worst layer, largest first."""
    count = len(numbers(cfg.get("filament_diameter")))
    matrix = np.array(numbers(cfg.get("flush_volumes_matrix")))
    if len(matrix) % (count * count) or max(slots) > count:
        return [matrix.max() * _number(cfg, "flush_multiplier", 1)] * (len(slots) - 1 + _fixed_order(cfg))
    # One table per nozzle: from the filament of the row to the filament of the column.
    matrix = matrix.reshape(-1, count, count).max(axis=0) * _number(cfg, "flush_multiplier", 1)
    if _fixed_order(cfg):
        listed = numbers(cfg.get("toolchange_cyclic_order"))
        order = [n - 1 for n in sorted(slots, key=lambda n: listed.index(n) if n in listed else len(listed) + n)]
        return sorted(matrix[[order[-1], *order[:-1]], order], reverse=True)
    worst = []
    for start in slots:
        # Orca looks for the order that wastes least. Going to the cheapest next filament is no better than that.
        at, left, path = start - 1, {n - 1 for n in slots} - {start - 1}, []
        while left:
            to = min(left, key=lambda n: matrix[at, n])
            path.append(matrix[at, to])
            left.remove(to)
            at = to
        worst = max(worst, path, key=sum)
    return sorted(worst, reverse=True)


def _cone(width, depth, height, angle) -> Polygon:
    """The round foot of a tower with cone walls."""
    radius = tan(radians(angle / 2)) * height
    half, deep = .33 * width, depth / 2
    diagonal = hypot(half, deep)
    wide = 1.0
    if radius > diagonal:
        wide += (radius - diagonal) * deep / diagonal * (half / deep + deep / half) / half
    # The depth is an estimate, so the middle may be a little off.
    return scale(Point(width / 2, deep).buffer(radius + 1), 1 / wide, 1)
