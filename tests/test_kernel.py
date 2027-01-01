"""scripts/kernel.py: the calls that replace the source file."""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "skill" / "scripts" / "kernel.py"
SOURCE = "#include <cstdio>\n#ifndef WORK\n#define WORK %d\n#endif\nint main() { std::printf(\"%%d\\n\", WORK); }\n"
PERF = """#!/bin/sh
# Stands in for perf, which CI runners do not have: runs the command and gives each event the count 1.
while [ "$1" != -- ] && [ $# -gt 1 ]; do [ "$1" = -e ] && echo "1;;$2;1;100.00" >&2; shift; done
[ "$1" = -- ] && shift; exec "$@"
"""


def counters():
    """True when perf counts cycles here."""
    try: r = subprocess.run(["perf", "stat", "-x;", "-e", "cycles:u", "true"], capture_output=True, text=True)
    except FileNotFoundError: return False
    return any(line[:1].isdigit() for line in r.stderr.splitlines())


COUNTERS = counters()


def project(folder):
    (folder / "src").mkdir()
    (folder / "src" / "k.cpp").write_text(SOURCE % 50)
    (folder / "bin").mkdir()
    (folder / "bin" / "perf").write_text(PERF)
    (folder / "bin" / "perf").chmod(0o755)
    (folder / "tmp").mkdir()


def call(folder, *options, before=()):
    env = {**os.environ, "PATH": f"{folder / 'bin'}:{os.environ['PATH']}"}
    return subprocess.run([*before, sys.executable, str(SCRIPT), *options], cwd=folder, env=env, capture_output=True, text=True)


def last_call(folder, check, original=80, **more):
    project(folder)
    lost = {"name": "x", "from": SOURCE % 80, "text": SOURCE % 40, "time": 40, "tested": 3, "tried": []}
    now = {"name": "now", "from": SOURCE % 50, "text": SOURCE % 50, "time": 50, "tested": 3, "tried": [], "others": [lost]}
    (folder / "tmp" / "tune.json").write_text(json.dumps(now))
    (folder / "tmp" / "kept").mkdir()
    (folder / "tmp" / "kept" / "0.cpp").write_text(SOURCE % original)
    options = {"src": "src/k.cpp", "build": "g++ -o drive src/k.cpp", "check": check, "run": "./drive", "times": [50], "search": 0, "events": [], "group": "", "work": [], **more}
    (folder / "tmp" / "kernel.json").write_text(json.dumps(options))
    return call(folder, "--last")


def test_last_call_takes_a_tuned_version_that_lost_before(tmp_path):
    r = last_call(tmp_path, "test -x drive")
    assert r.returncode == 0, r.stderr
    assert "Finished: 40, 2 times faster" in r.stdout and "passed with 8 new seeds" in r.stdout, r.stdout
    assert "The build took" not in r.stdout, r.stdout
    assert (tmp_path / "src" / "k.cpp").read_text() == SOURCE % 40


def test_last_call_goes_back_to_a_faster_original(tmp_path):
    r = last_call(tmp_path, "test -x drive", original=30)
    assert "Finished: 30, 1 times faster" in r.stdout, r.stdout + r.stderr
    assert (tmp_path / "src" / "k.cpp").read_text() == SOURCE % 30


def test_last_call_reports_a_wrong_result(tmp_path):
    """The check passes one time for each folder, so only the last eight checks fail."""
    r = last_call(tmp_path, "test ! -e seen && touch seen")
    assert "THE CHECK FAILED" in r.stdout and "Finished" not in r.stdout, r.stdout + r.stderr


def test_the_page_names_a_slow_build(tmp_path):
    r = last_call(tmp_path, "test -x drive", build="sleep 11; g++ -o drive src/k.cpp")
    assert "The build took 1" in r.stdout and "Finished" in r.stdout, r.stdout + r.stderr


