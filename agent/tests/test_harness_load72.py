"""R72 single revision. Pure fixtures for path, identity, budget and rollback."""
import gzip
import json
from pathlib import Path
import re
import time

import pytest

from r2g_agent import harness_load72 as f
from test_harness_finish72 import parent
from test_pipeline33 import project, snapshot


def fixture(buffers=None):
    """Both paths include a DFF, one logic anchor and zero or more data buffers."""
    buffers = buffers if buffers is not None else [("place5", f._FAST, 3.5)]
    m, report = parent(n=len(buffers) + 1)
    lines = []
    for line in report.decode().splitlines():
        if (match := re.search(r"_(\d+)_/([AY]) ", line)) and int(match[1]) > 0:
            name, cell, cap = buffers[int(match[1]) - 1]
            line = line.replace("OR5x1" + f.base._SUFFIX, cell).replace("_" + match[1] + "_/", name + "/")
            if match[2] == "Y":
                line = line.replace("2 1 ", f"2 {cap} ", 1)
        lines.append(line)
    report = "\n".join(lines).encode()
    m.update(path_report=f.ph._sha(report), diagnosis=f.diag.diagnose(report.decode()))
    return m, report


def pair(buffers=None, other=None):
    m, report = fixture(buffers)
    first = f.base.candidates(m, report)[0]
    n, post = fixture(other if other is not None else buffers)
    return m, report, dict(candidate=n, plan=first), post


def option():
    return f.candidates(*pair())[0]


def test_only_intersection_and_diversity():
    source = [("place2", f._FAST, 3), ("rebuffer3", f._FAST, 4), ("place4", f._FAST, 8),
              ("place5", f._SMALL, 2), ("place6", f._FAST, 2)]
    after = source[:4] + [("place7", f._FAST, 2)]
    opts = f.candidates(*pair(source, after))
    assert len(opts) == 4
    assert {p["buffer"]["leaf"] for p in opts} == {"place2", "rebuffer3", "place4", "place5"}
    assert {p["buffer"]["target"] for p in opts} == {f._SMALL, f._FAST, f._LARGE}
    assert [p["buffer"]["target"] for p in f.candidates(*pair())] == [f._SMALL, f._LIGHT]
    assert not f.candidates(*pair(other=[("place5", f._SMALL, 3)]))
    assert not f.candidates(*pair(other=[("clkbuf0", f._FAST, 2)]))
    assert not f.candidates(*pair(other=[]))


@pytest.mark.parametrize("bad", ["old", "prior", "anchor", "repeat", "closed"])
def test_path_binding(bad):
    args = list(pair())
    if bad == "old":
        args[1] += b"!"
    if bad == "prior":
        args[3] += b"!"
    if bad == "anchor":
        args[2]["plan"]["leaf"] = "_999_"
    if bad == "repeat":
        args = pair([("place5", f._FAST, 2)] * 2)
    if bad == "closed":
        args[2]["candidate"]["metrics"] = snapshot(1, 0)["metrics"]
        assert f.candidates(*args) == []
        return
    with pytest.raises(ValueError):
        f.candidates(*args)


@pytest.mark.parametrize("bad", [{"leaf": "place5;exit"}, {"leaf": "clkbuf_0"}, {"target": f._FAST},
                                 {"target": "BUFx3_ASAP7_75t_SL"}, {"input_ff": 0},
                                 {"master": f._LARGE}, {"load_ff": float("nan")}])
def test_filter_code_and_wrong_library(bad):
    plan = option()
    plan["buffer"].update(bad)
    with pytest.raises(ValueError):
        f.program(plan)


def test_two_swaps_one_incremental_route():
    plan = option()
    script = f.program(plan)
    assert script.count("swapMaster") == script.count("R2G72_EDIT") == 2
    assert script.count("isDoNotTouch") == script.count("isFixed") == 2
    assert script.count("-start_incremental") == script.count("-end_incremental") == 1
    assert script.index("-start_incremental") < script.rindex("swapMaster") < script.index("detailed_placement")
    assert script.index("check_placement") < script.index("-end_incremental")
    marks = ["R2G72_EDIT " + " ".join(x) for x in f._edits(plan)]
    f._verify_edit("\n".join(marks), plan)
    for bad in (marks[1:], marks + marks, marks[::-1]):
        with pytest.raises(ValueError):
            f._verify_edit("\n".join(bad), plan)


