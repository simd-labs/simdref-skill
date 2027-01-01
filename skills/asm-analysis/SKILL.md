---
name: asm-analysis
description: |-
  Use when the user asks to look at, analyse, profile, or optimise
  ASSEMBLY or the runtime performance of compiled C/C++ — from a source
  file, CMake/Makefile target, object file, binary, or raw .s listing.

  TRIGGER on: "look at the asm", "inspect codegen", "why is this loop
  slow", "can this be vectorised", "what intrinsic replaces this",
  "annotate this .s", and on any "make this faster / vectorise / tune /
  maximise throughput" request for C/C++, including hardware-specific
  ones ("faster on Zen4", "tune for Skylake-X", "use AVX-512", "avoid
  the port-5 bottleneck"). Default here whenever the goal is runtime
  performance of compiled C/C++, unless scoped to source-only
  (readability, algorithmic complexity, API ergonomics).

  DO NOT TRIGGER for pure source refactoring, style, or C++ semantics
  questions that don't require reading generated code.
---

<!-- generated from skill/ — do not edit -->

# Make compiled code faster

One command does a full round in about 10 seconds. You write versions of the source file. The script does the rest: builds, checks, timing, parameter values and profiles. Do not write your own scripts for these. For a question without a code change (what limits this program, what does this instruction do), go to section 5.

    python3 DIR/scripts/kernel.py --src src/kernel.cpp --check "./drive check {seed}" --run "./drive time" --arch ICX --minutes 14 a b
    python3 DIR/scripts/kernel.py c d       # later calls: only the names of the new versions
    python3 DIR/scripts/kernel.py --last    # in the last 2 minutes: collect the background search, check with 8 seeds

- `DIR` is the folder of this file. Work on Linux with `perf`, hardware counters and `kernel.perf_event_paranoid` of 1 or less, in a new small folder with only the source file, its headers and the test program: the script builds each version in a copy of the current folder. At the end, copy the source file back to the project. `--arch` is the `simdref` name of the core, such as `ICX`, `MTL-P` or `ZEN4`.
- `--check` is a command that fails for a wrong result. `--run` prints its time for one element first. It takes the time from the clock, not from processor counters, because the script uses these. Both can be scripts: they start in the folder of each version, which has all files of the current folder except `tmp/`. When the project has no such commands, write one small program for both before the first call: it compares the function with a copy of the original, on random inputs and on the edge cases of the contract. Keep the check below 5 seconds: each round runs it, and `--last` runs it 8 times. `--build` is the build command (`make -s` when it is not given).
- `a` is the file `tmp/a.cpp`, a full replacement of the source file. `{seed}` becomes a new random seed. `--minutes` is the time for the work. The first call sets it.
- Write each number that only changes the speed as a parameter: block size, unroll factor, prefetch distance, table size, cell size, threshold, 0/1 for a choice.

      #ifndef BLOCK
      #define BLOCK 512
      #endif

  While you think, the script searches better values in the background (up to 150 s), also for the versions that lost. The next call puts them into the source file and into your new versions. So never sweep values yourself, and never use a call only for values. A number that the result depends on (degree, tolerance, size limit of the contract) is a `constexpr`, not a parameter.

## A large project, or a run of more than 10 seconds

Do not repeat the full run. Sample it one time, work on a small copy of the hot function, and race the old and the new program at the end. Before the first edit, copy the original program and library: the race and the check need them.

1. Start the usual run in the background, and write one sample file for each 5 seconds of it. Read the newest complete file, the first one after 5 seconds:

       rm -f /tmp/hot.2*
       perf record -q -F 199 --switch-output=5s -o /tmp/hot -p PID &
       f=$(ls /tmp/hot.2* | tail -n 1)
       perf report -i $f --stdio --no-inline --sort dso
       perf report -i $f --stdio --no-inline --percent-limit 1

   Many programs start with a long initialization: they read files, plan an FFT, or build a table or a tree. Its functions are then on top, and not the hot loop. While it runs, find the loop in the source. Read the next files until its functions are on top, then stop `perf record`. The initialization is a stage too, but its share is the one in a usual run, not in a short test.

   The first report gives each library as one stage: the many small functions of an FFT or BLAS library are not in the second report. Write one line for each stage with its share `s`. A stage can make the run at most `1 / (1 - s)` times faster.
2. First remove work that the result does not need. For each stage above 5 %, libraries included, read the code that calls it: results that nobody reads, input that is always zero, a copy, a sort or a set-up that repeats. Make such a change directly in the project, without the small folder. Check it with a small program that runs the same inputs through the old and the new library. Write the answer for each stage before you continue with step 3.
3. Then copy the hot function and the code that it calls into the source file of the small folder. Keep only the types and the template values in the name that `perf` prints. Use the compiler flags of the original file, from `compile_commands.json` or from the verbose output of the build, and `-g`. Compile the copy of the original and the test program one time, to object files outside of the build command, because each round needs several builds.
4. The test program needs the conditions of the real call: sizes, value ranges, order, tables and the part of hits. They decide what the largest cause is. Read them at the place of the call, or write the arguments to a file in the real run with a few temporary lines. With such a file, the small folder needs no initialization. It also needs the same number of threads on the same cores (`--pin "taskset -c 6,7"`), each thread with its own copy of the data. A version with more instructions can win alone and lose when two threads share one core. In the first page of the script, the same loop must be the hot one as in the sample.
5. Put the first version that wins into the project at once, for all its types and template values, with the changes that it needs in its callers (alignment, free space at the end). Build only the necessary target, in the background, while you continue. Then run the old and the new program in turns, five short runs each, and compare the smallest number of cycles of the changed functions and those that they call. Do not compare the time or the cycles of the whole run: other programs and the clock can change the time by a factor of 2, and a long initialization hides the gain. Let the loop run for 3 seconds or more. When one run takes minutes, give both programs the same smaller number of steps, load the result of the initialization from a file (FFTW wisdom, a saved table), or do two runs each.

       taskset -c N perf record -q -F 199 -e cycles:u -o /tmp/run PROGRAM
       perf report -i /tmp/run --stdio --no-inline -F period,sym

   Use the same core `N` for both programs. Keep the low rate: at 999 samples each second the kernel can drop more than half of the cycles, and the comparison is then wrong. When the gain is not there, the small folder does not have the conditions of step 4. When it is there, sample the new program as in step 1: another function can be the hot one now.
6. Two project builds take a part of your time: subtract them from `--minutes`. After `--last`, put the final version into the project, run the tests of this function, and race the old and the new program again. Keep only changes that win there.

## 1. First call: two different designs

Do not measure or profile the slow original first. Read the contract. Find the least work for each element: what can be computed one time, shared, sorted, put into a table, or skipped with a cheap test? Then write two complete designs that differ in the algorithm or the data layout, both for the widest vectors that the build flags permit. Send both in the first call.

The machine of the test can have wider vectors than the flags permit, for example AVX-512 with `-march=haswell`. Code that uses them stops with an illegal instruction on the processors that the build is for. So use them only in a second version of the function, behind `__builtin_cpu_supports`, and keep the first version for the other processors. Test both. Without this test at run time, use them only when the user wants the program for this machine alone.

A version must accept each input that the original accepts. When it needs a new limit, for example an input below 4 GiB for 32-bit positions, test the limit in the code and stop with an error or use the old path. A comment is not enough: the program then gives a wrong result without a message.

When most elements take one short path and a few take a long one (a new key, a collision, a match), do not mix them in one loop. A first loop handles a block of 64 to 512 elements without branches, for the short path only, and writes the indices of the other elements to a list (`compress`). A second loop handles the list.

When the steps of one element are long (a polynomial, a table, a gather), one vector at a time makes the core wait, because each step needs the one before. Do each step for `K` vectors before the next step:

      #pragma GCC unroll 8
      for (int k = 0; k < K; ++k) x[k] = _mm512_loadu_ps(in + i + 16 * k);
      #pragma GCC unroll 8
      for (int k = 0; k < K; ++k) y[k] = _mm512_fmadd_ps(x[k], c5, c4);    // and so on, one loop for each step

`K` is a parameter, 4 at first. Write it in the first version: later it is a rewrite.

## 2. Each next call: remove the largest cause on the page

The page ends with a list: "Next versions, the largest possible gain first". Write one to three versions, each with one idea. One of them is always for entry 1: in tests, these versions gave 10 % or more two times as often as the others. Start from the source file: it has the best version with the tuned values. Write an idea as code at once: a round costs 10 seconds, less than a long consideration.

- "The loop waits" means that the instructions are not the limit. Remove what the loop waits for. The line "One pass that runs alone" names the source lines of the longest path, with the cycles of each. Two repairs are possible: `K` vectors side by side as in section 1, with the `K` of the page, or a shorter path. For a shorter path, take the line with the most cycles first: two half polynomials for one long one, a table in a register for a gather, no division or root before the other steps.
- "A short loop" is a loop of few passes: the time is in its start and its end, and no change of its body helps. Turn the two loops around: several rows or elements of the loop around it at the same time, one in each vector or lane. Or let a cheap test remove most of the short loops.
- "Only fewer instructions make it faster" means that the loop runs as fast as the core can. Reordering, alignment, prefetch and more unrolling give nothing there. Change the work:
  - Count which part of the computed values enters the result. If it is below one half, the largest gain is a better filter: finer cells, sorted input, an early test for a full vector, `compress` of the survivors before the costly part.
  - One instruction for many candidates: keep keys, tags, limits or boxes together in one cache line, as the smallest integers that can only err on the safe side. Test 8 to 64 of them with one compare. Then check the survivors exactly.
  - A shorter formula: a table in registers with a lower degree, range reduction that needs fewer operations, an estimate with one correction step, no work that the accuracy limit does not need.
  - `float` or smaller integers where the contract permits: two times the elements in each vector.
  - Each value one time: symmetric pairs, sums that move from one element to the next, results for groups.
- Write no version for a pragma, a compiler flag, a prefetch or an alignment, when the page shows less than 10 % for it. These almost never gave 10 %.

`simdref NAME --arch ICX` prints the cost of an instruction. `simdref llm op NAME` prints what it does, exactly (`simdref` 0.0.27 or later; an older one prints a search without results). Read it before you use or explain an instruction, unless you can write each element of its result from memory. Most errors are in the bits of an immediate, the order of the sources, saturation and signs, and pairs of elements. Some new instructions have no such text: run them one time on known values.

## 3. When the last two calls gave less than 2 %

Stop the small changes: they stay below 2 %. Now a longer consideration is worth its time. The page has a line "Work for one element" with the measured cycles, instructions, floating-point operations, loads and stores. Write down the least that the contract needs for one element, from the best algorithm that you know: operations / (lanes x 2) for floating-point work, one load for each input, one store for each result. Then compare the two lines, number by number. The largest quotient names the next design:

- Too many operations: lanes with a rejected candidate, a formula with too many terms, a value that is computed two times.
- Too many loads or stores: elements that move through memory more than one time, a build step that repeats, values that a register can keep.
- Too few lanes: a part that is still scalar, partly filled vectors at the ends of short loops.
- Few operations but many cycles: dependencies, wrong predictions, cache misses. The list on the page names the loop.

Write a new design from zero that does not have the largest of these. A patch of the current version is not a new design. When all quotients are below 1.5, only a formula with fewer operations helps.

The new design can lose its first race, because its values are not tuned. The background search also tunes the versions that lost. A tuned one comes back into the race with a `+` after its name. The page shows where its time goes, so repair it one time before you drop it.

## 4. Use all of the time

The first good version usually leaves a factor of 1.5 or more. A large speedup, or a round without a gain, is not a reason to stop. Each page prints the minutes that are left. Continue with new versions until 2 minutes are left. Then call `--last`. It prints a line that starts with `Finished:`. Put this line into your report: without it the work is not complete. An earlier `--last` prints the open list, and works after three more calls with new versions. Without a time limit, stop after three different designs in sequence without a gain.

## 5. A question without a code change

To find what limits a program, give the script the shell command that runs it. It builds nothing and changes no file:

    python3 DIR/scripts/kernel.py --show "./prog < input.txt" --arch ICX

The list at the end names the causes, the largest first, with the part of the time that each one takes. Each loop has its own causes below its title, so the answer for one loop can be different from the answer for the whole program. Answer from this page, and do not write your own `perf` scripts. Run it one time for each program, or for each of two versions that you compare. It runs the command four times or more, on one core: for a run of more than 10 seconds use a smaller input, and for more threads give their cores with `--pin "taskset -c 6,7"`.

To explain a listing, or to find the cost of its instructions or a replacement for one of them, follow `references/workflow.md`.

## Claude Code install and updates

This skill lives at `skills/asm-analysis/SKILL.md` inside the simdref
source tree, which is also published as a Claude Code plugin
marketplace. Preferred install at the Claude Code prompt:

```
/plugin marketplace add simd-labs/simdref-skill
/plugin install asm-analysis@simdref
```

To refresh later:

```
/plugin marketplace update simdref
/plugin install asm-analysis@simdref
```

Manual alternatives, either symlink from a checkout for always-current
updates or install a one-off snapshot:

```bash
git clone https://github.com/simd-labs/simdref-skill.git ~/src/simdref-skill
mkdir -p ~/.claude/skills
ln -sf ~/src/simdref-skill/skills/asm-analysis ~/.claude/skills/asm-analysis
# later: (cd ~/src/simdref-skill && git pull)  # updates skill in place

# or snapshot:
mkdir -p ~/.claude/skills/asm-analysis && \
  curl -fsSL https://raw.githubusercontent.com/simd-labs/simdref-skill/main/skills/asm-analysis/SKILL.md \
  -o ~/.claude/skills/asm-analysis/SKILL.md
```

If the user has an older PyPI-shipped copy, point them at the packaged
location for the upgrade diff:

```bash
pip show -f simdref | grep SKILL.md
```
