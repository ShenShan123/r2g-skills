# Changelog

Notable changes to the `r2g-skills` collection. Earlier history lives in the
git log (the commit messages are the long-term record — see CLAUDE.md "When
You Fix a Bug").

## 2026-12-03 — Agent context management, `wait_for_job`, recipe families

- **Agent: the model is sent a shortened view, the stored conversation stays whole** (`agent/r2g_agent/context.py`).
  Old tool results become one-line stubs once they pass a threshold; if the view is still too long, the oldest
  turns are omitted behind a digest of the earlier requests and every job id. Both work in blocks and record
  their decision on the stored messages, so the cached prompt prefix is stable between compactions. Before
  this the whole history, with every 12 k tool result, was re-sent on every call without limit.
  `R2G_CONTEXT_COMPACT_CHARS` / `R2G_CONTEXT_MAX_CHARS` override the defaults.
- **Agent: `wait_for_job`** returns when a design finishes or fails, the job ends, the user presses stop, or
  the timeout passes: one call instead of repeated `job_status` polls.
- **signoff-loop: recipe families** (`knowledge/recipe_families.py`): groups LLM-distilled candidates that are
  the same repair written differently and plans the runs that could validate one representative. A family is a
  hypothesis; admission stays with `learned_recipes.retrieve` (see `knowledge/README.md`).

## 2026-11-25 — ASAP7 becomes a conditional platform (all skills, agent, web UI)

ASAP7 is supported **only on a host that has the Calibre apparatus**, and switches on by itself there:
a Calibre executable, a reachable licence, the official ASAP7 r1p7 Calibre DRC and LVS decks
(`CALIBRE_EXE`, `MGLS_LICENSE_FILE`, `ASAP7_CALIBRE_DRC_DECK`, `ASAP7_CALIBRE_LVS_DECK`). Nothing licensed
is shipped. Everywhere else it is refused, with the list of what is missing. Record of the real runs:
`docs/asap7_conditional_platform_20261125.md`; contract: `signoff-loop/references/calibre-signoff.md`.

- **Probe.** `platform_capability.py`: `UNSUPPORTED_PLATFORMS` → a capability probe. Tier
  `strict_signoff_ready` with every item present, `conditional_unavailable` otherwise (fail closed, item by
  item). `check_env.sh` prints each item; `run_orfs.sh` exit 65 names the missing ones.
- **Signoff.** New `scripts/flow/calibre_signoff.py` + `run_calibre_drc.sh` / `run_calibre_lvs.sh`;
  `run_drc.sh` / `run_lvs.sh` hand ASAP7 to them, so `tools/run_signoff.sh` and `fix_signoff.sh` are graded
  by Calibre unchanged. `extract_drc.py` / `extract_lvs.py` read the Calibre verdicts; an ASAP7 project
  without one is never clean. The scaffold `extract_calibre_drc.py` is removed.
- **Flow.** `run_orfs.sh` appends the frozen ASAP7 apparatus to a config that does not set it.
  Pin access has two routes: the stock OpenROAD with the new side-safe cell LEF (default, no modified
  tool), or a declared OpenROAD with the pin-access fix (`R2G_ASAP7_OPENROAD_EXE`) with the edge LEF.
- **Fix loop.** The two `TECH_LEF` recipes now write `override export` (a plain export was ignored by
  make); the V1 recipe picks the LEF of the design's pin-access route.
- **def-graph.** ASAP7 datasets build and verify. Timing labels and `freq_Hz` are now true ns / Hz
  on ASAP7 (the libraries are in ps; failure-patterns #73); the verifier reads the unit from the liberty.
- **Agent / web UI.** `asap7` is a known platform; `/api/platforms` lists every platform with `available`
  and `missing`; tools, `POST /api/jobs` and the CLI refuse an unavailable platform with the same list;
  the picker shows ASAP7 disabled with what is missing (zh/en). New `r2g platforms`.
- **eda-install.** `bootstrap.sh --with-asap7` / `install_asap7.sh` (opt-in, optional): builds the
  pin-access-fix OpenROAD from a patch file the operator supplies. The default install is unchanged.

## 2026-08-01 — def-graph gains the R2G2.0 four-stage dataset (failure-patterns #60)

Ingested the manually-verified `Dataset_R2G2.0(B).zip` four-stage builder as a
**second dataset product** of `def-graph`, alongside the b–f views. It emits four
`HeteroData` graphs per design — `floorplan`, `placement`, `cts`, `route` — that
share one post-synthesis canonical topology (from `1_2_yosys.v`, not the DEF) and
one post-route label set, and differ only in what each prediction cutoff could
legally read. Upstream logic is vendored verbatim under `def-graph/scripts/r2g2/`
so future drops are re-vendored, not hand-merged.

- **New:** `def-graph/scripts/flow/run_stage_dataset.sh` (signoff gate → config →
  `01`…`05` → both upstream checkers), `def-graph/scripts/stage_dataset/`
  (`make_sample_config.py`, `build_encode_map.py`, `emit_timing_reports.py`) which
  derive upstream's `/data/...` config contract from an ORFS run — stage DEFs out
  of the `.odb` snapshots, per-platform `encode_map.csv`, and an OpenSTA
  `r2g2-opensta-timing-v3` manifest run from exactly `route_def + spef + sdc`.
- **Eleven upstream deltas, all recorded in `def-graph/scripts/r2g2/R2G2_UPSTREAM.md`
  and pinned by `def-graph/tests/test_r2g2_stage_dataset.py`.** Upstream was
  verified on one nangate45 sample, so eight of them are invisible there:
  - **D1** LEF/DEF `FN`/`FS` pin transforms swapped — 0/190 → 190/190 against
    OpenDB on FS-oriented pins; the third appearance of this exact swap here.
  - **D2** quote-intolerant Liberty regexes — 1771/1771 → 0/1771 pins with an
    empty direction on sky130hd; had been collapsing every Liberty feature and
    every gate→gate edge.
  - **D3** a nangate45 Metal3 constant documented as "technology-derived"
    (2.1 µm vs sky130hd's 6.9 µm), hardcoded in four places incl. the validator.
  - **D4** module-scope SciPy import taking four unrelated labels down with IR drop.
  - **D5** `nodes_iopin.csv` had no alignment check against the base graph.
  - **D6** an unmatched-gate statistic that always equalled the gate count.
  - **D7** exact float `==` between two differently-computed copies of the grid
    constant; only sky130hs's pitch exposes it. Fixing D3 surfaced D7.
  - **D8** gzipped Liberty read as text — gf180 ships only `.lib.gz`, so zero
    cells parsed with **no exception**: every gate at `UNKNOWN`, every pin
    direction empty, zero gate→gate edges. Fixed with transparent decompression
    plus a fail-closed guard on an empty parse.
  - **D9** stage 01 scanned the platform Liberty *directory* (stage 02 did not),
    which on gf180 mixes 7-track and 9-track libraries across every PVT corner.
    Fixing D8 surfaced D9 — and D8's new guard is what caught it loudly.
  - **D10** LEF pin geometry read from `RECT` only; gf180 std cells use `POLYGON`
    for nearly every signal pin, zeroing `pin_position_valid` everywhere and
    NaN-ing every net's HPWL.
  - **D11** well-tap detection was the literal substring `"TAP"`, missing gf180's
    324 `__filltie`/`__endcap` instances; now platform-aware via `techlib.profile`.
- **Verified end to end on FOUR technologies** — `cordic` built on nangate45,
  sky130hd, sky130hs and gf180 (the nangate45 and gf180 backend runs were produced
  for this, since the corpus had none). Both mandatory checkers PASS on all four:
  `validate_four_stage.py` (contract, NaN↔valid parity, stage input whitelist,
  route-DEF leakage) and `summarize_four_stage_graph_data.py`
  (`structural_issues=0` over 642 statistic columns each). All 4106 pin
  coordinates in the sky130hd dataset match OpenDB exactly, and on nangate45 the
  adapter re-derives upstream's hardcoded 2.1 µm grid from the tech LEF.
- **Cross-platform statistics diff is the detector that found D10/D11.** Three
  technologies agreed on their all-NaN column set; gf180 had 13 more. After the
  fixes all four agree on exactly two — `ir_drop_mV` (unavailable on this
  toolchain) and `place_density` (not configured by this design, flagged by
  `place_density_is_default=1`).
- **Timing label coverage.** `-endpoint_path_count` caps paths *per endpoint*, so
  the original setting spent 10,005 paths on 19 of cordic's 107 endpoints. Now one
  worst path per endpoint: 107/107 covered (56 sequential cells + 51 output ports),
  `pin_setup_slack` 19→61 and `io_pin` setup/hold 0→51.
- **Known limit:** `ir_drop_mV` is unavailable, not skipped by preference — R2G2.0
  solves the VDD network from a PDNSim SPICE export and stock OpenROAD 26Q1 offers
  only `-voltage_file`/`-error_file`/`-em_outfile`. The column is NaN with
  `irdrop_valid=0`, and `run_stage_dataset.sh` says so.

## 2026-07-26 — pilot + held-out remediation round 3 (failure-patterns #58)

The 2026-07-24/25 fixed pilot and the 2026-07-26 held-out campaign (commit
74a0113) confirmed one P0 + two P1 production defects; all three are closed.
Both P1s had reproduced identically across cohorts — shared-contract defects,
not design bugs.

- **RMD3-P0-01 (P0): globally non-regressive live repair.** New
  `signoff-loop/knowledge/result_vector.py` — the ONE global comparator for the
  live fix loop AND the A/B judge (versioned result vector; every signal bound
  to the layout it graded; fires only on measured fresh good→bad flips).
  `fix_signoff.sh` now snapshots config + pre-vector around every reflow,
  records `regression` (never `applied`) on measured cross-check damage,
  REVERTS the config edit, and writes session-end reconciliation evidence; the
  ingester excludes such sessions' unexplained wins from positive recipe
  evidence. Replaying the sky130hs SHA-256 `density_relief` transition
  (DRC 10→8, route 0→32) can no longer learn a win.
- **RMD3-P1-01 (P1): ONE effective stage-evidence resolver.** New
  `signoff-loop/scripts/flow/effective_stages.py` (versioned): local ledger +
  digest-verified parent lineage, fail-closed on null/tampered/foreign/cyclic
  lineage. def-graph `signoff_gate.py` delegates to it; `extract_ppa.py`,
  `ingest_run.py`, and `repair_run_status.py` apply the same upgrade — a valid
  floorplan resume now reads `complete` in FLOW, ppa.json, and the knowledge
  store alike (the pilot's FLOW-vs-LEARNING disagreement is gone).
- **RMD3-P1-02 (P1): capability metadata bound to the executed environment.**
  `platform_capability.resolve_signoff_env()` sources the same `_env.sh` the
  child checkers use; `build_signoff_manifest.py` probes under it, persists
  `resolved_env` + `env_digest`, and fails the consistency check when
  strict_clean would contradict selected-platform capability. No more
  `missing=["lvs"]` manifests wrapping clean Netgen evidence.
- **LIM-HO-01 (telemetry):** bounded DRC verdicts now carry `cell_count`,
  `gds_bytes`, `wall_s`, `peak_rss_kb` into `reports/drc.json` (supervision-tick
  RSS sampling in `r2g_bounded_run`). The 7,200s bound and `stuck` semantics
  are unchanged — this feeds the KLayout scaling investigation, it does not
  relax it.

## 2026-07-25 — asap7 unsupported + the dead-corpus-root family (all skills, tools)

**`asap7` is NOT SUPPORTED in this version.** This is a product-scope decision, not a
capability gap: asap7's ORFS platform dir is present and its DRC deck resolves, so every
installed-capability check happily awarded it `research_ready` and let campaigns spend hours
on it. It can never reach an honest clean verdict — the community KLayout deck carries an
irreducible false-violation floor (min ~8 on a geometrically clean design), there is no LVS
deck at all, and the authoritative Calibre deck is not installed — and a platform that can
never read clean can never promote a recipe, so it yields only failure evidence the learning
loop cannot close on.

- `platform_capability.UNSUPPORTED_PLATFORMS` is the single source of truth; `probe_platform`
  short-circuits to tier `unsupported` / `strict_signoff_ready=False` **before** any capability
  probe, so scope outranks whatever happens to be installed.
- `run_orfs.sh` refuses an unsupported platform with **exit 65** before any ORFS work, naming
  the remedy (`setup_rtl_designs.py --platform sky130hd --force`).
- **The default platform moved `asap7` → `sky130hd`** in all 13 sites (`run_orfs.sh`, the six
  signoff flow scripts, the four def-graph flow scripts, `engineer_loop --platform`,
  `fmax_search`, `normalize_spec`). Leaving an unsupported platform as the fallback would have
  been incoherent. `run_calibre_drc.sh` keeps its asap7 default — it IS the asap7 Calibre scaffold.
- Deliberate experimentation stays possible via `R2G_ALLOW_UNSUPPORTED_PLATFORM=1`; the probe
  still reports the truth, and results are not sign-off quality.
- The abandoned asap7 round was retired to
  `design_cases/_batch/asap7_campaign.jsonl.retired_unsupported_platform_20260725` with a README.
  It had 710 `pending` designs whose config.mk had since been re-pointed to sky130hs — so
  `run_orfs.sh` (which builds config.mk's PLATFORM, never the ledger's) was silently producing
  sky130hs results under an asap7 round. **Treat "ledger platform != config.mk PLATFORM" as a
  round-level alarm.**
- The asap7 material in `failure-patterns.md` is deliberately KEPT — it records WHY the platform
  behaves this way, and re-deriving it once cost a fabricated-clean incident (2026-06-30/07-01).

**The dead-corpus-root defect family (failure-patterns #57).** Found by running a campaign wave
to exercise #56's newly-wired structural gate: the wave finished in seconds with exit 0 and
escalated 76 designs without running a single flow, while every honesty gate stayed green. The
`agent-r2g` → `r2g-skills` rename had left dead absolute paths in four layers — ledgers (3,266
designs), both memory DBs (130,289 rows, where `project_path` is the project IDENTITY key),
`config.mk` (848 files / 3,639 paths, the only layer that reached the learner as 24 bogus
`fail`/synth runs), and stage hooks (already self-healing since #39).

- `Ledger.reroot_project_paths()` re-roots stale entries at every drain entrypoint;
  `_run_flow` returns `PROJECT_INPUTS_MISSING_RC` (66) and both call sites escalate
  `project_inputs_missing` **without ingesting** — infra absence can no longer become a symptom.
- `run_orfs.sh` now checks that config.mk's `VERILOG_FILES`/`SDC_FILE`/`VERILOG_INCLUDE_DIRS`
  actually EXIST (presence of the key was never presence of the files), exit 66.
- **`tools/reroot_project_paths.py`** repairs all four layers together, discovers the old root
  from the data, dry-runs by default, and rolls back if the honesty gates reject. Re-rooting one
  side alone is worse than neither — it manufactured `fabricated=6/backed=0` on an unchanged corpus.
- **GATE-P1-02** — #56's structural gate computed its verdict and discarded it: a bare `main()`
  instead of `sys.exit(main())` meant `--rtl-verify <case> || revert` read 0 on a REJECT. Its ten
  tests missed it because they call `main()` in-process and assert the return value, which is not
  a process exit status. Fixed, with subprocess-level tests and an `R2G_CASES` seam.
- **OPS-P1-01** — a `pool.env` retuned on an idle day silently overrode an explicit
  `WORKERS=2 NUM_CORES=4` with `8x8=64` cores on a host with 9 free. It still wins (that is the
  documented no-restart retune) but now warns per overridden key and on oversubscription.
- `tools/fix_orfs_failures.py` batch mode now reads `design_cases/_batch/orfs_results.jsonl` —
  the file README and failure-patterns.md always said it read. It had only ever read
  `/tmp/fail_categories.json`, which nothing in this repo writes, so the documented command was a
  no-op; a missing results file is now a loud non-zero exit.

## 2026-07-24 — gate-layer audit: harness fail-closed + the two untested gates (tools, signoff-loop)

Swept all 37 `GC-*` gate conditions (`tools/run_v1_validation_registry.py gates` → **23/23
executable PASS**, 11 formal conditions / 45 cases + 3 operator conditions deferred) and
hand-executed all three deferred `operator` conditions: GC-GRA-02 batch verifier green over the
7-dataset corpus (0 `graph_id` collisions), GC-SIG-04 hang sweep clean, GC-LRN-04 promotion
liveness green on all four platforms (asap7 13/1, nangate45 151/10, sky130hd 135/2, sky130hs
98/12 trials/promoted — no arms-identical alarm). The audit's findings were about the **gate
layer itself**, not the system under test (failure-patterns #56).

- **GATE-P0-01 harness fail-closed** — `command_gates.execute()` and `command_diagnostics`
  caught only `TimeoutExpired`, so a gate condition whose command binary cannot be executed
  raised `FileNotFoundError` out of the sweep: every downstream condition went unexecuted AND
  the evidence report was never written, leaving the *previous* run's `gate-conditions.json`
  still asserting its verdict — a stale green surviving a red run. Both sites now catch
  `OSError` and record the `harness_error` status the registry already declares, so the
  condition fails closed, the sweep continues, and the report is still written.
- **The arbiter now has tests** — `tools/run_v1_validation_registry.py` decides every gate
  verdict and had **zero** tests; a bug in it cannot be caught by the gates it runs.
  `signoff-loop/tests/test_v1_registry_runner.py` (9 negative controls) pins the fail-closed
  contract: failing condition, missing binary, timeout, raising builtin, `--dry-run` never
  fabricating a pass, and the lint blocking gates on an unfrozen protocol digest / an
  out-of-spec GC id / an unknown builtin.
- **GATE-P1-01 the anti-hollowing-out gate was never called — now it fires** —
  `check_structural_preservation.py` enforces the seven researcher-signed B-thresholds against an
  LLM gutting the RTL, but `fix_orfs_failures.py` only recorded the `snapshot`; nothing in the
  repo called `verify`, and it had no tests. Rules pinned by
  `tests/test_check_structural_preservation.py` (19 — every rule with a negative AND a clean
  control, the fingerprint, the CLI exit-code contract). Wiring pinned by
  `tests/test_rtl_fix_structural_gate.py` (10): `apply_rtl_error_fix` now verifies the previous
  iteration's edits BEFORE snapshotting, the verdict rides `rtl_error_context.json` as
  `structural_check` + `_batch/rtl_structcheck.json`, `--rtl-error` exits 2 on a `reject`, and a
  new `--rtl-verify <case>` runs the gate standalone with the verdict as its exit code.
  The non-obvious half: `_snapshot_baseline` used to OVERWRITE the baseline every call, so
  calling `verify` without fixing that would have compared each edited design against a
  fingerprint taken after the edit — `pass` forever. The baseline is now written once and
  `preserved` thereafter.
- **Recorded, not changed** — GC-GRA-02 stays `operator` (its corpus is gitignored and
  machine-local, so a `command` binding would red the sweep on a fresh clone); GC-LRN-04's
  evidence is already machine-produced by `check_db_integrity.py` K3 (WARN by design — the
  manual step is the judgement, not the query); `check_ledger_signoff_backed.py` remains
  unwired into the registry (hand-run: `fabricated=0, backed=32, not_ingested=531`).

## 2026-07-24 — three-platform revalidation remediation (signoff-loop, def-graph, eda-install)

Closed the 2026-07-24 revalidation findings (pilot at agent commit 8d449b0 — nangate45 40/49,
sky130hd 45/49, sky130hs 44/49 Gate cells; `docs/superpowers/plans/2026-07-24-three-platform-*.md`,
failure-patterns #55). Real design/tool limits (sky130hd GCD `m3.2`, sky130hs SHA-256
non-closure, nangate45 full-DRC scale) are preserved as measured results, never "fixed" by
weakening decks, budgets, or gates.

- **RMD2-P0-01 bounded checker termination** — new `_bounded_run.sh` (`r2g_bounded_run`): each
  checker runs in its own session/process group, logs directly to the run-local file (no
  `timeout | tee` pipe whose reader can outlive the run), gets TERM→grace→KILL delivered to the
  WHOLE group at expiry, and no session survivor may exist before the verdict is written. The
  pilot's Nangate45 SHA-256 DRC had orphaned KLayout at `PPID=1` (GNU timeout supervised the
  non-exec ORFS wrapper) and froze the campaign behind the tee pipe until an operator SIGKILL.
  Migrated: `run_drc.sh` (KLayout invoked directly; stuck-rule diagnosis + exit 124 preserved;
  verdicts also record `cell_count` + `wall_s` for RMD2-LIM-01 scale-stratified throughput),
  `run_lvs.sh` (crash-retry loop; the pattern-scoped pkill reaper is retired — the supervisor's
  unconditional session reap covers the 2026-06-03 klayout-leak case), `run_netgen_lvs.sh`
  (Magic extraction — the cd-into-scratch happens inside the session via `bash -c … exec` —
  plus the Netgen compare and the OpenROAD powered-netlist write), and the advisory
  `run_magic_drc.sh` (whose count parse also no longer aborts pre-JSON on a countless log).
  Grace knobs: `DRC_KILL_GRACE` / `LVS_KILL_GRACE` / `NETGEN_KILL_GRACE` / `MAGIC_KILL_GRACE`.
- **RMD2-P0-02 digest-complete resume lineage** — ONE versioned stage→artifact contract
  (`stage_artifacts.py`, v2; the old inline map fingerprinted the nonexistent `1_synth.v`, so
  every repair run recorded `synth.sha256=null` and the gate accepted it). `run_orfs.sh` appends
  a per-stage `stage_artifact_manifest.jsonl` row (canonical path/size/sha256, identity,
  toolchain) after every successful stage; BEFORE a `FROM_STAGE` resume mutates anything,
  `resume_lineage.py verify` hashes each reused workspace artifact and STOPS the resume (exit 4)
  unless the bytes match a recorded parent digest (legacy parents degrade LOUDLY to
  `legacy_stage_log`/unverified — never silently to "newest clean sibling";
  `R2G_RESUME_LINEAGE_ENFORCE=0` is a recorded operator override). `signoff_gate.py`
  independently re-verifies every recorded entry — valid sha256, canonical artifact name,
  same-design/platform/variant parent with a matching manifest digest, acyclic chain, preserved
  bytes re-hashed — and any failure hard-blocks graph generation; the verdict's
  `lineage_root_digest` rides `signoff_health` into every graph manifest. def-graph carries a
  sync-tested fallback copy of the contract.
- **RMD2-P1-01 fail-closed strict-platform install** — platforms selected via
  `bootstrap.sh --strict-platforms` / `R2G_STRICT_PLATFORMS` / `--platforms` are FATAL on a
  missing or failing rule installer or an unverifiable canary, and are gated post-install by
  `platform_capability.py --strict` with the resolved env; the capability verdict + per-platform
  collateral sha256 digests land in `eda-install/references/install_manifest.json`; unselected
  platforms keep best-effort behavior; repeated installation is idempotent.

## 2026-07-22 — three-platform pilot remediation (signoff-loop, def-graph, eda-install)

Closed the four P0 defects of the 2026-07-22 three-platform pilot (nangate45 / sky130hd /
sky130hs, agent commit 2025737; `docs/superpowers/plans/2026-07-22-three-platform-*.md`,
failure-patterns #54). Two were residuals of #53 guards that detected post-hoc without removing
the cause.

- **RMD-P0-01 frozen-layout DRC** — `run_drc.sh` is checker-only: KLayout invoked directly on the
  preserved backend GDS (no `make drc`; plain `timeout`, closing this file's leftover #40
  `setsid`); restage stamps non-stage results (incl. `clock_period.txt`, a YOSYS dependency)
  OLDER than stage 1 and numbered logs at their stage-result epoch; `run_lvs.sh` gains a
  fail-closed `make --question` preflight (`physical_rebuild_required`) + a full artifact digest
  set replacing the single-GDS guard.
- **RMD-P0-02 strong signoff provenance** — one shared backend-run resolver (`_backend_run.sh`)
  for restage/DRC/LVS/netgen/RCX writes `backend/.r2g_signoff_run` (run tag + GDS/DEF sha256)
  where `report_io` actually reads it (the old marker glob was a dead path — 12/12 pilot reports
  `source=latest_run`); checkers record the exact layout digest graded; extractors carry it (the
  netgen + skip LVS paths previously stamped NO provenance) and accept `--run-dir`; the def-graph
  gate's new `artifact_digest` check hard-blocks digest mismatches and unreadable records, and
  digestless legacy evidence can never be a strict `pass`.
- **RMD-P0-03 fail-closed platform readiness** — `check_env.sh --platform <p>` /
  `R2G_TARGET_PLATFORM` makes the named campaign platform's strict capability REQUIRED;
  `platform_capability.py` reports tiers (`installed`/`research_ready`/`strict_signoff_ready`).
- **RMD-P0-04 sky130hs GDS import postcondition** — capability requires the modern `.lyt`
  (patched-options check), and `install_platform_rules.sh` verifies `patch_sky130hs_lyt.py
  --check` + the new `tools/sky130hs_gds_canary.py` (synthetic DEF import must land routing /
  pin / special / via geometry on canonical sky130A layer numbers — the legacy failure mode is
  wrong numbers, not missing shapes) and FAILS setup on a broken repair.

Out of repo scope: RMD-P1-01 (pilot grader registry identity — external harness), RMD-P1-02
(nangate45 strict-support decision — V1 owner), RMD-P1-03 (sky130hd GCD `m3.2` design case —
lives in the pilot workspace).

## 2026-07-20 — the identity chain (all three skills)

Closed the ten claims the 2026-07-19 post-consolidation audit left parked as "architectural"
(failure-patterns.md #52 continued), plus the P0-R3 operator ruling. They shared one root:
**identity was inferred from mutable paths, filenames, timestamps and file presence instead of
carried**. Each fix is a call site of a small shared recorder rather than another bespoke guard.
Tests 1485 → 1534 (signoff-loop 969, def-graph 461, rtl-acquire 104); honesty gates green;
`check_db_integrity` unchanged (`0 alarm, 1 warn, 15 pass`); committed `knowledge.sqlite` and
`heuristics.json` unchanged.

- **def-graph** — new `scripts/flow/_stage_provenance.py` stamps the DEF's sha256 + run tag +
  X/Y schema version into each stage marker, so `run_graphs.sh` reuses features/labels only on a
  content match (P0-R8; mtimes never were identity). `build_graphs.py` builds into a staging
  generation and publishes only when every view exists, so a failed rebuild leaves the previous
  generation byte-identical (P0-R9). Every manifest now declares `graph_schema_version` +
  `generation_id`, and `verify_graph_dataset.py` rejects an unversioned generation with a rebuild
  hint (P0-N7). `signoff_gate` gained `report_binding`: a DRC/LVS report naming a different backend
  run now BLOCKS, while unattributed reports stay a caveat and single-run projects stay clean
  (P0-R7).
- **rtl-acquire** — expansion freezes a typed `compile_manifest` (top params, defines, frontend,
  include order, transitive header closure, `config_digest`); promotion reads that instead of
  re-parsing the mutable synth `config.mk`, and blocks on drift (P0-N2). The header closure is
  vendored into the promoted project, which no longer inherits external include dirs (P0-R5).
  `resolve_candidate_rtl` falls back to the corpus's own vendored `rtl/` by longest path tail —
  **708/708 local candidates now resolve** where 0 did — and EACCES became a structured failure
  instead of aborting an entire `--all` run (P1-N6).
- **signoff-loop** — a no-PPA ingest now derives run identity from the backend RUN tag + stage
  ledger digest instead of a constant, so distinct attempts stop overwriting each other (P1-R1;
  the with-ppa derivation is byte-identical, test-pinned). `build_diagnosis` lets a terminal-clean
  stage ledger veto a superseded intermediate timing message (P1-R3). Per the 2026-07-20 operator
  ruling, untraceable legacy A/B evidence is **quarantined forward only** — it can no longer drive
  a promotion, but nothing is demoted: re-judging all 114 real trial keys changed 0 statuses and
  left promoted at 25 (P0-R3).

Two deliberate, test-pinned contract changes: `promote_candidates` returns `rtl_files_unresolved`
rather than a generic `failed` for unreachable RTL, and an unversioned graph manifest now fails
`verify_graph_dataset.py`.

## 2026-07-18 — learning-loop module consolidation (signoff-loop knowledge/)

Merged the small single-purpose modules into their subsystem homes so each memory system is
ONE core module (knowledge/README.md "Module map" is the new orientation; every caller, test,
and living doc updated in the same change — old names survive only in dated narratives).
**No schema, no DB rows, and no behavior changed**: 927 signoff-loop + 80 rtl-acquire tests
green, honesty gates 5/5 green over the committed store, `check_db_integrity` verdict
unchanged (pre-existing J4 WARN only), `ab_runner.py reconcile-verdicts --dry-run` flips 0 of
397 stored trials.

- **journal system → `journal_db.py`**: absorbed `journal_action.py` (producer CLI — flow
  scripts now call `journal_db.py action|summarize|report`) and `summarize_log.py`
  (deterministic summarizer). The CLI now also honors `R2G_JOURNAL_DB` without an explicit
  `--db` (parity with every library caller).
- **knowledge read API → `knowledge_db.py`**: absorbed `query_knowledge.py`
  (`get_family_heuristics`/`get_closing_period`/`get_deterioration`/`list_families`).
- **A/B maintenance → `ab_runner.py`**: absorbed `reconcile_ab_verdicts.py` as
  `reconcile_verdicts()` + the `ab_runner.py reconcile-verdicts [--dry-run]` CLI.
- **read-only forensics → `observe.py`** (new): `health` (formerly `monitor_health.py`) +
  `trace` (formerly `trace_provenance.py`); firewall-test allowlist updated to match.
- **invariant-32 timestamp**: ONE canonical `knowledge_db.now_local()` replaces 14 duplicated
  local-offset stamp copies across both DBs' writers (drift risk eliminated); the firewall and
  local-timestamp gates still pass through each module's `_now` alias.
- Housecleaning sweep found **no dead scripts**: every `tools/` + `scripts/` entry is
  referenced by a living runbook, the four `_env.sh` copies stay byte-identical (md5
  `9fa599b7…`), and `auto_demote_on_regression` has its production caller in `learn()`.

## 2026-07-16 — close both 2026-07-16 external audits: 21 issues + 1 found in verification (all four skills)

Two external adversarial reports (`docs/superpowers/plans/2026-07-16-{agent-logic,full-pipeline}-issue-report.md`,
probed at cb50537) were audited against live code — **all 21 findings confirmed** — and fixed TDD.
Detail: failure-patterns **#50** (agent-logic, 9 issues) + **#51** (full-pipeline, 12 issues + the
verification-found #13). Committed `knowledge.sqlite`: one nullable column added
(`recipe_status.status_version`), **0 rows moved, 0 verdicts flipped** (verified old-vs-new evidence
counting identical across all 114 trial keys; honesty gates green before/after).

### signoff-loop
- **A/B evidence OWNERSHIP** (`_arms_owned`): decisive trials must cite THEIR OWN arms (role, subject,
  strategy tail, platform), not just existing runs; stamped-True provenance is re-derived at judge time.
- **Deterministic tie**: a tied decisive corpus re-queues as `candidate` (order-independent), never
  inheriting a transient promote/demote.
- **Causal isolation**: baseline-region (outside the fix auto-block) knob equality across arms; a
  divergence vetoes decisive verdicts both ways.
- **Global regression veto**: a target-symptom win that flips LVS/timing/ORFS/DRC good→bad (or loses a
  check A definitively ran) is vetoed; both arms' global vectors ride `metrics_json`.
- **Apply/judge lifecycle revalidation**: `--apply` re-reads the CURRENT lifecycle (rc=5; `--rank-first`
  = the arm-B bypass); `recipe_status.status_version` bumps on every transition and cancels trials whose
  recipe was withdrawn mid-flight.
- **Trial identity**: arm dirs carry a per-trial hash; the judge groups by full `ab_key` — two symptoms
  sharing a subject+strategy can no longer merge/overwrite each other's experiments.
- **Exact-domain demotion**: regression auto-demote counts only live-provenance events on the key's own
  platform + design_class.
- **Verified-effect apply**: rc=0 only when every declared edit LANDED (rc=4 `precondition_failed`/
  `no_effect`; literal `create_clock -period N` SDCs now rewritable; `applied_no_op` for recheck-only
  strategies).
- **Flow identity**: collision-proof `RUN_<ts>_<pid>_<rand>` backend dirs, per-workspace flock with the
  hard-rule message, `flow_variant` in run-meta.json, fix_signoff `--variant` + run-meta recovery
  forwarded to all six runner call sites; identity-bearing `.r2g_restaged` (a newer backend run now
  re-stages; the empty-marker forever-pin is gone).
- **Diagnosis**: PPL-0024 gets a first-class `io_pin_capacity_overflow` kind; utilization overflow is
  error-code-anchored (Yosys "100% utilization" info no longer matches); "No setup violations found" no
  longer reads as a timing violation.

### def-graph
- **DEF binding preserved end-to-end**: extractor re-gates pass `--def`, the gate fingerprint gains a
  content sha256, and the verifier fails an unbound embedded verdict (binding rode the manifest before
  but was overwritten to unknown on every first build).
- **Atomic regeneration**: gate-blocked `run_graphs.sh` exits 7 + stamps `blocked_unsigned` over a stale
  green manifest; stale variant/kind `.pt` files are deleted before the manifest commit.
- **Provenance beats an explicit platform arg** (#13, found verifying these fixes): `_provenance.sh` now
  corrects a contradicting CLI platform to the DEF's run-meta platform (`R2G_PLATFORM_FORCE=1` opt-out).

### rtl-acquire
- **Byte provenance**: `source_manifest` sha256s at expansion; promote refuses
  `rtl_bytes_changed_since_synth`.
- **License/revision fail-closed publish**: resolved commit + conservative license classification ride
  clone summary → design_meta → publish gate (`allowed_license_status`, `require_source_commit`).
- **rc + freshness**: a failed rerun can no longer be reconstructed as success from stale artifacts
  (synthesize checks rc + mtime; failed reruns quarantine prior artifacts; the index rebuilder trusts
  design_meta).
- **`reject` removed from the shipped publish policy** + loader validation of terminal actions.
- **Clock inference + gate**: `common/clock_infer.py` (top-body posedge/negedge inputs); sequential
  designs falling back to a virtual clock are `rejected_unconstrained_clock` unless overridden.
- **Containment**: safe tar/zip extraction; discovery skips paths resolving outside their repo root.
- **Closure honesty**: `bundle_incomplete` markers + `retry,missing_local_module` classification.
- **Quality schema honesty**: `cell_histogram` emitted; absent schema blocks assessment instead of
  scoring zeros.

### tools / housecleaning
- Removed dead one-off wrappers `run_two_designs.sh`, `run_full_sweep.sh`, `batch_run.sh` (superseded by
  batch_flow.sh/batch_orfs_only.sh; ghost comment references reworded).
- Suites after all fixes: signoff-loop **925 passed/1 skipped**, def-graph **421 passed/14 skipped**,
  rtl-acquire **80 passed**; `verify_graph_dataset --batch` green over all 7 built datasets (iir proven
  294/294 after the #13 red→green).

## 2026-07-16 — def-graph emits HeteroData by default (def-graph)

The five post-layout dataset views `{b..f}_graph.pt` are now torch_geometric **`HeteroData`** by
default, generalizing the external RTL2Graph `generate_hetero_bgraph.py` (b-graph only) to all five
views — including the folded `edge_attr`/`edge_y` families and the RC parasitic edge set. The verified
block-positional **homogeneous `Data` is still built first as the source of truth** (every
filter/sort/label-join happens there); the hetero graph is a **value-preserving re-view**
(`graph_lib.homo_to_hetero`, exact inverse `hetero_to_homo`).

### def-graph
- **Heterogeneous default** — per-type node stores (`gate`/`net`/`iopin`/`pin`; the redundant
  `node_type` col0 dropped, so `x` is width 9 and `y`/`y_raw` width 5) + `(src_type, relation, dst_type)`
  edge stores. The **relation is the folded entity** from the view's `edge_schema` (b physical edges →
  `connects`; c/d/e/f → `pin`/`net`/`gate`/…; RC → `rc_coupling`/`rc_resistance`). View **e** folds
  *both* gates and nets onto pin↔pin edges, so the folded entity is REQUIRED in the relation key
  (`(pin,gate,pin)` vs `(pin,net,pin)`).
- **`R2G_GRAPH_KIND`** (= `build_graphs.py --kind`) — `hetero` (default) / `homo` (legacy flat
  `x[N,10]`/`y[N,6]`) / `both` (hetero `{v}_graph.pt` + homo `{v}_graph_homo.pt`). The manifest records
  `graph_kind` + a per-variant per-type/per-relation `hetero` breakdown.
- **`netlist_graph.pt` stays homogeneous** — it is a pre-layout artifact shared with the `rtl-acquire`
  corpus supply line, whose contract is homogeneous.
- **Verifier is hetero-aware** — `tools/verify_graph_dataset.py` reconstructs the homogeneous `Data`
  **independently** (a second implementation of `hetero_to_homo`, so a conversion bug fails a homo check)
  and runs the full topology/feature/label/RC/signoff surface on it, then adds a `hetero.*` group (node
  types, per-type tensor widths, relations over present types, manifest-breakdown parity) and swaps the
  homo `[fwd,rev]` interleaving guard for a hetero-native per-store alignment + reverse-relation symmetry
  guard. Negative controls on a corrupted hetero label / `edge_attr` fail loudly.
- Validated on adder_tree sky130hs: verifier **294/294**, exact homo→hetero→homo round-trip on all five
  views, def-graph pytest **406 passed / 14 skipped**.

## 2026-07-14 — RTL2Graph_v3 reference alignment: raw-label twins + num_drivers no-fill + LEF pin geometry (def-graph)

Compared a fresh `RTL2Graph_v3` reference drop subsystem-by-subsystem against `def-graph`. The reference
("updated after debugging") is **behind** ours on correctness — it never absorbed our 2026-07 silent-value
fixes — so its four bugs (congestion vertical-demand transpose, wirelength/congestion RECT-patch not stripped,
timing STA↔ODB name not de-escaped, and the c/d/e/f `[all-fwd|all-rev]` edge-attr misalignment = our "bug #5")
were **reported, not ported** (`failure-patterns.md` #47). Three deliberate reference improvements were adopted
(user-approved: keep both raw + normalized labels). Validated end-to-end on cordic sky130hs: verifier
**212/212**, def-graph pytest **395 passed / 14 skipped**, OpenDB orientation oracle **5105/5105**.

### def-graph
- **Raw-label twins** — every label tensor gains a parallel raw twin (`y_raw` / `edge_y_raw` / `rc_edge_y_raw`)
  carrying the raw physical value (EDA-Schema/CircuitNet convention: demand/cap ratio, mV, path-delay ns, um,
  fF, Ohm) beside the normalized log/sqrt target, so a downstream trainer picks either convention without a
  regen. The raw columns already lived in the label CSVs; `graph_lib`/`build_graphs`/`attach_rc_labels` surface
  them, with a `y_raw_schema` on the tensor + manifest.
- **`num_drivers` no-fill** — `nodes_net.py` no longer fabricates `num_drivers=1` on a driver parse-miss (which
  also corrupted `num_sinks`); a genuinely undriven / unresolved net honestly reads 0. Verifier `>=1 on ALL
  nets` assert relaxed accordingly.
- **LEF pin-center geometry** — new `techlib.lef.macro_pin_geometry` + `apply_orient` place pins at their true
  orientation-aware in-cell centers, so `hpwl_um` / `pin_x/y_std_um` are real geometry (matters for macros);
  `run_features.sh` now exports `SC_LEF`/`ADDITIONAL_LEFS`; empty cell LEF ⇒ instance-origin fallback.

### Post code-review (xhigh) fixes
- **`apply_orient` FN/FS swap** — the initial port carried the reference's transposed FN/FS (FN returned MX,
  FS returned MY). FS is the alternating-row flip = **~half of all std cells** (cordic 2488/5105), so
  `hpwl_um`/`pin_x/y_std_um` were wrong for every net touching a flipped cell — and the verifier's
  `_v_apply_orient` + the unit test replicated the same swap, so the build verified green anyway. Fixed (swap
  FN↔FS) and **validated against OpenDB placed pin locations** (cordic FS=MX matched 2488/2488).
- **Timing raw `+inf`** — the raw twin read `Cell_Slack_ns`, which is the string `"INF"` off-path (→ `+inf`);
  switched to `Path_Delay_ns` (finite, clean `y[:,3]==log1p(y_raw[:,3])` identity). `Cell_Slack_ns` stays a
  CSV-only column.
- Verifier hardening: raw-tensor value checks (timing/wirelength/ground-cap `log1p` identities + SPEF-oracle
  raw ground/coupling), the raw edge twins added to the interleave (bug-#5) oracle, a `num_drivers==0` no-fill
  honesty check (covers 0-driver nets past the 200-net sample cap), `SC_LEF` whitespace-split + `CELL_LEFS`
  parity with the extractor, POLYGON `MASK` tolerance, and a `hasattr` guard against pre-raw-twin corpora.

## 2026-07-13 — MemoryStore & A/B evidence-chain audit: contract-drift + provenance fixes (#43–#46)

Acted on a 10-step read-only MemoryStore/A-B audit (report `docs/superpowers/plans/07-13-report.html`;
verdicts + fix map in `docs/superpowers/plans/2026-07-13-memorystore-audit.md`). Every claim re-verified
against the current tree (the report's `r2g-skills/shared/**`, `r2g-rtl2gds/**` paths are stale). 4 real code
bugs fixed (TDD); the state/operational findings (re-run pre-2026-07-10 A/B, inconclusive governance,
`journal.sqlite` fixture) are noted as follow-ups. Suites: signoff-loop **843 passed / 2 skipped**,
rtl-acquire **61 passed**, honesty **5/5**; store reprojected (heuristics gen 6036, `improved:46`, 250
symptom-split sessions).

### signoff-loop
- **MemoryStore contract unified (#43)** — `analyze_execution._derive_status` now delegates to the canonical
  `ingest_run._derive_orfs_status` (int/bool exit codes + `flow_scope`; the string-only copy classified every
  int-status run `partial`). `rank_proposals` reads the canonical `fix_recipes["orfs_stage"][stage]` (legacy
  `orfs` fallback) and `analyze()` surfaces `learned_stage_ranking` — the 91 stage recipes finally have a reader.
- **Trajectory honesty (#44)** — new `improved` outcome for a partial `win` (winner preserved, strictly below
  `resolved`); `fix_trajectories` PK grows `symptom_id` so a symptom-shifting session splits per symptom
  (`knowledge_db._migrate_drop_stale_fix_trajectories` drops the legacy-PK projection for recreation).
- **A/B + fix_event provenance (#45)** — `ab_trials` back-reference both arms' run-ids + stamp
  `provenance_complete`/`tool_versions`; `record_trial` warns on a decisive verdict without distinct run-ids.
  New `knowledge/tool_versions.py` (cached, fail-safe) finally writes the long-empty `tool_versions_json`.

### rtl-acquire
- **Dual-memory honesty (#46)** — `project_frontend_diagnosis --check` no longer reads an empty `synth_only`
  projection as convergence (`0==0`); reports COVERAGE, prints `COVERAGE EMPTY … UNPROVEN`, and adds
  `--require-nonempty` (empty ⇒ exit 2).

## 2026-07-13 — Codex debug-findings audit: `build_diagnosis` `kind:none` gap + git-pollution hygiene (#42)

Audited 5 instance-testing findings + 6 architectural learnings from an external reviewer
(grading in `docs/superpowers/plans/2026-07-13-codex-debug.md`). Only **1 of 5** Part-I
findings was a real (cosmetic) gap; the other 4 were phantom causes or already-shipped
features (#36/#38). Suites green: signoff-loop **833 passed / 2 skipped**, honesty **5/5**.

### signoff-loop
- **`build_diagnosis` reported `kind:none` for a backend stage abort/timeout** (`build_diagnosis.py`;
  #42). A stage SIGKILLed at `ORFS_TIMEOUT` (#40) leaves no `make` error line, so every text-log rule
  missed it and `main()` fell through to `kind:none` — even though `build_run_summary()` already knew
  `signoff.orfs_status='fail'`. `main()` now consults the ORFS stage ledger first: `_orfs_fallback_kind`
  emits `orfs_stage_failed` / `orfs_stage_incomplete` (naming the fail stage) with `issues:[]`
  (presentation-only ⇒ **no** duplicate `failure_event`; the learner already derived the `orfs-fail-<stage>`
  event independently from `stage_log`). Also echoes `antenna_nonconverged.json` into `run_summary`.
  The 4 other proposed rules were rejected as firing on non-existent conditions (see the plan doc).

### repo hygiene
- **`.gitignore`** now covers `tools/_*_resume_logs/` (~370 MB of campaign wave logs, same class as
  `design_cases/` — genuine untracked pollution). Added **`.gitattributes`** marking the tracked, churning
  `knowledge.sqlite` blob `binary` (cleaner diffs; cross-operator sharing stays on `knowledge_sync.py`).
  The reviewer's "gitignore the store" was rejected — it breaks the tracked shipped-store invariant (D14),
  a migration already tried and reverted 2026-06-23.

## 2026-07-12 — Codex robustness-suggestion audit: 5 latent bugs + per-metric/observability hardening (#38)

Audited 7 Codex robustness suggestions against the actual code (grading in
`docs/superpowers/plans/2026-7-12-codex-suggestion.md`). The 2026-07-10 sweep had
already shipped the big items; this pass closes **5 latent bugs** and 4 **partial**
gaps, each with tests + failure-patterns #38. Full suites green:
signoff-loop 818, def-graph 386, rtl-acquire 60.

### signoff-loop
- **Antenna non-convergence counter was cumulative, not consecutive** (`fix_signoff.sh`;
  #38a). `antenna_noimp` incremented but never reset on an improving antenna iteration, so
  a design converging via interleaved wins/no-ops (10→5→5→3→3) was falsely aborted at the
  2nd cumulative no-op. Now resets on each improving antenna iteration.
- **Diagnosis mislabeled route/LVS `ERROR` lines as synthesis errors** (`build_diagnosis.py`;
  #38b). `parse_synth_errors` got the full concatenated log; now scoped to the `synth.log`
  section (new `section_text`). Also **consolidated `run_summary`** (codex #7): stage
  durations + repair repetitions + DRC/LVS/route/timing status in `diagnosis.json`.
- **ORFS resume provenance** (codex #3). `run_orfs.sh` stamps per-stage `ts_start`/`ts_end`
  + output `artifact` into `stage_log.jsonl` (additive; contract preserved), tees the
  reuse/rerun decision to `flow.log` with its concrete `R2G_RERUN_REASON` (from
  `fix_signoff.sh`), and writes `resume_meta.json`.

### def-graph
- **Antenna is now its own gate dimension** (`signoff_gate.py` `_check_antenna`; codex #5) —
  clean/fail/nonconverged/not_covered/unknown, decoupled from routing-DRC so a
  routing-clean-but-antenna-dirty design is visible in `signoff_health` (a caveat, never a
  new blocker).
- **`_check_route` gates on the count, not the status string** (#38c): a foreign
  `status="clean"`+`violations>0` no longer reads clean; a genuine `unknown` no longer
  mislabels `dirty`.
- **Graph SKIP manifests carry the specific upstream reason** (`graph_skip_manifest.py`;
  codex #6) — antenna-nonconvergence marker / ORFS `orfs_fail_stage` / signoff blockers /
  newest `stage_log.jsonl` failing stage threaded into `graph_dataset.json`, not a bare
  "no 6_final.def".

### rtl-acquire
- **Promote manifest re-dumped after `--run`** (`promote_candidates.py`; #38d) — a failed
  immediate flow now records `promoted_flow_failed` on disk, not a stale `promoted`.
- **High-mem round guard scoped to runnable candidates** (`run_expansion_round.py`
  `runnable_high_mem_designs`; #38e) — a `resource_tier=high` row filtered out by
  `--priorities` no longer hard-blocks a round it was never in.
- **Low-priority deferral queue** (`expand_candidates.py`; codex #1) — risk-flagged /
  `resource_tier=high` candidates stable-sorted to the tail of the round (observable via a
  `risk_deferred` stage marker); `--no-defer-risky` opts out. Deeper static analysers
  (memory-bit estimate, dependency-completeness) remain a documented follow-up.

## 2026-07-11 — campaign driver single-instance guard end-anchors pgrep (#37)

### signoff-loop
- **The wave driver's single-instance guard no longer false-matches its own
  launching shell** (`tools/campaign_resume_waves.sh`; failure-patterns #37).
  The guard rejected a double-launch with an **un-anchored**
  `pgrep -f "campaign_resume_waves\.sh"`, which also matched the operator's
  launching shell — its `setsid bash tools/campaign_resume_waves.sh …` command
  line literally names the script. In the natural `… & sleep N; pgrep`
  confirm-it-came-up pattern the launcher outlives the check, so the guard saw a
  "rival" and refused to start, leaving a round dead-in-the-water after a reboot
  **while every DB honesty gate stayed green** (a driver that never starts is
  invisible to a store that only records runs that happened). Fix: END-ANCHOR the
  pattern (`campaign_resume_waves\.sh$`) so it matches only a process *exec'd* on
  the script, plus a `$PPID` exclude for the residual exact-match case; the robust
  per-ledger `flock` remains the primary guard underneath. A `R2G_GUARD_SELFTEST=1`
  hook runs the guard in isolation (report + exit before any wave work) so it is
  unit-testable. Tests: `signoff-loop/tests/test_campaign_driver_guard.py`
  reproduces the false-positive and proves a genuine second driver is still caught.
  **Lesson:** a `pgrep -f` liveness guard must match on the process's *exec
  identity* (anchored path), not on any command line that happens to *name* it.

## 2026-07-10 — robustness sweep across all four sub-skills

Six operator-reported robustness gaps, each closed with code + tests + a
failure-pattern entry (`signoff-loop/references/failure-patterns.md` #34–#36):

### rtl-acquire
- **Keyword screening is risk-marking, not rejection.** The RAM/hard-macro
  denylist no longer hard-rejects candidates on a raw whole-text substring hit
  (picorv32 was thrown away because the formal-only `RISCV_FORMAL_BLACKBOX_*`
  macro names contain "blackbox"). Tokenized, comment-stripped matching lives
  in `scripts/common/rtl_risk.py`; flags ride the candidate CSV `notes`
  (`risk_flags=…`); the synth attempt arbitrates, and the repair-side
  classifier excludes only on failure evidence (memory tokens only).
- **CWD-proof candidate paths.** `~`/`$VAR` expand; relative paths bind to the
  candidate CSV's directory, then the repo root — never the caller's CWD
  (`references/candidate_csv_schema.md` "Paths").
- **Retry mechanics.** Failed candidates always retried by default (unchanged);
  new `expand_candidates.py --force` re-runs recorded successes, and
  `discover_download_candidates.py --retry-excluded` re-emits candidates parked
  in `failed_candidates_exclude.csv`.
- **One-click promote** (`scripts/promote/promote_candidates.py`): synth-proven
  candidate (index `status==success`, optional publish gate) → ready-to-run
  signoff-loop full-flow project under `design_cases/` — vendored RTL, template
  config.mk carrying the proven synth knobs + floorplan directive (drops
  `R2G_FLOW_SCOPE=synth_only`), clock-port-detected SDC (virtual-clock
  fallback), `validate_config.py` as the readiness gate, optional `--run`.

### signoff-loop
- **Stage-scoped reflow instead of full rebuilds** (#35). `run_orfs.sh` now
  runs `make clean_<FROM_STAGE>` before a resume so a config edit is
  guaranteed to apply (ORFS's Makefile has no dependency on config.mk — a
  plain resume silently NO-OPed the edit) while earlier stages' artifacts are
  reused; `R2G_RESUME_NO_CLEAN=1` keeps the pure crash-resume. `fix_signoff.sh`
  resumes from each strategy's `rerun_from` by default (`--resume` is a no-op
  alias; `R2G_FIX_FULL_REFLOW=1` restores the old full rebuild).
- **Antenna repair non-convergence auto-exit** (#36). Two non-improving
  antenna strategies end the check with the terminal verdict
  `antenna_nonconverged` (ingested as `no_change` — negative evidence) and
  persist `reports/antenna_nonconverged.json`; later fix sessions auto-exclude
  the proven-futile strategies instead of re-burning the same diode+reroute
  reflows (the SHA-1/SHA-256 loop). `R2G_FIX_RETRY_NONCONVERGED=1` retries
  deliberately; the marker self-clears on CLEAN.

### def-graph
- **Automatic signoff gate before dataset generation** (#34). A `6_final.def`
  alone no longer builds a dataset: the shared `scripts/flow/signoff_gate.py`
  checks DRC ∈ {clean, clean_beol}, LVS ∈ {clean, skipped}, ORFS completion
  (`stage_log.jsonl`), and route/antenna residuals — fail-closed on missing
  reports. `run_graphs.sh` enforces; `run_labels.sh`/`run_features.sh` warn;
  `R2G_SIGNOFF_GATE=enforce|warn|off` overrides. The verdict is stamped into
  `graph_manifest.json` as `signoff_health`, and
  `tools/verify_graph_dataset.py`'s Group-C gate is now fail-closed (a dataset
  with neither signoff reports nor a recorded gate verdict FAILS instead of
  passing vacuously).

Tests: signoff-loop 806 passed / 1 skipped; def-graph 372 passed / 14 skipped
(torch venv); rtl-acquire 51 passed.
