# KLayout batch script: complete a hard macro's LEF obstructions from its GDS.
#
#   klayout -zz -r macro_lef_obs.py -rd gds=<macro.gds> -rd lef=<macro.lef> \
#       -rd cell=<master> -rd layers="met1=68/20,met2=69/20,..." -rd out_lef=<path>
#
# A macro's LEF is the only thing the router and the power-grid generator know
# about its metal. The sky130 platform SRAMs (platforms/sky130ram) ship a LEF
# that leaves out part of it: on sky130_sram_1rw1r_44x64_8, 8% of the met1 area,
# 5% of met2, 13% of met3 and ALL of met4 (98 shapes) are in the GDS and in no
# PIN or OBS. A design routed against that LEF runs wires and power straps next
# to -- or onto -- metal it was never told about: 273 spacing violations on a
# 1.2k-cell design, and a short there would be invisible to a black-box LVS.
#
# For every routing layer this adds the GDS metal that no LEF PIN/OBS shape
# covers. Metal that is one polygon with a pin's own shape is the same node as
# that pin, so it is added to the pin as extra PORT geometry -- marking it an
# obstruction would wall the pin in (the first version did, and the router
# answered "[ERROR DRT-0073] No access point for u_ram/clk0"). Everything else
# becomes OBS rectangles -- including the little that lies outside the macro
# outline. Sizes and existing shapes are untouched; nothing is removed. Prints
# one JSON line.
# (references/failure-patterns.md "Hard-macro designs"; signoff-contract.md.)
import json
import re

import pya

res = {"cell": cell, "out": "", "added": {}}  # noqa: F821  (-rd variables)
g = pya.Layout()
g.read(gds)  # noqa: F821
gc = g.cell(cell)  # noqa: F821
lay = pya.Layout()
lay.read(lef)  # noqa: F821
lc = lay.cell(cell)  # noqa: F821
if gc is None or lc is None:
    res["reason"] = "master not found in %s" % ("the GDS" if gc is None else "the LEF")
    print(json.dumps(res))
    raise SystemExit(0)

scale = lay.dbu / g.dbu
outline = None
for i in lay.layer_indexes():
    if lay.get_info(i).name == "OUTLINE":
        r = pya.Region(lc.begin_shapes_rec(i))
        outline = r.bbox() if r.count() else None
box = (outline if outline is not None else lc.bbox())
box = pya.Box(int(round(box.left * scale)), int(round(box.bottom * scale)),
              int(round(box.right * scale)), int(round(box.top * scale)))

text = open(lef, encoding="utf-8", errors="ignore").read()  # noqa: F821
m = re.search(r"^[ \t]*MACRO[ \t]+%s[ \t]*$.*?^([ \t]*)END[ \t]+%s[ \t]*$" % (re.escape(cell), re.escape(cell)),  # noqa: F821
              text, flags=re.M | re.S)
block = text[m.start():m.end()] if m else ""
NUM = r"-?\d+(?:\.\d+)?"
# {layer: {pin: Region of its LEF rectangles, GDS database units}}
pin_shapes = {}
for pm in re.finditer(r"^[ \t]*PIN[ \t]+(\S+)[ \t]*$(.*?)^[ \t]*END[ \t]+\1[ \t]*$", block, flags=re.M | re.S):
    layer = None
    for line in pm.group(2).splitlines():
        lm = re.match(r"[ \t]*LAYER[ \t]+(\S+)", line)
        if lm:
            layer = lm.group(1)
            continue
        rm = re.match(r"[ \t]*RECT[ \t]+(%s)[ \t]+(%s)[ \t]+(%s)[ \t]+(%s)" % (NUM, NUM, NUM, NUM), line)
        if rm and layer:
            x0, y0, x1, y1 = (int(round(float(v) / g.dbu)) for v in rm.groups())
            pin_shapes.setdefault(layer, {}).setdefault(pm.group(1), pya.Region()).insert(pya.Box(x0, y0, x1, y1))


def _boxes(region):
    out = []
    for p in region.decompose_trapezoids_to_region(pya.Polygon.TD_htrapezoids).each():
        b = p.bbox()                        # a non-Manhattan piece: its box (a superset)
        if b.width() > 0 and b.height() > 0:
            out.append((b.left, b.bottom, b.right, b.top))
    return out


