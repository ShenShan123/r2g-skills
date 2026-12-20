# KLayout batch script: the macro-only layout inside a few windows, flattened.
#
#   klayout -zz -r macro_window_gds.py -rd in_gds=<6_drc_macro_only.gds> -rd top=<design> \
#       -rd windows=<windows.json> -rd out_gds=<path>
#
# Second look for the markers the first differential pass left with the design
# (macro_support.drc_windows explains why). Every layer of the macro-only layout
# is cut to the windows and written into one flat top cell of the same name, so
# the deck checks exactly the macro's own shapes there, with no hierarchy to
# change its answer. A window's edge cuts shapes and can create markers of its
# own; those lie at the edge, at least the window margin away from the marker
# being rechecked, and a baseline marker only sets a design marker aside when it
# covers it -- so edge effects cannot excuse it.
# (references/failure-patterns.md "Hard macros with a real layout", item 9.)
import json

import pya

src = pya.Layout()
src.read(in_gds)  # noqa: F821
top = src.cell(top)  # noqa: F821
wins = json.load(open(windows)).get("windows", [])  # noqa: F821
out = pya.Layout()
out.dbu = src.dbu
otop = out.create_cell(top.name)
clip = pya.Region()
for x0, y0, x1, y1 in wins:
    clip.insert(pya.DBox(x0, y0, x1, y1).to_itype(src.dbu))
clip.merge()
n = 0
for li in src.layer_indexes():
    info = src.get_info(li)
    shapes = pya.Region()
    for box in clip.each():
        shapes += pya.Region(top.begin_shapes_rec_touching(li, box.bbox()))
    shapes = shapes & clip
    if not shapes.is_empty():
        otop.shapes(out.layer(info)).insert(shapes)
        n += shapes.count()
out.write(out_gds)  # noqa: F821
print("macro_window_gds: windows=%d polygons=%d" % (len(wins), n))
