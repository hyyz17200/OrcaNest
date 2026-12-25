"""Areas on a fine grid. What they cost depends on their size, not on how many lines cover them."""

from __future__ import annotations

import math

import numpy as np
import shapely
from shapely.geometry.base import BaseGeometry

CELL = 0.05             # mm
_HALF = math.sqrt(0.5)  # from the middle of a cell to its corners, in cells
_LINES = 50_000         # at a time


class Grid:
    """An area is an array with one flag per cell. Every row runs along x."""

    def __init__(self, bounds, margin: float):
        x0, y0, x1, y1 = bounds
        self.low = np.floor([(x0 - margin) / CELL, (y0 - margin) / CELL]).astype(int)
        columns, rows = np.ceil([(x1 + margin) / CELL, (y1 + margin) / CELL]).astype(int) - self.low
        self.size = rows, columns

    def fill(self, shape: BaseGeometry) -> np.ndarray:
        """All cells whose middle lies in the shape."""
        points, ring = shapely.get_coordinates(shapely.get_rings(shapely.get_parts(shape)), return_index=True)
        points = points / CELL - self.low - 0.5     # the middle of a cell has whole numbers now
        same = ring[1:] == ring[:-1]
        (x0, y0), (x1, y1) = points[:-1][same].T, points[1:][same].T
        first = np.ceil(np.minimum(y0, y1)).astype(int)
        count = np.ceil(np.maximum(y0, y1)).astype(int) - first
        # Take every edge once for each row that it crosses. A row enters or leaves the shape there.
        edge = np.repeat(np.arange(len(count)), count)
        row = first[edge] + np.arange(len(edge)) - np.repeat(np.cumsum(count) - count, count)
        x = x0[edge] + (row - y0[edge]) * (x1 - x0)[edge] / (y1 - y0)[edge]
        area = np.zeros(self.size, bool)
        np.logical_xor.at(area, (row, np.ceil(x).astype(int)), True)
        return np.logical_xor.accumulate(area, axis=1)

    def strokes(self, paths: np.ndarray) -> np.ndarray:
        """All cells that the paths (x0, y0, x1, y1, width) touch, and a few more around them."""
        area = np.zeros(self.size, bool)
        widths = np.ceil(paths[:, 4] / CELL - 1e-6)
        for width in np.unique(widths):
            chosen, marks = np.flatnonzero(widths == width), np.zeros(self.size, bool)
            for part in np.array_split(chosen, len(chosen) // _LINES + 1):
                self._mark(marks, paths[part, :4] / CELL)
            # A printed point is this far from a mark at most: along the line and across,
            # then to the middle of the marked cell and from the middle of its own.
            area |= grow(marks, math.hypot(1, width / 2) + 2 * _HALF + 0.01)
        return area

    def _mark(self, area, lines):
        """Mark points on the lines, at most two cells apart."""
        start, way = lines[:, :2] - self.low, lines[:, 2:] - lines[:, :2]
        steps = np.maximum(1, np.ceil(np.hypot(*way.T) / 2))
        order = np.argsort(-steps)      # the longest first, so that a slice holds all that are not done yet
        start, step, steps = start[order], (way / steps[:, None])[order], steps[order]
        for k, count in enumerate(np.searchsorted(-steps, -np.arange(steps[0] + 1), side="right")):
            x, y = (start[:count] + k * step[:count]).astype(int).T
            area[y, x] = True

    def rectangles(self, area: np.ndarray) -> np.ndarray:
        """The marked cells as polygons, one for every run in a row."""
        area = np.pad(area, ((0, 0), (1, 1)))
        row, x = np.nonzero(area[:, 1:] != area[:, :-1])    # each run starts and ends once
        x, y = x + self.low[0], row[::2] + self.low[1]
        return shapely.box(x[::2] * CELL, y * CELL, x[1::2] * CELL, (y + 1) * CELL)


def grow(area: np.ndarray, radius: float) -> np.ndarray:
    """All cells whose middle is at most ``radius`` cells from that of a marked one."""
    out, wide, reach = np.zeros_like(area), area.copy(), 0
    for row in range(int(radius), -1, -1):      # from the top of the disc to its widest row
        while reach < int(math.sqrt(radius * radius - row * row)):
            reach += 1
            wide[:, reach:] |= area[:, :-reach]
            wide[:, :-reach] |= area[:, reach:]
        out[row:] |= wide[:len(wide) - row]
        out[:len(out) - row] |= wide[row:]
    return out


def shrink(area: np.ndarray, radius: float) -> np.ndarray:
    return ~grow(~area, radius)


def close(area: np.ndarray, radius: float) -> np.ndarray:
    """Fill gaps that are less than about twice the radius wide."""
    radius += 0.5       # The top of a disc with a whole radius is a single cell, which fits into every dent.
    return shrink(grow(area, radius), radius)
