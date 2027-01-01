"""scripts/kernel.py: the calls that replace the source file."""
import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "skill" / "scripts" / "kernel.py"
SOURCE = "#include <cstdio>\n#ifndef WORK\n#define WORK %d\n#endif\nint main() { std::printf(\"%%d\\n\", WORK); }\n"
PERF = """#!/bin/sh
# Stands in for perf, which CI runners do not have: runs the command and gives each event the count 1.
while [ "$1" != -- ] && [ $# -gt 1 ]; do [ "$1" = -e ] && echo "1;;$2;1;100.00" >&2; shift; done
[ "$1" = -- ] && shift; exec "$@"
"""


def project(folder):
    (folder / "src").mkdir()
    (folder / "src" / "k.cpp").write_text(SOURCE % 50)
    (folder / "bin").mkdir()
    (folder / "bin" / "perf").write_text(PERF)
    (folder / "bin" / "perf").chmod(0o755)
    (folder / "tmp").mkdir()


def call(folder, *options):
    env = {**os.environ, "PATH": f"{folder / 'bin'}:{os.environ['PATH']}"}
    return subprocess.run([sys.executable, str(SCRIPT), *options], cwd=folder, env=env, capture_output=True, text=True)


def last_call(folder, check):
    project(folder)
    lost = {"name": "x", "from": SOURCE % 80, "text": SOURCE % 40, "time": 40, "tested": 3, "tried": []}
    now = {"name": "now", "from": SOURCE % 50, "text": SOURCE % 50, "time": 50, "tested": 3, "tried": [], "others": [lost]}
    (folder / "tmp" / "tune.json").write_text(json.dumps(now))
    options = {"src": "src/k.cpp", "build": "g++ -o drive src/k.cpp", "check": check, "run": "./drive", "times": [50], "search": 0, "events": [], "slots": False, "work": []}
    (folder / "tmp" / "kernel.json").write_text(json.dumps(options))
    return call(folder, "--last")


def test_last_call_takes_a_tuned_version_that_lost_before(tmp_path):
    r = last_call(tmp_path, "test -x drive")
    assert r.returncode == 0, r.stderr
    assert "Finished: 40," in r.stdout and "passed with 8 new seeds" in r.stdout, r.stdout
    assert (tmp_path / "src" / "k.cpp").read_text() == SOURCE % 40


def test_last_call_reports_a_wrong_result(tmp_path):
    """The check passes one time for each folder, so only the last eight checks fail."""
    r = last_call(tmp_path, "test ! -e seen && touch seen")
    assert "THE CHECK FAILED" in r.stdout and "Finished" not in r.stdout, r.stdout + r.stderr


def test_first_call_keeps_the_original_source(tmp_path):
    project(tmp_path)
    (tmp_path / "tmp" / "a.cpp").write_text(SOURCE % 30)
    call(tmp_path, "--src", "src/k.cpp", "--build", "g++ -o drive src/k.cpp", "--check", "true", "--run", "./drive", "a")
    assert (tmp_path / "src" / "k.cpp").read_text() == SOURCE % 30
    assert (tmp_path / "tmp" / "kept" / "0.cpp").read_text() == SOURCE % 50


def test_without_hardware_counters_the_message_names_the_cause(tmp_path):
    project(tmp_path)
    (tmp_path / "bin" / "perf").write_text(PERF.replace('"1;;', '"<not supported>;;'))
    r = call(tmp_path, "--src", "src/k.cpp", "--build", "g++ -o drive src/k.cpp", "--check", "true", "--run", "./drive")
    assert r.returncode == 1 and "perf counts no cycles here" in r.stderr, r.stderr
