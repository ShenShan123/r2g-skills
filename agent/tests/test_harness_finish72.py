"""R72 synthetic path, netlist and restoration fixtures. No EDA execution."""
from copy import deepcopy
import gzip
import json
from pathlib import Path
import re
import time

import pytest

from r2g_agent import harness_finish72 as f
from test_diagnosis33 import path
from test_pipeline33 import project, snapshot

SUFFIX = "_ASAP7_75t_R"


def parent(*, width=2, master="OR5x1", buf=False, n=5):
    m = snapshot(0, -8)
    text = path(slack=-4, gate=15, width=width, levels=n, cell=master + SUFFIX)
    text = re.sub(r"\bu([0-9]+)/", r"place\1/" if buf else r"_\1_/", text)
    text = (text + path("min")).replace("Path Group: clk", "Path Group: core_clk")
    raw = text.encode()
    m.update(diagnosis=f.diag.diagnose(text), path_report=f.ph._sha(raw))
    return m, raw


def edit():
    return f.candidates(*parent())[0]


def test_derive_bounded_same_function_only():
    options = f.candidates(*parent())
    assert len(options) == f.MAX_PROBES == 4
    assert options[0] == dict(leaf="_0_", master="OR5x1" + SUFFIX,
                              target="OR5x2" + SUFFIX, fanout=2, delay=15, slew=2)
    tcl = f.program(options[0])
    assert tcl.count("swapMaster") == tcl.count("R2G72_EDIT") == 1
    assert "isFixed" in tcl and "isDoNotTouch" in tcl
    assert tcl.index("-start_incremental") < tcl.index("swapMaster") < tcl.index("-end_incremental")
    assert "check_placement" in tcl and "repair_timing" not in tcl and "clock" not in tcl


def test_no_clock_edit_and_no_low_fanout_buffer():
    assert not f.candidates(*parent(master="BUFx6f", width=11, buf=True))
    assert not f.candidates(*parent(master="BUFx6f", width=30))
    opts = f.candidates(*parent(master="BUFx6f", width=22, buf=True))
    assert [a["leaf"] for a in opts] == ["place0", "place1", "place2", "place3"]
    assert all(a["target"] == "BUFx12f" + SUFFIX for a in opts)


@pytest.mark.parametrize("leaf", ["_1_;exit", "_1_\n", "[exit]", "clkbuf_0_clk", "place1",
                                  "src", "capture", "_123456789123456789_"])
def test_leaf_injection_and_clock(leaf):
    with pytest.raises(ValueError, match="unapproved"):
        f.program(dict(edit(), leaf=leaf))


@pytest.mark.parametrize("key", ["master", "target"])
def test_block_other_cells(key):
    with pytest.raises(ValueError):
        f.program(dict(edit(), **{key: "OR5x1_ASAP7_75t_SL"}))


def test_pin_signature_for_library():
    cdl = Path(__file__).resolve().parents[2] / (
        "r2g-skills/signoff-loop/assets/platforms/asap7/asap7sc7p5t_R_lvs_cells.cdl")
    cells = dict(re.findall(r"^\.SUBCKT (\S+) (.+)$", cdl.read_text(), re.M))
    for old, new in f._PAIRS.items():
        assert old.partition("x")[0] == new.partition("x")[0]
        assert old.endswith(SUFFIX) and new.endswith(SUFFIX)
        assert cells[old].split() == cells[new].split()


@pytest.mark.parametrize("bad", ["logic", "pins", "ok"])
def test_liberty_boolean_identity(tmp_path, monkeypatch, bad):
    item = edit()
    def cell(master, key, fn):
        return f"""  cell ({master}) {{
    pin (Y) {{
      direction : output;
      function : "{fn}";
    }}
    pin ({key}) {{
      direction : input;
    }}
  }}
"""
    body = cell(item["master"], "A", "A") + cell(item["target"], "B" if bad == "pins" else "A",
                                               "!A" if bad == "logic" else "A")
    data = gzip.compress(body.encode())
    name = "test_SIMPLE_RVT_FF.gz"
    (tmp_path / name).write_bytes(data)
    monkeypatch.setattr(f.probe, "KIT", f.ph._sha(data) + "  " + name)
    if bad == "ok":
        assert f._verify_logic(tmp_path, item)["function"] == "A"
    else:
        with pytest.raises(ValueError, match="logic-changing"):
            f._verify_logic(tmp_path, item)


