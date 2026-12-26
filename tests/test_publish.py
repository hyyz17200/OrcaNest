"""Runs the publish step of the release workflow offline: curl is a stub, nothing is sent."""
import json
import os
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

WORKFLOW = Path(__file__).parents[1] / ".github/workflows/publish-orcacloud.yml"
STEP = "      - name: Publish release to OrcaCloud\n        run: |\n"
CURL = r"""#!/bin/sh
while [ $# -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift ;;
    --form-string) form="$2"; shift ;;
  esac
  shift
done
if [ -z "$out" ]; then echo '{"value":"token"}'; exit; fi
printf %s "$form" > form.txt
echo '{"version":"1.2.3","error":"version is not higher"}' > "$out"
printf %s "$STATUS"
"""

pytestmark = pytest.mark.skipif(os.name != "posix" or not shutil.which("jq"), reason="needs a POSIX shell and jq")


def publish(folder, notes, status="201"):
    script = textwrap.dedent(WORKFLOW.read_text(encoding="utf-8").split(STEP)[1])
    curl = folder / "curl"
    curl.write_text(CURL)
    curl.chmod(0o755)
    (folder / "upload").mkdir(exist_ok=True)
    (folder / "upload/x.whl").touch()
    (folder / "event.json").write_text(json.dumps(dict(release=dict(body=notes))))
    env = dict(PATH=f"{folder}{os.pathsep}{os.environ['PATH']}", STATUS=status, GITHUB_REF_NAME="v1.2.3",
               GITHUB_EVENT_PATH="event.json", PUBLISH_URL="https://publish.invalid",
               ACTIONS_ID_TOKEN_REQUEST_URL="https://token.invalid/?", ACTIONS_ID_TOKEN_REQUEST_TOKEN="x")
    return subprocess.run(["bash", "-e", "-c", script], cwd=folder, env=env, capture_output=True,
                          encoding="utf-8", timeout=60)


@pytest.mark.parametrize("notes, sent", [
    (None, None), ("", None), ('中文 "x" $(y)\n- z', '中文 "x" $(y)\n- z'),
    ("a" * 4000, "a" * 4000), ("a" * 4001, "a" * 4000), ("界" * 2000, "界" * 1333), ("🐈" * 1001, "🐈" * 1000),
    ("a" * 125000, "a" * 4000),  # the longest that GitHub takes; more than a pipe holds
], ids=["none", "empty", "special", "limit", "over", "chinese", "emoji", "longest"])
def test_release_notes_of_any_length_are_sent(tmp_path, notes, sent):
    run = publish(tmp_path, notes)
    assert run.returncode == 0, run.stderr
    metadata = json.loads((tmp_path / "form.txt").read_text(encoding="utf-8").removeprefix("metadata="))
    assert metadata == (dict(version="1.2.3") if sent is None else dict(version="1.2.3", changelog=sent))


def test_refused_release_fails_with_the_reason(tmp_path):
    run = publish(tmp_path, "notes", "409")
    assert run.returncode == 1
    assert "HTTP 409" in run.stderr and "version is not higher" in run.stderr
