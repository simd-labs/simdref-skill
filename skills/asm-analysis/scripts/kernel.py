#!/usr/bin/env python3
"""One round of optimization in one call.

kernel.py [OPTIONS] [VERSION ...]

VERSION NAME is the file tmp/NAME.cpp, a full replacement of the source file. The call builds and checks all versions at the same time, runs them in turns against the current source, copies the fastest correct one over the source file, and prints where its time goes. Without a VERSION it measures the current source.

--show COMMAND is for a question about a program: it prints where the time of this shell command goes, for example --show "./prog < input" --arch ICX. It builds nothing, changes no file and needs no other option.

After the call, a background search changes the parameters of the source for up to 150 s. A parameter is a number in this form:
    #ifndef BLOCK
    #define BLOCK 512
    #endif
The next call stops the search and takes its result into the source file and into the new versions. --last waits for the result and checks the source with 8 seeds.

The build must work in a copy of the current folder. Compile with -g. The first number that the run prints is its time, lower is better; without a number the user cycles count. The script corrects the time for changes of the clock frequency. tmp/kernel.json stores the options: give them in the first call only. tmp/kept has the original (0) and the best version after each call."""
import argparse, bisect, collections, difflib, json, math, os, pathlib, random, re, shlex, shutil, signal, subprocess, sys, tempfile, time

PMU = "cpu_core" if os.path.isdir("/sys/devices/cpu_core") else "cpu"
DATA = "smaller data, data in the order of use, or blocks that fit the cache; a prefetch only for addresses without a pattern"
CAUSES = {  # event: (cycles for one event, order of magnitude; name; what removes it)
    "branch-misses": (17, "wrong branch predictions", "no branch on data: masks, compress, always store and advance by the count, or sort into groups first"),
    "cycle_activity.stalls_l1d_miss": (1, "waits for data that is not in L1", DATA), "memory_activity.stalls_l1d_miss": (1, "waits for data that is not in L1", DATA),
    "cycle_activity.stalls_l2_miss": (1, "of these, data that is not in L2", ""), "memory_activity.stalls_l2_miss": (1, "of these, data that is not in L2", ""),
    "exe_activity.bound_on_stores": (1, "waits for a full store buffer", "fewer or wider stores, no clearing of memory that is written again, or a small buffer for each target"),
    "dtlb_load_misses.walk_active": (0.5, "page walks", "huge pages, or less memory in use at a time"), "ld_blocks.store_forward": (12, "loads that wait for an earlier store of another width", "the same width for the store and the load, or no trip through memory"),
    "mem_inst_retired.split_loads": (1, "loads across two cache lines", "aligned arrays"), "mem_inst_retired.split_stores": (2, "stores across two cache lines", "a short first step up to the alignment"),
    "arith.divider_active": (0.5, "divider", "one division for many elements, or an estimate with a Newton step"), "arith.div_active": (0.5, "divider", "one division for many elements, or an estimate with a Newton step")}
LANES = {f"fp_arith_inst_retired.{e}": n for e, n in {"scalar_double": 1, "scalar_single": 1, "128b_packed_double": 2, "128b_packed_single": 4, "256b_packed_double": 4, "256b_packed_single": 8, "512b_packed_double": 8, "512b_packed_single": 16}.items()}
WORK = {"mem_inst_retired.all_loads": "loads", "mem_inst_retired.all_stores": "stores", "branch-misses": "wrong branch predictions"}
PARAMETER = re.compile(r"^#ifndef (\w+)[ \t]*\n[ \t]*#[ \t]*define \1[ \t]+(\d+(?:\.\d*)?)(?=[fuUlL]*[ \t]*(?://.*|/\*.*)?$)", re.M)
SLOTS = ["{" + ",".join(f"{PMU}/{e}/" for e in ("slots", "topdown-retiring", "topdown-bad-spec", "topdown-fe-bound", "topdown-be-bound", *more)) + "}:u" for more in (["topdown-mem-bound"], [])]
TUNE = pathlib.Path("tmp/tune.json"); STORE = pathlib.Path("tmp/kernel.json")
run = lambda *a, **k: subprocess.run(a, capture_output=True, text=True, **k)
percent = lambda x: f"{x:.0%}"
folder_name = lambda version: re.sub(r"\W", "_", version)
parameters = lambda text: dict(PARAMETER.findall(text))


def last_cpu():
    """The last CPU that this process may use. On a hybrid processor it is a fast core, because PMU counts only there."""
    cpus = os.sched_getaffinity(0)
    if PMU == "cpu_core": cpus &= {c for part in pathlib.Path("/sys/devices/cpu_core/cpus").read_text().split(",") for a, b in [(part.split("-") * 2)[:2]] for c in range(int(a), int(b) + 1)}
    return max(cpus) if cpus else sys.exit("This process may use slow cores only, where the events do not count. Give a fast core with --pin, for example: --pin \"taskset -c 2\"")


def with_values(text, values):
    for k, v in values.items(): text = re.sub(rf"(?m)^(#ifndef {k}[ \t]*\n[ \t]*#[ \t]*define {k}[ \t]+)\d+(\.\d*)?", rf"\g<1>{v}", text)
    return text