def test_netlist_must_have_exactly_one_instance():
    item = edit()
    line = b" OR5x1_ASAP7_75t_R _0_ (.A(in), .Y(out));\n"
    other = line.replace(b"_0_", b"_00_")
    old = line + other
    changed = line.replace(b"OR5x1", b"OR5x2") + other
    assert f._expected_netlist(old, item) == f.ph._sha(changed)
    assert f._expected_netlist(old, item) != f.ph._sha(changed.replace(b".Y(out)", b".Y(bad)"))
    for raw in (other, line * 2):
        with pytest.raises(ValueError):
            f._expected_netlist(raw, item)


@pytest.mark.parametrize("fault", ["report", "slack", "diagnosis"])
def test_mismatch(fault):
    m, raw = parent()
    if fault == "report":
        raw += b"\n"
    if fault == "slack":
        m["metrics"]["setup_wns"] -= 1
    if fault == "diagnosis":
        m["diagnosis"]["mechanism"] = "clean"
    with pytest.raises(ValueError):
        f.candidates(m, raw)


@pytest.mark.parametrize("bad", [
    dict(drc_violations=1, drc_rules={"M1.S.2": 1}), dict(hold_wns=0),
    dict(setup_violating_endpoints=3), dict(setup_wns=-11, setup_tns=-15),
    dict(setup_wns=0, setup_tns=0, setup_violating_endpoints=0)])
def test_no_attempt_outside_scope(bad):
    m, raw = parent()
    m["metrics"].update(bad)
    assert not f.candidates(m, raw)


def test_estimates_preserve_hold_and_setup_select_full_closure():
    before = parent()[0]["metrics"]
    def estimate(t, w, h):
        return dict(rc=0, observed=dict(setup_tns=t, setup_wns=w, hold_tns=min(0,h), hold_wns=h))
    bad = [estimate(0, 3, -1), estimate(-6, -5, 1)]
    assert f.select(before, bad) is None
    rows = bad + [estimate(-2, -1, 2), estimate(0, .1, .1)]
    assert f.select(before, rows) == 3
    with pytest.raises(ValueError):
        f.select(before, rows + [rows[-1]])
    with pytest.raises(ValueError):
        f.select(before, [estimate(.5, .5, 1)])


@pytest.mark.parametrize("fault", ["normal", "bad_marker", "bad_log", "wrong_input"])
def test_probe_once(tmp_path, fault):
    item = edit()
    row = {}
    class Pipe:
        def _sh(self, jid, top, stage, cmd, p, *, timeout):
            assert 0 < timeout <= 90
            script = Path(cmd[-1])
            text = script.read_text()
            assert text.index("read_db") < text.index("swapMaster") < text.index("read_spef")
            assert "write_db" not in text and "detailed_placement" not in text
            token = stage.removeprefix("probe72_")
            marker = "R2G72_EDIT " + " ".join(f._edit(item))
            data = (f"{marker}\nSTA52_BEGIN_{token}\ntns max 0\nworst slack max 4\n"
                    f"tns min 0\nworst slack min 2\nSTA52_END_{token}\n")
            if fault == "bad_marker":
                data += marker + "\n"
            if fault == "bad_log":
                data = data.replace("tns min", "tns MAX")
            if fault == "wrong_input":
                script.write_text("broken\n")
            (p / "agent_logs" / (stage + ".log")).write_text(data)
            return 0
    def run():
        f._estimate(Pipe(), "job", "dut", tmp_path, dict(odb="a",spef="b",sdc="c"), tmp_path,
                    "fake", [], item, time.monotonic() + 30, row)
    if fault == "normal":
        run()
        assert row["observed"]["setup_wns"] == 4
    else:
        with pytest.raises(ValueError):
            run()


