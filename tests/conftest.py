import math
import os
import sys

import numpy as np
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
FIXTURES = os.path.join(ROOT, "tests", "fixtures")


def star_points(R=25.0, r=10.0, n=5):
    return [((R if i % 2 == 0 else r) * math.cos(math.pi / 2 + i * math.pi / n),
             (R if i % 2 == 0 else r) * math.sin(math.pi / 2 + i * math.pi / n)) for i in range(2 * n)]


def prism(points, height=5.0, offset=(0.0, 0.0, 0.0), holes=()):
    """Closed prism mesh (vertices, triangles) extruded from a polygon."""
    import trimesh
    from shapely.geometry import Polygon
    m = trimesh.creation.extrude_polygon(Polygon(points, list(holes)), height)
    return np.asarray(m.vertices) + np.array(offset), np.asarray(m.faces)


@pytest.fixture
def star_a1():
    return os.path.join(FIXTURES, "star_a1.3mf")
