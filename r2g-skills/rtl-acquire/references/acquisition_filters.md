# Acquisition filters

Optional criteria on what a round acquires. All are off by default; with none
set every script behaves exactly as before. The rules live in ONE module,
`scripts/common/acquire_filters.py` (stdlib-only; the agent loads the same
file), and every script takes the same flags.

| Criterion | Flags | What is measured |
| --- | --- | --- |
| RTL size | `--min-rtl-loc N` `--max-rtl-loc N` | non-empty, comment-stripped lines of the design's own file bundle |
| circuit size | `--min-cells N` `--max-cells N` | instances in the synthesized netlist |
| hard macros | `--macros any\|none\|required` `--min-macros N` `--max-macros N` | instances of platform hard-macro masters in the synthesized netlist |
| hard macro variety | `--min-macro-types N` | distinct instantiated masters after synthesis |
| hard macro layout | `--macro-layout any\|gds` | GDS availability for every instantiated master |
| testbench | `--testbench any\|required\|absent` | a testbench that drives THIS design's top |

A hard macro is a LEF `MACRO` of `CLASS BLOCK` with a same-stem liberty in the
ORFS platform (nangate45: the 22 `fakeram45_*`; sky130hd: `sky130ram/*`). A
count range implies `--macros required`; `--max-macros 0` means `none`.
Which designs *reference* a macro is one rule, `bundle_macro_refs`, read by the
filters, the synthesis binder and the agent's full flow alike: a catalog master
the bundle instantiates and either does not define, or defines only as a model
of that macro (a module of the same name with every signal pin of the LEF
macro — repositories ship such a model so the design simulates). A module that
merely shares the name keeps the design macro-free. A
testbench is a file outside the bundle that instantiates the top and is
tb-named or has stimulus, or a cocotb/Makefile harness naming it `TOPLEVEL`;
a tb-named file that never mentions the top does not count. The
search covers the repository the design came from: the nearest ancestor that
is a real git checkout (`.git/HEAD`, or a worktree/submodule gitfile) and is
not the filesystem root, `$HOME` or a sticky world-writable directory. A bare
`.git` entry is not enough — an empty `/tmp/.git` left by another user once
turned all of `/tmp` into "the repository" (`acquire_filters.enclosing_checkout`).

Standing defaults: the `filters` block of `references/candidate_policy.json`
(keys starting with `_` are ignored). Command-line flags override it.

## Each criterion is decided at the cheapest stage that can decide it

| Stage | Cost | Script | What is decided there |
| --- | --- | --- | --- |
| 0 query | none (rides the search) | `discover_repo_manifest_candidates.py` | repository size qualifiers (`size:`), so oversized and, with `--min-rtl-loc`, undersized repositories are never returned; under `--macros required`, the search asks for the platform's macro family by name (below) |
| 1 file listing | one API call, no clone | repository discovery | A complete listing can exclude a repository without HDL or one whose total known HDL bytes cannot hold the minimum line count. Filename hints affect priority. |
| 2 source | a clone, no synthesis | discovery and expansion | Count RTL lines, check top-specific driver evidence and look for platform macros. Rank candidates by fit. |
| 3 netlist | one synthesis | expansion and job pipeline | Measure cells, hard-macro instances and distinct masters. Check requested layout files against the platform catalog. |

Three verdicts: `pass`, `reject`, `unknown`. Unknown is never a pass. Every
reason carries a `basis`:

- `exact` — measured.
- `sound` — cannot be wrong given how the flow works (a bundle that
  instantiates no platform macro has 0 hard macros; a repository whose HDL
  bytes cannot hold N lines holds no N-line design).
- `predicted` — an estimate (cells from RTL lines). A predicted miss is
  skipped by default; `--filter-verify-predicted` synthesizes it instead.
- `cached` — an exact number an earlier round measured (see the ledger).
- `unverified` — a source-level criterion could not be measured (for example
  the repository checkout is gone); the design is set aside, not accepted.

A truncated file listing proves nothing: the repository is `unknown` and is
cloned normally. Without a token the GitHub API allows 60 calls an hour; the
prescreen stops before the budget is spent (rows it did not reach read
`prescreen=not_checked` and sort after the screened ones), and listings are
cached (`--tree-cache-dir`, default `.tree_cache` beside the output CSV).
`GITHUB_TOKEN`/`GH_TOKEN` is used when already set.

## Order: the most promising first, then stop

Cells cannot be known before synthesis, so they are *ranked*, not guessed:
`CellPredictor` maps RTL lines to cells, and each number it gives is used only
for what it can carry (next section). `expand_candidates.py` synthesizes
candidates in descending fit, and `--target-accepted N` ends the round after N
designs passed, so the number of synthesis runs tracks the number wanted, not
the size of the queue. Repositories are cloned in the same spirit: under
`--macros required` those that name the macro family first, then rejects last,
unscreened next, the rest by fit.

## How good is the cell estimate

