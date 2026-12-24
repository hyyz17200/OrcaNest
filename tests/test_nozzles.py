"""Where parts may lie on printers with two nozzles. The areas are those of the Bambu Lab H2D."""

import pytest
import shapely
from shapely.geometry import box

from orcanest import geometry as geo
from orcanest import pipeline
from orcanest.nesting import NestParams
from orcanest.nozzles import reach
from orcanest.project3mf import Bed, bed_from_config

PLATE = box(0, 0, 350, 320)
LEFT, RIGHT, SHARED = box(0, 0, 325, 320), box(25, 0, 350, 320), box(25, 0, 325, 320)
AREAS = ["0x0,325x0,325x320,0x320", "25x0,350x0,350x320,25x320"]
H2D = {"printable_area": "0x0,350x0,350x320,0x320", "extruder_printable_area": "#".join(AREAS), "master_extruder_id": "2",
       "filament_map_mode": "Auto For Flush", "filament_map": (1, 1, 1)}
MANUAL = {"filament_map_mode": "Manual", "filament_map": (2, 1, 2)}


@pytest.mark.parametrize("settings, filaments, expected, shared", [
    ({}, {1}, RIGHT, SHARED),                                           # Orca prefers the main nozzle
    ({"master_extruder_id": "1"}, {1}, LEFT, SHARED),
    ({"extruder_printable_area": AREAS}, {1}, RIGHT, SHARED),           # as in a project file
    ({"filament_printable": "3,1"}, {1}, RIGHT, SHARED),
    ({"filament_printable": "3,1"}, {2}, LEFT, None),                   # the main nozzle cannot take it
    ({}, {1, 2}, SHARED, None),
    ({}, (), SHARED, None),                                             # not known
    ({"filament_map_mode": "Auto For Match"}, {1}, SHARED, None),       # depends on what the printer has loaded
    ({"filament_map_mode": ""}, {1}, SHARED, None),
    (MANUAL, {1, 3}, RIGHT, None),
    (MANUAL, {2}, LEFT, None),
    (MANUAL, {1, 2}, SHARED, None),
    ({**MANUAL, "filament_map_mode": "Nozzle Manual"}, {1}, RIGHT, None),
    ({"extruder_printable_area": None}, {1}, PLATE, None),              # one nozzle
    ({"extruder_printable_area": ""}, {1}, PLATE, None),
    ({"extruder_printable_area": []}, {1}, PLATE, None),
    ({"extruder_printable_area": AREAS[1]}, {1}, PLATE, None),
    ({"extruder_printable_area": AREAS[0] + "#25x0,350x0"}, {1}, PLATE, None),
    ({"extruder_printable_area": "0x0,99x0,99x99,0x99#200x0,300x0,300x99,200x99"}, {1, 2}, PLATE, None),
])
def test_area_follows_the_nozzle(settings, filaments, expected, shared):
    bed = bed_from_config({**H2D, **settings}, filaments)
    assert bed.shape.equals(expected) and bed.plate.equals(PLATE) and bed.size == (350, 320)
    assert bed.shared is None if shared is None else bed.shared.equals(shared)
    assert reach(PLATE, {**H2D, **settings}, filaments)[0].equals(expected)


@pytest.mark.parametrize("bed, limit, spacing, x0, side", [
    (Bed(RIGHT, plate=PLATE, shared=SHARED), 4, 2, None, ""),
    (Bed(RIGHT, plate=PLATE, shared=SHARED), 99, 2, 32, ""),            # 286 mm wide, both nozzles reach all of it
    (Bed(RIGHT, plate=PLATE, shared=SHARED), 99, 8, 28, "right"),       # 304 mm wide
    (Bed(LEFT, plate=PLATE, shared=SHARED), 99, 8, 18, "left"),
    (Bed(RIGHT, plate=PLATE), 99, 8, 28, ""),                           # the user has chosen the nozzle
])
def test_layout_is_centred_on_the_plate(bed, limit, spacing, x0, side):
    """Every nozzle reaches the middle. Only a layout that is too wide for that moves to the side of its nozzle."""
    part = box(0, 0, 70, 55)
    job = pipeline.Job(None, ("1",), (1,), (geo.simplify_footprint(part, part.area),), bed)
    result = pipeline.run(job, NestParams(limit, spacing, time_limit=1, rotation_step=360))
    assert result.report.ok and result.count == min(limit, 20) and pipeline.only_nozzle(result) == side
    left, _, right, _ = shapely.union_all([geo.place(part, p.angle, p.x, p.y) for p in result.placements]).bounds
    assert (left if x0 else (left + right) / 2) == pytest.approx(x0 or 175, abs=.1)
