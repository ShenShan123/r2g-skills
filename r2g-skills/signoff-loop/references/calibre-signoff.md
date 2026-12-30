# ASAP7: the conditional platform (Calibre signoff)

ASAP7 is supported **only on a host that has the Calibre apparatus**, and it turns on by itself
there. Everywhere else it is refused. This page is the contract: what is needed, how it is
configured, what runs, and what a verdict means.

## Why it is conditional

An ASAP7 pass means something only under the **official Calibre r1p7 DRC and LVS decks**. They are
licensed and encrypted. They are **never shipped with r2g**, and neither is a Calibre licence.
The open alternative cannot stand in:

- the community KLayout `asap7.lydrc` has an irreducible false-violation floor (it never reads
  clean, even on ORFS's own `gcd`; `failure-patterns.md` "ASAP7 residual-DRC-by-design");
- there is no open ASAP7 LVS deck at all.

So a host without Calibre can never produce an honest ASAP7 verdict. The platform is refused there
rather than left to burn hours and report `skipped`.

**Never copy the decks or a licence file into the repository**, into `design_cases/`, or into any
archive that leaves your site. r2g only ever reads the paths you configure.

## What ASAP7 needs, and how each item is configured

Every item is read from the environment: the caller's shell, `$R2G_ENV_FILE`, or
`references/env.local.sh` (see `env.local.sh.template`). There is no flag to switch ASAP7 on.

| Item | Configure | The probe checks |
|---|---|---|
| Calibre executable | `CALIBRE_EXE`, or `MGC_HOME` (`$MGC_HOME/bin/calibre`), or `calibre` on `PATH` | an executable file |
| Calibre licence, reachable | `MGLS_LICENSE_FILE`, or `SALT_LICENSE_SERVER`, or `LM_LICENSE_FILE` | `port@host`: a TCP connection succeeds. A licence file: readable, and any `SERVER` line in it connects |
| Official ASAP7 Calibre DRC deck | `ASAP7_CALIBRE_DRC_DECK` (or `ASAP7_PDK_DIR`, then `calibre/ruledirs/drc/drcRules_calibre_asap7.rul` under it) | the file exists and is not the ~400-byte placeholder README the public PDK ships |
| Official ASAP7 Calibre LVS deck | `ASAP7_CALIBRE_LVS_DECK` (or under `ASAP7_PDK_DIR`, `.../lvs/lvsRules_calibre_asap7.rul`) | same |
| OpenROAD for ASAP7 | nothing by default (the pinned `OPENROAD_EXE`); optionally `R2G_ASAP7_OPENROAD_EXE` | see "Pin access" below |
| KLayout | `KLAYOUT_CMD` (a normal install has it) | an executable |
| ORFS `asap7` platform | `ORFS_ROOT` (a normal install has it) | `flow/platforms/asap7/config.mk` |
| ASAP7 cell netlist for LVS | shipped: `assets/platforms/asap7/asap7sc7p5t_R_lvs_cells.cdl` (override: `ASAP7_LVS_CELL_CDL`) | the file exists |

Optional: `ASAP7_PDK_DIR` is also exported to the decks as `$pdk_path`.

The licence value is never printed or written by r2g: the probe reports only that the variable is
set and whether the licence is reachable; the persisted capability manifest records `<set>`.
"Reachable" is necessary, not sufficient. Whether a seat can be checked out is only known when
Calibre runs; a failed checkout is retried, then recorded as `skipped` (never clean).

## How to see the state

```bash
bash scripts/flow/check_env.sh --platform asap7      # exit 0 only when ASAP7 is ready
python3 scripts/flow/platform_capability.py --platform asap7 --summary
```

Ready:

```
asap7        STRICT-READY                 drc_deck=ok lvs=ok antenna=ok rcx=ok timing=ok
             ok   Calibre executable: /eda/calibre/.../bin/calibre
             ok   Calibre licence: MGLS_LICENSE_FILE set, licence reachable
             ...
```

Not ready (each missing item with how to configure it):

```
asap7        NOT AVAILABLE on this host — needs: Calibre executable, official ASAP7 Calibre DRC deck, ...
             MISS Calibre executable (not found) — set CALIBRE_EXE (or MGC_HOME), or put `calibre` on PATH
             ...
MISS strict capability: asap7 (target platform must be strict_signoff_ready — RMD-P0-03)
```

The one probe (`platform_capability.py`) is the single source of truth. `check_env.sh`,
`run_orfs.sh`, the agent's tools, `/api/platforms` and the web UI all ask it, so they cannot
disagree.

| | apparatus complete | any item missing |
|---|---|---|
| probe tier | `strict_signoff_ready` | `conditional_unavailable`, `supported: false` |
| `run_orfs.sh … asap7` | runs | refuses before any ORFS work, exit 65, names what is missing |
| `run_drc.sh` / `run_lvs.sh … asap7` | Calibre verdict | `skipped` (not a pass) |
| agent tools, `POST /api/jobs` | accepted | refused with the list (HTTP 400) |
| web UI platform picker | selectable | shown, disabled, with the list of what is missing |

`R2G_ALLOW_UNSUPPORTED_PLATFORM=1` lets a deliberate **flow** experiment through the `run_orfs.sh`
gate. It changes nothing else: the checkers still report `skipped`, the probe still reports
unavailable, the agent still refuses.

## What runs

### The flow: frozen apparatus

`run_orfs.sh` appends, once, to an ASAP7 project's `config.mk` whatever of the frozen baseline it
does not set itself (`# r2g-asap7-apparatus`), so the config stays the record of what ran:

```make
override export TECH_LEF = <assets>/asap7_tech_asym.lef        # VIA12 asymmetric M1 enclosure, M4 EOL keep-out
export SC_LEF  = <assets>/<pin-window cell LEF for the pin-access route>
export PDN_TCL = <assets>/pdn_m1m2m3.tcl                       # M1/M2 followpins + M3 straps
export VIA_IN_PIN_MIN_LAYER = M1
export VIA_IN_PIN_MAX_LAYER = M1
```

A repair recipe's or your own `TECH_LEF` / `SC_LEF` is left alone. `R2G_ASAP7_NO_APPARATUS=1` opts
out. ASAP7's libraries are in **ps**: write the SDC in ps (the agent does: its `period_ns` is true
ns and is scaled at the SDC).