@pytest.mark.parametrize("issue", ["ok", "cap", "invert", "extra_pin"])
def test_pinned_liberty(tmp_path, monkeypatch, issue):
    plan = option()
    def cell(name, broken=False):
        cap = 0 if broken and issue == "cap" else f._CAP[name]
        fun = "!A" if broken and issue == "invert" else "A"
        extra = '    pin (B) {\n      direction : input;\n    }\n' if broken and issue == "extra_pin" else ""
        return f"""  cell ({name}) {{
    pin (Y) {{
      direction : output;
      function : "{fun}";
    }}
    pin (A) {{
      direction : input;
      capacitance : {cap};
    }}
{extra}  }}
"""
    data = gzip.compress((cell(f._FAST) + cell(f._SMALL, True)).encode())
    name = "test_INVBUF_RVT_FF.gz"
    (tmp_path / name).write_bytes(data)
    monkeypatch.setattr(f.probe, "KIT", f.ph._sha(data) + "  " + name)
    monkeypatch.setattr(f.base, "_verify_logic", lambda *_: "verified")
    if issue == "ok":
        proof = f._verify_logic(tmp_path, plan)
        assert proof["anchor"] == "verified" and proof["buffer"]["input_ff"] == [1.33316, .693513]
    else:
        with pytest.raises(ValueError):
            f._verify_logic(tmp_path, plan)


def test_lvs_ports():
    cdl = Path(__file__).resolve().parents[2] / (
        "r2g-skills/signoff-loop/assets/platforms/asap7/asap7sc7p5t_R_lvs_cells.cdl")
    cells = dict(re.findall(r"^\.SUBCKT (\S+) (.+)$", cdl.read_text(), re.M))
    assert all(cells[c].split() == cells[f._FAST].split() for c in f._CAP)


def test_exact_two_master_delta():
    plan = option()
    line = b" OR5x1_ASAP7_75t_R _0_ (.A(in), .Y(out));\n"
    buf = b" BUFx6f_ASAP7_75t_R place5 (.A(out), .Y(y));\n"
    old = line + buf
    one = old.replace(b"OR5x1", b"OR5x2")
    expected = one.replace(b"BUFx6f", b"BUFx3")
    prior = dict(expected_netlist=f.ph._sha(one))
    assert f._expected_netlist(old, plan, prior) == f.ph._sha(expected)
    for bad in [line, one, old + buf, old + line, old.replace(b".Y(y)", b".Y(other)")]:
        with pytest.raises(ValueError):
            f._expected_netlist(bad, plan, prior)


def test_gate_on_paired_slack_and_incurred_optimism():
    source = dict(audit=dict(observed=fixture()[0]["metrics"]))
    prior = dict(probes=[dict(observed=dict(setup_wns=3.47))], selected=0,
                 candidate=dict(metrics=dict(setup_wns=-.15)))
    def row(w, h=3):
        return dict(rc=0, observed=dict(setup_tns=min(0, w), setup_wns=w, hold_tns=min(0,h), hold_wns=h))
    assert f.required_slack(prior) == pytest.approx(3.62)
    rows = [row(3.61), row(10, -1)]
    assert f.select(source, prior, rows) is None
    assert f.select(source, prior, rows + [row(3.7), row(4.1)]) == 3
    prior["probes"][0]["observed"]["setup_wns"] = -1
    assert f.required_slack(prior) == 0
    assert f.select(source, prior, [row(-.2), row(0)]) is None
    with pytest.raises(ValueError):
        f.select(source, prior, [row(1)] * 5)


