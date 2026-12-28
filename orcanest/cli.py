"""Command line: python -m orcanest project.3mf [--object ID] ..."""

from __future__ import annotations

import argparse
import sys

from . import clearance, pipeline
from .nesting import NestParams
from .project3mf import Project3MF


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="orcanest", description="High-density irregular nesting for Orca 3MF projects")
    ap.add_argument("project")
    ap.add_argument("--object", help="object id (default: the only / first object)")
    ap.add_argument("--max", type=int, help="maximum number of copies (60)")
    ap.add_argument("--spacing", type=float, default=2.0, help="part to part gap, mm (2.0)")
    ap.add_argument("--margin", type=float, default=3.0, help="bed edge margin, mm (3.0)")
    ap.add_argument("--time", type=float, default=120.0, help="solver time limit, s (120)")
    ap.add_argument("--rotation-step", type=float, default=0.0, help="0 = free rotation, else step in degrees")
    ap.add_argument("--bed", help="override bed size WxH in mm, e.g. 256x256")
    ap.add_argument("--ignore-prime-tower", action="store_true",
                    help="do not keep the prime tower position free (single-colour, no tower)")
    ap.add_argument("-o", "--output", help="output path (default: <name>_nested.3mf)")
    ap.add_argument("--svg", help="also write a preview SVG")
    ap.add_argument("--list", action="store_true", help="list objects and exit")
    ap.add_argument("-v", "--verbose", action="store_true", help="print the solver search log")
    a = ap.parse_args(argv)

    proj = Project3MF(a.project)
    objs = pipeline.list_objects(proj)
    if a.list or not objs:
        for o in objs:
            print(f"{o['id']:>4}  {o['name']}  (instances: {o['instances']}, parts: {o['parts']})")
        return 0 if objs else 1
    oid = a.object or objs[0]["id"]
    bed = tuple(float(v) for v in a.bed.lower().split("x")) if a.bed else None

    for w in pipeline.project_warnings(proj):
        print("WARNING:", w, file=sys.stderr)
    job = pipeline.prepare(proj, oid, bed, avoid_prime_tower=not a.ignore_prime_tower)
    w, h = job.footprint.size
    print(f"object {oid} '{proj.objects[oid].name}': footprint {w:.1f} x {h:.1f} mm, "
          f"area {job.footprint.area:.1f} mm2, bed {job.bed.size[0]:.0f} x {job.bed.size[1]:.0f} mm, "
          f"obstacles {len(job.obstacles)}")
    margin = clearance.margin(proj, [oid], {}, a.margin)
    if margin > a.margin:
        print(f"margin {margin:g} mm instead of {a.margin:g} mm, to keep the skirt on the bed")
    params = NestParams(60 if a.max is None else a.max, a.spacing, margin, a.time, a.rotation_step,
                        explicit_limit=a.max is not None)

    def progress(n, t, how):
        print(f"  {t:6.1f}s  best = {n}  ({how})", flush=True)

    res = pipeline.run(job, params, progress)
    if a.verbose:
        print("\n".join(res.log))
    r = res.report
    from .outcome import comparison
    if comparison(res):
        print(comparison(res))
    print(f"result: {res.count} copies (solver {res.solver_count}) in {res.elapsed:.1f}s; "
          f"min gap {r.min_gap:.3f} mm, min edge {res.outer_edge:.3f} mm, valid={r.ok}")
    if a.svg:
        with open(a.svg, "w", encoding="utf-8") as f:
            f.write(pipeline.preview_svg(res))
    if res.count == 0:
        print("nothing fits", file=sys.stderr)
        return 2
    print("saved", pipeline.save(res, a.output))
    return 0


if __name__ == "__main__":
    sys.exit(main())