Measured on 92 real designs taken through nangate45 synthesis (2026-12-19),
cells per RTL line:

| percentile | 1 % | 5 % | 25 % | 50 % | 75 % | 95 % | 99 % |
| --- | --- | --- | --- | --- | --- | --- | --- |
| cells / line | 0.06 | 0.23 | 3.0 | 13.5 | 42 | 147 | 346 |

A log-log fit on the line count is off by ×4.2 at the median and ×16 at the
90th percentile. Adding what can be read from the source without elaborating
it — declared bits, memory bits, operator counts, `always`/`case`/instance
counts — brings the median error only to ×3.5: parameters, generate loops and
replicated instances decide the size, and none of them is visible in the text.
The first macro design run after the measurement made the point: 1,336 lines,
a 168-element generate array, 1.41 M cells — 1,058 per line, above all 92.

So the estimate is split into three numbers with three jobs:

| number | value | used for |
| --- | --- | --- |
| `low` … `high` | 0.03 … 5000 cells/line | ruling a design OUT before synthesis. `low` is half the measured 1st percentile; `high` is deliberately not taken from a sample (replication has no ceiling), so "too small to ever reach `--min-cells`" is only claimed below 1/5000 of it |
| `likely` | 3 … 42 cells/line | the middle half of measured designs — the range shown to a person (`likely_cells`; "Roughly 3,000–42,000 cells" in the web UI) |
| `typical` | 13.5 cells/line | order only: candidates nearest the wanted range are synthesized first |

With 30 (lines, cells) pairs in the corpus index and filter ledger the median,
the likely range and `low` become the corpus's own; `high` only ever widens.
The accurate number is the netlist's: it costs one synthesis and is checked
before any place-and-route. Bytes per RTL line, used by the file-listing
stage, were measured on the same designs (23 / 44 / 79 at the 5th / 50th /
95th percentile). Byte-to-line ratios guide priority only.

## A filtered design is not a failure

Failure tooling (repair, retry, the index rebuilder) reads `index.csv` and the
design directories, so a filtered design appears in neither:

- no `index.csv` row, no `<out_root>/<design>/` directory;
- one row in the ledger `<out_root>/_filtered/filtered.csv` (`design, top,
  stage, basis, criterion, reason, rtl_loc, cells, macro_count, has_testbench,
  source_path, measurement_key, filters, at`);
- for a design rejected after synthesis, its evidence (netlist, logs,
  `filter_meta.json`) under `<out_root>/_filtered/<design>/`;
- `filter_summary.json` per round, with `synthesis_runs_avoided`.

A cached rejection can be reused when the platform, source identity, top,
catalog metadata and candidate still match. Hidden includes or memory reads
disable that shortcut. Use `--force` after a toolchain change.
The source check reads current files on each filtered round.
An earlier exact count may rule a design out without
another synthesis run. Accepted designs carry the measured values in
`index.csv` (`rtl_loc`, `macro_count`, `has_testbench`) and in
`design_meta.json` (`acquisition_metrics`, `platform_macros`), which is what
`promote_candidates.py` checks when given the same flags (`filtered_out` /
`filter_unverified`).

## `--macros required` searches for the macro, not for the keyword

A repository that uses a platform macro ships no LEF or liberty (it relies on
the flow's), and a keyword search for "risc-v" returns hundreds of cores of
which almost none instantiates one. Cloning and synthesizing them to find that
out is the brute force this stage removes. Under `--macros required` the
repository search runs, before the plain keyword query:

1. `<keyword> <family> in:name,description,readme`
2. `<family> in:name,description,readme`

where the family is the platform's macro name stem (`fakeram45` for nangate45,
`sky130_sram` for sky130hd/hs; from the ORFS macro catalog, `--platform`
selects it, `--macro-term` adds more). No language qualifier and no star floor:
such repositories are often filed as Tcl or Python and have few stars. A hit
carries `macro_evidence=<family>`, scores +40, sorts before every keyword-only
hit and takes the file-listing budget first. Live check (`risc-v`, nangate45):
12 repositories returned, all 12 naming `fakeram45`.

Two things keep this usable behind a shared network address: a search answer
is cached for 30 minutes (a changed filter or a retry costs no API call), and
a rate-limit refusal is retried four times with back-off before it is
reported as such. Listing calls retry three times.

## Platform macros are bound for synthesis

A design that instantiates a platform hard macro used to fail synthesis on an
undefined module. The synth project now adds that macro's LEF and liberty
(`ADDITIONAL_LEFS` / `ADDITIONAL_LIBS`), so the design synthesizes and its
macro instances can be counted. On by default; `--no-bind-platform-macros`
restores the old behaviour. Promotion re-resolves the macros on the promotion
platform and blocks with `platform_macro_unavailable` when one is missing
there. A bound macro is no longer counted as a missing module, so a macro
design is `closure_complete`.

