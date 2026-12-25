"""How many parts does the search place, and how fast? For comparing versions of OrcaNest, always on the same computer.

    python tools/benchmark.py [--seconds 10] [--source DIR] [case ...]

One case after the other, each with all processors. --source takes the plugin from another copy of
the repository, such as one made with "git worktree add ../old v0.7.0".

Columns: time until the first layout, parts (kits: sets) after 1 and 5 s and at the end, how much of
the bed the parts cover, and whether the independent check of the exact outlines passed.
"""
import argparse
import math
import os
import sys

from shapely import affinity, union_all
from shapely.geometry import Point, Polygon, box

L = Polygon([(0, 0), (60, 0), (60, 15), (15, 15), (15, 60), (0, 60)])
T = Polygon([(0, 0), (50, 0), (50, 12), (31, 12), (31, 50), (19, 50), (19, 12), (0, 12)])
SMALL_L = Polygon([(0, 0), (30, 0), (30, 10), (10, 10), (10, 30), (0, 30)])
TRIANGLE = Polygon([(0, 0), (55, 0), (18, 38)])
SMALL_TRIANGLE = Polygon([(0, 0), (30, 0), (0, 20)])
RING = Point(0, 0).buffer(32, quad_segs=24).difference(Point(0, 0).buffer(24, quad_segs=24))
DISC = Point(0, 0).buffer(15, quad_segs=24)
# A long foot, a short arm, a slanted rib and a round lug.
BRACKET = union_all([box(0, 0, 70, 12), box(0, 0, 12, 48), Polygon([(12, 12), (34, 12), (12, 34)]),
                     Point(64, 14).buffer(9, quad_segs=12), box(-8, 36, 12, 48)])
STAR = Polygon([(r * math.cos(k * math.pi / 5), r * math.sin(k * math.pi / 5)) for k, r in enumerate([26, 11] * 5)])
WRENCH = union_all([box(0, -5, 90, 5), Point(0, 0).buffer(13), Point(90, 0).buffer(11)]).difference(
    union_all([box(-20, -5, 0, 5), box(90, -4, 110, 4)]))
BED = box(0, 0, 256, 256)
CORNER = [box(0, 0, 18, 28)]        # what Orca keeps free on a P1S

# name: parts, how many of each in a set, bed, areas to keep free
CASES = {
    "l": ([L], [1], BED, []),
    "t": ([T], [1], BED, []),
    "triangle": ([TRIANGLE], [1], BED, []),
    "ring": ([RING], [1], BED, []),
    "bracket": ([BRACKET], [1], BED, []),
    "star": ([STAR], [1], BED, []),
    "wrench": ([WRENCH], [1], BED, []),
    "small-l": ([SMALL_L], [1], BED, []),
    "small-triangle": ([SMALL_TRIANGLE], [1], BED, []),
    "small-disc": ([affinity.scale(DISC, .5, .5, origin=(0, 0))], [1], BED, []),
    "askew-l": ([affinity.rotate(L, 17, origin=(0, 0))], [1], BED, []),
    "askew-bracket": ([affinity.rotate(BRACKET, 33, origin=(0, 0))], [1], BED, []),
    "corner-bracket": ([BRACKET], [1], BED, CORNER),
    "round-l": ([L], [1], Point(125, 125).buffer(125, quad_segs=24), []),
    "round-star": ([STAR], [1], Point(125, 125).buffer(125, quad_segs=24), []),
    "kit-bracket": ([BRACKET, SMALL_L, DISC], [1, 3, 1], BED, []),
    "kit-wrench": ([WRENCH, STAR, DISC], [1, 1, 2], BED, []),
    "kit-ring": ([RING, DISC, SMALL_TRIANGLE], [1, 1, 2], BED, []),    # the disc fits into the ring
}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cases", nargs="*", metavar="case", help=", ".join(CASES))
    ap.add_argument("--seconds", type=float, default=10)
    ap.add_argument("--source", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
    args = ap.parse_args()
    if unknown := set(args.cases) - set(CASES):
        ap.error(f"unknown case: {', '.join(sorted(unknown))}")
    sys.path.insert(0, os.path.abspath(args.source))
    import orcanest
    from orcanest import geometry as geo, pipeline
    from orcanest._compat import import_packingsolver
    from orcanest.nesting import NestParams
    from orcanest.project3mf import Bed
    import_packingsolver()

    print(f"OrcaNest {orcanest.__version__} from {os.path.dirname(orcanest.__file__)}, {args.seconds:g} s per case")
    print(f"{'case':16}{'first':>7}{'1 s':>6}{'5 s':>6}{'end':>6}{'cover':>8}  check")
    for name in args.cases or CASES:
        parts, quantities, bed, zones = CASES[name]
        smallest = min(g.area for g in parts)
        job = pipeline.Job(None, tuple(map(str, range(len(parts)))), tuple(quantities),
                           tuple(geo.simplify_footprint(g, smallest) for g in parts),
                           Bed(bed, zones), zones, zones, (0.0,) * len(zones))
        res = pipeline.run(job, NestParams(max_count=3000, spacing=2, margin=3, time_limit=args.seconds))
        steps = [(t, n // sum(quantities)) for t, n in res.history]
        first, after = f"{steps[0][0]:.2f}" if steps else "-", lambda t: max((n for u, n in steps if u <= t), default=0)
        cover = sum(parts[p.part].area for p in res.placements) / bed.area
        print(f"{name:16}{first:>7}{after(1):6}{after(5):6}{res.sets:6}{cover:8.1%}  {'ok' if res.report.ok else 'FAILED'}", flush=True)


if __name__ == "__main__":
    main()
