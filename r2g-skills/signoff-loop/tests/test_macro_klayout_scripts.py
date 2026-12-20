"""The hard-macro KLayout batch scripts, run under a real KLayout on tiny layouts.

test_macro_support.py covers the Python side with a fake KLayout; these run the
scripts themselves (macro_gds_unique / macro_window_gds / macro_only_gds /
macro_lef_obs). Skipped where KLayout is absent. (failure-patterns.md "Hard
macros with a real layout (sky130 SRAM)", items 2, 4, 8, 9.)
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

FLOW = Path(__file__).resolve().parent.parent / "scripts" / "flow"


def _klayout() -> str | None:
    return os.environ.get("KLAYOUT_CMD") or shutil.which("klayout")


pytestmark = pytest.mark.skipif(_klayout() is None, reason="KLayout not available")


def _kl(script: Path, **rd) -> str:
    cmd = [_klayout(), "-zz"]
    for k, v in rd.items():
        cmd += ["-rd", f"{k}={v}"]
    cmd += ["-r", str(script)]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    assert p.returncode == 0, p.stdout + p.stderr
    return p.stdout


def _py(tmp: Path, body: str, **rd) -> str:
    """Run a small pya snippet (fixture builder or probe) and return its stdout."""
    s = tmp / f"probe_{abs(hash(body)) % 10**8}.py"
    s.write_text("import json\nimport pya\n" + textwrap.dedent(body))
    return _kl(s, **rd)


def _json_line(out: str) -> dict:
    return json.loads([ln for ln in out.splitlines() if ln.startswith("{")][-1])


def test_two_macros_with_same_named_subcells_no_longer_merge(tmp_path):
    # the sky130 SRAMs share sub-cell names ("bank") with different contents; read
    # into one layout, the stock pair merges, the renamed pair does not
    _py(tmp_path, """
        for name, x in (("sramA", 0), ("sramB", 2)):
            ly = pya.Layout(); ly.dbu = 0.001
            m1 = ly.layer(68, 20)
            top = ly.create_cell(name); bank = ly.create_cell("bank")
            bank.shapes(m1).insert(pya.DBox(x, x, x + 1, x + 1))
            top.insert(pya.DCellInstArray(bank.cell_index(), pya.DTrans()))
            ly.create_cell("junk").shapes(m1).insert(pya.DBox(9, 9, 10, 10))
            ly.write(out + "/" + name + ".gds")
    """, out=str(tmp_path))
    res = {}
    for name in ("sramA", "sramB"):
        res[name] = _json_line(_kl(FLOW / "macro_gds_unique.py", gds=tmp_path / f"{name}.gds",
                                   cell=name, out_gds=tmp_path / f"{name}.u.gds"))
        assert res[name]["renamed"] == 1 and res[name]["out"] == str(tmp_path / f"{name}.u.gds")
    probe = """
        ly = pya.Layout()
        for f in files.split(","):
            ly.read(f)
        m1 = ly.find_layer(68, 20)
        area = {c: pya.Region(ly.cell(c).begin_shapes_rec(m1)).area() * ly.dbu ** 2
                for c in ("sramA", "sramB")}
        print(json.dumps({"area": area, "cells": sorted(c.name for c in ly.each_cell())}))
    """
    stock = _json_line(_py(tmp_path, probe, files=f"{tmp_path}/sramA.gds,{tmp_path}/sramB.gds"))
    assert stock["area"]["sramA"] == pytest.approx(2.0)          # each drawn over the other
    fixed = _json_line(_py(tmp_path, probe, files=f"{tmp_path}/sramA.u.gds,{tmp_path}/sramB.u.gds"))
    assert fixed["area"] == {"sramA": pytest.approx(1.0), "sramB": pytest.approx(1.0)}
    assert fixed["cells"] == ["sramA", "sramA__bank", "sramB", "sramB__bank"]   # junk pruned
    missing = _json_line(_kl(FLOW / "macro_gds_unique.py", gds=tmp_path / "sramA.gds",
                             cell="nope", out_gds=tmp_path / "x.gds"))
    assert missing["out"] == "" and "not found" in missing["reason"]


def test_window_gds_is_flat_and_clipped_to_the_windows(tmp_path):
    _py(tmp_path, """
        ly = pya.Layout(); ly.dbu = 0.001
        m1, m2 = ly.layer(68, 20), ly.layer(69, 20)
        top = ly.create_cell("des"); mac = ly.create_cell("mac")
        mac.shapes(m1).insert(pya.DBox(0, 0, 10, 10))
        mac.shapes(m2).insert(pya.DBox(20, 20, 30, 30))
        top.insert(pya.DCellInstArray(mac.cell_index(), pya.DTrans(pya.DVector(100, 100))))
        ly.write(out)
    """, out=str(tmp_path / "mo.gds"))
    (tmp_path / "w.json").write_text(json.dumps({"windows": [[104, 104, 106, 106], [105, 105, 107, 107]]}))
    out = _kl(FLOW / "macro_window_gds.py", in_gds=tmp_path / "mo.gds", top="des",
              windows=tmp_path / "w.json", out_gds=tmp_path / "win.gds")
    assert "windows=2" in out
    got = _json_line(_py(tmp_path, """
        ly = pya.Layout(); ly.read(f)
        top = ly.top_cells()
        r = {str(ly.get_info(li)): pya.Region(top[0].begin_shapes_rec(li)).area() * ly.dbu ** 2
             for li in ly.layer_indexes()}
        print(json.dumps({"tops": [c.name for c in top], "cells": ly.cells(),
                          "insts": top[0].child_instances(), "area": r}))
    """, f=str(tmp_path / "win.gds")))
    assert got["tops"] == ["des"] and got["cells"] == 1 and got["insts"] == 0   # flat
    assert got["area"] == {"68/20": pytest.approx(7.0)}       # union of the two windows; no met2 there


def test_macro_only_gds_keeps_just_the_macro_instances_in_place(tmp_path):
    _py(tmp_path, """
        ly = pya.Layout(); ly.dbu = 0.001
        m1 = ly.layer(68, 20)
        top = ly.create_cell("des"); mac = ly.create_cell("mac"); std = ly.create_cell("std")
        mac.shapes(m1).insert(pya.DBox(0, 0, 10, 10))
        std.shapes(m1).insert(pya.DBox(0, 0, 1, 1))
        top.shapes(m1).insert(pya.DBox(50, 50, 60, 51))                    # a design wire
        top.insert(pya.DCellInstArray(mac.cell_index(), pya.DTrans(pya.DVector(100, 0))))
        top.insert(pya.DCellInstArray(std.cell_index(), pya.DTrans(pya.DVector(0, 0))))
        ly.write(out)
    """, out=str(tmp_path / "full.gds"))
    out = _kl(FLOW / "macro_only_gds.py", in_gds=tmp_path / "full.gds",
              out_gds=tmp_path / "mo.gds", masters="mac", top="des")
    assert "macro_instances=1" in out
    got = _json_line(_py(tmp_path, """
        ly = pya.Layout(); ly.read(f)
        top = ly.cell("des"); m1 = ly.find_layer(68, 20)
        print(json.dumps({"cells": sorted(c.name for c in ly.each_cell()),
                          "bbox": [v * ly.dbu for v in (top.bbox().left, top.bbox().bottom,
                                                        top.bbox().right, top.bbox().top)]}))
    """, f=str(tmp_path / "mo.gds")))
    assert got["cells"] == ["des", "mac"]
    assert got["bbox"] == pytest.approx([100, 0, 110, 10])          # same place, no design shapes


def test_lef_completion_adds_pin_metal_as_port_and_the_rest_as_obs(tmp_path):
    _py(tmp_path, """
        ly = pya.Layout(); ly.dbu = 0.001
        m1 = ly.layer(68, 20)
        c = ly.create_cell("mac")
        c.shapes(m1).insert(pya.DBox(0, 0, 3, 1))       # the pin's shape (0..1) plus its own metal
        c.shapes(m1).insert(pya.DBox(5, 5, 6, 6))       # undeclared metal, not a pin
        c.shapes(m1).insert(pya.DBox(9.5, 2, 10.5, 3))  # crosses the outline (overhang kept)
        c.shapes(m1).insert(pya.DBox(2, 8, 8, 9))       # declared OBS
        ly.write(out)
    """, out=str(tmp_path / "mac.gds"))
    lef = tmp_path / "mac.lef"
    lef.write_text(textwrap.dedent("""\
        VERSION 5.7 ;
        UNITS
          DATABASE MICRONS 1000 ;
        END UNITS
        LAYER met1
          TYPE ROUTING ;
          DIRECTION HORIZONTAL ;
          WIDTH 0.14 ;
        END met1
        MACRO mac
          CLASS BLOCK ;
          ORIGIN 0 0 ;
          SIZE 10 BY 10 ;
          PIN a
            DIRECTION INPUT ;
            PORT
              LAYER met1 ;
                RECT 0 0 1 1 ;
            END
          END a
          OBS
            LAYER met1 ;
              RECT 2 8 8 9 ;
          END
        END mac
        END LIBRARY
        """))
    res = _json_line(_kl(FLOW / "macro_lef_obs.py", gds=tmp_path / "mac.gds", lef=lef, cell="mac",
                         layers="met1=68/20", out_lef=tmp_path / "out.lef"))
    assert res["out"] == str(tmp_path / "out.lef"), res
    assert res["pin_geometry"]["pins"] == 1 and res["pin_geometry"]["area_um2"] == pytest.approx(2.0)
    assert res["added"]["met1"]["area_um2"] == pytest.approx(2.0)      # 1 inside + the 1x1 crossing box
    assert res["outside_outline_um2"] == pytest.approx(0.5)
    text = (tmp_path / "out.lef").read_text()
    pin = text[text.index("PIN a"):text.index("END a")]
    assert "RECT 1.000 0.000 3.000 1.000 ;" in pin                       # extra PORT, not an obstruction
    obs = text[text.index("  OBS"):text.index("END mac")]
    assert "RECT 5.000 5.000 6.000 6.000 ;" in obs and "RECT 9.500 2.000 10.500 3.000 ;" in obs
    assert "RECT 2 8 8 9 ;" in obs and text.count("  OBS") == 1          # appended to the existing block
    # a LEF that already declares everything is left alone
    again = _json_line(_kl(FLOW / "macro_lef_obs.py", gds=tmp_path / "mac.gds", lef=tmp_path / "out.lef",
                           cell="mac", layers="met1=68/20", out_lef=tmp_path / "out2.lef"))
    assert again["out"] == "" and "already covers" in again["reason"]