def test_an_early_last_call_works_after_three_more_calls(tmp_path):
    r = last_call(tmp_path, "test -x drive", minutes=100)
    assert r.returncode == 1 and "Not yet" in r.stderr and "after 3 more calls" in r.stderr, r.stdout + r.stderr
    state = json.loads((tmp_path / "tmp" / "kernel.json").read_text())
    for calls, done in ((2, False), (3, True)):
        (tmp_path / "tmp" / "kernel.json").write_text(json.dumps({**state, "times": [50] * (1 + calls)}))
        r = call(tmp_path, "--last")
        assert (r.returncode == 0) == done, r.stdout + r.stderr
    assert r.returncode == 0 and "passed with 8 new seeds" in r.stdout, r.stdout + r.stderr


def test_first_call_keeps_the_original_source(tmp_path):
    project(tmp_path)
    (tmp_path / "tmp" / "a.cpp").write_text(SOURCE % 30)
    call(tmp_path, "--src", "src/k.cpp", "--build", "g++ -o drive src/k.cpp", "--check", "true", "--run", "./drive", "a")
    assert (tmp_path / "src" / "k.cpp").read_text() == SOURCE % 30
    assert (tmp_path / "tmp" / "kept" / "0.cpp").read_text() == SOURCE % 50


def test_the_original_stays_after_a_first_call_that_did_not_end(tmp_path):
    project(tmp_path)
    (tmp_path / "tmp" / "kept").mkdir()
    (tmp_path / "tmp" / "kept" / "0.cpp").write_text(SOURCE % 80)
    call(tmp_path, "--src", "src/k.cpp", "--build", "g++ -o drive src/k.cpp", "--check", "true", "--run", "./drive")
    assert (tmp_path / "tmp" / "kept" / "0.cpp").read_text() == SOURCE % 80


def test_the_limit_of_the_check_counts_cpu_time(tmp_path):
    """`ulimit -t` counts CPU time, so a check with many threads needs more than its wall time."""
    r = last_call(tmp_path, "sleep 1.3")
    assert json.loads((tmp_path / "tmp" / "kernel.json").read_text())["limit"] == 5, r.stdout + r.stderr


def test_a_slower_version_does_not_win_when_other_programs_disturb_the_race(tmp_path):
    """Two of three runs of the faster current source take two times as long, and one of three runs of version a."""
    project(tmp_path)
    (tmp_path / "tmp" / "a.cpp").write_text(SOURCE % 55)
    (tmp_path / "noisy").write_text("#!/bin/sh\ncd $(dirname $0); t=$(./drive); echo >> n; case $t$(($(wc -l < n) % 3)) in 501|502|550) t=$((2 * t));; esac; echo $t\n")
    (tmp_path / "noisy").chmod(0o755)
    r = call(tmp_path, "--src", "src/k.cpp", "--build", "g++ -o drive src/k.cpp", "--check", "true", "--run", "./noisy", "a")
    assert (tmp_path / "src" / "k.cpp").read_text() == SOURCE % 50, r.stdout + r.stderr


def test_a_run_script_measures_the_program_of_each_version(tmp_path):
    project(tmp_path)
    (tmp_path / "tmp" / "a.cpp").write_text(SOURCE % 30)
    (tmp_path / "score").write_text("#!/bin/sh\n./drive\n")
    (tmp_path / "score").chmod(0o755)
    r = call(tmp_path, "--src", "src/k.cpp", "--build", "g++ -o drive src/k.cpp", "--check", "true", "--run", "./score", "a")
    assert (tmp_path / "src" / "k.cpp").read_text() == SOURCE % 30, r.stdout + r.stderr


@pytest.mark.skipif(not COUNTERS, reason="needs perf and hardware counters")
def test_the_profile_finds_the_program_that_a_run_script_starts(tmp_path):
    tmp_path = tmp_path / "with space"
    tmp_path.mkdir()
    project(tmp_path)
    (tmp_path / "bin" / "perf").unlink()
    (tmp_path / "src" / "k.cpp").write_text("#include <cstdio>\nint main() {\n  volatile double x = 1;\n  for (int i = 0; i < 100000000; i++) x = x * 0.5 + 1;\n  std::printf(\"%g\\n\", x / 2);\n}\n")
    (tmp_path / "score").write_text("#!/bin/sh\n./drive\n")
    (tmp_path / "score").chmod(0o755)
    r = call(tmp_path, "--src", "src/k.cpp", "--build", "g++ -O1 -g -o drive src/k.cpp", "--check", "true", "--run", "./score")
    assert r.returncode == 0 and "in the loop at k.cpp:4" in r.stdout, r.stdout + r.stderr
    state = json.loads((tmp_path / "tmp" / "kernel.json").read_text())
    state.pop("group", None)
    (tmp_path / "tmp" / "kernel.json").write_text(json.dumps({**state, "slots": True}))  # as version 0.0.7 writes it
    r = call(tmp_path)
    assert r.returncode == 0 and "in the loop at k.cpp:4" in r.stdout, r.stdout + r.stderr


