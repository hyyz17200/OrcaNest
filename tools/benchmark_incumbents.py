"""Compare qualified incumbent plates against independent searching, offline.

Generate synthetic incumbents once from a pinned source with --make-fixtures FILE.
Then run each --case in a fresh process with --fixtures FILE and --source DIR.
No OrcaSlicer process, project or plugin installation is accessed.
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace as NS

import numpy as np
import shapely
from shapely.geometry import Polygon

from benchmark import CASES


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--source", default=str(Path(__file__).resolve().parents[1]))
    ap.add_argument("--seconds", type=float, default=3)
    ap.add_argument("--make-fixtures", type=Path)
    ap.add_argument("--fixtures", type=Path)
    ap.add_argument("--case", choices=["bracket", "kit-bracket", "round-star", "corner-bracket", "fill-corner"])
    args = ap.parse_args()
    sys.path.insert(0, os.path.abspath(args.source))
    import orcanest
    from orcanest import geometry as geo, pipeline
    from orcanest.nesting import NestParams
    from orcanest.project3mf import Bed, BuildItem, Component, ObjectInfo, Placement

    def encode(shape):
        return [{"outer": list(p.exterior.coords), "holes": [list(h.coords) for h in p.interiors]}
                for p in geo.polygons(shape)]

    def decode(polygons):
        return shapely.union_all([Polygon(p["outer"], p["holes"]) for p in polygons])

    params = NestParams(max_count=1000, spacing=2, margin=3, time_limit=args.seconds)
    if args.make_fixtures:
        fixtures = {}
        for name in ("bracket", "kit-bracket", "round-star", "corner-bracket"):
            parts, quantities, bed, zones = CASES[name]
            smallest = min(g.area for g in parts)
            job = pipeline.Job(None, tuple(map(str, range(len(parts)))), tuple(quantities),
                               tuple(geo.simplify_footprint(g, smallest) for g in parts),
                               Bed(bed, zones), zones, zones, (0.0,) * len(zones))
            result = pipeline.run(job, params)
            if not result.report.ok or not result.count:
                raise RuntimeError(f"No qualified fixture for {name}")
            fixtures[name] = dict(parts=list(map(encode, parts)), quantities=quantities, bed=encode(bed),
                                  zones=list(map(encode, zones)),
                                  placements=[[p.angle, p.x, p.y, p.part] for p in result.placements])
        fixtures["fill-corner"] = dict(fixtures["corner-bracket"], keep=True)
        args.make_fixtures.write_text(json.dumps(dict(version=orcanest.__version__, seconds=args.seconds,
                                                     cases=fixtures)), encoding="utf-8")
        print(json.dumps({name: len(c["placements"]) for name, c in fixtures.items()}))
        return
    if not args.fixtures or not args.case:
        ap.error("give --make-fixtures, or --fixtures and --case")
    spec = json.loads(args.fixtures.read_text(encoding="utf-8"))["cases"][args.case]
    parts, quantities = list(map(decode, spec["parts"])), tuple(spec["quantities"])
    placements = [Placement(*p) for p in spec["placements"]]
    objects, oriented = {}, []
    for i, shape in enumerate(parts):
        own, items = [p for p in placements if p.part == i], []
        oriented.append(geo.place(shape, own[0].angle, 0, 0))
        for p in own:
            matrix = geo.rotation_z(p.angle)
            matrix[:2, 3] = p.x, p.y
            items.append(BuildItem(str(i), matrix, ""))
        objects[str(i)] = ObjectInfo(str(i), str(i), [Component("", "m", np.eye(4))], {}, items)
    zones = list(map(decode, spec["zones"]))
    fixed = [geo.place(parts[p.part], p.angle, p.x, p.y) for p in placements] if spec.get("keep") else []
    obstacles = zones + fixed
    smallest = min(g.area for g in oriented)
    job = pipeline.Job(NS(objects=objects), tuple(objects), quantities,
                       tuple(geo.simplify_footprint(g, smallest) for g in oriented),
                       Bed(decode(spec["bed"]), zones), obstacles, obstacles, (0.0,) * len(obstacles),
                       kept=len(fixed))
    started = time.perf_counter()
    result = pipeline.run(job, params)
    wall = time.perf_counter() - started
    baseline = getattr(result, "baseline", None)
    print(json.dumps(dict(version=orcanest.__version__, case=args.case, seconds=args.seconds,
                          original=len(placements), count=result.count, sets=result.sets,
                          valid=result.report.ok, wall=round(wall, 4),
                          first=round(result.history[0][0], 4) if result.history else None,
                          baseline_valid=baseline.valid if baseline else None,
                          source=getattr(result, "source", None))))


if __name__ == "__main__":
    main()