def neighbours(v):
    if "." in v: return [str(round(float(v) * f, 4)) for f in (1.25, 0.8)] if float(v) else []
    x = int(v); near = [2 * x, x // 2] + ([x + 1, x - 1] if x <= 32 else [3 * x // 2, 3 * x // 4])
    return [str(n) for n in dict.fromkeys(near) if n >= 0 and n != x]


def count(cmd, events):
    """Time that the command prints, wall time, and counters of one run. The events share the counters in turns."""
    spec = ["task-clock", "page-faults", f"{PMU}/cycles/k", f"{PMU}/cycles/u", f"{PMU}/instructions/u", *(f"{PMU}/{e}/u" for e in events)]
    start = time.perf_counter(); r = run(*pin, "perf", "stat", "-x;", *[a for e in spec for a in ("-e", e)], "--", *cmd); wall = time.perf_counter() - start
    if r.returncode: sys.exit(f"{shlex.join(cmd)}: exit status {r.returncode}: {(r.stdout + r.stderr)[-400:]}")
    v = [float(f[0]) if f[0][:1].isdigit() else 0.0 for f in (l.split(";") for l in r.stderr.splitlines()) if len(f) > 4]
    if not v[3]: sys.exit("perf counts no cycles here. The script needs a machine with hardware counters. Many virtual machines have none.")
    printed = re.search(r"\d+\.?\d*(e[-+]?\d+)?", r.stdout); clock = (v[2] + v[3]) / v[0] / 1e6 if printed else 1; conf.setdefault("clock", clock)
    return {"time": (float(printed[0]) if printed else v[3]) * clock / conf["clock"], "wall": wall, "faults": v[1], "kernel": v[2], "cycles": v[3], "instructions": v[4], **dict(zip(events, v[5:]))}


def find_events():
    """The events that this processor counts."""
    works = lambda e: not (r := run(*pin, "perf", "stat", "-x;", "-e", e, "true")).returncode and "<not" not in r.stderr
    conf["events"] = [*{CAUSES[e][1]: e for e in CAUSES if works(f"{PMU}/{e}/u")}.values()]; conf["group"] = next(filter(works, SLOTS), ""); conf["work"] = [e for e in (*WORK, *LANES) if works(f"{PMU}/{e}/u")]


def start(step, folder, log):
    limit = f"ulimit -t {conf.get('limit', 60)}; " if step == "check" else ""  # seconds of CPU time: a version can loop without end
    return subprocess.Popen(["nice", "sh", "-c", limit + conf[step].replace("{seed}", str(random.randrange(1, 10**6)))], cwd=folder, stdout=open(log, "w"), stderr=subprocess.STDOUT)


def race(names, command, turns=3):
    """Measure in turns until the two smallest times of each version near the best agree. Other programs only add time, so the smallest time counts."""
    runs = {}; cost = lambda n: min(r["time"] for r in runs[n]); begin = time.time()
    spread = lambda n: sorted(r["time"] for r in runs[n])[1] / cost(n) - 1 if len(runs[n]) > 1 else turns > 1
    for turn in range(5 * turns):
        near = [n for n in names if n not in runs or n == "now" or cost(n) <= (1.06 if spread(n) <= 0.02 else 3) * min(map(cost, runs))]
        if turn >= turns and (max(map(spread, near), default=0) <= 0.02 or time.time() - begin > 10): break
        for n in random.sample(near, len(near)): runs.setdefault(n, []).append(count(command(n), conf["events"]))
    return runs, cost, max(map(spread, near), default=0)


def trial(codes, root, turns=3):
    """Build and check all versions at the same time. Then race them."""
    shutil.rmtree(root, ignore_errors=True); folder = {n: pathlib.Path(root, folder_name(n)) for n in codes}; fault = {}
    for n, d in folder.items():
        shutil.copytree(".", d, ignore=lambda at, inside: {".git", "tmp"} & set(inside)); (d / src).write_text(codes[n])
    for step in ("build", "check"):
        used = sum(os.times()[2:4]); begin = time.time()
        for n, j in {n: start(step, d, f"{d}.log") for n, d in folder.items() if n not in fault}.items():
            if j.wait() in (-9, -24, 137, 152): fault[n] = f"DOES NOT END: the check used more than {conf.get('limit', 60)} s"
            elif j.returncode:
                log = open(f"{folder[n]}.log").read().strip().splitlines() or [f"exit status {j.returncode}"]
                fault[n] = f"{step.upper()} FAILED: " + ("\n    ".join([l for l in log if "error" in l][:4] or log[-1:]) if step == "build" else log[-1])[:700]
            elif step == "check" and n == "now": conf["limit"] = max(5, int(5 * (sum(os.times()[2:4]) - used)))
        if (took := time.time() - begin) > 10: print(f"The {step} took {took:.0f} s. Each call waits for it. " + ("Make it shorter now: unroll and inline fully only the sizes that the test measures, and use plain loops in normal functions for the others." if step == "build" else "Use fewer or smaller cases, but keep the edge cases."))
    command = lambda n: ["env", "-C", str(folder[n]), *shlex.split(conf["run"])]
    return *race([n for n in codes if n not in fault], command, turns), fault, command


def tune():
    """Search better values for the parameters of the source, then for the versions that lost. The results go only to the state file."""
    state = json.loads(TUNE.read_text()); end = time.time() + 150
    def save(): new = TUNE.with_suffix(".new"); new.write_text(json.dumps(state)); new.replace(TUNE)
    for s in (state, *state["others"]): climb(s, end, save)


def climb(state, end, save):
    tried = {tuple(t) for t in state["tried"]}; hope = []; won = False
    width = min(8, max(2, len(os.sched_getaffinity(0)) - 1))
    while time.time() < end:
        now = parameters(state["text"]); lists = [[{k: v} for v in neighbours(x) if (k, v) not in tried] for k, x in now.items()]
        todo = (hope + [l[i] for i in range(4) for l in lists if i < len(l)])[:width]
        if not todo:
            if not won: break
            won = False; tried = set(now.items()); continue  # one more pass: the best value of one parameter depends on the others
        change = {" ".join(f"{k}={v}" for k, v in c.items()): c for c in todo}
        codes = {"now": state["text"], **{n: with_values(state["text"], c) for n, c in change.items()}}
        runs, cost, _, _, command = trial(codes, "tmp/v/tune", 1); tried |= {i for c in todo for i in c.items()}; hope = []
        if "now" not in runs: break
        state["time"] = cost("now"); wins = sorted((n for n in runs if cost(n) < 0.985 * cost("now")), key=cost)
        if wins:  # one run each, so the best is often luck: it must win a second race
            _, again, _ = race(["now", wins[0]], command)
            if again(wins[0]) > 0.985 * again("now"): wins = []
        if wins:
            won = True; state.update(text=codes[wins[0]], time=cost(wins[0])); tried |= set(now.items())
            others = {k: v for n in reversed(wins[1:]) for k, v in change[n].items() if k not in change[wins[0]]}
            if others: hope = [others]
        state.update(tried=sorted(tried), tested=state["tested"] + len(todo)); save()


def stop_search(wait):
    """End the background search of the last call and give its state."""
    alive = lambda: os.path.exists(f"/proc/{conf['search']}/cmdline") and b"--tune" in pathlib.Path(f"/proc/{conf['search']}/cmdline").read_bytes()
    if "search" not in conf: return None
    while wait > 0 and alive(): time.sleep(0.2); wait -= 0.2
    if alive(): os.killpg(conf["search"], signal.SIGTERM)
    while alive(): time.sleep(0.02)
    return json.loads(TUNE.read_text())


def kind(name):
    """memcpy and memmove are one function in glibc, and a call does not show the names inside of the other libraries."""
    return "copy" if re.search("mem(move|cpy)", name) else "set" if "memset" in name else "other"


def reach(exe, functions, text):
    """The functions of the program that the code of the source file can reach, and the kinds of library functions that it calls. Empty when the listing does not show it."""
    entry = list(functions); calls = collections.defaultdict(set); name = os.path.basename(conf["src"])
    for x, code in text.items():
        if m := re.match(r"(?:call|jmp)q? +([0-9a-f]+) <|callq? +[*]", code): calls[entry[bisect.bisect_right(entry, x) - 1]].add(int(m[1] or "0", 16))
    todo = [a for a, line in zip(entry, run("addr2line", "-e", exe, input="\n".join(map(hex, entry))).stdout.splitlines()) if os.path.basename(line.rsplit(":", 1)[0]) == name]; mine = set()
    while todo:
        if (x := todo.pop()) not in mine and x in functions: mine.add(x); todo += calls[x]
    if any(0 in calls[x] or "*ABS*" in functions[x] for x in mine): return set()
    return mine and mine | {kind(functions[x]) for x in mine if "@plt" in functions[x]}


def profile(cmd, t):
    """Where the cycles of the command go: causes, functions, innermost loops."""
    events = conf["events"]; whole = t["cycles"] + t["kernel"]
    slots = [float(l.split(";")[0]) for l in run(*pin, "perf", "stat", "-x;", "-e", conf["group"], "--", *cmd).stderr.splitlines() if l[:1].isdigit()] if conf["group"] else []
    price = {e: CAUSES[e][0] for e in events}
    if slots and slots[0] and t.get("branch-misses"): price["branch-misses"] = slots[2] / slots[0] * whole / t["branch-misses"]  # measured: the slots that wrong predictions waste
    seen = [e for e in events if t[e] * price[e] > 0.04 * whole]
    exact = open(f"/sys/devices/{PMU}/caps/max_precise").read().strip() == "3"  # at a lower level most samples are on the slow instructions, and the number of passes is wrong
    record = {"cycles": f"{PMU}/cycles,freq=400/pp", "instructions": f"{PMU}/instructions,freq=350/upp" + "p" * exact, **{e: f"{PMU}/{e},freq={240 // len(seen)}/u" + "pp" * e.startswith(("branch", "mem_")) for e in seen}}
    hits = collections.defaultdict(collections.Counter); symbols = collections.Counter()
    with tempfile.TemporaryDirectory() as d:  # less than 1000 samples in a second for all events together: a high rate can hang a machine
        r = run(*pin, "perf", "record", "-q", "-o", d + "/p", *[a for e in record.values() for a in ("-e", e)], "--", "sh", "-c", "; ".join([shlex.join(cmd)] * max(1, round(1.5 / t["wall"]))))
        samples = re.findall(r"^\s*(\d+)\s+(\S+?):\s+([0-9a-f]+) (.*?) ?\((\[[^]]*\]|/.*?)(?:\+0x([0-9a-f]+))?\)$", run("perf", "script", "-i", d + "/p", "-F", "period,event,ip,sym,dso,dsoff").stdout, re.M)
    files = collections.Counter(dso for _, e, _, _, dso, _ in samples if "cycles" in e and dso[0] == "/")
    if not files: sys.exit("no samples: " + r.stderr[-300:])
    exe = max(files, key=lambda f: (f.startswith(os.getcwd() + "/"), files[f]))  # the command can be a script that starts the program
    load = [[int(x, 16) for x in l.split()[1:5]] for l in run("readelf", "-lW", exe).stdout.splitlines() if l.split()[:1] == ["LOAD"]]
    address = lambda off: next((off - s[0] + s[1] for s in load if s[0] <= off < s[0] + s[3]), 0)
    listing = run("objdump", "-d", "-C", "--no-show-raw-insn", exe).stdout; text = {int(a, 16): s.split("#")[0].expandtabs(1).rstrip() for a, s in re.findall(r"^\s*([0-9a-f]+):\t(.*)", listing, re.M)}; at = sorted(text)
    functions = {int(a, 16): name for a, name in re.findall(r"^([0-9a-f]+) <(.*)>:$", listing, re.M)}; entry = list(functions); called = set()
    if conf.get("src") and (mine := reach(exe, functions, text)):  # the test program is not in the measured time
        inside = lambda ip, sym, dso, off: ip[:4] == "ffff" or (entry[bisect.bisect_right(entry, address(int(off, 16))) - 1] in mine if dso == exe and off else kind(sym) in mine)
        total, kept, test = collections.Counter(), collections.Counter(), collections.Counter(); every, samples = samples, []
        for sample in every:
            size, e = int(sample[0]), next(k for k in record if k in sample[1]); user = sample[2][:4] != "ffff"; total[e] += size * user
            if inside(*sample[2:]): samples.append(sample); kept[e] += size * user
            else: test[sample[3]] += size * (e == "cycles")
        t = {**t, **{e: t[e] * kept[e] / total[e] for e in total if total[e]}}; whole = t["cycles"] + t["kernel"]
        if (out := 1 - kept["cycles"] / total["cycles"]) > 0.03: print(f"{percent(out)} of the run is in the test program ({', '.join(re.sub('[(].*', '', f) for f, _ in test.most_common(2))}). It does not count in the lines below.")
    for size, e, ip, sym, dso, off in samples:  # the kernel changes the period in the run: a sample stands for that many events
        e = next(k for k in record if k in e); hits[e][address(int(off, 16)) if dso == exe and off else sym] += int(size)
        if e == "cycles": symbols[re.sub(r"<.*>|[(].*", "", sym.replace("(anonymous namespace)::", ""))[:60] if dso == exe else "the kernel" if ip[:4] == "ffff" else f"{sym} in {os.path.basename(dso)}"] += int(size)
    n = sum(symbols.values())

    jumps = {a: int(m[1], 16) for a, s in text.items() for m in [re.match(r"j\w+ +([0-9a-f]+)\b", s)] if m}; targets = set(jumps.values()); loops = {}
    for a, to in jumps.items():
        if 0 <= a - to < 8000: loops[to] = max(a, loops.get(to, 0))
    for a, b in zip(entry, entry[1:] + [at[-1] + 1]):  # a function without a loop is a loop when the caller repeats it: `ret` goes back to the start
        end = next((x for x in at[bisect.bisect_left(at, a):bisect.bisect_left(at, b)] if text[x].startswith("ret")), None)
        if end and not any(a <= x < b for x in loops): called.add((a, end)); text[end] = f"jmp {a:x}"
    hot = sorted(x for x in hits["cycles"] if isinstance(x, int)); ran = sorted((x, k) for x, k in hits["instructions"].items() if isinstance(x, int))
    part = lambda a, b: sum(k for _, k in ran[bisect.bisect_left(ran, (a, 0)):bisect.bisect_left(ran, (b, 0))]) / max(1, bisect.bisect_left(at, b) - bisect.bisect_left(at, a))  # how often the code from a to b runs
    spans = {(a, b) for a, b in loops.items() if bisect.bisect_left(hot, a) < bisect.bisect_right(hot, b)}
    while two := next(((i, k) for i in sorted(spans) for k in sorted(spans) if i[0] < k[0] <= i[1] < k[1]), None):  # two loops that overlap: the part that runs more often is the loop inside
        (a, b), (c, d) = two; first, second = part(a, c), part(b + 1, d + 1)
        spans -= {k for k, more in ((two[0], first > 2 * second), (two[1], second > 2 * first)) if not more}; spans.add((a, d))
    spans |= called
    inner = lambda x: min(((b - a, a, b) for a, b in spans if a <= x <= b), default=(0, 0, 0))[1:] if isinstance(x, int) else None
    owner = collections.defaultdict(list)
    for x in hits["cycles"]: owner[inner(x)].append(x)
    weight = lambda xs, *e: sum(hits[k][x] for k in e for x in xs)
    top = [(l, xs) for l, xs in sorted(owner.items(), key=lambda i: -weight(i[1], "cycles")) if l and weight(xs, "cycles") > 0.05 * n][:5]
    around = {l: min((s for s in spans if s != l and s[0] <= l[0] and l[1] <= s[1]), key=lambda s: s[1] - s[0], default=None) for l, _ in top if l[1]}
    path = {}; body = {l: [x for x in at[bisect.bisect_left(at, l[0]):bisect.bisect_right(at, l[1])] if inner(x) == l or x == l[1]] for l in [*around, *filter(None, around.values())]}  # without the loops inside, but always with the jump back
    for l, code in body.items():
        blocks = [[]]
        for x in code:
            if x in targets and blocks[-1]: blocks.append([])
            blocks[-1].append(x)
            if x in jumps: blocks.append([])
        mean = lambda k: sum(weight(k, e) / sum(hits[e].values()) for e in ("cycles", "instructions")) / len(k)
        path[l] = {x for k in blocks if k and mean(k) >= 0.3 * mean(code) for x in k}  # the blocks that run in most passes
    often = lambda l: sum(hits["instructions"][x] for x in path[l]) / len(path[l])
    ask = sorted({x for c in hits.values() for x in c if isinstance(x, int)} | {x for code in body.values() for x in code}); place = {}
    for part in run("addr2line", "-a", "-i", "-e", exe, input="\n".join(map(hex, ask))).stdout.split("0x")[1:]:  # the line in the user's code, not in a header of the compiler
        a, *lines = part.splitlines(); place[int(a, 16)] = next((re.sub(r" \(disc.*", "", l).rsplit("/", 1)[-1] for l in lines if "/include/" not in l and "?" not in l), "?")
    if set(place.values()) == {"?"}: print("No source lines: add -gdwarf-4 to the build command.")
    def by_line(xs, amount, most=4):
        c = collections.Counter()
        for x in xs: c[place.get(x, str(x))] += amount(x)
        shown = ", ".join(f"{l} {percent(v / (sum(c.values()) or 1))}" for l, v in c.most_common(most) if v > 0.04 * sum(c.values()))
        lines = sorted(int(l.rsplit(":", 1)[1]) for l in c if l.rsplit(":", 1)[-1].isdigit())
        return shown or (f"lines {lines[0]} to {lines[-1]}" if lines else "?")

    if conf["work"]:
        w = count(cmd, conf["work"]); one = w["time"] * conf["clock"] / w["cycles"]; flops = sum(w.get(e, 0) * k for e, k in LANES.items()); vectors = sum(w.get(e, 0) for e in LANES)
        print(("Work of one run: " if w["time"] == w["cycles"] else "Work for one element (one unit of the printed time): ") + f"{w['cycles'] * one:.3g} cycles, {w['instructions'] * one:.3g} instructions, " + (f"{flops * one:.3g} floating-point operations in vectors of {flops / vectors:.2g} lanes, " if flops > 0.02 * w["instructions"] else "") + ", ".join(f"{w[e] * one:.2g} {name}" for e, name in WORK.items() if e in w))
    if slots and slots[0]: print("Use of the core: " + ", ".join(f"{percent(v / slots[0])} {k}" for k, v in zip(("useful work", "wrong branch predictions", "waits for instructions", "waits for data or for ports", "waits for data alone (a part of these, L1 included)"), slots[1:])))
    for e in sorted(seen, key=lambda e: -t[e] * price[e]): print(f"  about {percent(min(1, t[e] * price[e] / whole))} of the time: {CAUSES[e][1]}: {by_line(hits[e], lambda x: hits[e][x])}")
    if t["kernel"] > 0.03 * whole: print(f"  {percent(t['kernel'] / whole)} of the time: the kernel, {t['faults']:.0f} page faults")
    print("Functions: " + ", ".join(f"{percent(c / n)} {s}" for s, c in symbols.most_common(8) if c > 0.02 * n))
    def steps(links):
        """The source lines of a chain or path, with the cycles and the slowest instructions of each."""
        lines = {}
        for i in links:
            if i["cycles"]: lines.setdefault(place.get(int(i["address"], 16) % 2**32, "?"), collections.Counter())[i["text"].split()[0]] += i["cycles"]
        most = sorted(lines, key=lambda k: -sum(lines[k].values()))[:5]
        return ", ".join(f"{k} {sum(c.values()):.3g} ({', '.join(op for op, _ in c.most_common(2))})" for k, c in lines.items() if k in most)
    limits = {}; full = []; named = {}; gains = [(min(1, t[e] * price[e] / whole), f"{CAUSES[e][1]} at {by_line(hits[e], lambda x: hits[e][x], 3)}: {CAUSES[e][2]}") for e in seen if CAUSES[e][2]]
    gains += [(c / n, f"{s}: no set-up work in each call, keep the memory between calls") for s, c in symbols.items() if re.match("the kernel|.*(memset|malloc|free|page)", s)]
    if conf["arch"] and around:
        with tempfile.NamedTemporaryFile("w") as f:
            far = lambda i, x: f"{x + (i << 32):x}"  # each loop is one straight pass in its own address range: loops can share code
            f.write("".join(f"{far(i, x)} {int(x in path[l])}\n" for i, l in enumerate(around) for x in body[l])); f.flush()
            r = run("simdref", "llm", "asm", "-", "--arch", conf["arch"], "--runs", f.name, "-F", "json", input="".join(f"  {far(i, x)}:\t{text[x].split()[0] + ' ' + far(i, to) if x in jumps or x == l[1] else re.sub(' <.*', '', text[x])}\n" for i, l in enumerate(around) for x, to in zip(body[l], body[l][1:] + body[l][:1])))
        if r.returncode or any("path" not in l for l in json.loads(r.stdout)["loops"]): print("no loop limits, which need simdref 0.0.28 or later: " + r.stderr.strip()[-160:])
        else: report = json.loads(r.stdout); limits = {list(around)[int(l["first"], 16) >> 32]: l for l in report["loops"]}; ports = {int(i["address"], 16) % 2**32: "+".join(i.get("ports") or []).replace("1*", "") for i in report["instructions"]}
    for l, xs in top:
        c = weight(xs, "cycles")
        if l not in around: print(f"\n{percent(c / n)} outside of loops: {by_line(xs, lambda x: hits['cycles'][x], 8)}"); continue
        code = body[l]; share = lambda e: weight(code, e) / (sum(hits[e].values()) or 1); passes = share("instructions") * t["instructions"] / len(path[l]); one = c / n * whole / passes if passes else 0
        width = collections.Counter(next((w for w in ("zmm", "ymm", "xmm") if "%" + w in text[x]), "other") for x in code); spills = sum("(%rsp)" in text[x] or "(%rbp)" in text[x] for x in path[l]); limit = limits.get(l)
        print(f"\n{percent(c / n)} in the {'function without a loop' if l in called else 'loop'} at {next((place[x] for x in code if place[x] != '?'), '?')}, {len(path[l])} instructions ({', '.join(f'{v} {k}' for k, v in width.items())}{f', {spills} use the stack' if spills > 2 else ''})" + (f": one pass takes {one:.3g} cycles" if one else ""))
        near = False; waits = [(share(e) * t[e] * price[e] / (c / n * whole), e) for e in seen]
        if limit and one:
            least, chain = limit["throughput_least_cycles"], limit["chain_least_cycles"]; near = least > 0.75 * one; unsure = not near and chain <= 0.75 * one < chain + 5 * len(limit["not_known"])  # an instruction without data adds about 5 cycles at most
            print(f"     The least possible: {least:.3g} cycles for {limit['throughput_part']}, {chain:.3g} for the longest dependency chain." + (" So only fewer instructions make it faster." if near else f" So break the chain: {steps(limit['chain'])}." if chain > 0.75 * one else "" if unsure else " So the loop waits."))
            if unsure: print("     Both can be too low, because there is no data for " + ", ".join(sorted({text[int(a, 16) % 2**32].split()[0] for a in limit["not_known"]})) + ".")
            if near:
                part = limit["throughput_part"]; busy = lambda p: not part[-1].isdigit() or any(q.rstrip("0123456789") == part.rstrip("0123456789") and set(q) <= set(part) for q in re.sub(r"\d\*", "", p).split("+"))
                kinds = [f"{k} {op}" + f" ({p})" * bool(p) for (op, p), k in collections.Counter((text[x].split()[0], ports.get(x, "")) for x in path[l] if busy(ports.get(x, ""))).most_common(9)]
                named[l] = c / n; full.append((c / n, f"{by_line(path[l], lambda x: 1, 2)} ({', '.join(kinds[:3])})"))
            elif chain > 0.75 * one: named[l] = c / n * (1 - least / one); gains.append((named[l], f"dependency chain of the loop at {by_line(path[l], lambda x: 1, 2)}: more accumulators, or independent elements at the same time"))
            else:
                alone = limit["path_least_cycles"]; slow = min(one, alone, alone * len(path[l]) / 100)  # the core holds about 100 instructions that wait
                idle = min(slow - least, one - least - one * sum(w for w, e in waits if CAUSES[e][2])) / one; passes = math.ceil(alone / least); k = min(8, passes)
                print(f"     One pass that runs alone takes at least {alone:.3g} cycles: {steps(limit['path'])}.")
                if idle > 0.1:
                    print(f"     So {passes} passes must be in work at the same time. These are {passes * len(path[l])} instructions, and the core alone holds about 100 that wait. So write {k} vectors side by side.")
                    named[l] = c / n * idle; gains.append((named[l], f"steps of one element that wait for each other in the loop at {by_line(path[l], lambda x: 1, 2)}: do step 1 for K vectors, then step 2 for all K, and so on, with K = {k} as a parameter (the compiler keeps this order), or make the path in the list above shorter"))
                inside = [s for s in spans if s != l and l[0] <= s[0] and s[1] <= l[1]]; times = often(l) / often(around[l]) if around[l] and often(around[l]) else 99
                if (rest := (one - max(least, slow)) / one - sum(w for w, e in waits if CAUSES[e][2])) > 0.2 and (inside or times < 12):
                    print("     " + ("It starts when a loop inside it ends, and waits for the last results of that loop." if inside else f"It makes about {times:.0f} passes each time. Its start waits for the code before it at {by_line(path[around[l]], lambda x: 1, 2)}, and the next start waits for its last results."))
                    named[l] = named.get(l, 0) + c / n * rest; gains.append((c / n * rest, f"the start and the end of a short loop at {by_line(path[l], lambda x: 1, 2)}: do several elements of the loop around it at the same time, or move the sum, the division and the test at its end out of the way: fewer passes of the loop around it, or one test for many"))
        if not near and (waits := [f"about {percent(min(1, w))} {CAUSES[e][1]}" for w, e in sorted(waits, reverse=True) if w > 0.05]): print("     " + ", ".join(waits))
        if near: print("     Instructions by line: " + by_line(path[l], lambda x: 1, 10) + f"\n     They fill {part}: " + ", ".join(kinds)); continue
        for x in sorted(sorted(xs, key=lambda x: -hits["cycles"][x])[:5]): print(f"     {percent(hits['cycles'][x] / c):>4}  {re.sub(' <.*', '', text.get(x, '?'))[:62]:62} {place.get(x, '?')}")
    if slots and slots[0]:  # the slots that wait, without the part that a cause above explains
        rest = slots[4] / slots[0] * t["cycles"] / whole - sum(t[e] * price[e] / whole for e in seen if CAUSES[e][2] and e != "branch-misses") - sum(named.values())
        other = [l for l in around if l not in named]; rest = min(rest, sum(weight(body[l], "cycles") for l in other) / n if around else 1)
        at_loop = f" in the loop at {by_line(path[other[0]], lambda x: 1, 2)}" if other else ""
        if rest > 0.1: gains.append((rest, f"instructions that wait for the result of an earlier one, most{at_loop}, without a cache miss and with free ports: the next address, position or value must not need the last one: find all positions first in one vector pass, work on several elements at the same time, or keep the value in a register"))
    if full: gains.append((sum(g for g, _ in full) / 3, f"{percent(sum(g for g, _ in full))} of the time is in loops that run as fast as the core can, at {'; '.join(w for _, w in full[:3])}: less work for each element: count which part of the computed values the result uses and filter earlier, or a shorter formula, a cheaper replacement for the most frequent instruction, shared work, smaller types"))
    conf["next"] = [f"  {k}. up to {percent(g)}: {what}" for k, (g, what) in enumerate(sorted(gains, reverse=True)[:4], 1) if g > 0.05 or k == 1]; print("\nNext versions, the largest possible gain first:", *conf["next"], sep="\n")


p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter); p.add_argument("versions", nargs="*", metavar="VERSION")
for name, text in {"src": "the source file", "build": "build command", "check": "command that fails for a wrong result; {seed} becomes a new number in each call", "run": "command that measures", "arch": "core name for simdref, such as ICX or ZEN4", "pin": "command in front of each measured run", "minutes": "time for the work, counted from the first call; later calls cannot change it"}.items(): p.add_argument("--" + name, help=text)
p.add_argument("--show", metavar="COMMAND", help="print where the time of this shell command goes, and change nothing"); p.add_argument("--last", action="store_true", help="wait for the background search, then check the source with 8 seeds"); p.add_argument("--tune", action="store_true", help=argparse.SUPPRESS)
o = vars(p.parse_args()); names = o.pop("versions"); last = o.pop("last"); tuning = o.pop("tune"); show = o.pop("show"); begin = time.time()
stored = json.loads(STORE.read_text()) if STORE.exists() and not show else {}
conf = {"build": "make -s", "pin": o["pin"] or stored.get("pin") or f"taskset -c {last_cpu()}", "arch": "", "start": begin, "times": [], **stored, **{k: v for k, v in o.items() if v is not None}, **{k: stored[k] for k in ("minutes",) if k in stored}}
pin = shlex.split(conf["pin"])
if conf["arch"] and not shutil.which("simdref"): p.error("--arch needs simdref 0.0.28 or later: pipx install simdref")
if show:
    find_events(); cmd = ["sh", "-c", f"{{ {show}\n}} > /dev/null"]; t = count(cmd, conf["events"]); print(f"{t['cycles']:.4g} user cycles, {t['wall']:.3g} s"); sys.exit(profile(cmd, t))
