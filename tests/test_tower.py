"""Size and place of the prime tower, against towers that OrcaSlicer 2.6 printed.

The bounds come from G-code of its command line for the printers' own profiles, brim and line width
included: left, front, right and back edge from the stored position, along the sides of the tower.
The settings are those of the profiles, as far as they matter here.
"""

import numpy as np
import pytest
from shapely.affinity import rotate

from orcanest import tower

RAMMING = "120 100 6.6 6.8 7.2 7.6 7.9 8.2 8.7 9.4 9.9 10.0| 0.05 6.6 0.45 6.8"
BAMBU = dict(printer_model="Bambu Lab A1", prime_tower_width="35", filament_prime_volume="30", filament_change_length="5",
             filament_adhesiveness_category="100", wipe_tower_type="type2")
H2D = {**BAMBU, "printer_model": "Bambu Lab H2D", "prime_tower_width": "60", "prime_tower_brim_width": "-1",
       "nozzle_diameter": "0.4,0.4", "filament_change_length": "4"}
XL = dict(printer_model="Prusa XL 5T", wipe_tower_rotation_angle="90", wipe_tower_extra_spacing="150%", single_extruder_multi_material="0",
          filament_multitool_ramming="1", filament_multitool_ramming_volume="5", nozzle_diameter="0.4,0.4,0.4,0.4,0.4")
MMU = dict(printer_model="Prusa MK4S MMU3", wipe_tower_extra_spacing="110%", wipe_tower_extra_flow="250%", purge_in_prime_tower="1",
           single_extruder_multi_material="1", enable_filament_ramming="1", filament_ramming_parameters=RAMMING, flush_multiplier="0.3")
ELEGOO = dict(printer_model="Elegoo Centauri Carbon 2", prime_tower_width="35", single_extruder_multi_material="1",
              filament_multitool_ramming="1", filament_multitool_ramming_volume="5")
CREATOR = dict(printer_model="Flashforge Creator 5", wipe_tower_wall_type="cone", wipe_tower_cone_angle="12", prime_tower_width="28",
               prime_tower_brim_width="5", prime_volume="40", wipe_tower_extra_spacing="120%", initial_layer_print_height="0.25",
               filament_multitool_ramming="1", filament_multitool_ramming_volume="5")
PLAIN = dict(wipe_tower_wall_type="rectangle")
CYCLIC = dict(toolchange_ordering="cyclic")
WHITE = [0, 395, 395, 395, 395], [166, 0, 60, 60, 60], [166, 60, 0, 60, 60], [166, 60, 60, 0, 60], [166, 60, 60, 60, 0]


def flush(count):
    return ",".join(str(v) for row in WHITE[:count] for v in row[:count])


def outline(settings, filaments, height=6):
    cfg = {"enable_prime_tower": "1", "wipe_tower_x": "100", "wipe_tower_y": "100", "layer_height": "0.2",
           "filament_diameter": ",".join(["1.75"] * filaments), **settings}
    return tower.outline(cfg, range(1, filaments + 1), height)


def size(shape):
    return np.subtract(shape.bounds[2:], shape.bounds[:2])


