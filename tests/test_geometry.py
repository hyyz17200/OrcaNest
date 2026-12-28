import math
import os
from unittest.mock import patch

import numpy as np
import pytest
from shapely.errors import GEOSException
from shapely.geometry import LineString, Polygon, box

from orcanest import geometry as geo
from orcanest.i18n import chinese
from conftest import FIXTURES, prism, star_points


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


@pytest.mark.parametrize("name", ["union_lost_0.7mm2", "union_lost_25mm2", "union_lost_88mm2"])
def test_footprint_covers_every_triangle(name):
    """GEOS 3.14.1 leaves out a piece of these random meshes, without an error."""
    with np.load(os.path.join(FIXTURES, name + ".npz")) as mesh:
        v, t = mesh["vertices"], mesh["triangles"]
    footprint = geo.mesh_footprint(v, t)
    # No union here, because the outline itself comes from one: every triangle on its own, then points all over.
    triangles = geo.shapely.polygons(v[t][:, :, :2])
    assert geo.shapely.area(geo.shapely.difference(triangles, footprint.buffer(1e-3))).max() < 1e-6
    x0, y0, x1, y1 = footprint.bounds
    points = geo.shapely.points(np.random.default_rng(0).uniform((x0, y0), (x1, y1), (5000, 2)))
    points = points[geo.shapely.covers(footprint.buffer(-1e-2), points)]
    assert len(points) > 1000
    assert len(np.unique(geo.shapely.STRtree(triangles).query(points, predicate="intersects")[0])) == len(points)


@pytest.mark.parametrize("tile, broken", [(4000, 1), (4, 1), (4, 1000)])
def test_a_union_that_lacks_a_piece_is_repeated(monkeypatch, tile, broken):
    """Whatever GEOS does with the cases above: in the only union, in a tile and in every merge."""
    v, t = prism(star_points())
    right = geo.mesh_footprint(v, t)
    union, lost, repeated = geo.shapely.union_all, [], []

    def lossy(polys, grid_size=None):
        whole = union(polys, grid_size=grid_size)
        if grid_size is not None:
            repeated.append(grid_size)
        elif len(lost) < broken:
            lost.append(1)
            x0, y0, x1, y1 = whole.bounds
            return whole.difference(Polygon([(x0, y0), ((x0 + x1) / 2, y0), ((x0 + x1) / 2, y1), (x0, y1)]))
        return whole

    monkeypatch.setattr(geo, "_TILE", tile)
    monkeypatch.setattr(geo.shapely, "union_all", lossy)
    footprint = geo.mesh_footprint(v, t)
    assert lost and repeated == [1e-6] * len(lost)
    assert footprint.symmetric_difference(right).area < 1e-3


def _crossed(whole):
    x0, y0, x1, y1 = whole.bounds
    return Polygon([(x0, y0), (x1, y1), (x1, y0), (x0, y1)])


BROKEN = {
    "piece missing": lambda whole: whole.difference(box(*whole.bounds[:2], whole.centroid.x, whole.bounds[3])),
    "empty": lambda whole: Polygon(),
    "crossed": _crossed,
    "line": lambda whole: LineString(whole.envelope.exterior.coords),
    "covered twice": lambda whole: geo.MultiPolygon(geo.polygons(whole) * 2),       # invalid, but nothing is missing
}


@pytest.mark.parametrize("tile", [4000, 4])
@pytest.mark.parametrize("grids", [(1e-6,), (1e-6, 1e-5)])
@pytest.mark.parametrize("fault", BROKEN)
def test_a_broken_repeat_is_noticed(monkeypatch, fault, grids, tile):
    """In the only union or in one of the tiles. The next grid makes up for it, or there is no outline at all."""
    v, t = prism(star_points())
    right = geo.mesh_footprint(v, t)
    union, asked, tried = geo.shapely.union_all, [], []

    def project(polys, grid_size=None):
        asked.append(polys)
        if polys is not asked[0]:
            return union(polys, grid_size=grid_size)
        tried.append(grid_size)
        if grid_size is None:
            raise GEOSException("TopologyException: side location conflict")
        whole = union(polys, grid_size=grid_size)
        return BROKEN[fault](whole) if grid_size in grids else whole

    monkeypatch.setattr(geo, "_TILE", tile)
    monkeypatch.setattr(geo.shapely, "union_all", project)
    if 1e-5 in grids:
        with pytest.raises(ValueError, match="could not be worked out"):
            geo.mesh_footprint(v, t)
    else:
        assert geo.mesh_footprint(v, t).symmetric_difference(right).area < 1e-3
    assert tried == [None, 1e-6, 1e-5]