if missing := [k for k in ("src", "check", "run") if k not in conf]: p.error("the first call needs --" + ", --".join(missing))
src = pathlib.Path(conf["src"]); os.makedirs("tmp/kept", exist_ok=True)
if tuning: sys.exit(tune())
left = lambda: float(conf["minutes"]) - (time.time() - conf["start"]) / 60 if "minutes" in conf else None
if last and left() and left() > 2 and (more := conf.setdefault("asked", len(conf["times"])) + 3 - len(conf["times"])) > 0:
    STORE.write_text(json.dumps(conf)); sys.exit(f"Not yet: {left():.1f} minutes are left. --last works after {more} more calls with new versions. The time after each call was {', '.join(f'{t:.4g}' for t in conf['times'])}. {src} is safe, so use the time: if the small changes gave nothing, write a design with another algorithm or data layout. The last page gave this list:\n" + "\n".join(conf.get("next", [])))

state = stop_search(60 if last else 0); codes = {"now": src.read_text(), **{n: pathlib.Path(f"tmp/{n}{src.suffix}").read_text() for n in names}}
if state and state["from"] == codes["now"]:
    old, new = parameters(state["from"]), parameters(state["text"]); changed = {k: v for k, v in new.items() if old[k] != v}
    print(f"Background search: {state['tested'] or 'no new'} settings of {src} tested, " + (", ".join(f"{k} {old[k]} -> {v}" for k, v in changed.items()) + ". The source and the new versions have these values now." if changed else "no better one."))
    codes = {n: with_values(c, {k: v for k, v in changed.items() if parameters(c).get(k) == old[k]}) for n, c in codes.items()}; src.write_text(codes["now"])
    for s in state["others"]:  # a new design often loses only because its values are not tuned yet
        if s["tested"]: print(f"  {s['name']}, which lost before: {s['tested']} settings tested, {s['time']:.4g} with the best one")
        if s["text"] != s["from"] and s["time"] < 1.05 * conf["times"][-1]: codes[s["name"] + "+"] = s["from"] = s["text"]
