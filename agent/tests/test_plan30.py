"""Synthetic full exports and an in-memory project. No model or worker."""
import json

import pytest

from r2g_agent import harness_lab as lab, harness_physical as ph
from tools import rsi_joint_plan as plan
from test_forge27 import lab_db
from test_physical27 import exports, write


def _clean(path, tns):
    r = json.loads((path / "result.json").read_bytes())
    for name in ("proof/signoff.json", "signoff.log", "sta.json"):
        entry = json.loads((path / name).read_bytes())
        if name == "sta.json":
            entry["finish__timing__setup__tns"] = tns
        else:
            entry.update(drc="clean", drc_results=0)
            if name.startswith("proof"):
                entry["drc_violations"] = {}
        r["artifacts"][name] = write(path / name, entry)
    write(path / "result.json", r)


@pytest.fixture
def inputs(tmp_path, exports, lab_db, monkeypatch):
    p, ctrl, prior = exports
    split, _, _ = lab_db
    archive = tmp_path / "archive"
    (archive / "artifacts").mkdir(parents=True)
    base = ph.verify(ctrl, p)["metrics"]
    p["baseline"]["metrics"] = {k: v for k, v in base.items()
                                if k not in ("report", "gds", "power", "area", "leakage")}
    p["baseline"]["ppa"].update({k: base[k] for k in ("power", "area", "leakage")})
    _clean(ctrl, -4)
    _clean(prior, -2.5)
    monkeypatch.setattr(plan.rsi_runs, "load_runs", lambda root: [p] if root == archive else [])
    return dict(archive=archive, case=p["case"], split=split, control=ctrl), prior, p


def test_bounded_and_redacted(inputs):
    args, _, p = inputs
    result = plan.preflight(**args, order="light", limit=88, budget=175)
    assert result["dry_run"] and not result["promotion_authorized"]
    assert result["reserved_s"] == 88 and result["condition"] == "tns_only"
    req, = result["requests"]
    assert req == lab.request(p, "/work", "light", req["program"], 88, split=args["split"])
    assert result["model_task"]["delta"]["setup_tns"] == -1
    assert not any(s in json.dumps(result["model_task"]) for s in ("C00001", "/work", "M5", p["receipt"]))
    assert result["project"] == result["incumbent"]["receipt"] == p["receipt"]


def test_incumbent_survives_shorter_new_timeout(inputs):
    args, prior, p = inputs
    result = plan.preflight(**args, prior=[prior], limit=5)
    assert result["incumbent"]["id"] == "auto1"
    assert result["prior"] == [result["incumbent"]["receipt"]]
    assert result["requests"] == [] and result["model_task"] is None
    with pytest.raises(ValueError, match="duplicate"):
        plan.preflight(**args, prior=[prior, prior])


def test_no_task_when_safe_or_out_of_budget(inputs):
    args, _, _ = inputs
    assert plan.preflight(**args, budget=239)["model_task"] is None
    _clean(args["control"], -2.5)
    result = plan.preflight(**args)
    assert result["incumbent"]["id"] == "control" and not result["requests"]
    assert result["model_task"] is None


@pytest.mark.parametrize("target", ["archive", "control", "split", "prior", "source", "blocked", "compact"])
def test_refuse_substitution_or_incomplete_export(inputs, tmp_path, target):
    args, prior, p = inputs
    if target in ("archive", "control", "split"):
        alias = tmp_path / "alias"
        alias.symlink_to(tmp_path)
        args[target] = alias / args[target].relative_to(tmp_path)
    elif target == "prior":
        (prior / "eco.tcl").write_text("exit")
        args["prior"] = [prior]
    elif target == "source":
        path = args["control"]
        q = json.loads((path / "request.json").read_bytes())
        r = json.loads((path / "result.json").read_bytes())
        r["request"] = write(path / "request.json", dict(q, source="/work//C00001"))
        write(path / "result.json", r)
    elif target == "blocked":
        p["aliases"] = ["reserved"]
    else:
        (args["control"] / "6_final.gds").unlink()
    with pytest.raises(ValueError):
        plan.preflight(**args)


def test_cli_no_overwrite(inputs, tmp_path):
    args, _, _ = inputs
    out = tmp_path / "plan.json"
    argv = [word for k, v in dict(args, output=out).items() for word in ("--" + k, str(v))]
    plan.main(argv)
    assert out.stat().st_mode & 0o077 == 0
    assert len(json.loads(out.read_text())["requests"]) == 2
    with pytest.raises(FileExistsError):
        plan.main(argv)
