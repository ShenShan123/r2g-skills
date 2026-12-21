# ASAP7 apparatus and repair recipes

ASAP7 is a conditional platform: it is on only where the host has Calibre, a licence and the official decks
(`references/calibre-signoff.md`). It is graded only by the official Calibre r1p7 DRC/LVS decks. They are licensed
and encrypted, so they are not shipped here. Everything in this folder is derived from the open ASAP7 7.5-track RVT library and technology LEFs
(BSD-3-Clause, `ASAP7` from Arizona State University), plus scripts written for this repository.

## Frozen baseline apparatus (every ASAP7 flow uses these)

| File | sha256 (prefix) | What it is |
|---|---|---|
| `asap7_tech_asym.lef` | `c1cc22f0895272b4` | Technology LEF with VIA12 asymmetric M1 enclosure (5 nm / 2 nm) and the M4 end-of-line keep-out at database precision |
| `asap7sc7p5t_R_edge_pin_window.lef` | `f26bfe2b12d36dc3` | Cell LEF with M1 access windows narrowed at side-edge pins; the remaining metal is kept as OBS (the M1 pin+OBS union matches the cell GDS for all 212 cells) |
| `pdn_m1m2m3.tcl` | `6b65d4a7978f4e83` | PDN: M1/M2 followpins plus grid-aligned M3 straps |

Two more files are part of the apparatus (added 2026-11-25, when ASAP7 became a conditional platform):

| File | sha256 (prefix) | What it is |
|---|---|---|
| `asap7sc7p5t_R_side_safe_pin_window.lef` | `0a8f0f1e39717ffe` | The cell LEF for the **stock** OpenROAD: the edge pin-window LEF with the side zone of every signal pin reduced to the points where a VIA12 landing stays on real pin metal (`tools/side_safe_pins.py`; 141 pins in 117 cells; the removed pin metal stays as OBS) |
| `asap7sc7p5t_R_lvs_cells.cdl` | `022309a875c9abd3` | Transistor-level netlist of the 212 RVT cells, the LVS source library: the published xACT-extracted netlist of the open library (`The-OpenROAD-Project/asap7sc7p5t_28`, commit `e5bd25da`, `CDL/xAct3D_extracted/asap7sc7p5t_28_R.sp`) with parasitic R/C removed and `DFFASRHQNx1`'s `RESETn`/`SETn` ports spelled `RESETN`/`SETN` as in the LEF and liberty. Every MOS, bulk pin, model and L/W/nfin is unchanged. BSD 3-Clause (header in the file) |

## Multi-VT twins (2026-12-08, used only by the A/B-gated `asap7_vt_swap_lvt` timing recipe)

| File | sha256 (prefix) | What it is |
|---|---|---|
| `asap7sc7p5t_L_side_safe_pin_window.lef` | `f835f8220bf11cd2` | LVT twin of the side-safe RVT cell LEF |
| `asap7sc7p5t_SL_side_safe_pin_window.lef` | `5604620ffdf0922a` | SLVT twin (not offered by any recipe; kept for experiments) |
| `asap7sc7p5t_L_lvs_cells.cdl` | `c4027f1112b84f9d` | LVT twin of the RVT LVS cell netlist |
| `asap7sc7p5t_SL_lvs_cells.cdl` | `205df67cea711981` | SLVT twin |

All four are derived, not upstream: `tools/derive_vt_variant.py` renames the master suffix (`_R` -> `_L`/`_SL`),
the LEF implant OBS layers (`RVTN/RVTP` -> `LVTN/LVTP`/`SLVTN/SLVTP`, all defined in the tech LEF) and the netlist
device models (`[np]mos_rvt` -> `[np]mos_lvt`/`[np]mos_slvt`). Topology, L, W and nfin are unchanged. The script
refuses a partial rename and is byte-reproducible:

```bash
python3 tools/derive_vt_variant.py L asap7sc7p5t_R_side_safe_pin_window.lef asap7sc7p5t_R_lvs_cells.cdl \
        asap7sc7p5t_L_side_safe_pin_window.lef asap7sc7p5t_L_lvs_cells.cdl
```

The LEF macro and pin sets match ORFS's own LVT LEF. `calibre_signoff.write_source` gives `write_cdl` every VT's
port order, and adds a VT netlist to the LVS source only when the layout places that VT. An RVT-only design's
`source.cdl` is byte-identical to before (checked on a real layout, 2026-12-08). **No Calibre DRC/LVS verdict on a
multi-VT layout has been recorded yet.** Until one has, the recipe stays A/B-gated.

## Pin access: which cell LEF goes with which OpenROAD

Stock OpenROAD `26Q3-318-g6b9d7fb806` does not enforce via-in-pin in Y for access points within three
M1 widths (54 nm) of a cell side. With the edge pin-window LEF alone, the official deck then reports
`V0.M1.AUX.3` / `M1.S.6` (7 of 7 designs measured). Two ways out, selected automatically:

| Pin-access route | OpenROAD | `SC_LEF` | V1 recipe LEF |
|---|---|---|---|
| `stock` (default) | the pinned stock build | `asap7sc7p5t_R_side_safe_pin_window.lef` | `recipes/asap7sc7p5t_R_side_safe_obsbloat10.lef` |
| `patched` (`R2G_ASAP7_OPENROAD_EXE` declared) | a build with the pin-access fix (Y enclosure enforced at side boundaries when via-in-pin is requested) | `asap7sc7p5t_R_edge_pin_window.lef` | `recipes/asap7sc7p5t_R_pin_window_obsbloat10.lef` |

The fixed binary is not shipped, and neither is its patch
(`experiments/asap7_qualification_20261116/reference_diagnosis/strict_via_in_pin.patch`, local).
The recorded evidence in the recipe table below was measured on the `patched` route. The comparison
of the two routes is in `docs/asap7_conditional_platform_20261125.md`.

Regenerating the side-safe LEFs (byte-identical to the shipped ones):

```bash
klayout -b -rd LEF_IN=asap7sc7p5t_R_edge_pin_window.lef -rd LEF_OUT=asap7sc7p5t_R_side_safe_pin_window.lef \
        -rd REPORT=side_safe_report.json -r tools/side_safe_pins.py
klayout -b -rd LEF_IN=recipes/asap7sc7p5t_R_pin_window_obsbloat10.lef \
        -rd LEF_OUT=recipes/asap7sc7p5t_R_side_safe_obsbloat10.lef -rd REPORT=r.json -r tools/side_safe_pins.py
```

## Repair recipes (`recipes/`)

These are router-input changes only. The GDS, rule deck and netlist are never touched. The fix loop offers each
recipe only when its rule family is present in the **current** Calibre DRC result (see
`scripts/reports/diagnose_signoff_fix.py`, `_asap7_drc_strategies`).

| Recipe id | Eligible when | Edit | sha256 | Evidence (recorded repair arms, 2026-11-17..19) |
|---|---|---|---|---|
| `asap7_upper_metal_skip` | only M5–M7 rules remain (no GATE) | `TECH_LEF` = `asap7_tech_um_skip.lef`: M5 SPACING 24→25 nm, M6/M7 32→33 nm (incl. spacing tables), so adjacent tracks are never both used. This fixes Mx.S.4/S.5 min-PRL/tip-to-tip rules the router LEF cannot express. | `b85075d3d0911598` | `um_skip_all`: 131 of 145 upper-metal-only designs clean; 14 DRC incomplete |
| `asap7_gate_pad1_um` | any GATE.* rule, padding < 1 | `CELL_PAD_IN_SITES_DETAIL_PLACEMENT=1` + the `um_skip` tech LEF | — | `combo_pad1_um`: 89 of 283 mixed designs clean (the rest mostly V1.S.1 or GATE.S.3 left); `gate_pad1`: GATE.S.3 = a lone FILLERxp5 in a one-site gap (50 of 54 markers) |
| `asap7_v1_obs_bloat` | any V1.* rule | `SC_LEF` = `asap7sc7p5t_R_pin_window_obsbloat10.lef` (on the `stock` pin-access route: its side-safe twin `asap7sc7p5t_R_side_safe_obsbloat10.lef`, `8db4e11f17064503`): the V1/M2 shapes 5 cells carry in GDS but not LEF are added as OBS (`tools/complete_obs.py`), and those V1 OBS are grown by 10 nm (`tools/bloat_v1_obs.py`) | `246c07f581b82297` | `v1_obsbloat10`: 97 of 107 clean, 9 DRC incomplete |
| `asap7_gate_pad2` | GATE.* remains after padding 1 | `CELL_PAD_IN_SITES_DETAIL_PLACEMENT=2` | — | `gate_pad2_um`: 12 of 64 clean |