@pytest.mark.parametrize("fault", ["failure", "cancel", "skip", "apply", "screened", "closed"])
def test_controller_restores_incumbent(project, monkeypatch, fault):
    (project/"metadata.json").write_text(json.dumps(dict(top="dut", platform="asap7")))
    m, raw = parent()
    folder = project/"backend/RUN_0"
    (folder/"reports_orfs").mkdir()
    (folder/"reports_orfs/6_finish.rpt").write_bytes(raw)
    if fault == "closed":
        m["metrics"] = snapshot(0, 0)["metrics"]
    source = dict(candidate=m, period=125)
    monkeypatch.setattr(f.port.native, "site", lambda: None)
    monkeypatch.setattr(f.port.native, "check_environment", lambda: None)
    monkeypatch.setattr(f.port.native, "observe", lambda p: m)
    monkeypatch.setattr(f, "_source", lambda *a: folder)
    monkeypatch.setattr(f, "_probe", lambda *a: a[-3][0])
    def fake_route(*args):
        assert fault not in ("closed", "skip")
        p = args[3]
        f.port.native.isolate_signoff(p)
        (p/"reports/verdict").write_text("new")
        (p/"backend/RUN_1").mkdir()
        (p/"constraints/config.mk").write_text("new")
        if fault == "failure":
            raise ValueError("proof failed")
        if fault == "cancel":
            raise f.pipeline.Cancelled("cancelled")
        args[-1].update(status="eligible" if fault == "apply" else "screened")
    monkeypatch.setattr(f, "_route", fake_route)
    def run():
        return f.finish(object(), "job", "dut", project, original={}, source=source,
                        deadline=time.monotonic() + (1 if fault == "skip" else 60),
                        apply=True)
    if fault == "cancel":
        with pytest.raises(f.pipeline.Cancelled):
            run()
    else:
        rec = run()
        f.audit.sealed(rec)
        if fault == "apply":
            assert rec["applied"] and not rec["restored"]
            assert (project/"reports/verdict").read_text() == "new"
            return
        assert rec["status"] == ("skipped" if fault in ("closed", "skip") else
                                 "failed" if fault == "failure" else "screened")
        assert rec["restored"] and not rec["applied"]
    assert not (project/"backend/RUN_1").exists()
    assert (project/"reports/verdict").read_text() == "RUN_0"
    assert (project/"constraints/config.mk").read_text() == "export ABC_AREA = 1\n"


@pytest.mark.parametrize("fault", ["foreign", "stale", "unproved", "mismatch", "no_change"])
def test_exact_upstream_proof(project, monkeypatch, fault):
    root = snapshot(0, -20, drc=1)
    candidate = snapshot(1, -8)
    rec = dict(method="yosys-dff-cut-sat56", status="equivalent", top="dut", mapped=["a"*64, "b"*64],
               kit=f.timing.digest(f.probe.KIT), yosys=f.h.lec.YOSYS)
    source = dict(key="ksB_dc22_nf_b1_c", period=125, candidate=candidate,
                  mapped=list(rec["mapped"]), equivalence=deepcopy(rec))
    def mapped(run, ps, key=None):
        assert ps == 125
        if key is None:
            return "a"*64
        return ("z" if fault == "mismatch" else "b")*64
    monkeypatch.setattr(f.h, "abc", mapped)
    run = project/"backend/RUN_1"
    run.mkdir()
    if fault == "foreign":
        rec["top"] = "wrong"
        source["equivalence"]["top"] = "wrong"
    elif fault == "stale":
        rec["method"] = "other"
    elif fault == "unproved":
        rec["status"] = "timeout"
        source["equivalence"]["status"] = "timeout"
    (run/"rsi56-proof.json").write_text(json.dumps(rec))
    if fault == "no_change":
        assert f._mapped(project, "dut", root, source) == rec
    else:
        with pytest.raises(ValueError):
            f._mapped(project, "dut", root, source)


@pytest.mark.parametrize("fault", ["missing_cts", "conflicting_hook", "linked_hook", "wrong_master", "valid"])
def test_route_only_install(project, monkeypatch, fault):
    if fault == "conflicting_hook":
        (project/"constraints/config.mk").write_text("export POST_GLOBAL_ROUTE_TCL = gap_close.tcl\n")
    if fault == "linked_hook":
        (project/"constraints"/f.HOOK).symlink_to("bad.tcl")
    (project/".rsi33").mkdir()
    for ext in ("odb","sdc"):
        (project/"backend/RUN_0/results"/("4_cts."+ext)).write_text("sealed")
    env = {} if fault == "missing_cts" else {"FROM_STAGE":"route"}
    monkeypatch.setattr(f.port.native, "_resume", lambda *a: dict(env))
    item = edit()
    if fault == "wrong_master":
        item["target"] = "BUFx3_ASAP7_75t_R"
    def install():
        return f._install(project, "dut", snapshot(), f.program(item))
    if fault == "valid":
        opts, config = install()
        assert opts["FROM_STAGE"] == "route"
        assert opts["RSI50_ODB"] == opts["RSI50_SDC"] == f.ph._sha(b"sealed")
        assert b"POST_GLOBAL_ROUTE_TCL" in config
        assert (project/"constraints"/f.HOOK).read_text() == f.program(item)
    else:
        with pytest.raises(ValueError):
            install()
        assert not (project/"constraints"/f.HOOK).exists()
