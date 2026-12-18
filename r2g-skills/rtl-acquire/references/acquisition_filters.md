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
count range implies `--macros required`; `--max-macros 0` means `none`. A
testbench is a file outside the bundle that instantiates the top and is
tb-named or has stimulus, or a cocotb/Makefile harness naming it `TOPLEVEL`;
a tb-named file that never mentions the top does not count.

Standing defaults: the `filters` block of `references/candidate_policy.json`
(keys starting with `_` are ignored). Command-line flags override it.

## Each criterion is decided at the cheapest stage that can decide it

| Stage | Cost | Script | What is decided there |
| --- | --- | --- | --- |
| 0 query | none (rides the search) | `discover_repo_manifest_candidates.py` | repository size qualifiers (`size:`), so oversized and, with `--min-rtl-loc`, undersized repositories are never returned |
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
`CellPredictor` maps RTL lines to a cell band. Its prior is deliberately wide
(0.05–1000 cells per line: an 8-line registered 32×32 multiplier is 3110
nangate45 cells) and it calibrates itself from the corpus index and the
filter ledger once 30 (lines, cells) pairs exist. `expand_candidates.py`
synthesizes candidates in descending fit, and `--target-accepted N` ends the
round after N designs passed, so the number of synthesis runs tracks the
number wanted, not the size of the queue. Repositories are cloned in the same
spirit: rejects last, unscreened next, the rest by fit.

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

## Platform macros are bound for synthesis

A design that instantiates a platform hard macro used to fail synthesis on an
undefined module. The synth project now adds that macro's LEF and liberty
(`ADDITIONAL_LEFS` / `ADDITIONAL_LIBS`), so the design synthesizes and its
macro instances can be counted. On by default; `--no-bind-platform-macros`
restores the old behaviour. Promotion re-resolves the macros on the promotion
platform and blocks with `platform_macro_unavailable` when one is missing
there.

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
ingested as a failure, not picked up by the default retry). The web UI's
"Find RTL" page and the optional filter step on the start page set them.
