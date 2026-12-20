# KLayout batch script: give a hard macro's sub-cells names no other macro uses.
#
#   klayout -zz -r macro_gds_unique.py -rd gds=<macro.gds> -rd cell=<master> -rd out_gds=<path>
#
# ORFS builds the final GDS by reading every macro GDS into ONE layout, one file
# after another (util/def2stream.py). KLayout merges a cell it reads under a name
# that is already there into that cell. The sky130 platform SRAMs are four
# OpenRAM outputs whose sub-cells share names -- 43 of the 160 cells of the
# 44x64 and 80x64 are named alike (bank, bitcell_array_0, control_logic_rw, ...)
# with DIFFERENT contents -- so a design with two SRAM sizes got each macro's
# bank drawn on top of the other's: 1.97 million DRC markers and 77,000 places
# where design metal lay on macro metal, on a layout whose LVS (macros compared
# by their pins) was clean.
#
# Here every cell below the master is renamed <master>__<name>. The master keeps
# its name (the DEF instantiates it), no shape changes, and a second run gives
# the same file. Prints one JSON line.
# (references/failure-patterns.md "Hard macros with a real layout", item 8.)
import json

import pya

res = {"cell": cell, "out": "", "renamed": 0}  # noqa: F821  (-rd variables)
lay = pya.Layout()
lay.read(gds)  # noqa: F821
top = lay.cell(cell)  # noqa: F821
if top is None:
    res["reason"] = "master not found in the GDS"
    print(json.dumps(res))
    raise SystemExit(0)
keep = {top.cell_index()} | set(top.called_cells())
for c in list(lay.each_cell()):            # anything not under the master is not the macro's
    if c.cell_index() not in keep and not c._destroyed():
        c.prune_cell()
prefix = cell + "__"  # noqa: F821
for idx in top.called_cells():
    c = lay.cell(idx)
    if not c.name.startswith(prefix):
        c.name = prefix + c.name
        res["renamed"] += 1
lay.write(out_gds)  # noqa: F821
res["out"] = out_gds  # noqa: F821
print(json.dumps(res))
