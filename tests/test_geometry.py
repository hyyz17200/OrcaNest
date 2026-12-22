import math
from unittest.mock import patch

import pytest
from shapely.errors import GEOSException
from shapely.geometry import Polygon

from orcanest import geometry as geo
from conftest import prism, star_points


@pytest.mark.parametrize("retry", [False, True])
def test_footprint_keeps_concavity_and_hole(retry):
    hole = [(3 * math.cos(a / 8 * 2 * math.pi), 3 * math.sin(a / 8 * 2 * math.pi)) for a in range(8)]
    v, t = prism(star_points(), holes=[hole])
    union = geo.shapely.union_all

    def project(polys, grid_size=None):
        if retry and grid_size is None:
            raise GEOSException("TopologyException: Ring edge missing")
        return union(polys, grid_size=grid_size)

    with patch.object(geo.shapely, "union_all", side_effect=project) as calls:
        fp = geo.mesh_footprint(v, t)
    assert calls.call_count == (2 if retry else 1)
    assert fp.is_valid
    star = Polygon(star_points(), [hole])
    # exact projection: same area as the star with its hole, far from the convex hull
    assert abs(fp.area - star.area) < 0.05
    assert fp.area < 0.6 * star.convex_hull.area
    assert len(geo.polygons(fp)[0].interiors) == 1


def test_footprint_of_tilted_mesh_is_projection():
    # an L-shape rotated 90 deg about X: the shadow is a rectangle (width x height)
    import numpy as np
    pts = [(0, 0), (20, 0), (20, 5), (5, 5), (5, 20), (0, 20)]
    v, t = prism(pts, height=8)
    rx = np.array([[1, 0, 0], [0, 0, -1], [0, 1, 0]])
    fp = geo.mesh_footprint(v @ rx.T, t)
    x0, y0, x1, y1 = fp.bounds
    assert abs((x1 - x0) - 20) < 1e-6 and abs((y1 - y0) - 8) < 1e-6
    assert abs(fp.area - 20 * 8) < 0.05


def test_conservative_simplify_contains_original():
    circle = Polygon([(30 * math.cos(a / 2000 * 2 * math.pi), 30 * math.sin(a / 2000 * 2 * math.pi))
                      for a in range(2000)])
    s = geo.conservative_simplify(circle, max_vertices=60)
    assert geo.vertex_count(s) <= 60
    assert s.buffer(2e-3).contains(circle)  # contract: superset up to 2 um grid snapping
    assert s.area < circle.area * 1.05


def test_useless_holes_dropped():
    outer = [(0, 0), (50, 0), (50, 50), (0, 50)]
    small = [(10, 10), (12, 10), (12, 12), (10, 12)]
    big = [(20, 20), (45, 20), (45, 45), (20, 45)]
    p = Polygon(outer, [small, big])
    out = geo.drop_useless_holes(p, min_hole_area=100)
    assert len(out.interiors) == 1


def test_place_rotates_about_origin_then_translates():
    sq = Polygon([(0, 0), (2, 0), (2, 1), (0, 1)])
    g = geo.place(sq, 90, 10, 0)
    x0, y0, x1, y1 = g.bounds
    assert (round(x0, 9), round(y0, 9), round(x1, 9), round(y1, 9)) == (9, 0, 10, 2)
