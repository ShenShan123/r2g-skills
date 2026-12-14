#!/usr/bin/env python3
"""derive_vt_variant.py VT SRC_LEF SRC_CDL OUT_LEF OUT_CDL

Derive the LVT or SLVT twin of the shipped RVT side-safe cell LEF and RVT LVS cell netlist.

ASAP7's three 7.5-track VT libraries share one layout per cell: the masters differ only in the cell-name
suffix (_R / _L / _SL) and in the threshold-implant layers. Neither the abstract LEF (no implant geometry)
nor the transistor netlist (topology, L/W/nfin unchanged) carries anything else, so the twin is
the RVT file with
  * every `_ASAP7_75t_R` master name -> `_ASAP7_75t_<VT>`,
  * (LEF only) the implant OBS layers RVTN/RVTP -> LVTN/LVTP or SLVTN/SLVTP (all defined in the tech LEF), and
  * (netlist only) the device models nmos_rvt/pmos_rvt -> nmos_<vt>/pmos_<vt>.
The script refuses when a substitution count does not match the number of masters/devices, so a
changed source cannot silently produce a partial twin. Output is deterministic (byte-identical on
re-run).

Status: derived, not upstream. The official Calibre LVS verdict on a multi-VT layout (the deck
extracts nmos_lvt/nmos_slvt from the LVTN/SLVTN implant layers) is the only validation; until that
has been recorded, the multi-VT timing recipe that uses these files stays A/B-gated
(diagnose_signoff_fix.py, `asap7_vt_swap_lvt`).
"""
import re
import sys

TAG = {"L": "lvt", "SL": "slvt"}


def main(argv):
    if len(argv) != 6 or argv[1] not in TAG:
        sys.exit(__doc__)
    vt, src_lef, src_cdl, out_lef, out_cdl = argv[1:]
    lef = open(src_lef).read()
    n_macro = len(re.findall(r"^MACRO \S+_ASAP7_75t_R\s*$", lef, re.M))
    lef2, n = re.subn(r"_ASAP7_75t_R\b", f"_ASAP7_75t_{vt}", lef)
    if n_macro == 0 or n != 3 * n_macro:          # MACRO <name> / FOREIGN <name> / END <name>
        sys.exit(f"LEF: {n} renames for {n_macro} macros (expected 3 per macro)")
    n_imp = len(re.findall(r"\bLAYER RVT[NP] ;", lef2))
    lef2, k = re.subn(r"\bLAYER RVT([NP]) ;", lambda x: f"LAYER {vt}VT{x.group(1)} ;", lef2)
    if k != n_imp or re.search(r"\bRVT[NP]\b", lef2):
        sys.exit(f"LEF: {k} implant-layer renames for {n_imp} RVTN/RVTP shapes")
    cdl = open(src_cdl).read()
    n_sub = len(re.findall(r"^\.SUBCKT \S+_ASAP7_75t_R ", cdl, re.M))
    n_dev = len(re.findall(r"\b[np]mos_rvt\b", cdl))
    cdl2, n = re.subn(r"_ASAP7_75t_R\b", f"_ASAP7_75t_{vt}", cdl)
    if (n_sub == 0 or re.search(r"_ASAP7_75t_R\b", cdl2)
            or len(re.findall(rf"^\.SUBCKT \S+_ASAP7_75t_{vt} ", cdl2, re.M)) != n_sub):
        sys.exit(f"CDL: {n} renames did not rename all {n_sub} subcircuits")
    cdl2, m = re.subn(r"\b([np])mos_rvt\b", lambda x: f"{x.group(1)}mos_{TAG[vt]}", cdl2)
    if m != n_dev or re.search(r"\b[np]mos_rvt\b", cdl2):
        sys.exit(f"CDL: {m} model renames for {n_dev} devices")
    note = (f"* {vt}VT twin DERIVED from the RVT netlist below by derive_vt_variant.py: master suffix _R -> _{vt},\n"
            f"* device models [np]mos_rvt -> [np]mos_{TAG[vt]}; topology, L, W and nfin unchanged.\n")
    open(out_lef, "w").write(lef2)
    open(out_cdl, "w").write(note + cdl2)
    print(f"{vt}: {n_macro} LEF macros, {n_sub} subcircuits, {m} devices")


if __name__ == "__main__":
    main(sys.argv)
