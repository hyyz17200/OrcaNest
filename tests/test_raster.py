"""Areas on the grid contain everything that is printed, and hardly more."""

import numpy as np
import pytest
import shapely
from shapely.geometry import LineString, MultiPolygon, Point, Polygon

from orcanest import raster
from orcanest.raster import CELL, Grid, grow, shrink


def middles(grid):
    row, column = np.indices(grid.size)
    return (column + grid.low[0] + .5) * CELL, (row + grid.low[1] + .5) * CELL


def test_fill_marks_the_cells_whose_middle_is_inside():
    ring = Point(1.03, -2).buffer(3).difference(Point(1.5, -2).buffer(1.2))
    shape = MultiPolygon([ring, Polygon([(4.51, 0), (6, 3.3), (4.2, 5)])])
    grid = Grid(shape.bounds, .3)
    area = grid.fill(shape)
    assert np.array_equal(area, shapely.contains_xy(shape, *middles(grid)))
    outline = shapely.union_all(grid.rectangles(area))
    assert outline.area == pytest.approx(area.sum() * CELL ** 2)
    assert np.array_equal(area, shapely.contains_xy(outline, *middles(grid)))


@pytest.mark.parametrize("radius", [1.5, 4, 6.07])
def test_grow_and_shrink_reach_as_far_as_a_disc(radius):
    area = np.random.default_rng(3).random((40, 50)) < .01
    marked, cells = np.argwhere(area), np.argwhere(np.ones_like(area))
    near = np.hypot(*(cells[:, None] - marked).T).min(axis=0).reshape(area.shape) <= radius
    assert np.array_equal(grow(area, radius), near)
    assert np.array_equal(shrink(~area, radius), ~near)


def test_strokes_contain_every_path(monkeypatch):
    rng = np.random.default_rng(5)
    start = rng.uniform(0, 30, (100, 2))
    paths = np.c_[start, start + rng.normal(0, 6, (100, 2)), rng.choice([.42, .5, .85], 100)]
    paths[:20, 2:4] = paths[:20, :2]        # dots
    exact = shapely.union_all([LineString([p[:2], p[2:4]]).buffer(p[4] / 2) if (p[:2] != p[2:4]).any()
                               else Point(p[:2]).buffer(p[4] / 2) for p in paths])
    grid = Grid(exact.bounds, .5)
    area = grid.strokes(paths)
    found = shapely.union_all(grid.rectangles(area))
    assert found.buffer(1e-6).contains(exact) and exact.buffer(.2).contains(found)
    monkeypatch.setattr(raster, "_LINES", 40)
    assert np.array_equal(grid.strokes(paths), area)
