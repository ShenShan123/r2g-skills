"""Synthetic OpenSTA/Liberty/Verilog and an opt-in Q00015 replay. Never launch EDA."""
import gzip
import json
import os
from pathlib import Path
import re

import pytest

from r2g_agent import harness_arc95 as h
from test_diagnosis33 import path
from test_pipeline33 import snapshot


def sample(cell="NOR2x1",*,io=False,width=2,levels=3):
    current = snapshot(0,-8.)
    launch = path(slack=-4.,cell=cell+h.SUFFIX,levels=levels,width=width)
    if io:
        launch = launch.replace("src (rising edge-triggered flip-flop","src (input port")
        launch = launch.replace("dst (rising edge-triggered flip-flop","dst (output port")
        launch = re.sub(r"(?m)^.*(?:clock_driver/Y|src/CLK).*\n","",launch)
        launch = launch.replace("src/Q (DFFHQNx1_ASAP7_75t_R)","src (in)")
        launch = launch.replace("dst/D (DFFHQNx1_ASAP7_75t_R)","dst (out)")
    prefix = r"place\1/" if cell.startswith("BUF") else r"_\1_/"
    launch = re.sub(r"\bu([0-9]+)/",prefix,launch)
    if io and cell.startswith("BUF"):
        launch = launch.replace("place0/","input11/").replace(f"place{levels-1}/","output9/")
    launch = launch.replace("clock_driver/","place999/").replace("capture/","place888/")
    text = (launch+path("min")).replace("clk","core_clk")
    return bind(current,text)


def bind(current,text):
    raw = text.encode()
    current.update(path_report=h.ph._sha(raw),diagnosis=h.diag.diagnose(text))
    return current,raw


def test_io_path_buffers_and_distinct_alternatives():
    pool = h.candidates(*sample("BUFx2",io=True))
    assert {e["leaf"] for e in pool}=={"input11","place1","output9"}
    assert {e["target"] for e in pool}=={"BUFx3"+h.SUFFIX,"BUFx4"+h.SUFFIX}
    assert all(e["direction"]=="up" and e["input_pin"]=="A" for e in pool)
    edits = [pool[0],pool[2]]
    assert h.validate(edits,pool)
    with pytest.raises(ValueError,match="multiple"):
        h.validate(pool[:2],pool)
    with pytest.raises(ValueError):
        h.validate([dict(edits[0],delay=0.)],pool)
    with pytest.raises(ValueError):
        h.validate(edits,pool+pool)


def test_no_launch_or_capture_clock_cell_and_no_high_load_downsize():
    allbuf = h.candidates(*sample("BUFx3",width=4))
    assert {e["leaf"] for e in allbuf}=={"place0","place1","place2"}
    assert all(e["direction"]=="up" for e in allbuf)
    assert not h.candidates(*sample("XOR2x2",width=3))
    downs = h.candidates(*sample("XOR2x2",width=1))
    assert downs and all(e["direction"]=="down" and e["target"]=="XOR2x1"+h.SUFFIX for e in downs)


@pytest.mark.parametrize("bad",["report","stale","slack","missing","dup","clockpin","unexpected_pin"])
def test_unbound_or_ambiguous_paths(bad):
    m,raw = sample()
    if bad=="report":
        raw += b"\n"
    elif bad=="stale":
        m["diagnosis"]["mechanism"] = "other"
    elif bad=="slack":
        m["metrics"]["hold_wns"] += 2.
    else:
        old,new = {"missing":("_0_/A","_9_/A"),"dup":("_0_/","_1_/"),
                   "clockpin":("_0_/A","_0_/CLK"),"unexpected_pin":("_0_/A","_0_/UNREGISTERED")}[bad]
        m,raw = bind(m,raw.decode().replace(old,new))
    with pytest.raises(ValueError):
        h.candidates(m,raw)


@pytest.mark.parametrize("change",[
    dict(drc_rules={"M7.S.5":2},drc_violations=2),
    dict(setup_violating_endpoints=3),dict(hold_wns=0.),
    dict(setup_wns=0.,setup_tns=0.,setup_violating_endpoints=0)])
def test_no_action_on_other_tasks(change):
    m,r = sample()
    m["metrics"].update(change)
    assert h.candidates(m,r)==[]


def test_no_clock_port_or_unapproved_master():
    m,r = sample(io=True)
    assert not h.candidates(*bind(m,r.decode().replace("src","input_clk")))
    assert not h.candidates(*sample("UNSUPPORTEDx1"))
    with pytest.raises(ValueError):
        h.program([dict(leaf="_7_",master="AOI21x1"+h.SUFFIX,target="AOI21x2"+h.SUFFIX)])


def test_verified_bounded_script_and_exact_order():
    edits = h.candidates(*sample())
    assert len(edits)==3
    tcl = h.program(edits)
    probe = h.swap(edits)
    assert tcl.count("swapMaster")==probe.count("swapMaster")==3
    assert tcl.count("isDoNotTouch")==tcl.count("isFixed")==3
    assert tcl.count("detailed_placement")==tcl.count("check_placement")==1
    assert tcl.index("-start_incremental")<tcl.index(probe)<tcl.index("-end_incremental")
    assert "route" not in probe and "repair_timing" not in tcl and "clock" not in tcl
    markers = [f"R2G95_EDIT {e['leaf']} {e['master']} {e['target']}" for e in edits]
    assert h.verify_edit("\n".join(markers),edits)
    for bad in (markers[::-1],markers[:-1],markers+markers,["x"]+markers+["R2G95_EDIT missing"]):
        with pytest.raises(ValueError):
            h.verify_edit("\n".join(bad),edits)


