"""Probe unit tests never invoke OpenROAD or the remote worker."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from tools import rsi_eco_probe as probe
from r2g_agent import harness_forge as forge


@pytest.fixture
def site(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    flow = tmp_path/"orfs"
    monkeypatch.setattr(probe, "worker", SimpleNamespace(ORFS=flow, __file__=__file__, run=None))
    spec = dict(case="C01131", source="/fixture/C01131", report="a"*64, gds="b"*64,
                config="c"*64, id="model", limit=10, program=forge.build([["setup", 19, 66]]))
    ref = tmp_path/spec["case"]/"control"

    def write(path, text):
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(text)
        return probe.sha(path)

    monkeypatch.setattr(probe,"ROUTE",write(flow/"flow/scripts/global_route.tcl","test"))
    control = dict(spec,id="control",program=None)
    old = dict(case=spec["case"],id="control",ok=True,sources={},top="example",
               binary=write(flow/"tools/install/OpenROAD/bin/openroad","bin"),
               request=write(ref/"request.json",json.dumps(control)),
               config=write(ref/"config.mk","config"),worker=probe.sha(Path(probe.worker.__file__)),
               checkpoint={n: write(ref/"work/results/asap7/example/base"/n,n)
                           for n in ("4_cts.odb","4_cts.sdc")})
    write(ref/"result.json",json.dumps(old))
    calls = []

    def execute(args, log, env, deadline, cwd):
        calls.append(args)
        assert args[-1] == "do-5_1_grt" and "-j1" in args and "NUM_CORES=2" in args
        assert env["OMP_NUM_THREADS"] == "2" and env["HOME"] == str(log.parent)
        assert "PRE_GLOBAL_ROUTE_TCL="+str(log.parent/"inspect.tcl") in args
        text = (log.parent/"inspect.tcl").read_text()
        assert text.endswith("exit 0\n") and text.count("write_verilog ") == text.count("write_def ") == 2
        assert text.index("before.v") < text.index(forge.tcl(spec["program"])) < text.index("after.def")
        assert log.parent == tmp_path/"probes"/spec["case"]/spec["id"]
        for n in ("before.def","before.v","after.def","after.v"):
            (log.parent/n).write_text(n)
        log.write_text("R2G_ECO_BEGIN\nR2G_ECO_END\nR2G_PROBE_EXIT\n")
    monkeypatch.setattr(probe.worker,"run",execute)
    return tmp_path,spec,calls


def test_offline_hint_never_requires_or_launches_the_site_worker(tmp_path, monkeypatch):
    monkeypatch.setattr(probe, "worker", None)
    assert probe.hint({})["status"] == "unavailable"
    with pytest.raises(ValueError, match="private site worker"):
        probe.probe(tmp_path, {})
    assert not list(tmp_path.iterdir())


def test_bound_execution_cached_once_byte_comparison_only(site):
    root, spec, calls = site
    r = probe.probe(root,spec)
    assert r["ok"] and not r["signoff"] and not r["cached"] and r["seconds"] > 0
    assert probe.probe(root,spec) == dict(r,cached=True)
    assert len(calls) == 1
    assert probe.hint(r)["status"] == "distinct"
    match = dict(r,id="candidate")
    assert probe.hint(match,[r]) == dict(status="duplicate",matches=["model"],signoff=False)
    assert probe.hint(dict(match,after=r["before"]))["status"] == "same_as_cts"
    for update in (dict(control="1"*64),dict(before=r["after"]),dict(case="C00000"),
                   dict(after=dict(r["after"],v="1"*64))):
        assert not probe.hint(dict(match,**update),[r])["matches"]
    with pytest.raises(ValueError, match="different probe"):
        probe.probe(root,dict(spec,program=forge.build([["power", 5]])))
    (root/"probes"/spec["case"]/spec["id"]/"after.v").write_text("changed")
    with pytest.raises(ValueError, match="changed cache"):
        probe.probe(root,spec)


@pytest.mark.parametrize("bad", ["program","report","checkpoint","limit","route"])
def test_invalid_input_cannot_start_worker(site,bad):
    root,spec,calls = site
    s = deepcopy(spec)
    if bad == "program":
        s["program"]["steps"][0][1] = "1; puts BAD"
    elif bad == "report":
        s["report"] = "0"*64
    elif bad == "checkpoint":
        (root/s["case"]/"control/work/results/asap7/example/base/4_cts.sdc").write_text("changed")
    elif bad == "route":
        (root/"orfs/flow/scripts/global_route.tcl").write_text("changed")
    r = probe.probe(root,s,limit=61 if bad=="limit" else 10)
    assert "error" in r and not r["ok"] and not calls
    assert probe.hint(r)["status"] == "unavailable"


def test_timeout_recorded_and_never_retried_silently(site,monkeypatch):
    root,spec,calls = site
    def timeout(*args):
        calls.append(True)
        raise subprocess.TimeoutExpired("probe", 1)
    monkeypatch.setattr(probe.worker,"run",timeout)
    r = probe.probe(root,spec,limit=1)
    assert not r["ok"] and "timed out" in r["error"] and r["seconds"] > 0
    assert probe.probe(root,spec,limit=1) == dict(r,cached=True)
    assert len(calls) == 1


def test_output_never_escapes_probes(site):
    root,spec,calls = site
    with pytest.raises(ValueError):
        probe.probe(root,dict(spec,id="../../bad"))
    (root/"probes").symlink_to(root/spec["case"],target_is_directory=True)
    with pytest.raises(ValueError):
        probe.probe(root,spec)
    assert not calls


def test_changed_site_cannot_reuse_success(site):
    root,spec,calls = site
    r = probe.probe(root,spec)
    assert r["ok"]
    for change in (dict(site="0"*64),dict(after=None),dict(checkpoint={}),dict(control=None)):
        assert probe.hint(dict(r,**change))["status"] == "unavailable"
    (root/"orfs/tools/install/OpenROAD/bin/openroad").write_text("changed")
    with pytest.raises(ValueError, match="site drift"):
        probe.probe(root,spec)
    assert len(calls) == 1
