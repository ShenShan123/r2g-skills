# KLayout batch script: design metal lying on hard-macro metal that is not a pin.
#
#   klayout -zz -r macro_overlap.py -rd in_gds=<6_final.gds> -rd top=<design> \
#       -rd macros="<master>=<lef>,<master>=<lef>" -rd layers="met1=68/20,..." -rd out_json=<path>
#
# A hard macro is compared as a black box at LVS (pins only), and a same-layer
# overlap is not a DRC rule. So a design wire or power strap that lands on a
# macro's internal metal -- a short to a node the design never sees -- would
# pass both checks. This closes that hole directly: on every routing layer, the
# design's own shapes are intersected with each macro's metal, and whatever is
# hit must belong to a polygon that carries a LEF pin. Anything else is
# reported, in top-cell coordinates, and run_drc.sh counts it as a violation
# (rule `r2g.macro_overlap`). A hit on a pin's own polygon is a connection and
# is the LVS's to judge.
# (references/failure-patterns.md "Hard-macro designs"; signoff-contract.md.)
import json

import pya

ly = pya.Layout()
ly.read(in_gds)  # noqa: F821  (-rd variables)
topc = ly.cell(top)  # noqa: F821
pairs = dict(x.split("=", 1) for x in macros.split(",") if "=" in x)  # noqa: F821
lmap = {}
for item in [x for x in layers.split(",") if x]:  # noqa: F821
    name, spec = item.split("=")
    lmap[name] = tuple(int(v) for v in spec.split("/"))

res = {"overlaps": [], "macros": {}, "layers": sorted(lmap)}
if topc is None:
    res["reason"] = "top cell not found"
else:
    masters = {n: ly.cell(n) for n in pairs if ly.cell(n) is not None}
    skip = [c.cell_index() for c in masters.values()]
    for name, mc in masters.items():
        lef = pya.Layout()
        lef.read(pairs[name])
        lc = lef.cell(name)
        scale = lef.dbu / ly.dbu
        insts = [i for i in topc.each_inst() if i.cell_index == mc.cell_index()]
        res["macros"][name] = len(insts)
        for lname, (ln, dt) in lmap.items():
            li = ly.find_layer(ln, dt)
            if li is None:
                continue
            metal = pya.Region(mc.begin_shapes_rec(li))
            metal.merge()
            if metal.is_empty():
                continue
            pins = pya.Region()
            if lc is not None:
                for i in lef.layer_indexes():
                    info = lef.get_info(i).name
                    if info.split(".")[0] == lname and info.endswith(".PIN"):
                        pins += pya.Region(lc.begin_shapes_rec(i))
                if abs(scale - 1.0) > 1e-9:
                    pins = pins.transformed(pya.ICplxTrans(scale))
            internal = metal.not_interacting(pins) if not pins.is_empty() else metal
            if internal.is_empty():
                continue
            for inst in insts:
                trans = [inst.cplx_trans] if not inst.is_regular_array() else [
                    pya.ICplxTrans(pya.Trans(inst.a * ia + inst.b * ib)) * inst.cplx_trans
                    for ia in range(inst.na) for ib in range(inst.nb)]
                for t in trans:
                    here = internal.transformed(t)
                    it = topc.begin_shapes_rec_overlapping(li, here.bbox())
                    it.unselect_cells(skip)
                    design = pya.Region(it)
                    hit = design & here
                    hit.merge()
                    for p in hit.each():
                        b = p.bbox()
                        res["overlaps"].append({"layer": lname, "macro": name, "box": [
                            round(b.left * ly.dbu, 3), round(b.bottom * ly.dbu, 3),
                            round(b.right * ly.dbu, 3), round(b.top * ly.dbu, 3)]})
res["count"] = len(res["overlaps"])
with open(out_json, "w") as fh:  # noqa: F821
    json.dump(res, fh)
print(json.dumps({"count": res["count"], "macros": res["macros"]}))