@pytest.mark.parametrize("change",[
    dict(leaf="clkbuf_3"),dict(leaf="_1_;exit"),dict(leaf="[exec]"),dict(leaf="place3"),
    dict(master="NOR2x1_ASAP7_75t_SL"),dict(target="NOR3x2"+h.SUFFIX),dict(target=None)])
def test_no_unsafe_tcl_or_substitution(change):
    one = dict(h.candidates(*sample())[0],**change)
    for check in (h.program,h.swap,lambda edits:h.expected_netlist(b"test",edits)):
        with pytest.raises(ValueError):
            check([one])


def test_reject_duplicates_and_unbounded_batch():
    one = h.candidates(*sample())[0]
    for edits in ([],[one,one],[dict(one,leaf=f"_{i}_") for i in range(h.MAX_EDITS+1)]):
        with pytest.raises(ValueError):
            h.program(edits)


def test_exact_multi_master_delta_no_alias_or_rewire():
    edits = h.candidates(*sample(levels=2))
    lines = [f"  {x['master']} {x['leaf']} (.A(a), .B(b), .Y(y));\n" for x in edits]
    original = "".join(lines)+lines[0].replace("_0_","_00_")
    expected = "".join(lines).replace("NOR2x1","NOR2x2")+lines[0].replace("_0_","_00_")
    digest = h.expected_netlist(original.encode(),edits)
    assert digest==h.ph._sha(expected.encode())
    assert digest!=h.ph._sha(expected.replace(".Y(y)",".Y(wrong)").encode())
    for bad in (lines[0],original+lines[1],original+lines[1].replace("NOR2x1","INVx1"),
                original+lines[0].replace("_0_","\\_0_"),original.replace("NOR2x1","NOR3x1")):
        with pytest.raises(ValueError):
            h.expected_netlist(bad.encode(),edits)


def test_all_permitted_pairs_agree_with_rvt_cdl_signal_and_supply_pins():
    cdl = Path(__file__).resolve().parents[2]/(
        "r2g-skills/signoff-loop/assets/platforms/asap7/asap7sc7p5t_R_lvs_cells.cdl")
    pins = dict(re.findall(r"^\.SUBCKT (\S+) (.+)$",cdl.read_text(),re.M))
    for old,targets in h._PAIRS.items():
        for new in targets:
            assert old.partition("x")[0]==new.partition("x")[0]
            assert old.endswith(h.SUFFIX) and new.endswith(h.SUFFIX)
            assert pins[old].split()==pins[new].split()


@pytest.mark.parametrize("fault",["ok","function","pin","duplicate","missing","hash"])
def test_verify_pinned_library_and_exact_logic(tmp_path,monkeypatch,fault):
    item = h.candidates(*sample())[0]
    def cell(master,in_b="B",fun="!(A+B)"):
        return f"""  cell ({master}) {{
    pin (A) {{
      direction : input;
    }}
    pin ({in_b}) {{
      direction : input;
    }}
    pin (Y) {{
      direction : output;
      function : "{fun}";
    }}
  }}
"""
    old = cell(item["master"])
    new = cell(item["target"],"C" if fault=="pin" else "B","A+B" if fault=="function" else "!(A+B)")
    blob = gzip.compress((old+new*{"duplicate":2,"missing":0}.get(fault,1)).encode())
    name = "fixture_SIMPLE_RVT_FF_nldm.lib.gz"
    (tmp_path/name).write_bytes(blob)
    digest = "0"*64 if fault=="hash" else h.ph._sha(blob)
    monkeypatch.setattr(h.probe,"KIT",digest+"  "+name)
    if fault=="ok":
        result, = h.logic(tmp_path,[item])
        assert result["library_sha256"]==digest and result["function"]=="!(A+B)"
        assert result["pins"]==dict(A="input",B="input",Y="output")
    else:
        with pytest.raises(ValueError):
            h.logic(tmp_path,[item])


@pytest.mark.skipif(not os.environ.get("R2G_ARC95_PORTABLE"),reason="opt-in Q00015 report")
def test_only_registered_io_report():
    d = Path(os.environ["R2G_ARC95_PORTABLE"])/"readings/Q00015/initial"
    s = json.loads((d/"result.json").read_bytes())["structural"]["candidate"]
    pool = h.candidates(s,(d/"6_finish.rpt").read_bytes())
    assert len({e["leaf"] for e in pool})>=30
    assert any(e["leaf"]=="input18" and e["fanout"]==8 for e in pool)
    assert any(e["leaf"]=="_1598_" and e["direction"]=="down" for e in pool)
    assert not any(e["target"] in {"AOI21x2"+h.SUFFIX,"OAI21x2"+h.SUFFIX} for e in pool)
    assert h.validate([pool[0]],pool)
