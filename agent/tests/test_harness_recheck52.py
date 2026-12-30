"""Offline STA cross-check fixtures, never invoke an EDA binary."""
import json
from pathlib import Path
import re

import pytest

from r2g_agent import harness_recheck52 as sta, pipeline
from test_harness_branch50 import setup, write


OUTPUT = """tns max -12.00000
worst slack max -3.00000
tns min 0.00000
worst slack min 0.00000"""


class Fake:
    def __init__(self):
        self.calls = []
        self.rc = 0
        self.output = OUTPUT
        self.before_return = None

    def _sh(self, jid, name, stage, cmd, project, timeout):
        self.calls.append((jid, name, stage, cmd, project, timeout))
        assert jid == "job" and name == "design" and stage == "recheck52"
        assert 0 < timeout < 180
        assert cmd[:-1] == ["/fake/openroad", "-threads", "1", "-no_init", "-no_splash", "-exit"]
        script = Path(cmd[-1])
        text = script.read_text()
        assert f"read_db {{{project}/backend/RUN_base/results/6_final.odb}}" in text
        assert f"read_sdc {{{project}/backend/RUN_base/results/6_final.sdc}}" in text
        assert f"read_spef {{{project}/backend/RUN_base/rcx/6_final.spef}}" in text
        assert "estimate_parasitics" not in text and "set_propagated_clock [all_clocks]" in text
        assert all(q in text for q in sta.probe.QUERY)
        nonce, = re.findall(r"puts STA52_BEGIN_([0-9a-f]+)", text)
        with (project / "agent_logs/recheck52.log").open("a") as f:
            if self.output is not None:
                print("STA52_BEGIN_" + nonce, self.output, "STA52_END_" + nonce, sep="\n", file=f)
        if self.before_return:
            self.before_return(script)
        return self.rc