@pytest.mark.parametrize("settings, filaments, height, printed", [
    (BAMBU, 2, 6, (-2.6, -3.4, 23.6, 22.9)),
    (BAMBU, 3, 6, (-2.7, -3.5, 30.2, 29.8)),
    (BAMBU, 4, 6, (-2.7, -3.4, 35.2, 34.3)),
    (BAMBU, 8, 4, (-2.7, -3.5, 50.2, 49.3)),
    ({**BAMBU, "layer_height": "0.08"}, 3, 4, (-3.4, -3.5, 41.8, 41.8)),
    (BAMBU, 2, 120, (-2.8, -3.4, 29.8, 28.9)),
    ({**BAMBU, **PLAIN}, 2, 120, (-3.5, -3.4, 38.5, 26.6)),
    ({**BAMBU, **PLAIN}, 8, 4, (-3.5, -3.4, 38.5, 56.4)),
    ({**BAMBU, "timelapse_type": "1"}, 1, 6, (-3.1, -3.4, 9.9, 9.5)),
    ({**BAMBU, "timelapse_type": "1"}, 1, 90, (-3.1, -3.4, 25.5, 25.6)),
    ({**BAMBU, "enable_wrapping_detection": "1"}, 1, 90, (-3.5, -3.5, 16.0, 16.0)),     # on the P2S, only 4 mm tall
    ({**BAMBU, "enable_wrapping_detection": "1", "timelapse_type": "1"}, 1, 90, (-3.4, -3.4, 23.7, 23.7)),
    ({**BAMBU, "wipe_tower_fillet_wall": "0"}, 3, 6, (-4.8, -4.8, 33.9, 33.5)),
    (H2D, 2, 6, (-0.8, -1.0, 24.2, 22.8)),
    (H2D, 4, 6, (-0.7, -0.9, 35.2, 34.8)),
    ({**H2D, "enable_wrapping_detection": "1"}, 1, 90, (-0.6, -0.7, 13.1, 13.1)),
    (XL, 2, 6, (-3.7, -3.7, 26.7, 26.3)),
    (XL, 5, 6, (-3.7, -3.7, 50.7, 47.4)),
    ({**XL, **PLAIN}, 4, 6, (-3.7, -3.7, 63.7, 26.7)),
    ({**XL, **PLAIN}, 2, 110, (-3.7, -3.7, 63.7, 10.9)),
    ({**MMU, "flush_volumes_matrix": flush(3)}, 3, 6, (-3.8, -3.8, 39.5, 41.0)),
    ({**MMU, "flush_volumes_matrix": flush(5), "prime_tower_brim_width": "2"}, 5, 6, (-2.5, -2.5, 45.3, 50.3)),
    (ELEGOO, 4, 6, (-3.5, -3.5, 34.6, 35.5)),
    ({**ELEGOO, "wipe_tower_wall_type": "cone"}, 3, 6, (-3.4, -3.4, 38.4, 17.4)),       # as on the WonderMaker ZR
    (CREATOR, 4, 6, (-5.4, -5.4, 33.4, 37.1)),
    (CREATOR, 2, 110, (-5.4, -11.9, 33.4, 22.0)),       # the foot of the cone is deeper than the tower
    ({**CREATOR, "wipe_tower_rotation_angle": "40"}, 3, 60, (-5.4, -5.4, 33.4, 26.3)),
    ({**BAMBU, **CYCLIC}, 2, 6, (-2.7, -3.5, 30.2, 29.8)),
    ({**H2D, **CYCLIC}, 4, 6, (-0.7, -1.0, 40.3, 40.3)),
    ({**XL, **CYCLIC}, 2, 6, (-3.7, -3.7, 37.1, 34.1)),
    ({**ELEGOO, **CYCLIC}, 4, 6, (-3.5, -3.5, 39.1, 39.5)),
    ({**CREATOR, **CYCLIC}, 4, 6, (-5.4, -5.4, 33.4, 48.5)),
    ({**MMU, **CYCLIC, "toolchange_cyclic_order": "3,2,1", "flush_volumes_matrix": flush(3)}, 3, 6, (-3.8, -3.8, 45.5, 47.7)),
    ({**MMU, **CYCLIC, "toolchange_cyclic_order": "5,3,1", "flush_volumes_matrix": flush(5), "prime_tower_brim_width": "2"},
     5, 6, (-2.5, -2.5, 51.1, 53.7)),
])
def test_tower_covers_what_orca_prints(settings, filaments, height, printed):
    angle = float(settings.get("wipe_tower_rotation_angle", 0))
    ours = rotate(outline(settings, filaments, height), -angle, origin=(100, 100))
    bounds, printed = np.subtract(ours.bounds, 100), np.array(printed)
    assert all(bounds[:2] < printed[:2] + .5) and all(bounds[2:] > printed[2:] - .5)
    # Ribs make the area square. The tower itself may stay a bit below that.
    assert max(size(ours)) < max(printed[2:] - printed[:2]) + 4


def test_tower_grows_with_what_is_known():
    two, three = outline(BAMBU, 2).area, outline(BAMBU, 3).area
    cfg = {"enable_prime_tower": "1", "wipe_tower_x": "0", "wipe_tower_y": "0", "filament_diameter": ["1.75"] * 3, **BAMBU}
    assert tower.outline(cfg).area == pytest.approx(three)                  # the filaments in use are not known
    assert tower.outline(cfg, {1, 3}).area == pytest.approx(two)
    assert tower.outline(cfg, {2}).area == pytest.approx(two)               # Orca would print none
    assert tower.outline({**cfg, "wipe_tower_filament": "2"}, {1, 3}).area == pytest.approx(three)
    assert tower.outline({**cfg, "filament_prime_volume": ["30", "30", "90"]}, {1, 2}).area == pytest.approx(two)
    assert tower.outline({**cfg, "filament_prime_volume": ["30", "30", "90"]}, {1, 3}).area > two
    assert tower.outline({**cfg, "filament_adhesiveness_category": ["100", "300", "300"]}, {1, 2}).area > two
    assert tower.outline({**cfg, "enable_prime_tower": "0"}) is None
    assert tower.outline({**cfg, "wipe_tower_x": None}) is None


@pytest.mark.parametrize("filaments, order", [(2, {}), (3, {}), (2, CYCLIC), (3, CYCLIC)])
def test_flush_volumes_that_do_not_fit_the_filaments(filaments, order):
    odd = size(outline({**MMU, **order, "flush_volumes_matrix": "0,395,166"}, filaments))
    assert all(odd >= size(outline({**MMU, **order, "flush_volumes_matrix": flush(filaments)}, filaments)))