@pytest.mark.skipif(not COUNTERS, reason="needs perf and hardware counters")
@pytest.mark.parametrize("loop, waits, data", [("x = x * 7 + i;", True, False), ("v[i & 1023] = i;", False, False), ("v[i * 2654435761 >> 9 & 0xffffff]++, i += 9;", False, True)])
def test_show_names_the_wait_for_an_earlier_result_or_for_data_and_changes_no_file(tmp_path, loop, waits, data):
    (tmp_path / "k.c").write_text("unsigned long v[1 << 24], x;\nint main() {\n  for (unsigned long i = 0; i < 300000000; i++) LOOP\n  __builtin_printf(\"%lu\\n\", x + v[5]);\n}\n".replace("LOOP", loop))
    subprocess.run(["gcc", "-O2", "-g", "-o", "k prog", "k.c"], cwd=tmp_path, check=True)
    before = sorted(p.name for p in tmp_path.iterdir())
    r = subprocess.run([sys.executable, str(SCRIPT), "--show", "'./k prog' < /dev/null | cat"], cwd=tmp_path, capture_output=True, text=True)
    assert r.returncode == 0 and "in the loop at k.c:3" in r.stdout and "Work of one run" in r.stdout, r.stdout + r.stderr
    assert sorted(p.name for p in tmp_path.iterdir()) == before
    if "Use of the core" in r.stdout: assert ("wait for the result of an earlier one" in re.search(r"^  1\. .*", r.stdout, re.M)[0]) == waits, r.stdout
    if any(Path("/sys/bus/event_source/devices").glob("cpu*/events/topdown-mem-bound")):
        assert (int(re.search(r"(\d+)% waits for data alone|$", r.stdout)[1] or -1) > 30) == data and "waits for data alone" in r.stdout, r.stdout


KERNEL = """#include <string.h>
double v[1 << 20];
double kernel(const double *x, long n) {
  CLEAR;
  double s = 0;
  for (long i = 0; i < n; i++) s = s * 0.5 + x[i];
  return s + v[9];
}
"""
DRIVER = """#include <stdio.h>
#include <string.h>
double kernel(const double *, long);
double a[1 << 20], b[1 << 20];
int main() {
  double s = 0;
  for (int i = 0; i < 300; i++) { memcpy(a, b, sizeof a); memcpy(a, b, sizeof a); s += kernel(a, 1 << 18); }
  printf("%g\\n", 1 + s);
}
"""


@pytest.mark.skipif(not COUNTERS, reason="needs perf and hardware counters")
@pytest.mark.parametrize("clear, op, copies, clears", [("", "call", False, False), ("memset(v, n, sizeof v)", "callq", False, True), ("memcpy(v, x, sizeof v)", "callq", True, False)])
def test_the_page_counts_library_calls_of_the_source_and_not_those_of_the_test_program(tmp_path, clear, op, copies, clears):
    project(tmp_path)
    (tmp_path / "bin" / "perf").unlink()
    (tmp_path / "bin" / "objdump").write_text(f"#!/bin/sh\n{shutil.which('objdump')} \"$@\" | sed 's/\\tcallq\\? /\\t{op} /'\n")  # older versions print callq
    (tmp_path / "bin" / "objdump").chmod(0o755)
    (tmp_path / "src" / "k.c").write_text(KERNEL.replace("CLEAR", clear))
    (tmp_path / "main.c").write_text(DRIVER)
    r = call(tmp_path, "--src", "src/k.c", "--build", "gcc -O2 -g -o drive src/k.c main.c", "--check", "true", "--run", "./drive")
    functions = re.search("^Functions: .*", r.stdout, re.M)[0]
    assert r.returncode == 0 and "kernel" in functions, r.stdout + r.stderr
    assert ("memmove" in functions, "memset" in functions) == (copies, clears), r.stdout
    assert ("of the run is in the test program" in r.stdout) != copies, r.stdout