**The bundle's own model of a bound macro stays out of synthesis**
(`acquire_filters.without_macro_models`, 2026-12-19). The rule above binds the
macro when the bundle carries a simulation model under the macro's name; handed
that model as well, Yosys elaborated it in place of the liberty black box and
the netlist had no macro (a real sky130 accelerator: 730 cells, 0 macros, then
rejected by `--macros required`). Each model module is cut from the source
list: a file with nothing else is dropped, a file with other modules is
compiled from a copy under `<project>/rtl_without_macro_models/`. The acquired
sources are never edited.

The full flow carries the same binding through signoff: the agent writes
`ADDITIONAL_LEFS` / `ADDITIONAL_LIBS` (and `ADDITIONAL_GDS`, or
`GDS_ALLOW_EMPTY` for an abstract macro), sizes the die for the macros and
their halos, and signoff-loop supplies the macro CDL entries for LVS and keeps
the halo blockages out of the GDS (signoff-loop `SKILL.md`, "Macro / Hard
Memory Designs"). Verified on real repositories with 6 and 12 `fakeram45`
instances taken from search to DRC + LVS clean.

## Commands

```bash
# 50 mid-size, macro-free designs that come with a testbench
python3 scripts/search_and_expand_until_target.py --keyword uart --keyword spi --keyword fifo \
    --min-cells 1000 --max-cells 20000 --macros none --testbench required \
    --target-accepted 50

# the same filters on a local tree, checking predicted misses by synthesis
python3 scripts/run_expansion_round.py --discover \
    --min-rtl-loc 300 --macros required --min-macros 2 --filter-verify-predicted
```

In the agent the same filters are the `filters` object of `search_rtl`,
`fetch_rtl`, `start_job` and `start_batch`, and of `POST /api/rtl/search`,
`/api/rtl/fetch` and `/api/jobs`. A job checks RTL lines and testbench before
synthesis and cells and macros before place-and-route; a design that does not
match stops there with `detail.filtered` (shown as "filtered out", not
ingested as a failure, not picked up by the default retry). Job counts report
such designs as `filtered`, apart from `failed`; a job in which nothing failed
and nothing matched ends `done` with `result.no_match` ("No match"), not
`failed`. `search_rtl` and `/api/rtl/search` take a `platform`, which selects
the macro family searched for. The web UI's
"Find RTL" page and the optional filter step on the start page set them.

## Verified collection jobs

Pass an optional collection object to start_job, start_batch or POST /api/jobs.
For example, this object requests ten passing designs with at most 24 attempts.

    {"target": 10, "max_attempts": 24, "minutes_per_design": 90, "history": true}

The Web Find RTL page has the same controls. Normal submissions keep their
existing behavior. The job stores the ordered reserve and admits only the
missing number of designs, bounded by the worker and attempt limits. Failed
and filtered attempts consume a slot in the attempt budget. A candidate whose
testbench evidence already contradicts the testbench filter is never admitted:
the source gate must reject it, so it is counted in result.collection.ineligible
instead of spending an attempt. If this leaves an empty pool with no download
errors, the job reports no_match with zero attempts. The job page shows the
pre-dispatch exclusion count separately from dispatched attempts. A graph or image
delivery counts after signoff and dataset verification. Signoff-only jobs use
the signoff verdict. Check result.collection.stop for target_reached,
attempt_limit, pool_exhausted or cancelled. A partially successful job may
finish with status done and still be below target.

An optional repositories array accepts up to 30 explicit HTTPS project URLs
on GitHub, GitLab or Gitee. The scheduler fetches one repository when the
existing pool and active work are empty. The UI requires a separate opt-in.
Each fetch uses the same ranked list as Find RTL, with up to 40 rows.
Authorization to process repositories includes executing the usual local
design flow. Check the license and trust the sources before opting in.

The time budget starts when the design obtains a local execution slot. It
bounds subprocess execution across stages. Queueing, cloning and packaging
are outside this limit. Time between interruption and recovery counts toward
a started deadline.

Static testbench evidence links an HDL driver or a cocotb configuration to
a specific top. No simulation is executed. A truncated scan cannot establish
absence. A platform with no macro catalog binds no hard macro, so its netlist
holds exactly 0: macros=none passes and a macro requirement is rejected, both
before synthesis.
A layout requirement checks for a library GDS file. Physical signoff is separate.

The shared priority function ranks expected size fit first. Equal cell-count
fits prefer smaller RTL bundles. Optionally, equally suitable candidates with
enough history are ordered by median seconds divided by a smoothed pass rate.
Feedback uses recent local collection jobs with matching platform, output and
parameter overrides. Each source contributes once per group. Groups need five
distinct sources, bucketed by powers of four in RTL lines and macro presence.
A run stopped by its time limit counts as a failure at the time it used.
Filtered runs, internal errors and runs resumed after obtaining a slot are
excluded. An orderly shutdown also leaves downtime in the deadline clock.
Set history to false to bypass this adjustment. This ranking cannot certify a
design or relax the acceptance filters.
