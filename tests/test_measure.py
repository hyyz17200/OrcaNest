"""Reserves measured from G-code in both comment dialects."""

import pytest
from shapely.geometry import Polygon, box

from orcanest.measure import Reach, reaches, read_gcode


def ring(feature, x0, y0, x1, y1, width=.4, tag="; FEATURE: ", wtag="; LINE_WIDTH: "):
    corners = [(x1, y0), (x1, y1), (x0, y1), (x0, y0)]
    return [f"{tag}{feature}", f"{wtag}{width}", f"G1 X{x0} Y{y0} F9000",
            *(f"G1 X{x} Y{y} E.5" for x, y in corners)]


def line(feature, x0, y0, x1, y1):
    return [f"; FEATURE: {feature}", "; LINE_WIDTH: 0.4", f"G1 X{x0} Y{y0}", f"G1 X{x1} Y{y1} E1"]


def printed(label, *body):
    return [f"; printing object {label}", *body, f"; stop printing object {label}"]


A, B = box(0, 0, 20, 20), box(50, 0, 70, 20)
WALLS = [*printed("a id:0 copy 0", *ring("Outer wall", .2, .2, 19.8, 19.8)),
         *printed("b id:1 copy 0", *ring("Outer wall", 50.2, .2, 69.8, 19.8))]


@pytest.mark.parametrize("tags", [("; FEATURE: ", "; LINE_WIDTH: "), (";TYPE:", ";WIDTH:")])
@pytest.mark.parametrize("absolute_e", [False, True])
def test_dialects_and_extrusion_modes(tags, absolute_e):
    lines = [*ring("Brim", -4.8, 0, 20, 20, .4, *tags),
             *printed("a", *ring("Outer wall", .2, .2, 19.8, 19.8, .4, *tags))]
    if absolute_e:
        total, out = 0, ["M82", "G92 E0"]
        for text in lines:
            if " E.5" in text:
                total += .5
                text = text.replace("E.5", f"E{total}")
            out.append(text)
        lines = [*out, "G1 E0 F1800", "G92 E0"]
    else:
        lines = ["M83", *lines]
    result = reaches(read_gcode(lines), ["a"], [A])
    assert result["a"] == Reach(pytest.approx(5.0), 0, False) and result["a"].reserve == 5.0


def test_travel_retraction_and_other_features_do_not_count():
    lines = ["M83", *WALLS, "; FEATURE: Brim", "G1 X-30 Y-30 F9000", "G1 X-20 Y-30 E-.8", "G1 E.8",
             *ring("Skirt", -9, -9, 80, 30), *ring("Prime tower", 100, 100, 130, 130), *ring("Custom", -40, 0, 0, 0),
             "; FEATURE: Support", "G1 X{oops} Y3 E1", "G1 X-1 Y5", "G1 X-1 Y8 E1"]
    result = reaches(read_gcode(lines), ["a", "b"], [A, B])
    assert result["a"].brim == 0 and result["a"].support == pytest.approx(1.2)
    assert result["b"] == Reach(0, 0, False) and result["b"].reserve == 0


def test_label_wins_over_the_nearest_part_for_support():
    # A's support ends 28 mm away from A but only 2 mm away from B.
    support = printed("a id:0 copy 0", *line("Support interface", 10, 10, 48, 10))
    result = reaches(read_gcode(["M83", *WALLS, *support]), ["a", "b"], [A, B])
    assert result["a"].support == pytest.approx(28.2) and result["b"].support == 0
    unlabelled = [text for text in [*WALLS, *support] if "printing object" not in text]
    result = reaches(read_gcode(["M83", *unlabelled]), ["a", "b"], [A, B])
    assert result["b"].support > 14 and result["a"].support < 16


def test_late_stop_by_id_keeps_the_next_label():
    # Bambu order: B is announced before A is closed by its ID.
    support = ["; printing object a id:0 copy 0", "; start printing object, unique label id: 1",
               "; stop printing object a id:0 copy 0", "; printing object b id:1 copy 0",
               "; stop printing object, unique label id: 1", "; start printing object, unique label id: 2",
               *line("Support", 60, 10, 24, 10), "; stop printing object b id:1 copy 0"]
    result = reaches(read_gcode(["M83", *WALLS, *support]), ["a", "b"], [A, B])
    assert result["a"].support == 0 and result["b"].support == pytest.approx(26.2)


def test_copies_share_the_largest_value_and_concave_outlines_count():
    channel = Polygon([(0, 0), (30, 0), (30, 20), (20, 20), (20, 5), (10, 5), (10, 20), (0, 20)])
    lines = ["M83", *printed("c", *line("Outer wall", .2, .2, 29.8, .2), *line("Support", 15, 5, 15, 16)),
             *printed("a", *ring("Outer wall", 50.2, .2, 69.8, 19.8), *line("Support", 60, 20, 60, 23)),
             *printed("a2", *ring("Outer wall", 100.2, .2, 119.8, 19.8), *line("Support", 110, 20, 110, 26))]
    result = reaches(read_gcode(lines), ["c", "a", "a"], [channel, B, box(100, 0, 120, 20)])
    assert result["c"].support == pytest.approx(5.2, abs=.06)
    assert result["a"].support == pytest.approx(6.2)


def test_arcs_reach_beyond_their_end_points():
    lines = ["M83", *WALLS, "; FEATURE: Brim", "; LINE_WIDTH: 0.4", "G1 X0 Y5", "G3 X0 Y15 I0 J5 E1"]
    assert reaches(read_gcode(lines), ["a", "b"], [A, B])["a"].brim == 0  # bulges into the part
    lines[-1] = "G2 X0 Y15 I0 J5 E1"  # the other way round bulges to X-5
    assert reaches(read_gcode(lines), ["a", "b"], [A, B])["a"].brim == pytest.approx(5.2, abs=.05)


def test_crowded_brims_are_flagged():
    near = box(26, 0, 46, 20)
    walls = [*WALLS[:9], *printed("n", *ring("Outer wall", 26.2, .2, 45.8, 19.8))]
    lines = ["M83", *ring("Brim", -4.8, 0, 50.8, 20), *walls]
    result = reaches(read_gcode(lines), ["a", "n"], [A, near])
    assert result["a"].crowded and result["n"].crowded
    far = reaches(read_gcode(["M83", *ring("Brim", -4.8, 0, 20, 20), *WALLS]), ["a", "b"], [A, B])
    assert not far["a"].crowded


def test_other_coordinates_are_refused():
    for lines in (WALLS, ["; FEATURE: Brim", "G1 X1 Y1 E1"]):
        with pytest.raises(ValueError):
            reaches(read_gcode(["M83", *lines]), ["a", "b"], [box(9, 9, 29, 29), box(59, 9, 79, 29)])


@pytest.mark.parametrize("reach, reserve", [(5.1, 5.1), (5.115, 5.1), (5.13, 5.2), (0, 0), (0.01, 0), (80, 50)])
def test_reserve_rounds_up_and_stays_in_range(reach, reserve):
    assert Reach(reach).reserve == reserve