@pytest.mark.parametrize("polys", [
    [box(0, 0, 10, 10), Polygon([(10, 0), (50, 0), (50, 4e-7)])],
    [box(0, 0, 10, 10), Polygon([(9, 1), (60.1234567, 20.7654321), (60.1234567, 20.76543245)])],
    [Polygon([(0, 0), (40, 0), (40, 4e-7)]), Polygon([(0, 0), (40, 4e-7), (0, 4e-7)])],     # a tile of nothing else
    [Polygon([(0, k), (40, k), (40, k + 4e-7)]) for k in range(100)],     # 8e-4 mm2 together
])
def test_slivers_may_vanish_on_the_grid(monkeypatch, polys):
    """Real parts have them, in walls that are almost upright. They are no reason to refuse a part."""
    union, tried = geo.shapely.union_all, []

    def project(polys, grid_size=None):
        tried.append(grid_size)
        if grid_size is None:
            raise GEOSException("TopologyException: side location conflict")
        return union(polys, grid_size=grid_size)

    monkeypatch.setattr(geo.shapely, "union_all", project)
    whole = geo._union(polys)
    assert tried == [None, 1e-6]
    assert not geo.shapely.covers(whole.buffer(1e-4), polys).all()      # or this test shows nothing


def test_a_small_piece_is_no_sliver():
    part = box(0, 0, 10, 10)
    assert geo._missing(part, [part, box(10, 0, 10.02, .02)]) > 1e-4
    assert geo._missing(part, [part, box(10, 0, 10.001, 1)]) > 1e-4


def test_threads_that_join_tiles_keep_the_language(monkeypatch):
    union = geo.shapely.union_all
    monkeypatch.setattr(geo, "_TILE", 4)
    monkeypatch.setattr(geo.shapely, "union_all", lambda polys, grid_size=None: BROKEN["piece missing"](union(polys)))
    token = chinese.set(True)
    try:
        with pytest.raises(ValueError, match="无法算出零件的轮廓"):
            geo.mesh_footprint(*prism(star_points()))
    finally:
        chinese.reset(token)


@pytest.mark.parametrize("grid", [None, 1e-6])
def test_other_geos_errors_are_passed_on(monkeypatch, grid):
    def project(polys, grid_size=None):
        raise GEOSException("IllegalArgumentException: x" if grid_size == grid else "TopologyException: x")

    monkeypatch.setattr(geo.shapely, "union_all", project)
    with pytest.raises(GEOSException, match="IllegalArgumentException"):
        geo.mesh_footprint(*prism(star_points()))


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


def _bumpy_sphere(n=60):
    """Closed mesh with folds, so several faces overlap in projection."""
    import numpy as np
    lat, lon = np.meshgrid(np.linspace(0, np.pi, n + 1)[1:-1], np.arange(n) * 2 * np.pi / n, indexing="ij")
    r = 20 + 6 * np.sin(5 * lon) * np.sin(4 * lat)
    ring = np.stack([r * np.sin(lat) * np.cos(lon), r * np.sin(lat) * np.sin(lon), r * np.cos(lat)], axis=-1)
    v = np.vstack([ring.reshape(-1, 3), [[0, 0, 20], [0, 0, -20]]])
    top, bottom, last, t = len(v) - 2, len(v) - 1, (n - 2) * n, []
    for j in range(n):
        k = (j + 1) % n
        t += [(top, j, k), (bottom, last + k, last + j)]
        for i in range(n - 2):
            a, b, c, d = i * n + j, i * n + k, (i + 1) * n + j, (i + 1) * n + k
            t += [(a, c, d), (a, d, b)]
    return v, np.array(t)


@pytest.mark.parametrize("closed", [True, False])
def test_tiled_footprint_matches_plain_union(closed):
    import numpy as np
    v, t = _bumpy_sphere()
    assert geo._is_closed(t, len(v))
    if not closed:
        # A cap facing up and a separate one facing down: neither side is enough alone.
        z = v[t][:, :, 2].mean(axis=1)
        x = v[t][:, :, 0].mean(axis=1)
        t = t[((z > 5) & (x > 0)) | ((z < -5) & (x < 0))]
        assert not geo._is_closed(t, len(v))
    tri = v[t][:, :, :2]
    plain = geo.shapely.union_all(geo.shapely.polygons(np.concatenate([tri, tri[:, :1]], axis=1)))
    with patch.object(geo, "_TILE", 200), patch.object(geo.shapely, "polygons", wraps=geo.shapely.polygons) as made:
        tiled = geo.mesh_footprint(v, t)
    sizes = [len(call.args[0]) for call in made.call_args_list]
    assert max(sizes) <= 200 and sum(sizes) > 1000      # never a polygon for every triangle at once
    assert tiled.is_valid
    assert tiled.symmetric_difference(plain).area < 1e-3


def test_parts_are_turned_upright_only_if_that_helps():
    bar = Polygon([(0, 0), (40, 0), (40, 6), (10, 6), (10, 15), (0, 15)])
    for angle in (0, 90, 180, 270, 0.1):
        assert geo.upright(geo.place(bar, angle, 5, 5)) == 0
    for angle in (17, 45, 133, 260):
        askew = geo.place(bar, angle, 5, 5)
        x0, y0, x1, y1 = geo.place(askew, geo.upright(askew), 0, 0).bounds
        assert (x1 - x0, y1 - y0) == pytest.approx((40, 15))