else: state = None
if "group" not in conf:
    find_events()
    if not (original := pathlib.Path(f"tmp/kept/0{src.suffix}")).exists(): original.write_text(codes["now"])  # it exists after a first call that did not end
    if start("build", ".", "tmp/now.log").wait(): sys.exit("The current source does not build:\n" + open("tmp/now.log").read()[:1500])
if last: codes["original"] = pathlib.Path(f"tmp/kept/0{src.suffix}").read_text()
runs, cost, spread, fault, command = trial(codes, "tmp/v")
if not runs: sys.exit("No version is correct, not even the current source. tmp/kept has the earlier ones.\n" + "\n".join(f"{n}: {f}" for n, f in fault.items()))
best = min(runs, key=cost); wrong = {}
for n, f in fault.items():  # when no new version is correct, the page shows the fastest wrong one: its fault is often in a rare case
    if len(runs) < 2 and n != "now" and f.startswith("CHECK"):
        try: wrong[n] = count(command(n), conf["events"])
        except SystemExit: pass
if "now" in runs and cost(best) > 0.99 * cost("now"): best = "now"
now = cost("now") if "now" in runs else None; first = conf.setdefault("first", now or cost(best))
if "original" in runs: first = cost("original")
print(f"{'version':16}{'time':>10}{'against first':>15}{'against now':>13}")
for n in sorted(runs, key=cost): print(f"{n:16}{cost(n):10.4g}{first / cost(n):14.3g}x" + (f"{now / cost(n):12.3f}x" if now else "") + (f"  <- kept, now in {src}" if n == best != "now" else ""))
for n, f in fault.items(): print(f"{n:16}" + (f"{wrong[n]['time']:10.4g}, but " if n in wrong else "") + f + ("\nThe current source fails the check. tmp/kept has the earlier versions." if n == "now" else ""))
conf["times"].append(cost(best)); src.write_text(codes[best]); pathlib.Path(f"tmp/kept/{len(conf['times'])}{src.suffix}").write_text(codes[best])
if spread > 0.02: print(f"Other programs disturb the times: the two smallest times of one version differ by {percent(spread)}. A smaller difference between two versions can be luck. --pin 'taskset -c N' selects another core.")
print("Best time after each call: " + ", ".join(f"{t:.4g}" for t in conf["times"][-8:]))
if len(conf["times"]) > 2 and conf["times"][-1] > 0.98 * conf["times"][-3]: print(f"The last two calls gave less than 2 %. Stop the small changes. Compare the work for one element below with the least that the contract needs, as section 3 of SKILL.md tells.")
if last:
    checks = [start("check", pathlib.Path("tmp/v", folder_name(best)), f"tmp/last{i}.log") for i in range(8)]; failed = [i for i, c in enumerate(checks) if c.wait()]
    print(f"Finished: {cost(best):.4g}, {first / cost(best):.3g} times faster than the first version, after {len(conf['times'])} calls. The check passed with 8 new seeds." if not failed else "THE CHECK FAILED: " + open(f"tmp/last{failed[0]}.log").read()[-500:])