### Pin access: two routes

Stock OpenROAD `26Q3-318-g6b9d7fb806` does not enforce via-in-pin in Y for access points within
three M1 widths of a cell's side boundary. With the edge pin-window cell LEF alone, a VIA12 landing
can then leave the pin, and the official deck reports `V0.M1.AUX.3` and `M1.S.6`.

| Route | OpenROAD | Cell LEF (`SC_LEF`) | When |
|---|---|---|---|
| `stock` (default) | the pinned stock `OPENROAD_EXE` | `asap7sc7p5t_R_side_safe_pin_window.lef` | `R2G_ASAP7_OPENROAD_EXE` is not set |
| `patched` | `R2G_ASAP7_OPENROAD_EXE`, used for ASAP7 only | `asap7sc7p5t_R_edge_pin_window.lef` | you declare a build with the pin-access fix |

- **`stock`** needs nothing beyond the repository and the pinned toolchain. The side-safe LEF
  (`assets/platforms/asap7/tools/side_safe_pins.py`) keeps, inside the side zone of every signal
  pin, only the points where a via landing stays on real pin metal even when the router skips the
  Y check; the rest of the metal stays as OBS. Cell GDS, deck and netlist are untouched.
- **`patched`** is the lab baseline the recorded recipe statistics were measured with. The fixed
  build prints the same version string as the stock one, so it **cannot be recognised from the
  binary**: `R2G_ASAP7_OPENROAD_EXE` is your declaration, and the probe says so ("declared by the
  operator"). When r2g's installer built it (`eda-install/scripts/setup/install_asap7.sh --patch
  FILE`, or `bootstrap.sh --with-asap7`), a sidecar next to the binary records that. A declared path
  that is not an executable fails closed. The patch itself is not shipped in this repository.
- The two are **not interchangeable**. The edge pin-window LEF on a stock OpenROAD is the
  known-bad combination; `run_orfs.sh` warns when a config asks for it.

The comparison behind this (same RTL, die and decks; stock vs. fixed build vs. side-safe LEF) is
in `docs/asap7_conditional_platform_20261125.md`.

### DRC — `run_calibre_drc.sh` (reached through `run_drc.sh`)

`scripts/flow/calibre_signoff.py drc`, the procedure the ASAP7 qualification accepted:

1. Layout = the frozen run's `6_final.gds` with its top cell renamed `TOPCELL` (the deck hard-codes
   the name and the file `test.gds`). KLayout does the rename; no geometry changes.
2. The unchanged official deck, **flat**, `DRC MAXIMUM RESULTS ALL`, the four metal offsets 0.
3. Two rule groups, one after the other: **A** = every rule check except `ACTIVE.AUX.3`
   (`DRC UNSELECT CHECK`), then **B** = `ACTIVE.AUX.3` alone (one encrypted operation that grows
   super-linearly with design size). A + B is the whole deck. B is not run when A already has
   results (`R2G_CALIBRE_DRC_KEEP_GOING=1` runs it anyway).

Verdict in `drc/drc_result.json` (`engine: "calibre"`), which `extract_drc.py` turns into
`reports/drc.json`:

| status | meaning |
|---|---|
| `clean` | A and B both complete, zero results, **and** 334 rule checks executed (`ASAP7_CALIBRE_DRC_RULECHECKS`): a deck that silently ran nothing cannot read clean |
| `violations` (`fail` in `reports/drc.json`) | per-rule counts from Calibre's own report in `categories` |
| `timeout` | a group ran out its budget. A clean with B unfinished is `timeout`, never clean |
| `failed` | Calibre gave no complete report, the rule-check count was wrong, or the layout changed during the check |
| `skipped` | apparatus missing (the `missing` list says what), or no licence seat after the retries |

### LVS — `run_calibre_lvs.sh` (reached through `run_lvs.sh`)

1. Layout = `6_final.gds` with the top-level pin labels copied to the LVS text datatype
   (metal datatype 2 → 251).
2. Source = OpenROAD `write_cdl -include_fillers` of `6_final.odb` against the transistor-level
   cell library, zero-device tap/filler instances omitted, `$` in net names renamed (Calibre's
   SPICE reader treats it as a comment), the cell library prepended.
3. The official deck, `-hier`, `LVS SPICE SLASH IS SPACE NO`,
   `LVS PROPERTY RESOLUTION MAXIMUM 65536`; tolerances unchanged.

Verdict in `lvs/calibre_lvs_result.json` → `reports/lvs.json`: `clean` only on Calibre's
`LVS completed. CORRECT.`; `fail` on `INCORRECT`; `timeout` / `error` when there is no verdict;
`skipped` when the apparatus is missing.

The cell library `asap7sc7p5t_R_lvs_cells.cdl` is derived from the open ASAP7 7.5-track library
(BSD 3-Clause; provenance in `assets/platforms/asap7/README.md`).

### RCX

OpenRCX with the ORFS platform's `rcx_patterns.rules`, as on every other platform. Calibre xACT is
not used and not qualified.

### The fix loop

`fix_signoff.sh` re-checks through the same two scripts, so every repair is graded by Calibre.
`diagnose_signoff_fix.py` offers the ASAP7 recipes from the rule families in the **current**
Calibre result (`assets/platforms/asap7/README.md`). `asap7_v1_obs_bloat` picks the recipe LEF that
matches the pin-access route (side-safe route: the plain side-safe obsbloat10 LEF, never the XOR-patched one).
Added 2026-12-16 as A/B-gated candidates: `asap7_m1_xor_pinwin` (M1.S.2), `asap7_gate_gap_close`
(GATE.S.3, with um_skip, padding 0), and on the LVS side `lvs_keep_port_buffers` (Calibre INCORRECT with fewer
layout than source ports: output ports merged after `remove_buffers`). A port-count mismatch with MORE layout
ports -- e.g. `CLK`/`clk`, which Calibre compares case-insensitively -- has no flow recipe.

### Datasets

`def-graph` builds from an ASAP7 run like any other: its signoff gate reads `reports/drc.json` /
`reports/lvs.json`, which here are the Calibre verdicts. The dataset's `*_ns` columns and `freq_Hz`
are true ns/Hz although the libraries are in ps (`techlib.profile.time_unit_ns`).

## Knobs

| Variable | Default | Meaning |
|---|---|---|
| `CALIBRE_DRC_TIMEOUT` | `DRC_TIMEOUT`, else 21600 | seconds per DRC rule group |
| `CALIBRE_LVS_TIMEOUT` | `LVS_TIMEOUT`, else 21600 | seconds for LVS |
| `CALIBRE_LVS_TURBO` | 4 | `-turbo` threads for LVS |
| `R2G_CALIBRE_MAX_JOBS` | unset | Set the same positive integer on each participating worker to limit concurrent DRC and LVS jobs. An unset, blank or zero value leaves scheduling to the caller. |
| `R2G_CALIBRE_LOCK_DIR` | `$TMPDIR/r2g_calibre_seats_<uid>` | Optional shared directory for the limit. Uncapped jobs bypass the lock. Calibre still checks out licences in both modes. |
| `R2G_CALIBRE_LICENCE_RETRIES` / `R2G_CALIBRE_LICENCE_WAIT_S` | 5 / 120 | retries after a failed licence checkout, and the wait between them |
| `R2G_CALIBRE_DRC_KEEP_GOING` | unset | run `ACTIVE.AUX.3` even when group A has results |
| `CALIBRE_TOP_CELL` | `DESIGN_NAME` | layout top cell |
| `ASAP7_CALIBRE_DRC_RULECHECKS` | 334 | rule checks a complete r1p7 run executes |

Runtime: small designs sign in seconds. `ACTIVE.AUX.3` dominates large ones (minutes at a few
thousand cells, hours beyond tens of thousands); a design that does not finish it reads `timeout`.

## Getting the decks

Request them at <https://asap.asu.edu/download/> (licence agreement, manual approval). Keep the
`calibre/` directory outside the repository and point `ASAP7_CALIBRE_DRC_DECK` /
`ASAP7_CALIBRE_LVS_DECK` at the two `.rul` files. The decks were released for Calibre 2017.4;
the 203 validation ran them under 2025.1 (`docs/asap7_conditional_platform_20261125.md`). If your
Calibre cannot load them, DRC reads `failed` — it is never papered over.

## Tests

`tests/test_asap7_conditional.py`: the probe (ready, each missing item alone, fail-closed cases,
the licence value never printed), `check_env.sh` output, the Calibre runner's honesty rules against
stub tools, the extractors, and the dispatch from `run_drc.sh` / `run_lvs.sh`.
`tests/test_asap7_recipes.py`: recipe eligibility and the digests of the shipped assets. The real
Calibre runs are recorded in `docs/asap7_conditional_platform_20261125.md`.