LONG_PATH = """double v[1024], x = 0.999;
int main() {
  double s = 0;
  for (long i = 0; i < 20000000; i++) {
    double y = v[i & 1023];
#pragma GCC unroll 40
    for (int k = 0; k < 40; k++) y = y * x + 0.5;
    s += y;
  }
  __builtin_printf("%g\\n", s);
}
"""
SHORT_LOOP = """double v[64], t = 1; int n = 4;
int main() {
  for (long i = 0; i < 30000000; i++) {
    double s = 1;
    for (int k = 0; k < n; k++) s += v[k] * t;
    t = 1 / (s + t);
  }
  __builtin_printf("%g\\n", t);
}
"""
X87 = """long double v[1024], x = 0.999;
int main() {
  long double s = 0;
  for (long i = 0; i < 300000000; i++)
    s += v[i & 1023] * x;
  __builtin_printf("%Lg\\n", s);
}
"""


@pytest.mark.skipif(not COUNTERS or not Path("/sys/devices/cpu_core").exists(), reason="needs perf and a hybrid Intel processor")
@pytest.mark.parametrize("source, passes, expected", [
    (LONG_PATH, 20000000, r"One pass that runs alone takes at least \d+ cycles: .*k\.c:7 \d+ \((mul|add)sd.*\n     So \d+ passes must be in work.* So write [2-8] vectors side by side\.[^$]*1\. up to \d+%: steps of one element .*K = [2-8] "),
    (SHORT_LOOP, 120000000, r"(makes about \d passes each time|It starts when a loop inside it ends)[^$]*\d\. up to \d+%: the start and the end of a short loop"),
    (X87, 300000000, r"for the longest dependency chain\.\n     Both can be too low, because there is no data for .*fldt"),
])
def test_the_page_names_the_reason_of_a_wait_and_the_cycles_of_one_pass(tmp_path, source, passes, expected):
    (tmp_path / "k.c").write_text(source)
    subprocess.run(["gcc", "-O2", "-fno-tree-vectorize", "-g", "-o", "prog", "k.c"], cwd=tmp_path, check=True)
    r = subprocess.run([sys.executable, str(SCRIPT), "--show", "./prog", "--arch", "MTL-P"], cwd=tmp_path, capture_output=True, text=True)
    if "which need simdref" in r.stdout: pytest.skip("needs a newer simdref")
    assert r.returncode == 0 and re.search(expected, r.stdout), r.stdout + r.stderr
    share, one = re.search(r"(\d+)% in the loop at k\.c:[57],.*one pass takes ([\d.]+) cycles", r.stdout).groups()
    assert float(one) == pytest.approx(int(share) / 100 * float(re.match(r"\S+", r.stdout)[0]) / passes, rel=0.15), r.stdout


def test_without_hardware_counters_the_message_names_the_cause(tmp_path):
    project(tmp_path)
    (tmp_path / "bin" / "perf").write_text(PERF.replace('"1;;', '"<not supported>;;'))
    r = call(tmp_path, "--src", "src/k.cpp", "--build", "g++ -o drive src/k.cpp", "--check", "true", "--run", "./drive")
    assert r.returncode == 1 and "perf counts no cycles here" in r.stderr, r.stderr


@pytest.mark.skipif(not Path("/sys/devices/cpu_atom/cpus").exists(), reason="needs a hybrid processor")
def test_with_slow_cores_only_the_message_asks_for_a_pin(tmp_path):
    project(tmp_path)
    slow = Path("/sys/devices/cpu_atom/cpus").read_text().strip()
    options = ["--src", "src/k.cpp", "--build", "g++ -o drive src/k.cpp", "--check", "true", "--run", "./drive"]
    r = call(tmp_path, *options, before=["taskset", "-c", slow])
    assert r.returncode == 1 and r.stderr.startswith("This process may use slow cores only"), r.stderr
    assert "against first" in call(tmp_path, *options, "--pin", "env", before=["taskset", "-c", slow]).stdout