@pytest.fixture
def project(setup, monkeypatch):
    _, path, _ = setup
    run = path / "backend/RUN_base"
    shared = dict(platform="asap7", flow_variant=path.name, run_tag=run.name)
    write(run/"run-meta.json", dict(shared, make_status=0, finish_completed=True, design_name="design"))
    odb = write(run/"results/6_final.odb", "sample")
    write(run/"stage_artifact_manifest.jsonl",
          dict(shared, stage="finish", status=0, design="design", artifact="6_final.odb", sha256=odb))
    for folder in (path, run):
        write(folder/"rcx/6_final.spef", '*SPEF "ieee 1481-1999"\n*DESIGN "design"\n*DESIGN_FLOW "X"\n')
    for key in ("R2G_DEF", "R2G_SPEF", "R2G_ODB"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(sta.probe, "toolchain", lambda: (Path("/kit"), Path("/fake/openroad"), []))
    return Fake(), path, sta.native.observe(path)


def run(project, **kwargs):
    pipe, path, snap = project
    receipt = sta.recheck(pipe, "job", "design", path, snap, **kwargs)
    json.dumps(receipt, allow_nan=False)
    return receipt


def test_separate_reads_on_the_same_signed_design(project):
    pipe, path, snap = project
    write(path/"agent_logs/recheck52.log", "[ERROR stale]\n")
    before = {p: p.read_bytes() for p in path.rglob("*") if p.is_file() and "agent_logs" not in p.parts}
    a, b = run(project), run(project)
    assert len(pipe.calls) == 2 and a["folder"] != b["folder"]
    for row in (a, b):
        assert row["ok"] and not row["risks"] and row["error"] is None
        assert row["expected"] == row["observed"] and row["expected"]["setup_tns"] == -12
        assert row["source"] == sta.ev.digest(snap) and row["delta"] == dict.fromkeys(sta.FIELDS, 0.)
        assert row["inputs"]["spef"] == snap["spef"] and row["inputs"]["sdc"] == snap["applied"]
        assert row["log"] == sta.cache.file_digest(path/row["folder"]/"check.log")
        assert row["script"] == sta.cache.file_digest(path/row["folder"]/"check.tcl")
    assert before == {p: p.read_bytes() for p in path.rglob("*") if p.is_file() and "agent_logs" not in p.parts}


@pytest.mark.parametrize("fault", [
    "odb", "spef", "sdc", "manifest", "stage", "corner", "stale", "foreign_top",
    "platform", "link", "linked_log", "tool_env", "host", "timeout",
])
def test_refuse_before_new_process(project, fault, monkeypatch):
    pipe, path, snap = project
    folder = path/"backend/RUN_base"
    if fault in ("odb", "sdc", "spef"):
        write(folder/("rcx" if fault == "spef" else "results")/("6_final." + fault), "changed")
    elif fault == "manifest":
        write(folder/"stage_artifact_manifest.jsonl", "{}\n")
    elif fault == "stage":
        f = folder/"stage_artifact_manifest.jsonl"
        write(f, f.read_text()+"\n"+f.read_text())
    elif fault == "corner":
        write(folder/"logs/6_report.log", "read_liberty wrong\n")
    elif fault == "stale":
        snap["metrics"]["setup_wns"] = -4.
    elif fault == "foreign_top":
        for d in (path, folder):
            snap["spef"] = write(d/"rcx/6_final.spef", '*DESIGN "another_top"\n')
    elif fault == "platform":
        f = folder/"run-meta.json"
        write(f, dict(json.loads(f.read_text()), platform="nangate45"))
    elif fault == "link":
        f = folder/"results/6_final.odb"
        f.rename(f.with_name("other.odb"))
        f.symlink_to("other.odb")
    elif fault == "linked_log":
        (path/"agent_logs").symlink_to("reports")
    elif fault == "tool_env":
        monkeypatch.setenv("R2G_SPEF", "/external.spef")
    elif fault == "host":
        monkeypatch.setattr(sta.native, "site", lambda: sta.check(False, "not 203"))
    row = run(project, timeout=0 if fault == "timeout" else 180)
    assert not row["ok"] and row["error"] and not pipe.calls


@pytest.mark.parametrize("output", [
    None, "tns max -12", OUTPUT + "\ntns max -13", OUTPUT.replace("-12", "12"),
    OUTPUT.replace("-12.00000", "nan"), OUTPUT.replace("-12.00000", "1e999"),
    OUTPUT.replace("tns min", "tns max"), "[WARNING STA-0100] missing net\n" + OUTPUT,
    "[ERROR STA-1001] failed\n" + OUTPUT,
])
def test_incomplete_or_unsafe_output(project, output):
    pipe = project[0]
    assert run(project)["ok"]
    pipe.output = output
    row = run(project)
    assert not row["ok"] and row["error"] and not row["observed"]


@pytest.mark.parametrize("fault", ["timeout", "script", "changed_odb", "changed_report"])
def test_command_failure_or_mutation(project, fault):
    pipe, path, _ = project
    if fault == "timeout":
        pipe.rc = 124
    elif fault == "script":
        pipe.before_return = lambda script: write(script, "exit 0")
    elif fault == "changed_odb":
        pipe.before_return = lambda _: write(path/"backend/RUN_base/results/6_final.odb", "changed")
    else:
        pipe.before_return = lambda _: write(path/"reports/signoff_manifest.json", {})
    row = run(project)
    assert len(pipe.calls) == 1 and not row["ok"] and row["error"]


@pytest.mark.parametrize("signal", [pipeline.DesignBudgetExpired, pipeline.Cancelled,
                                    pipeline.StopUnconfirmed, pipeline.ShuttingDown])
def test_stop_signals_propagate(project, signal):
    def abort(_):
        raise signal()

    project[0].before_return = abort
    with pytest.raises(signal):
        run(project)


def test_small_errors_and_sign_changes(project):
    pipe = project[0]
    pipe.output = OUTPUT.replace("-12.00000", "-12.00004").replace("slack min 0.00000", "slack min 0.00001")
    assert run(project)["ok"]
    pipe.output = OUTPUT.replace("-12", "-11").replace("slack min 0.00000", "slack min -0.00001")
    row = run(project)
    assert not row["ok"] and row["error"] is None
    assert row["risks"] == ["setup_tns", "hold_wns"] and row["delta"]["setup_tns"] == 1
    before = dict.fromkeys(sta.FIELDS, -123456.)
    assert sta.compare(before, dict(before, setup_tns=-123456.4))[1] == []
    assert sta.compare(before, dict(before, hold_tns=-123451.5))[1] == ["hold_tns"]
