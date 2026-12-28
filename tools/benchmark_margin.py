"""Compare a checkout and an extracted wheel using the same private STL (read only)."""
import argparse
import sys
import threading
from dataclasses import replace
from pathlib import Path

import trimesh
from shapely.geometry import Point, Polygon, box
from shapely.ops import unary_union

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("stl", type=Path)
parser.add_argument("--root", type=Path, default=Path.cwd())
parser.add_argument("--repeat", type=int, default=3)
parser.add_argument("--cases", nargs="+", default=["40/20", "0/4", "100/4"])
parser.add_argument("--extra", action="store_true", help="Also check Stop/Continue and two non-square beds")
args = parser.parse_args()
sys.path.insert(0, str(args.root.resolve()))
from orcanest import geometry, outcome, pipeline
from orcanest.nesting import NestParams
from orcanest.project3mf import Bed

assert Path(pipeline.__file__).resolve().is_relative_to(args.root.resolve()), "Wrong OrcaNest import"
mesh = trimesh.load(args.stl, process=True)
fp = geometry.build_footprint(mesh.vertices, mesh.faces, mesh.bounds.mean(axis=0)[:2])
job = pipeline.Job(None, ("a",), (1,), (fp,), Bed(box(0, 0, 256, 256)))
print(pipeline.__file__, fp.size, fp.area, flush=True)
for case in args.cases:
    limit, seconds = map(int, case.split("/"))
    for run in range(args.repeat):
        params = NestParams(limit or 1000, 2, 8, seconds, 90)
        if hasattr(params, "explicit_limit"):
            params.explicit_limit = bool(limit)
        result = pipeline.run(job, params)
        assert result.report.ok and outcome.verified(job, params, result.placements)
        bounds = unary_union([geometry.place(fp.exact, p.angle, p.x, p.y) for p in result.placements]).envelope
        print(case, run, result.count, round(result.report.min_edge, 4), round(bounds.area, 2),
              round(result.elapsed, 3), result.search.get("tighten"), flush=True)

if args.extra:
    cancel = threading.Event()
    params = NestParams(40, 2, 8, 20, 90)

    def stop_on_gain(poses, start, edge):
        if edge > start + 1:
            cancel.set()

    stopped = pipeline.run(job, params, cancel=cancel, on_margin=stop_on_gain)
    assert cancel.is_set() and outcome.verified(job, params, stopped.placements)
    continued = pipeline.run(job, replace(params, time_limit=7), incumbent=stopped.placements,
                             search=stopped.search, baseline=stopped.baseline)
    assert continued.report.min_edge >= stopped.report.min_edge and outcome.verified(job, params, continued.placements)
    for label, result in [("stop", stopped), ("continue", continued)]:
        print(label, result.count, result.report.min_edge, result.elapsed, result.search["tighten"])
    for bed in [Point(128, 128).buffer(128, quad_segs=24),
                Polygon([(0, 0), (256, 0), (256, 190), (190, 256), (0, 256)])]:
        shaped = replace(job, bed=Bed(bed))
        result = pipeline.run(shaped, replace(params, max_count=12, time_limit=8))
        assert outcome.verified(shaped, result.params, result.placements)
        print("bed", bed.area, result.count, result.report.min_edge, result.elapsed, result.search.get("tighten"))
