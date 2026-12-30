"""Read the uncut gate-column boundaries in the signed GDS (KLayout -b only)."""
import hashlib
import json
import os
from pathlib import Path


def main():
    import pya
    src = Path(os.environ["R71_GDS"])
    dest = Path(os.environ["R71_EDGES"])
    layout = pya.Layout()
    layout.read(str(src))
    gates = pya.Region(layout.top_cell().begin_shapes_rec(layout.find_layer(7, 0))).merged()
    ends = {}
    for poly in gates.each():
        bb = poly.bbox()
        x, y0, y1 = (round(z * layout.dbu * 10000) for z in
                     (bb.center().x, bb.bottom, bb.top))
        if x in ends or not poly.is_box() or round(bb.width() * layout.dbu * 10000) != 200:
            raise ValueError("unexpected ASAP7 gate geometry")
        ends[x] = (y0, y1)
    with dest.open("x") as f:
        json.dump(dict(gds=hashlib.sha256(src.read_bytes()).hexdigest(),
                       columns=sorted(ends.items())), f)
    print("R71_EDGES", len(ends))


if __name__ == "__main__" or "R71_EDGES" in os.environ:
    main()