rects = {}          # layer -> OBS boxes
pin_rects = {}      # pin -> layer -> PORT boxes
lef_total = lef_outside = outside_area = 0
for item in [x for x in layers.split(",") if x]:  # noqa: F821
    name, spec = item.split("=")
    ln, dt = (int(v) for v in spec.split("/"))
    gi = g.find_layer(ln, dt)
    if gi is None:
        continue
    metal = pya.Region(gc.begin_shapes_rec(gi))
    metal.merge()
    if metal.is_empty():
        continue
    known = pya.Region()
    for i in lay.layer_indexes():
        if lay.get_info(i).name.split(".")[0] == name and lay.get_info(i).name.split(".")[-1] in ("OBS", "PIN"):
            known += pya.Region(lc.begin_shapes_rec(i))
    if abs(scale - 1.0) > 1e-9:
        known = known.transformed(pya.ICplxTrans(scale))
    known.merge()
    lef_total += known.area()
    lef_outside += (known - metal).area()
    # Not clipped to the macro outline: the SRAM's edge pins run 0.25 um past it,
    # and a design wire on the first track outside came within 0.11 um of that
    # metal (m2.2) when the overhang was left out.
    missing = metal - known
    outside_area += (missing - pya.Region(box)).area()
    if missing.is_empty():
        continue
    claimed = pya.Region()
    for pin, shapes in sorted(pin_shapes.get(name, {}).items()):
        # the pin's own node on this layer: every metal polygon one of its shapes sits on
        node = metal.interacting(shapes)
        extra = (missing & node) - claimed
        if extra.is_empty():
            continue
        claimed += extra
        boxes = _boxes(extra)
        if boxes:
            pin_rects.setdefault(pin, {})[name] = boxes
    out = _boxes(missing - claimed)
    if out:
        rects[name] = out

# The LEF and the GDS must describe the same thing in the same place. An
# abstract-only macro, or one whose LEF origin is shifted, has LEF shapes where
# the GDS has no metal; adding obstructions from such a pair would be noise.
if lef_total and lef_outside > 0.05 * lef_total:
    res["reason"] = "LEF and GDS do not register (%.0f%% of the LEF metal has no GDS metal under it)" % (
        100.0 * lef_outside / lef_total)
    print(json.dumps(res))
    raise SystemExit(0)
if not rects and not pin_rects:
    res["reason"] = "the LEF already covers the macro's metal"
    print(json.dumps(res))
    raise SystemExit(0)
if not m:
    res["reason"] = "MACRO block not found in the LEF text"
    print(json.dumps(res))
    raise SystemExit(0)
u = g.dbu


def _rect_lines(boxes, indent):
    return ["%sRECT %.3f %.3f %.3f %.3f ;" % (indent, l * u, b * u, r * u, t * u) for l, b, r, t in boxes]


def _area(boxes):
    return round(sum((r - l) * (t - b) for l, b, r, t in boxes) * u * u, 1)


# pins first: one extra PORT per layer, inserted before the pin's END line
res["pin_geometry"] = {"pins": len(pin_rects), "rects": 0, "area_um2": 0.0}
for pin, per_layer in pin_rects.items():
    end = re.search(r"^[ \t]*END[ \t]+%s[ \t]*$" % re.escape(pin), block, flags=re.M)
    if not end:
        continue
    lines = []
    for name, boxes in per_layer.items():
        lines += ["      PORT", "         # r2g: the pin's own metal, undeclared in this LEF (macro_lef_obs.py)",
                  "         LAYER %s ;" % name] + _rect_lines(boxes, "         ") + ["      END"]
        res["pin_geometry"]["rects"] += len(boxes)
        res["pin_geometry"]["area_um2"] = round(res["pin_geometry"]["area_um2"] + _area(boxes), 1)
    block = block[:end.start()] + "\n".join(lines) + "\n" + block[end.start():]

if rects:
    lines = ["      # r2g: metal present in the GDS that this LEF did not declare (macro_lef_obs.py)"]
    for name, boxes in rects.items():
        lines.append("      LAYER %s ;" % name)
        lines += _rect_lines(boxes, "         ")
        res["added"][name] = {"rects": len(boxes), "area_um2": _area(boxes)}
    end_macro = block.rfind("END")                       # the "END <cell>" line
    obs = [x for x in re.finditer(r"^[ \t]*OBS[ \t]*$", block, flags=re.M)]
    if obs:
        # the OBS block's own END: the last bare END before "END <cell>"
        ends = [x for x in re.finditer(r"^[ \t]*END[ \t]*$", block[:end_macro], flags=re.M)
                if x.start() > obs[-1].start()]
        at = ends[-1].start()
        block = block[:at] + "\n".join(lines) + "\n" + block[at:]
    else:
        at = block.rfind("\n", 0, end_macro) + 1
        block = block[:at] + "   OBS\n" + "\n".join(lines) + "\n   END\n" + block[at:]
with open(out_lef, "w", encoding="utf-8") as fh:  # noqa: F821
    fh.write(text[:m.start()] + block + text[m.end():])
res["outside_outline_um2"] = round(outside_area * u * u, 2)
res["out"] = out_lef  # noqa: F821
print(json.dumps(res))
