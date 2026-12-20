# KLayout batch script (run with: klayout -zz -r macro_only_gds.py -rd in_gds=... -rd out_gds=...
#   -rd masters=name1,name2 [-rd top=name]).
#
# Writes the layout that is left when everything the DESIGN owns is removed: the
# same top cell holding only the hard-macro instances, each exactly where the
# design placed it. Running the DRC deck on it shows what the macros report
# standing alone, which run_drc.sh subtracts from the design's own run
# (references/failure-patterns.md "Hard-macro designs"; signoff-contract.md
# "Hard macros").
import pya

ly = pya.Layout()
ly.read(in_gds)  # noqa: F821  (-rd variable)
want = {m for m in masters.split(",") if m}  # noqa: F821
try:
    top_cell = ly.cell(top)  # noqa: F821
except NameError:
    top_cell = None
if top_cell is None:
    tops = ly.top_cells()
    top_cell = max(tops, key=lambda c: c.bbox().area()) if tops else None
if top_cell is None:
    raise SystemExit("macro_only_gds: no top cell in %s" % in_gds)  # noqa: F821

kept = 0
for layer in ly.layer_indexes():
    top_cell.shapes(layer).clear()
for inst in list(top_cell.each_inst()):
    if inst.cell.name in want:
        kept += inst.na * inst.nb if inst.is_regular_array() else 1
    else:
        inst.delete()
for other in ly.top_cells():
    if other.cell_index() != top_cell.cell_index():
        other.prune_cell()
# cells that only the removed instances referenced
changed = True
while changed:
    changed = False
    for c in ly.top_cells():
        if c.cell_index() != top_cell.cell_index():
            c.prune_cell()
            changed = True
print("macro_only_gds: top=%s macro_instances=%d cells=%d" % (top_cell.name, kept, ly.cells()))
if kept:
    ly.write(out_gds)  # noqa: F821