else:
    shown = best if best != "now" or len(runs) == 1 or len(conf["times"]) == 1 else min(set(runs) - {"now"}, key=cost)  # a page that the reader does not know
    if wrong: shown = min(wrong, key=lambda n: wrong[n]["time"])
    print(f"\nWhere the time of {shown} goes{' (not kept)' if shown != best else ''}:"); sys.stdout.flush(); profile(command(shown), wrong[shown] if wrong else runs[shown][0])
    if parameters(codes[best]):
        fresh = lambda n: {"name": n, "from": codes[n], "text": codes[n], "time": cost(n), "tested": 0, "tried": []}
        others = [fresh(n) for n in runs if n not in (best, "now") and n[-1] != "+" and parameters(codes[n])] + [{**s, "tested": 0} for s in (state or {"others": []})["others"] if s["name"] + "+" != best]
        same = lambda s: difflib.SequenceMatcher(None, s["text"].split("\n"), codes[best].split("\n")).ratio()  # the most different design comes first
        TUNE.write_text(json.dumps({**fresh(best), "tried": state["tried"] if state and best == "now" else [], "others": sorted((s for s in others if s["time"] < 1.5 * cost(best)), key=same)[:6]}))
        STORE.write_text(json.dumps(conf)); conf["search"] = subprocess.Popen([sys.executable, __file__, "--tune"], start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=open("tmp/tune.log", "w")).pid
        print("\nThe background search now tests other values of " + ", ".join(parameters(codes[best])) + ".")
    else: conf.pop("search", None); print("\nNo parameters in the source. Write the block size, unroll factor and thresholds as `#ifndef B`, `#define B 8`, `#endif`: a background search then finds the best values while you think.")
print(f"This call took {time.time() - begin:.0f} s. " + (f"{left():.1f} minutes are left." if left() else f"{(time.time() - conf['start']) / 60:.1f} minutes since the first call."))
STORE.write_text(json.dumps(conf))