Refuted and not offered:
- `v1_s27`: V1 spacing 27 nm creates V1.M2.EN.2.
- `gate_noxp5`: dropping FILLERxp5 breaks fill (DPL-0002).
- `gate_pad1nos`: `-disallow_one_site_gaps` has no effect, because CTS/GRT legalisation recreates the gaps.
- `v1_obsfull`: OBS completion without bloat cleared only 5 of 107.
- `lvs_feedthru_stack`: port-feedthrough buffers left LVS INCORRECT.

### Added 2026-12-16 (A/B-gated candidates: offered, but live only after winning trials)

Developed on the tight-clock batch's dev set (`experiments/asap7_batch_20261214/recipes_dev`): screen designs outside the
evaluation cohort and its repository families. Stock OpenROAD 26Q3, side-safe cell LEF, period 0.75 × P0, Calibre r1p7
signed. An unchanged-flow control re-run showed zero run-to-run difference, so every delta below is the recipe's.

| Recipe id | Eligible when | Edit | Evidence |
|---|---|---|---|
| `asap7_m1_xor_pinwin` | M1.S.2 on a side-safe layout | `SC_LEF` = `recipes/asap7sc7p5t_R_side_safe_obsbloat10_xorpw.lef` (`841c51f6ab6047f8`): obsbloat10 + XOR2x1 pin A bar end (y < 0.072) moved to OBS. Cause: a VIA12 on that bar end, 45 nm from the VSS rail. Offered ONLY by this gated candidate: the promoted V1 recipe keeps the plain side-safe obsbloat10 LEF (`8db4e11f17064503`), so the XOR edit cannot reach a live run or this candidate's control arm through V1 | THIS file: only in the combined `d_stack_drc` arm (with um_skip + gap_close; see the gap-close row) -- not standalone evidence. The standalone `d_m1_xor_pinwin` arm used an XOR-only LEF that is not shipped (`368d3e1a1591042b`): M1.S.2 cleared on 6/6, DRC+LVS clean 2/6, C01129 total DRC 4 → 6 |
| `asap7_gate_gap_close` | GATE.* on a side-safe layout, padding 0, no POST_GLOBAL_ROUTE hook | `POST_GLOBAL_ROUTE_TCL` = `orfs_hooks/gap_close.tcl` (`R2G_GAP_MODE=even`) + the `um_skip` tech LEF. FILLERxp5 is the only odd-width fill cell, so the hook makes every gap even: one abutting chain per odd gap shifts by one site, the DPL blocked-layer rule is respected, `check_placement` is enforced, and the moved cells are rerouted incrementally | panel G (20): GATE.S.3 43 → 20, clean 0 → 14. Stacked with um_skip and the xorpw LEF on 58 designs: clean 0 → 51, DRC 2052 → 21 |
| `lvs_keep_port_buffers` (LVS) | Calibre INCORRECT, "Different numbers of ports", layout ports < source ports | `PRE_GLOBAL_PLACE_TCL` = `orfs_hooks/keep_port_bufs.tcl`: buffers that drive an OUTPUT port, where two or more of them share one input net, are marked doNotTouch before `remove_buffers` | C03877: 379 vs 418 ports → CORRECT. The other 10 designs on the panel (input→output feedthroughs) were unchanged |
| `cts_hold_buffer_cap` (engineer_loop **fixed recovery rule**, CTS abort RSZ-0060) | CTS stops at "Max buffer count reached" | `orfs_hooks/hb_hold.tcl` as PRE_CTS/PRE_GLOBAL_ROUTE: the setup pass is unchanged; the hold pass may use HB1-4xp67 (banned by the platform's `*xp*` dont-use) at `-max_buffer_percent 50` | 9 of 10 designs that failed every other hold arm completed. Buffer cap 50 alone: 5/10; hold margin −50 ps: 6/10. Residual hold is reported |
| `cts_no_ndr` (engineer_loop **fixed recovery rule**, CTS abort ODB-0445) | CTS crash ODB-0445, no CTS_* knob set | `CTS_ARGS` = stock args + `-apply_ndr none` | 3/3 completed |

The two CTS rows are **fixed recovery rules** for direct backend aborts. The planner parks them as
`fixed_recovery_rule` if they enter the A/B queue. Recovery requires ASAP7 in the design configuration, the ledger
and the failed run’s metadata. The loop checks literal assignments with GNU Make and respects user settings.
Conditional branches, included files, ambiguous expansions or conflicting inherited settings cause it to leave
the configuration unchanged. It verifies the new values after the edit and restores the original file on a mismatch.

Each invocation reports its RUN_TAG before recording stage results. An unambiguous passing CTS row in the retry
counts as `cleared`. Another CTS abort counts as `no_change`. Missing or contradictory evidence and failures before
CTS count as `inconclusive`. After a hold pass, including a failed one, `hb_hold.tcl` restores the configured
`DONT_USE_CELLS` patterns and Liberty restrictions. A runtime `unset_dont_use` from an earlier hook is invisible
to this reconstruction, so that cell may be banned again.

Refuted on 2026-12-16:
- `gap_close` without um_skip: GATE.S.3 halves, but M5/M6 spacing rises on 6/20 designs.
- `gap_close` at padding 2: GATE.S.3 62 → 59, and 7/20 flows broke.
- `t_swap_arith` (`OPENROAD_HIERARCHICAL=1`): median TNS −15%.
- `t_margin10`: no gain.

Not repairable by a flow recipe: input/output ports whose names differ only in case (Calibre compares names
case-insensitively; e.g. `CLK`/`clk`). Escalate.

`tie_pad_candidate.tcl` is a **candidate**, not offered yet. It pads only `TIELOx1`/`TIEHIx1`. Residual GATE.S.3 poly
columns pass through a TIELO edge 7.6× more often than other columns. It is being validated as the `tie_pad2` arm,
together with `tie_sep4` (`TIE_SEPARATION=4`).

## Regenerating `obsbloat10`

```bash
klayout -b -rd GDS=asap7sc7p5t_28_R_220121a.gds -rd LEF_IN=asap7sc7p5t_R_edge_pin_window.lef \
        -rd LEF_OUT=obsfull.lef -rd REPORT=obsfull_report.json -r tools/complete_obs.py
python3 tools/bloat_v1_obs.py obsfull.lef asap7sc7p5t_R_pin_window_obsbloat10.lef 0.010 \
        FAx1_ASAP7_75t_R,NAND3x2_ASAP7_75t_R,NOR3x2_ASAP7_75t_R,XNOR2x1_ASAP7_75t_R,XOR2x1_ASAP7_75t_R
```

`complete_obs.py` patches exactly these 5 cells (its origin check passes for all of them), and they are the only
macros that differ from the base pin-window LEF.

The record of every run behind the evidence column is `experiments/bare_agent/asap7/RECIPE_DEVELOPMENT_LOG.md`
(local).