@pytest.mark.parametrize("bad", ["ok", "marker", "script", "status"])
def test_cheap_probe_on_clean_inputs(tmp_path, bad):
    plan = option()
    row = {}
    class Pipe:
        def _sh(self, jid, top, stage, cmd, p, *, timeout):
            assert 0 < timeout <= 90
            script = Path(cmd[-1])
            text = script.read_text()
            assert text.count("swapMaster") == 2
            assert text.index("read_db") < text.rindex("swapMaster") < text.index("read_spef")
            assert "write_db" not in text and "detailed_placement" not in text
            token = stage.removeprefix("probe72_")
            marks = ["R2G72_EDIT " + " ".join(x) for x in f._edits(plan)]
            results = (f"\nSTA52_BEGIN_{token}\ntns max 0\nworst slack max 4\n"
                       f"tns min 0\nworst slack min 2\nSTA52_END_{token}\n")
            if bad == "marker":
                marks.pop()
            if bad == "script":
                script.write_text("broken\n")
            (p / "agent_logs" / (stage + ".log")).write_text("\n".join(marks) + results)
            return 2 if bad == "status" else 0
    def run():
        f._estimate(Pipe(), "job", "dut", tmp_path, dict(odb="a",spef="b",sdc="c"),
                    tmp_path, "fake", [], plan, time.monotonic()+30, row)
    if bad == "ok":
        run()
        assert row["observed"]["setup_wns"] == 4 and row["edit"] == plan
    else:
        with pytest.raises(ValueError):
            run()


def records():
    original = snapshot(3, -20)
    current, report, trial, prior_report = pair()
    candidate = trial["candidate"]
    candidate.update(run="RUN_1", sta="sta1", spef="spef1")
    candidate["metrics"].update(snapshot(1, -6)["metrics"])
    prior_report = prior_report.replace(b"-4 slack", b"-3 slack")
    candidate.update(path_report=f.ph._sha(prior_report), diagnosis=f.diag.diagnose(prior_report.decode()))
    options = f.base.candidates(current, report)
    def fields(s):
        return {k:s["metrics"][k] for k in f.sta.FIELDS}
    source = dict(candidate=current, period=125, mapped=["x","y"], equivalence={"a": 1},
                  audit=dict(observed=fields(current), inputs=dict(odb="old")),
                  signed=dict(edges_ps=[125]), candidate_clock=dict(clock_port="clk"))
    prior = fields(candidate)
    metrics = candidate["metrics"]
    plan = trial["plan"]
    data = b" OR5x1_ASAP7_75t_R _0_ (.A(in), .Y(out));\n BUFx6f_ASAP7_75t_R place5 (.A(out), .Y(y));\n"
    changed = f.base._expected_netlist(data, plan)
    trial.update(status="eligible", source=f.ev.digest(source), original=f.ev.digest(original),
                 inputs=source["audit"]["inputs"], period=125, incumbent=f.ev.digest(current),
                 options=options, probes=[dict(edit=plan, observed=prior, rc=0)], selected=0,
                 restored=True, applied=False, hook=f.timing.digest(f.base.program(plan)),
                 verdict=dict(dual_clean=True), decision=f.port.compare(original, current, candidate),
                 screen=dict(risks=[], run=candidate["run"], sta=candidate["sta"], observed=prior),
                 candidate_clock=dict(clock_port="clk"), reference_netlist=f.ph._sha(data),
                 signed=dict(gds=metrics["gds"], report=metrics["report"], run=candidate["run"],
                             lvs="CORRECT", drc=0, rules=334, edges_ps=[125]),
                 audit=dict(ok=True, error=None, rc=0, run=candidate["run"], source=f.ev.digest(candidate),
                            inputs=dict(sdc=candidate["applied"], spef=candidate["spef"]),
                            expected=prior, observed=prior, delta={k:0 for k in prior}, risks=[]),
                 expected_netlist=changed,
                 equivalence=dict(mapped_proof=f.ev.digest(source["equivalence"]), mapped=source["mapped"],
                                  method="one_rvt_master_identical_function_and_wiring",
                                  edit=plan, final_sha256=changed))
    trial["proof"] = f.ev.digest(trial)
    return original, source, trial, report, prior_report, data


@pytest.mark.parametrize("issue", ["ok", "seal", "proof", "sources", "clock", "lvs", "declined", "sta"])
def test_prior_must_be_signed_and_eligible(issue):
    original, source, prior, report, _, _ = records()
    if issue == "ok":
        f.validate_prior(original, source, prior, report)
        return
    if issue == "sources":
        prior["source"] = "wrong"
    if issue == "proof":
        prior["equivalence"]["mapped_proof"] = "wrong"
    if issue == "clock":
        prior["signed"]["edges_ps"] = [150]
    if issue == "lvs":
        prior["signed"]["lvs"] = "unknown"
    if issue == "declined":
        prior["decision"]["accepted"] = False
    if issue == "sta":
        prior["audit"]["ok"] = False
    prior.pop("proof")
    prior["proof"] = f.ev.digest(prior) if issue != "seal" else "bad"
    with pytest.raises(ValueError):
        f.validate_prior(original, source, prior, report)


