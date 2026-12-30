# ASAP7 as a conditional platform — implementation and validation record (2026-11-25)

**ASAP7 now switches on by itself on a host that has Calibre, a reachable Calibre licence and the
official ASAP7 r1p7 DRC and LVS decks, and is refused everywhere else with the list of what is
missing.** On host 203, with the real Calibre and the official decks, the three bundled examples went
RTL → GDS → Calibre DRC clean → Calibre LVS CORRECT → RCX using only the skill scripts, and the agent
ran the same designs from `POST /api/jobs` to a verified dataset. Nothing licensed was added to the
repository. Nothing was committed or pushed.

Two things differ from the brief and need a decision from the owner; both are in "Open items":
the OpenROAD patch was **not** added to the repository (the session's permission system refused it),
and ASAP7 **does not need it** any more: a cell LEF change gives the stock OpenROAD the same result.

## 1. What decides whether ASAP7 is on

One probe, `r2g-skills/signoff-loop/scripts/flow/platform_capability.py`. `check_env.sh`,
`run_orfs.sh`, the agent's tools, `/api/platforms`, the CLI and the web UI all ask it.

| Item | How it is configured | What the probe checks |
|---|---|---|
| Calibre executable | `CALIBRE_EXE`, or `MGC_HOME`, or `calibre` on `PATH` | an executable file |
| Calibre licence | `MGLS_LICENSE_FILE` (or `SALT_LICENSE_SERVER` / `LM_LICENSE_FILE`) | `port@host`: a TCP connection succeeds; a licence file: readable, and its `SERVER` line connects |
| Official ASAP7 Calibre DRC deck | `ASAP7_CALIBRE_DRC_DECK` | the file exists and is not the ~400-byte placeholder the public PDK ships |
| Official ASAP7 Calibre LVS deck | `ASAP7_CALIBRE_LVS_DECK` | same |
| OpenROAD for ASAP7 | nothing (the pinned `OPENROAD_EXE`); optional `R2G_ASAP7_OPENROAD_EXE` | an executable. A declared `R2G_ASAP7_OPENROAD_EXE` that is not executable fails closed |
| KLayout, ORFS `asap7` platform, LVS cell netlist | a normal install has them; the netlist is shipped | present |

All of it comes from the environment (`$R2G_ENV_FILE`, `references/env.local.sh`, or the shell). There
is no flag. All present → tier `strict_signoff_ready`. Any missing → tier `conditional_unavailable`,
and nothing is claimed for the platform. The licence value is never printed or stored: output says
"`MGLS_LICENSE_FILE` set, licence reachable"; the persisted manifest records `<set>`.

`R2G_ALLOW_UNSUPPORTED_PLATFORM=1` still lets a deliberate flow experiment past `run_orfs.sh`. It does
not change signoff: without Calibre every ASAP7 check reads `skipped`.

## 2. What was built

**Signoff (signoff-loop).**
- `scripts/flow/calibre_signoff.py` (new): the lab's Calibre DRC + LVS procedure, ported. DRC: the
  unchanged official deck, flat, all results, as two rule groups (everything but `ACTIVE.AUX.3`, then
  `ACTIVE.AUX.3`). LVS: layout with pin labels copied to the LVS text layer, source from OpenROAD
  `write_cdl` against the transistor-level cell library, the official deck.
- `run_calibre_drc.sh` (rewritten), `run_calibre_lvs.sh` (new). `run_drc.sh` and `run_lvs.sh` hand every
  `asap7` call to them, so `tools/run_signoff.sh`, `fix_signoff.sh` and the agent are graded by Calibre
  with no other change.
- `extract_drc.py`, `extract_lvs.py`: read the Calibre verdicts. An ASAP7 project without a Calibre
  verdict is never clean, whatever an open-deck artifact in `drc/` says.
- Honesty rules: DRC `clean` needs both rule groups complete, zero results and 334 rule checks executed;
  LVS `clean` only on `LVS completed. CORRECT.`; missing apparatus or no licence seat → `skipped`;
  budget expiry → `timeout`; a layout that changed during the check → `failed`.
- The original runner limited Calibre to one job at a time. As of Round 35 the caller controls
  concurrency by default. Set `R2G_CALIBRE_MAX_JOBS` to a positive integer for a shared local limit.
  Failed licence checkouts are retried in both modes.
- The old scaffold `extract_calibre_drc.py` and its test are removed (superseded).

**Flow.** `run_orfs.sh` replaces the fixed refusal with the probe (exit 65 names the missing items),
appends the frozen ASAP7 apparatus to a config that does not set it, and uses
`R2G_ASAP7_OPENROAD_EXE` for ASAP7 only when it is declared.

**Fix loop.** The four ASAP7 recipes run through `fix_signoff.sh` and are re-graded by Calibre. Running
them for the first time exposed three defects in them, all fixed (section 6).

**Datasets (def-graph).** ASAP7 datasets build and verify. One silent-value defect was found and
fixed: ASAP7's libraries are in ps, so `Path_Delay_ns` / `Cell_Slack_ns` / the timing label were 1000×
too large and `freq_Hz` 1000× too small (section 7).

**Agent and web UI.** `asap7` is a known platform with its frozen sizing rules (SDC written in ps).
`/api/platforms` lists every platform with `available`, `missing`, `conditional`. `start_job`,
`start_batch`, `flow_params`, `check_environment`, `POST /api/jobs` and `GET /api/params` refuse an
unavailable platform with the same list (HTTP 400). New CLI command `r2g platforms`. The picker shows
ASAP7 disabled with the missing items, in Chinese and English
(`docs/asap7_conditional_platform_20261125_ui_zh.png`, `…_ui_en.png`, taken on 208 where ASAP7 is
unavailable).

**Installer (eda-install).** `bootstrap.sh --with-asap7` and `scripts/setup/install_asap7.sh` (opt-in,
and optional even for ASAP7): build an OpenROAD with the pin-access fix from a patch file the operator
supplies. The default install and its plan are unchanged. Regenerating `env.local.sh` keeps the
operator's ASAP7 pins; a licence in the ambient shell is never written to a file.

**Docs.** `README.md`, `README.zh-CN.md` (support-table row + note), `CLAUDE.md`,
`signoff-loop/SKILL.md` (text + matrix), `references/calibre-signoff.md` (rewritten: the contract),
`references/signoff-contract.md` (asap7 section), `references/failure-patterns.md` (the conditional
tier, pin access, the recipe defects, dataset defect #73), `assets/platforms/asap7/README.md`,
`env.local.sh.template`, `CHANGELOG.md`, the agent's system prompt.

## 3. The OpenROAD patch: not needed, and not published

**Result: the stock OpenROAD works when the cell LEF is the new side-safe one. That is now the
default; the patched build is an optional alternative.**

All runs below: host 203, same RTL, die and period per design, frozen ASAP7 apparatus, graded by
Calibre 2025.1 with the official r1p7 decks. Cells = post-synthesis count.

| design | cells | stock OpenROAD + edge LEF | same, placement density 0.35 | patched OpenROAD + edge LEF | **stock OpenROAD + side-safe LEF** |
|---|---:|---|---|---|---|
| counter8 | 91 | 8 (M1.S.6 6, V0.M1.AUX.3 2) | 1 (V0.M1.AUX.3 1) | clean | clean |
| alu8 | 378 | 12 (M1.S.6 4, V0.M1.AUX.3 8) | 19 (M1.S.6 12, V0.M1.AUX.3 7) | clean | clean |
| uart_tx | 233 | 14 (M1.S.6 8, V0.M1.AUX.3 6) | 17 (M1.S.6 8, V0.M1.AUX.3 9) | clean | clean |
| lcd_timing | 355 | 24 (M1.S.6 6, V0.M1.AUX.3 18) | 28 (M1.S.6 14, V0.M1.AUX.3 14) | clean | clean |
| sie | 1134 | 29 (M1.S.6 26, V0.M1.AUX.3 3) | 26 (M1.S.6 24, V0.M1.AUX.3 2) | clean | clean |
| async_fifo | 3084 | 158 (V0.M1.AUX.3 158) | – | clean | clean |
| md5 | 8456 | 64 (M1.S.6 44, M5.S.4 1, M5.S.5 4, V0.M1.AUX.3 13, V1.S.1 2) | – | 2 (M5.S.5 1, V1.S.1 1) | clean |
| C00311__axi | 1578 | – | – | 3 (GATE.S.3 3) | 2 (GATE.S.3 2) |
| C00550__branch | 496 | – | – | 3 (GATE.S.3 1, M5.S.5 2) | 1 (GATE.S.3 1) |
| C00885__IO | 388 | – | – | 4 (GATE.S.3 3, M5.S.5 1) | 1 (M5.S.5 1) |
| C01225__main | 502 | – | – | clean | clean |
| C01581__amultp2 | 4867 | – | – | 10 (GATE.S.3 1, V1.S.1 9) | 11 (GATE.S.3 1, V1.S.1 10) |
| C01939__ram | 6435 | – | – | 7 (GATE.S.3 4, M5.S.5 2, M6.S.5 1) | 5 (GATE.S.3 5) |
| C02230__cp | 411 | – | – | clean | clean |
| C02573__serv | 8103 | – | – | 1 (M6.S.5 1) | 2 (M6.S.5 1, M7.S.5 1) |
| C02883__prim | 1463 | – | – | clean | clean |
| C03267__wishbone | 868 | – | – | clean | clean |
| C03612__CPU | 5853 | – | – | 2 (M5.S.5 2) | 5 (M5.S.5 3, V1.S.1 2) |

(`C…` = designs of the lab's certified corpus at their frozen-spec die and period. `–` = not run.)

- **Stock OpenROAD + the edge pin-window LEF (the lab apparatus without the patch): 7 of 7 designs
  dirty**, always `V0.M1.AUX.3` and/or `M1.S.6`. The qualification's low placement density did not
  help (5 of 5 still dirty).
- **Patched OpenROAD + edge LEF: 10 of 18 clean**, no pin-access rule anywhere.
- **Stock OpenROAD + side-safe LEF: 11 of 18 clean**, no pin-access rule anywhere.
- The designs that are not clean carry `GATE.S.3`, `M5`–`M7`, `V1.S.1` on both routes: the families the
  repair recipes exist for. Counts move by a few either way (the routing differs).
- All 48 flows completed and all 48 LVS runs read CORRECT.

Why it works: stock pin access skips the Y enclosure check for access points within three M1 widths
(54 nm) of a cell side, so a VIA12 landing may leave the pin there. The patch re-enables the check.
The side-safe LEF (`assets/platforms/asap7/asap7sc7p5t_R_side_safe_pin_window.lef`, generated by
`tools/side_safe_pins.py`) removes the opportunity instead: inside the side zone (72 nm from either
cell side) a signal pin keeps only the points where a landing stays on real pin metal (the metal
eroded 14 nm in Y); what is removed stays in the LEF as OBS. 141 pins in 117 of 212 cells change; no
pin disappears; cell GDS, deck and netlist are untouched. The file evaluated on 203 and the file in
the repository are byte-identical (sha256 `0a8f0f1e…`).

**What a user gets.**
- With nothing but the repository, the pinned toolchain and their own Calibre + decks: the `stock`
  route. No modified tool.
- With `R2G_ASAP7_OPENROAD_EXE` set: the `patched` route (that OpenROAD for ASAP7 only, edge LEF). The
  fixed build prints the same version string as the stock one (`26Q3-318-g6b9d7fb806`, confirmed on
  203), so it cannot be detected from the binary: the variable is a declaration, and `check_env.sh` says
  "declared by the operator; not verifiable from the binary". The two LEFs are not interchangeable;
  `run_orfs.sh` warns when a config asks for the edge LEF on a stock OpenROAD.

**Limits of this evidence.** 18 designs, 91 to 8,456 cells, one run each. The patched route was
qualified on the 1,249-design corpus; the stock route was not. The recorded recipe statistics were
measured on the patched route.

**The patch file was not added to the repository.** The updated instruction allowed publishing it, but
the session's permission system refused the copy (an approval relayed by another agent is not the
owner's approval). I did not work around that. `install_asap7.sh` therefore takes the patch as an
argument (`--patch FILE` or `R2G_ASAP7_OPENROAD_PATCH`). Its incremental mode (recompile one file,
relink into a new binary, shared sources and objects untouched) compiles the one patched file out of
tree into a private copy of `libdrt_lib.a` and relinks (~15 min on 4 cores, ~0.4 GB); `--full` builds a
patched copy of the whole source tree (1–2 h, ~15 GB) and runs only when asked for. Either way the
result is pinned as `R2G_ASAP7_OPENROAD_EXE` and never replaces the OpenROAD the other platforms use.

## 4. Real results on 203 — skill scripts only

Environment file with the Calibre variables (the licence line is sourced from the lab file, never
copied), then `run_orfs.sh` and `tools/run_signoff.sh`. Default (`stock`) route, final code.

| run | cells | flow s | DRC | DRC wall s (A / B) | LVS | LVS wall s | RCX |
|---|---:|---:|---|---|---|---:|---|
| counter8 | 91 | 58 | clean | 3.8 (1.6 / 0.7) | clean (CORRECT) | 7.4 | complete |
| alu8 | 378 | 64 | clean | 4.3 (1.8 / 0.8) | clean (CORRECT) | 16.4 | complete |
| uart_tx | 233 | 62 | clean | 46.1 (43.9 / 0.9) | clean (CORRECT) | 7.4 | complete |

Every DRC verdict: 334 rule checks executed, zero results. Every LVS: `LVS completed. CORRECT.`
Wall time per design, flow + DRC + LVS + RCX + report extraction: 71 s, 87 s, 117 s.

`check_env.sh --platform asap7` on that environment (exit 0):

```
asap7        STRICT-READY                 drc_deck=ok lvs=ok antenna=ok rcx=ok timing=ok
             ok   Calibre executable: /data/yangao/eda/calibre/2025.1_16.10/aok_cal_2025.1_16.10/bin/calibre
             ok   Calibre licence: MGLS_LICENSE_FILE set, licence reachable
             ok   official ASAP7 Calibre DRC deck: …/calibre/ruledirs/drc/drcRules_calibre_asap7.rul
             ok   official ASAP7 Calibre LVS deck: …/calibre/ruledirs/lvs/lvsRules_calibre_asap7.rul
             ok   OpenROAD for ASAP7: /home/yangao/r2g_toolchain/bin/openroad  [stock OpenROAD + side-safe cell LEF]
             ok   KLayout (prepares the layout for Calibre): …/klayout
             ok   ORFS asap7 platform: /data/yangao/orfs203/flow/platforms/asap7
             ok   ASAP7 cell netlist for LVS: …/assets/platforms/asap7/asap7sc7p5t_R_lvs_cells.cdl
```

Larger designs, for scale (`ACTIVE.AUX.3` is the second number in the DRC column):

| run | cells | flow s | DRC | DRC wall s (A / B) | LVS | LVS wall s | RCX |
|---|---:|---:|---|---|---|---:|---|
| sie (stock route) | 1134 | 103 | clean | 11.7 (4.0 / 5.8) | clean (CORRECT) | 17.7 | complete |
| async_fifo (stock route) | 3084 | 135 | clean | 48.5 (9.5 / 37.1) | clean (CORRECT) | 7.6 | complete |
| md5 (stock route) | 8456 | 363 | clean | 688.0 (42.1 / 644.0) | clean (CORRECT) | 10.0 | complete |
| C02883 prim_shifter_64bit (stock route) | 1463 | 86 | clean | 8.6 (3.9 / 3.3) | clean (CORRECT) | 7.5 | complete |
| async_fifo (patched route) | 3084 | 124 | clean | 47.4 (8.9 / 37.0) | clean (CORRECT) | 8.5 | complete |

`ACTIVE.AUX.3` took 644 s at 8,456 cells. It is run only when the other 333 rule checks are clean.

## 5. Negative control — the same commands with the Calibre variables unset

`check_env.sh --platform asap7` (exit 1):

```
asap7        NOT AVAILABLE on this host — needs: Calibre executable, Calibre licence, official ASAP7 Calibre DRC deck, official ASAP7 Calibre LVS deck
             MISS Calibre executable (not found) — set CALIBRE_EXE (or MGC_HOME), or put `calibre` on PATH
             MISS Calibre licence (no licence variable set) — set MGLS_LICENSE_FILE (or SALT_LICENSE_SERVER / LM_LICENSE_FILE) to a reachable licence server (port@host) or a readable licence file
             MISS official ASAP7 Calibre DRC deck (not configured) — set ASAP7_CALIBRE_DRC_DECK to drcRules_calibre_asap7.rul (request it from https://asap.asu.edu; never copy it into the repository)
             MISS official ASAP7 Calibre LVS deck (not configured) — set ASAP7_CALIBRE_LVS_DECK to lvsRules_calibre_asap7.rul
             ok   OpenROAD for ASAP7: /home/yangao/r2g_toolchain/bin/openroad  [stock OpenROAD + side-safe cell LEF]
             ok   KLayout (prepares the layout for Calibre): …
             ok   ORFS asap7 platform: /data/yangao/orfs203/flow/platforms/asap7
             ok   ASAP7 cell netlist for LVS: …
nangate45    STRICT-READY                 drc_deck=ok lvs=ok antenna=ok rcx=ok timing=ok
sky130hd     STRICT-READY                 drc_deck=ok lvs=ok antenna=ok rcx=ok timing=ok
sky130hs     STRICT-READY                 drc_deck=ok lvs=ok antenna=ok rcx=ok timing=ok
MISS strict capability: asap7 (target platform must be strict_signoff_ready — RMD-P0-03)
```

`run_orfs.sh <project> asap7` (exit 65, the project's `config.mk` untouched):

```
ERROR: platform 'asap7' is NOT AVAILABLE on this host: needs: Calibre executable, Calibre licence, official ASAP7 Calibre DRC deck, official ASAP7 Calibre LVS deck
       'asap7' is a conditional platform: it is enabled automatically once every
       item is configured (references/calibre-signoff.md). See what is missing with:
         bash …/signoff-loop/scripts/flow/check_env.sh --platform asap7
```

`run_drc.sh` / `run_lvs.sh` on a finished ASAP7 layout (exit 0, not a pass):

```
Calibre DRC: skipped (asap7_calibre_apparatus_missing: calibre_exe, calibre_licence, drc_deck)
Calibre LVS: skipped (asap7_calibre_apparatus_missing: calibre_exe, calibre_licence, lvs_deck)
reports/drc.json: {'status': 'skipped', 'reason': 'asap7_calibre_apparatus_missing: calibre_exe, calibre_licence, drc_deck', 'total_violations': None}
reports/lvs.json: {'status': 'skipped', 'reason': 'asap7_calibre_apparatus_missing: calibre_exe, calibre_licence, lvs_deck'}
```

Agent instance started with the same Calibre-less environment (127.0.0.1:8791):
`/api/platforms` returned all four platforms; `nangate45`, `sky130hd`, `gf180` with `available: true,
missing: []`; `asap7` with `available: false` and the four missing items (key, English and Chinese
label, how to configure). `POST /api/jobs` on `asap7` and `GET /api/params?platform=asap7` → HTTP 400:

```
{"detail":"平台 asap7 在本机不可用，缺少：Calibre 可执行文件、Calibre 许可证、官方 ASAP7 Calibre DRC 规则文件、官方 ASAP7 Calibre LVS 规则文件 (platform asap7 is not available on this host; needs: Calibre executable, Calibre licence, official ASAP7 Calibre DRC deck, official ASAP7 Calibre LVS deck)"}
```

`GET /api/params?platform=nangate45` on the same instance → 200. `r2g platforms` (the CLI) prints the
same thing: the three platforms as `可用 (available)`, `asap7` as `不可用 (not available)` with each
missing item in both languages and how to configure it. The instance was stopped afterwards.

## 6. Fix loop on real violations

`fix_signoff.sh <project> asap7 --check drc`, every repair re-graded by Calibre. Default route.

@@FIX@@

The first runs exposed three defects in the recipes committed earlier today. None could have been seen
before, because ASAP7 was refused and the recipes had never run through `fix_signoff.sh`:

1. **`TECH_LEF` edits were ignored by make.** The platform config assigns `TECH_LEF` with a plain `=`
   after the design config, so a recipe's `export TECH_LEF = …um_skip.lef` did nothing. Fixed: both
   `TECH_LEF` recipes declare `override_keys`.
2. **A LEF swap resumed from floorplan does not reach the layout.** ORFS bakes the LEFs into
   `1_synth.odb`. `asap7_v1_obs_bloat` reflowed against the old cell LEF and was recorded as
   `11 → 11 no_improvement`. `asap7_upper_metal_skip` produced a Calibre-clean layout (1 → 0, 334 rule
   checks) and was rolled back as `orfs_regression:complete->partial`, because make had regenerated
   `1_synth.odb` behind the stage ledger. Fixed: the three LEF-swapping recipes re-run from synth.
3. **The V1 recipe LEF belongs to the patched route.** On the stock route it would trade `V1.S.1` for
   pin-access violations. Fixed: a side-safe twin (`recipes/asap7sc7p5t_R_side_safe_obsbloat10.lef`)
   that the recipe picks when the design is on the stock route.

## 7. Datasets on ASAP7

- Graph dataset, skill scripts (`run_graphs.sh` on a dual-clean ASAP7 run): status `ok`,
  `dataset_tier: strict_clean`, signoff gate `pass` reading the Calibre reports, verifier 297 of 297.
- **Defect found and fixed** (failure-patterns #73): before the fix that same design read
  `Path_Delay_ns` up to 223.57 for a 300 ps clock and `freq_Hz` 3.3 MHz, with every check green (the
  verifier compared against the SDC in the same wrong unit). After: `Path_Delay_ns` ≤ 0.2236,
  `freq_Hz` 3,333,333,333. The verifier now reads `time_unit` from the raw liberty and has a unit check
  on `freq_Hz`. Platforms with ns libraries are untouched.
- Through the agent: see section 8.
- Not reviewed for ASAP7: the four-stage dataset (`run_stage_dataset.sh`).

## 8. Through the agent and web UI on 203

A separate instance: own `R2G_HOME` under `/data/yangao/r2g_asap7_platform_20261125/ui_state`,
127.0.0.1:8791, started with the ASAP7 environment, stopped afterwards. The instance on port 8770 was
not touched.

`GET /api/platforms`: `nangate45`, `sky130hd`, `gf180`, `asap7` — all `available: true, missing: []`.

| Job (`POST /api/jobs`) | Designs | Result | Per design | Wall |
|---|---|---|---|---:|
| `asap7`, output `graph` | counter8, alu8, uart_tx | **done, 3 of 3 passed**, dataset packaged | DRC clean, LVS clean (Calibre), dataset verifier 297 of 297 | 285 s |
| `asap7`, output `image` | counter8 | **done, 1 of 1 passed** | DRC clean, LVS clean, image verifier 19 of 19 | 105 s |

Sizing came from the ASAP7 frozen spec: counter8 91 cells → 14 µm die, 0.3 ns (written as 300 ps);
alu8 378 cells and uart_tx 233 cells → 14 µm, 0.5 ns. Two designs ran at a time (4 cores each); Calibre
ran one process at a time.

**One failed attempt, and what it was.** The first `graph` job reached DRC clean and LVS clean on all
three designs and then failed dataset verification with "0/0 checks": the verifier had been started
under the system `python3`, which has no pandas. Cause: my environment file `.`-included its tool list,
and the agent looked for `R2G_GRAPH_PYTHON` by reading the file's text. Not ASAP7-specific (the two
regression jobs of that first round failed the same way). Fixed in `agent/r2g_agent/pipeline.py`
(`graph_python()` now also asks the shell) with a test; the table above is the re-run on the fixed code.

## 9. Regression — the other platforms

Through the same agent instance and the same code, after the ASAP7 jobs:

| Job | Result | Signoff | Dataset verifier | Wall |
|---|---|---|---|---:|
| counter8 on `nangate45`, `graph` | done, passed | DRC clean (KLayout), LVS clean (KLayout) | 297 of 297 | 105 s |
| counter8 on `sky130hd`, `graph` | done, passed | DRC clean (KLayout), LVS clean (Netgen) | 297 of 297 | ran alongside |

`check_env.sh` reads the same as before for the other platforms (`nangate45`, `sky130hd`, `sky130hs`
STRICT-READY on 203 and 208). They never run the ASAP7 code paths: the Calibre hand-over is behind
`PLATFORM == asap7`, the probe returns the same result for them with or without the ASAP7 variables
(tested), and they keep their own `OPENROAD_EXE`. `/api/platforms` returns them as before plus the
three new fields.

Unit and integration suites on 208, final code:

| Suite | Result |
|---|---|
| `agent/tests` | 330 passed (was 298; 32 new) |
| `r2g-skills/signoff-loop/tests` | 1,714 passed, 1 failed: `test_knowledge_sync::test_committed_bundle_in_sync_with_db`, the known 208 failure (run without `PYTHONHOME`, so the known observer failure does not occur) |
| `r2g-skills/def-graph/tests` | 615 passed, 57 skipped; `test_verify_comprehensive.py` re-run after the last verifier edit: 25 passed |
| `r2g-skills/eda-install/tests` | 74 passed, 5 skipped |

New tests: `signoff-loop/tests/test_asap7_conditional.py` (probe ready; each missing item alone;
fail-closed cases; licence never printed; `check_env.sh` output; the Calibre runner against stub tools;
extractors; dispatch), additions to `test_asap7_recipes.py`, `test_platform_capability.py`,
`test_run_orfs_missing_inputs.py`, `test_support_matrix_matches_probe.py`;
`agent/tests/test_asap7_platform.py` (real probe with and without the apparatus; API, tools, CLI;
SDC in ps); `eda-install/tests/test_asap7_optional.py`; def-graph time-unit tests with negative
controls.

The four `_env.sh` copies are untouched and byte-identical (md5 `e86cde3d…`). The frozen LEFs that
`test_asap7_recipes.py` pins are unmodified.

## 10. What works on ASAP7, and what does not

| | State |
|---|---|
| Flow RTL → GDS | Works on both pin-access routes; 48 of 48 flows completed (91–8,456 cells) |
| DRC | Calibre, official deck, complete. Wall time: seconds for small designs; `ACTIVE.AUX.3` 644 s at 8.4k cells and super-linear beyond. A design that does not finish it reads `timeout`, never clean |
| LVS | Calibre, official deck. 48 of 48 CORRECT; 6–16 s typical |
| RCX | OpenRCX with the platform rules (`complete` on every run). Calibre xACT is not used |
| Fix loop | Runs, graded by Calibre. See section 6 for what cleared and what did not |
| Graph dataset | Works; verified |
| Image dataset | Works through the agent (section 8) |
| Four-stage dataset, Fmax search, `engineer_loop` A/B on ASAP7 | Not exercised |
| Agent / web UI | Listed everywhere; selectable only where the probe passes |
| Timing numbers in reports | `ppa.json`, `timing_check.json` and the UI show ASAP7 slack in the library's **ps** (e.g. `setup_wns 57.65`), under field names that elsewhere mean ns. Dataset labels are corrected; these reports are not |

## 11. Open items

1. **The patch file.** Not in the repository (see section 3). If the owner wants the `patched` route
   documented with its patch, the file is `experiments/asap7_qualification_20261116/reference_diagnosis/strict_via_in_pin.patch`;
   it would go to `r2g-skills/signoff-loop/assets/platforms/asap7/openroad/`. ASAP7 does not need it.
2. **Stock route at corpus scale.** Validated on 18 designs. Running the frozen ASAP7 dev set on the
   stock route would put it on the same footing as the patched one.
3. **New files `git` ignored by default.** `*.lef` is in `.gitignore`. I added exceptions for
   `assets/platforms/asap7/*.lef` and `recipes/*.lef`, so the two new LEFs now show as untracked. They
   must be committed, or ASAP7 breaks on a fresh clone.
4. **Timing units in reports** (section 10, last row).
5. **Licence probe.** It tests reachability, not that a seat is free. A failed checkout is retried
   (5 × 120 s) and then read as `skipped`.
6. **Calibre concurrency.** The qualification above used one process at a time. The lab runner used three.
7. **Removed.** `scripts/extract/extract_calibre_drc.py` and `tests/test_extract_calibre_drc.py`.
8. **Not ingested.** The skill-level validation runs were not ingested into the repository's
   `knowledge.sqlite` (the copy on 203 is a scratch checkout). The agent instance ingested its jobs into
   its own store.

## 12. Files changed (working tree, nothing committed)

```
 M .gitignore
 M CHANGELOG.md
 M CLAUDE.md
 M README.md
 M README.zh-CN.md
 M agent/r2g_agent/cli.py
 M agent/r2g_agent/pipeline.py
 M agent/r2g_agent/platforms.py
 M agent/r2g_agent/project.py
 M agent/r2g_agent/prompts/system.md
 M agent/r2g_agent/server.py
 M agent/r2g_agent/tools.py
 D agent/r2g_agent/web/dist/assets/index-DQyaXWof.js
 D agent/r2g_agent/web/dist/assets/index-DuhVLkTY.css
 M agent/r2g_agent/web/dist/index.html
 M agent/tests/test_project.py
 M r2g-skills/def-graph/scripts/extract/features/metadata.py
 M r2g-skills/def-graph/scripts/extract/labels/extract_timing.tcl
 M r2g-skills/def-graph/scripts/extract/techlib/profile.py
 M r2g-skills/def-graph/scripts/flow/run_labels.sh
 M r2g-skills/def-graph/tests/test_techlib_profile.py
 M r2g-skills/def-graph/tests/test_verify_comprehensive.py
 M r2g-skills/eda-install/bootstrap.sh
 M r2g-skills/eda-install/scripts/setup/write_env_local.sh
 M r2g-skills/signoff-loop/SKILL.md
 M r2g-skills/signoff-loop/assets/platforms/asap7/README.md
 M r2g-skills/signoff-loop/references/calibre-signoff.md
 M r2g-skills/signoff-loop/references/env.local.sh.template
 M r2g-skills/signoff-loop/references/failure-patterns.md
 M r2g-skills/signoff-loop/references/signoff-contract.md
 M r2g-skills/signoff-loop/references/spec-template.md
 D r2g-skills/signoff-loop/scripts/extract/extract_calibre_drc.py
 M r2g-skills/signoff-loop/scripts/extract/extract_drc.py
 M r2g-skills/signoff-loop/scripts/extract/extract_lvs.py
 M r2g-skills/signoff-loop/scripts/flow/platform_capability.py
 M r2g-skills/signoff-loop/scripts/flow/run_calibre_drc.sh
 M r2g-skills/signoff-loop/scripts/flow/run_drc.sh
 M r2g-skills/signoff-loop/scripts/flow/run_lvs.sh
 M r2g-skills/signoff-loop/scripts/flow/run_orfs.sh
 M r2g-skills/signoff-loop/scripts/reports/diagnose_signoff_fix.py
 M r2g-skills/signoff-loop/tests/test_asap7_recipes.py
 D r2g-skills/signoff-loop/tests/test_extract_calibre_drc.py
 M r2g-skills/signoff-loop/tests/test_platform_capability.py
 M r2g-skills/signoff-loop/tests/test_run_orfs_missing_inputs.py
 M r2g-skills/signoff-loop/tests/test_support_matrix_matches_probe.py
 M tools/build_pending_ledger.py
 M tools/claude-commands/r2g-debug.md
 M tools/setup_rtl_designs.py
 M tools/verify_graph_dataset.py
 M webui/src/lib/api.ts
 M webui/src/lib/i18n-en.ts
 M webui/src/pages/Home.tsx
?? agent/r2g_agent/web/dist/assets/index-BApQkWyZ.js
?? agent/r2g_agent/web/dist/assets/index-HqUyYtYI.css
?? agent/tests/test_asap7_platform.py
?? docs/asap7_conditional_platform_20261125.md
?? docs/asap7_conditional_platform_20261125_ui_en.png
?? docs/asap7_conditional_platform_20261125_ui_zh.png
?? r2g-skills/eda-install/scripts/setup/install_asap7.sh
?? r2g-skills/eda-install/tests/test_asap7_optional.py
?? r2g-skills/signoff-loop/assets/platforms/asap7/asap7sc7p5t_R_lvs_cells.cdl
?? r2g-skills/signoff-loop/assets/platforms/asap7/asap7sc7p5t_R_side_safe_pin_window.lef
?? r2g-skills/signoff-loop/assets/platforms/asap7/recipes/asap7sc7p5t_R_side_safe_obsbloat10.lef
?? r2g-skills/signoff-loop/assets/platforms/asap7/tools/side_safe_pins.py
?? r2g-skills/signoff-loop/scripts/flow/calibre_signoff.py
?? r2g-skills/signoff-loop/scripts/flow/run_calibre_lvs.sh
?? r2g-skills/signoff-loop/tests/test_asap7_conditional.py
```

`M` modified, `D` deleted, `??` new. The untracked user documents in the repository root are untouched.

## 13. Where the evidence is

Host 203, `/data/yangao/r2g_asap7_platform_20261125/` (3 GB): `runs/` (every project, with the Calibre
reports under `backend/RUN_*/{drc,lvs}/calibre/`), `logs/summary.jsonl` (one line per run), `final/`
(the outputs quoted here), `ui_state/` (the agent instance). The directory contains no deck and no
licence file; the environment files source the lab's licence file by path.
