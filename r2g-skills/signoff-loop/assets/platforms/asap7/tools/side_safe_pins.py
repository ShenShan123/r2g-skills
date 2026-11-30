"""side_safe_pins.py -- make a cell LEF safe for the STOCK OpenROAD pin-access code (KLayout script).

  klayout -b -rd LEF_IN=<cell lef> -rd LEF_OUT=<out lef> -rd REPORT=<json> -r side_safe_pins.py

Why: OpenROAD 26Q3 skips the Y-direction via-in-pin check for access points within three M1 widths
(54 nm) of a cell's left/right boundary. A VIA12 landing (18 x 25 nm, asymmetric) placed there may
stick out of the pin in Y; the official Calibre deck reports that as V0.M1.AUX.3 / M1.S.6. This
script removes the opportunity instead of patching the router: inside the side zone (within 72 nm
of either cell side, which covers the two outermost M1 tracks) a signal pin keeps only the points
where a landing fits on real pin metal whatever its orientation -- the metal eroded by 14 nm in Y.
What is removed from the PIN stays in the LEF as OBS (it is real metal of the cell), exactly like
the edge pin-window LEF this starts from. Outside the side zone nothing changes.

Only LEF PIN/OBS abstraction changes: the cell GDS, the DRC deck and the netlist are untouched.
A pin that would lose every access point is left as it was and listed in the report.
"""
import json
import re

import pya

DBU = 0.0001                                   # 0.1 nm


def n(x):
    return int(round(float(x) / DBU))


ZONE, ERODE = n(0.072), n(0.014)
src = open(LEF_IN).read()
stats = {"pins_changed": 0, "cells_changed": set(), "pins_left_as_is": [],
         "side_zone_um": 0.072, "y_erosion_um": 0.014}


def fmt(v):
    return ("%.4f" % (v * DBU)).rstrip("0").rstrip(".") or "0"


def rects_of(region):
    out = []
    for poly in region.merged().each():
        for t in pya.Region(poly).decompose_trapezoids_to_region().each():
            b = t.bbox()
            out.append((b.left, b.bottom, b.right, b.top))
    return out


def region_of(rects):
    r = pya.Region()
    for a in rects:
        r.insert(pya.Box(*a))
    return r


def macro_sub(m):
    name, body = m.groups()
    width = n(re.search(r"SIZE (\S+) BY", body)[1])
    obs_m = re.search(r"(?m)^\s*OBS\s*\n\s*LAYER M1 ;\n((?:\s*RECT [^\n]*\n)+)", body)
    obs = region_of([tuple(n(v) for v in r) for r in
                     re.findall(r"RECT (\S+) (\S+) (\S+) (\S+) ;", obs_m.group(1))] if obs_m else [])
    zone = (pya.Region(pya.Box(-10 ** 6, -10 ** 6, ZONE, 10 ** 6))
            + pya.Region(pya.Box(width - ZONE, -10 ** 6, 10 ** 6, 10 ** 6)))
    add_obs = pya.Region()

    def pin_sub(pm):
        nonlocal add_obs
        pin, pbody = pm.groups()
        if pin in ("VDD", "VSS") or set(re.findall(r"\bLAYER (\S+) ;", pbody)) != {"M1"}:
            return pm.group(0)
        rects = [tuple(n(v) for v in r) for r in re.findall(r"RECT (\S+) (\S+) (\S+) (\S+) ;", pbody)]
        pinr = region_of(rects).merged()
        if (pinr & zone).is_empty():
            return pm.group(0)
        # the real metal of this net: the pin plus the OBS pieces touching it
        metal = (pinr + obs.merged().interacting(pinr)).merged()
        safe = (metal & zone).merged().sized(0, -ERODE, 2)          # erode in Y only
        new = ((pinr - zone) + (safe & (pinr & zone))).merged()
        if new.is_empty():
            stats["pins_left_as_is"].append(name + "/" + pin)
            return pm.group(0)
        if (new ^ pinr).is_empty():
            return pm.group(0)
        add_obs += (pinr - new)
        stats["pins_changed"] += 1
        stats["cells_changed"].add(name)
        start = pbody.index("        RECT ")
        end = pbody.rfind(" ;") + 2
        lines = "\n".join("        RECT %s %s %s %s ;" % tuple(fmt(v) for v in r) for r in rects_of(new))
        return "  PIN " + pin + "\n" + pbody[:start] + lines + pbody[end:] + "  END " + pin

    newbody = re.sub(r"  PIN (\S+)\n(.*?)  END \1", pin_sub, body, flags=re.S)
    if not add_obs.is_empty():
        geom = "".join("        RECT %s %s %s %s ;\n" % tuple(fmt(v) for v in r) for r in rects_of(add_obs))
        o = re.search(r"(?m)^\s*OBS\s*\n\s*LAYER M1 ;\n", newbody)
        if o:
            newbody = newbody[:o.end()] + geom + newbody[o.end():]
        else:
            newbody += "\n  OBS\n    LAYER M1 ;\n" + geom + "  END\n"
    return "MACRO " + name + "\n" + newbody + "\nEND " + name


out = re.sub(r"MACRO (\S+)\n(.*?)\nEND \1", macro_sub, src, flags=re.S)
open(LEF_OUT, "w").write(out)
stats["cells_changed"] = len(stats["cells_changed"])
json.dump(stats, open(REPORT, "w"), indent=1)
print(json.dumps({k: (v if not isinstance(v, list) else len(v)) for k, v in stats.items()}))