@pytest.mark.parametrize("fault", ["success", "failure", "cancel", "skipped", "publication",
                                   "wrong_netlist", "wrong_report", "no_margin", "expired"])
def test_shadow_always_restores_b(project, monkeypatch, fault):
    original, source, prior, report, prior_report, data = records()
    (project/"metadata.json").write_text(json.dumps(dict(top="dut", platform="asap7")))
    folder = project / "backend/RUN_0"
    (folder/"reports_orfs").mkdir()
    (folder/"reports_orfs/6_finish.rpt").write_bytes(report)
    (folder/"results/6_final.v").write_bytes(data if fault != "wrong_netlist" else b"!")
    monkeypatch.setattr(f.port.native, "site", lambda: None)
    monkeypatch.setattr(f.port.native, "check_environment", lambda: None)
    monkeypatch.setattr(f.port.native, "observe", lambda p: source["candidate"])
    monkeypatch.setattr(f.base, "_source", lambda *a: folder)
    monkeypatch.setattr(f, "_probe", lambda *a: None if fault=="no_margin" else a[-3][0])
    calls = []
    def fake_route(*args):
        calls.append(args[7])
        assert fault not in ("skipped", "publication", "wrong_netlist", "wrong_report", "no_margin")
        p = args[3]
        f.port.native.isolate_signoff(p)
        (p/"reports/verdict").write_text("new")
        (p/"backend/RUN_1").mkdir()
        (p/"constraints/config.mk").write_text("new")
        if fault == "failure":
            raise ValueError("proof failed")
        if fault == "cancel":
            raise f.pipeline.Cancelled("cancelled")
        if fault == "expired":
            now = time.monotonic()
            monkeypatch.setattr(f.time, "monotonic", lambda: now+80)
        args[-1].update(status="eligible")
    monkeypatch.setattr(f, "_route", fake_route)
    def run():
        return f.finish(object(), "job", "dut", project, original=original, source=source, prior=prior,
                        prior_report=prior_report if fault!="wrong_report" else b"!",
                        deadline=time.monotonic() + (1 if fault == "skipped" else 60),
                        apply=fault=="publication")
    if fault == "cancel":
        with pytest.raises(f.pipeline.Cancelled):
            run()
    elif fault == "publication":
        with pytest.raises(ValueError):
            run()
    else:
        rec = run()
        f.audit.sealed(rec)
        expected = "eligible" if fault=="success" else ("skipped" if fault in ("skipped","no_margin") else "failed")
        assert rec["status"] == expected
        assert rec["restored"] and not rec["applied"]
    assert len(calls) == int(fault in ("success","failure","cancel","expired"))
    assert not (project/"backend/RUN_1").exists()
    assert (project/"reports/verdict").read_text() == "RUN_0"
    assert (project/"constraints/config.mk").read_text() == "export ABC_AREA = 1\n"


def test_screen_against_protected_not_just_structural_parent():
    original, source, prior, *_ = records()
    clean = snapshot(4, 0)["metrics"]
    assert f.guard_risks(original, prior, clean) == []
    assert f.guard_risks(original, prior, snapshot(4, -1)["metrics"]) == ["setup_still_open"]
    assert "power" in f.guard_risks(original, prior, dict(clean, power=1.11))
    assert "setup_tns" in f.guard_risks(original, prior, snapshot(4, -7)["metrics"])
    assert not f.port.joint.timing_risks(source["candidate"]["metrics"], snapshot(4, -7)["metrics"])


def test_duplicate_or_over_budget_estimates_fail_before_runtime():
    original, source, prior, report, after, _ = records()
    options = f.candidates(source["candidate"], report, prior, after)
    for bad in ([], options * 2, options * 3, [dict(options[0], anchor=dict(prior["plan"], leaf="_9_"))]):
        with pytest.raises(ValueError, match="invalid probe set"):
            f._probe(None, None, None, None, None, source, prior, bad, 100, {})
