"""Check a local wheel against this checkout, then smoke-test it without installing.

    python tools/check_wheel.py dist/orcanest-0.11.0-py3-none-any.whl

Uses the development interpreter's dependencies. Does not access OrcaSlicer.
"""

import argparse
import ast
import base64
import csv
import hashlib
import io
import json
import subprocess
import sys
import tomllib
import zipfile
from email.parser import Parser
from pathlib import Path


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("wheel", type=Path)
    args = ap.parse_args()
    wheel = args.wheel.resolve()
    root = Path(__file__).resolve().parents[1]
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    version = project["version"]
    assert wheel.name == f"orcanest-{version}-py3-none-any.whl", "wheel filename/version mismatch"
    info = f"orcanest-{version}.dist-info"
    with zipfile.ZipFile(wheel) as archive:
        assert archive.testzip() is None, "bad ZIP checksum"
        metadata = Parser().parsestr(archive.read(f"{info}/METADATA").decode("utf-8"))
        assert (metadata["Name"], metadata["Version"]) == ("orcanest", version)
        assert metadata["Requires-Python"] == project["requires-python"]
        assert "Tag: py3-none-any" in archive.read(f"{info}/WHEEL").decode()
        python_files = sorted((root / "orcanest").glob("*.py"))
        names = {name for name in archive.namelist() if not name.endswith("/")}
        expected = {"orcanest/" + path.name for path in python_files}
        assert {name for name in names if name.startswith("orcanest/") and name.endswith(".py")} == expected
        for path in [*python_files, root / "orcanest/_dll/python3.dll", root / "orcanest/_dll/LICENSE-PYTHON.txt"]:
            assert archive.read(path.relative_to(root).as_posix()) == path.read_bytes(), f"stale payload: {path.name}"
        tree = ast.parse(archive.read("orcanest/__init__.py"))
        found = [node.value.value for node in tree.body if isinstance(node, ast.Assign)
                 and any(isinstance(t, ast.Name) and t.id == "__version__" for t in node.targets)]
        assert found == [version]
        records = list(csv.reader(io.StringIO(archive.read(f"{info}/RECORD").decode())))
        assert {row[0] for row in records} == names
        for name, digest, size in records:
            if name == f"{info}/RECORD":
                continue
            data = archive.read(name)
            expected_hash = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
            assert digest == "sha256=" + expected_hash and size == str(len(data)), name
    smoke = """
import json,sys
sys.path.insert(0,sys.argv[1])
import orcanest
from orcanest import pipeline,geometry
from orcanest.nesting import NestParams
from orcanest.project3mf import Bed
from shapely.geometry import box
assert orcanest.__file__.startswith(sys.argv[1]),orcanest.__file__
fp=geometry.simplify_footprint(box(-4,-3,4,3),48)
job=pipeline.Job(None,('a',),(1,),(fp,),Bed(box(0,0,80,80)))
result=pipeline.run(job,NestParams(max_count=6,time_limit=1))
assert result.report.ok and result.count==6
print(json.dumps(dict(version=orcanest.__version__,count=result.count,valid=result.report.ok)))
"""
    done = subprocess.run([sys.executable, "-I", "-c", smoke, str(wheel)], capture_output=True,
                          text=True, encoding="utf-8", timeout=30, check=True)
    print(json.dumps(dict(wheel=str(wheel), version=version, python_files=len(python_files),
                          record_entries=len(records), sha256=hashlib.sha256(wheel.read_bytes()).hexdigest(),
                          smoke=json.loads(done.stdout))))


if __name__ == "__main__":
    main()
