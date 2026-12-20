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
| 1 file listing | one API call, no clone | same (`--prescreen-limit`, default 12) | total HDL too small for `--min-rtl-loc`; smallest HDL file already above `--max-rtl-loc`; no testbench-like file under `--testbench required`; no HDL at all. Such rows get `clone_decision=skip_filter` and `clone_repo_manifest.py` does not clone them |
| 2 source | a clone, no synthesis | `discover_download_candidates.py`, `expand_candidates.py` plan pass | exact RTL lines; exact testbench; `--macros required` on a bundle that instantiates no platform macro (exactly 0, so no synthesis is needed); a cell range the line count rules out |
| 3 netlist | one synthesis | `expand_candidates.py` | exact cell count, exact hard-macro instance count |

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
95th percentile; the bounds used are 12 and 160).

## A filtered design is not a failure

Failure tooling (repair, retry, the index rebuilder) reads `index.csv` and the
design directories, so a filtered design appears in neither:

- no `index.csv` row, no `<out_root>/<design>/` directory;
- one row in the ledger `<out_root>/_filtered/filtered.csv` (`design, top,
  stage, basis, criterion, reason, rtl_loc, cells, macro_count, has_testbench,
  source_path, filters, at`);
- for a design rejected after synthesis, its evidence (netlist, logs,
  `filter_meta.json`) under `<out_root>/_filtered/<design>/`;
- `filter_summary.json` per round, with `synthesis_runs_avoided`.

A later round with different filters reuses the ledger's exact numbers
instead of synthesizing again. Accepted designs carry the measured values in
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
