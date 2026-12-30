"""R74 software-only fault injection. All candidate reports below are synthetic."""
from copy import deepcopy
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from r2g_agent import harness_assets74 as model, rsi_evidence as ev
from test_harness_components60 import setup_bank
import test_harness_control70 as f

A, B = model.KEYS


@pytest.mark.parametrize("filename", model.Assets.SLOTS)
def test_bounded_load_fallback_and_no_automatic_authority(filename):
    bank, old, tasks, card = setup_bank()
    repo = model.Assets(card, expected=card["version"])
    trial = repo.isolate(filename)
    pair = repo.read(trial, tasks, max_calls=3)
    left, right = (repo.material(trial, tasks, max_calls=3, candidate=b) for b in (False, True))
    assert pair["state"] == "isolated" and left["version"] == old["version"]
    assert not right["promotion_authorized"] and repo.restore(trial) == bank.baseline()
    assert left["version"] != right["version"]
    if filename == "schedule.json":
        assert left["scheduled"] != right["scheduled"] and left["inputs"] == right["inputs"]
    else:
        assert left["scheduled"] == right["scheduled"] and left["inputs"] != right["inputs"]
    for tag in right["scheduled"]:
        assert left["inputs"][tag]["limit_s"] == right["inputs"][tag]["limit_s"]
    # Even a recomputed digest cannot turn a trial into a free-form directive.
    trial["candidate"]["controls"]["limit_s"] = 99999
    trial["proof"] = ev.digest({k: v for k, v in trial.items() if k != "proof"})
    with pytest.raises(ValueError):
        repo.material(trial, tasks, max_calls=3, candidate=True)
    assert repo.bank.baseline() == old


def test_cross_asset_substitution():
    bank, old, tasks, card = setup_bank()
    repo = model.Assets(card, expected=card["version"])
    trial = repo.isolate("critical.tcl")
    trial["candidate"] = bank.change(trial["candidate"], "guide")
    trial["proof"] = ev.digest({k: v for k, v in trial.items() if k != "proof"})
    with pytest.raises(ValueError):
        repo.read(trial, tasks, max_calls=3)
    assert repo.bank.baseline() == old
    with pytest.raises(ValueError):
        repo.isolate("evaluator.py")
    with pytest.raises(ValueError):
        repo.read(repo.isolate("recipe.json"), [dict(tasks[0], scope={})], max_calls=1)


@pytest.fixture
def lab(monkeypatch):
    path = Path(__file__).resolve().parents[2] / "experiments/rsi70/assets74.py"
    if not path.is_file():
        pytest.skip("requires development experiment controller")
    spec = importlib.util.spec_from_file_location("assets74_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "time", SimpleNamespace(time=lambda: 100.))
    return module


def save(path, row):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(row))
    return sha256(path.read_bytes()).hexdigest()


def repeat(data):
    return model.seal(**{k: v for k, v in data.items() if k != "proof"})


def logs(stages):
    calls = [f.call(stage) for stage in stages]
    for c in calls:
        c["sha256"] = ev.digest(c)
    return calls


def base(root, i, *, family=None, rtl=None, skipped=None, rules=None):
    t = f"Q{i + 5:05d}"
    phase = next((s for s, rr in model.SPLITS.items() if i in rr), "accept")
    h = ev.digest(rtl or ["source", i])
    q = dict(tag=t, family=family or f"family-{i}", hashes=[h], top="top",
             platform="asap7", url=f"Q{i}")
    row = dict(case=q, tag=t, top=q["top"], order=i, family=q["family"], scope=phase,
               cells=10000, clock=125., side=62, calibration=ev.digest(q))
    registration = save(root / "registration" / (t + ".json"), row)
    b = {k: row[k] for k in ("family", "scope", "clock", "cells", "top", "tag")}
    b.update(path=str(root / "state/workspace" / ("r70"+t) / ("top__r70"+t)), group="base",
             enrollment=registration, begin=80., end=99., limit=7200, cpu=5., error=None)
    if skipped == "failed":
        b.update(status="failed", calls=logs(["flow"]), error="synthetic timeout")
    else:
        p = f.f.snapshot("RUN_parent"+t, ev.digest(["sdc", i]))
        p.update(geometry=dict(core=3500., die=62**2), rtl={"rtl/main.v": h})
        if skipped:
            p["metrics"].update(setup_tns=0., setup_wns=2., setup_violating_endpoints=0)
        if rules:
            p["metrics"].update(drc_rules=rules, drc_violations=sum(rules.values()))
        dummy = deepcopy(p)
        dummy["run"] += "_dummy"
        witness = f.signed(dummy, p, A)
        calls = logs(["flow", "flow", "signoff", "recheck52"])
        witness["audit"].update(log=calls[-1]["sha256"])
        b.update(status="verified", parent=p, rtl=p["rtl"], calls=calls, audit=witness["audit"],
                 signed=witness["signed"], binding=witness["candidate_clock"],
                 mapped=ev.digest("old"), scout={"mapped": ev.digest("old")})
    b = model.seal(**b)
    save(root / "readings" / t / "base/result.json", b)
    return b


def arm(lab, root, p, b, key, *, bad=False, missing=False, ticket=None, late=False,
        slow=False, failed=False):
    t, g = b["tag"], lab.GROUPS[key]
    start = 101. if key == A else 120.
    folder = root / "readings" / t / g
    x = {k: b[k] for k in ("family", "scope", "clock", "cells", "top", "tag", "path",
                            "enrollment", "limit")}
    x.update(reference=b["proof"], group=g, begin=start, end=start+12., restored=True,
             cpu=4. if slow else 3., calls=logs(["flow", "equivalence56", "signoff", "recheck52"]))
    if failed:
        x.update(status="failed", error="synthetic timeout", calls=logs(["flow"]))
    else:
        if ticket:
            r = {}
            ticket.bind(r)
        else:
            r = dict(status="skipped", applied=False, signoff64=dict(key=key, source=p["source"]))
        if not missing:
            lab.bind(p, key, r)
        s = deepcopy(b["parent"])
        s["run"] = "RUN_"+t+g
        good = (key != p["fixed"]) != bad
        s["metrics"].update(gds=ev.digest([t, key, "gds"]), report=ev.digest([t, key, "report"]),
                            drc_rules={}, drc_violations=0, setup_wns=-10. if good else -15.,
                            setup_tns=-30. if good else -75.)
        r.update(f.signed(b["parent"], s, key))
        r["audit"].update(log=x["calls"][-1]["sha256"])
        r["files"] = {"rsi55.lef": lab.LEF, "config.mk": ev.digest("config"),
                      "rsi55.tcl": lab._mapping(key, folder / "orfs/flow/scripts/synth.tcl")}
        if ticket:
            r["control70"] = ticket.finish(r, calls=x["calls"], cpu_s=2., restored=True,
                                             receipt=ev.digest(r))
        else:
            status, gain, closed = f.c.outcome(b["parent"], 125., key, r, x["calls"],
                                                restored=True, apply=False)
            r["control70"] = dict(status=status, gain=gain, closed=closed,
                                  ticket=ev.digest([g, t]), cpu_s=2., usable=not late,
                                  on_time=not late, receipt=ev.digest(r))
        x.update(status=r["status"], error=None, structural=r)
    receipt = model.seal(**x)
    save(folder / "result.json", receipt)
    return receipt


def process(root, lab, study, i, *, bad=False, skipped=None, rules=None):
    b = base(root, i, skipped=skipped, rules=rules)
    p = study.plan(b["tag"])
    arms = {k: arm(lab, root, p, b, k, bad=bad) for k in p["keys"]}
    return study.settle(b["tag"], arms)


@pytest.mark.parametrize("baseline", (A, B))
def test_phase_boundary_activation_scope_and_rollback(lab, tmp_path, baseline):
    s = lab.Study(tmp_path, baseline)
    other = A if baseline == B else B
    for i in range(12):
        r = process(tmp_path, lab, s, i, skipped="failed" if i == 3 else None)
        assert r["selected"] == baseline
    proposal = s.close("discover")
    assert proposal["state"] == "proposed" and len(proposal["wins"]) == 11
    assert proposal["costs"]["study_cpu_s"] == 33.
    assert s.summary()["active"]["selected"] == baseline
    assert lab.Study(tmp_path, baseline).close("discover") == proposal
    for i in range(12, 24):
        r = process(tmp_path, lab, s, i, skipped="clean" if i >= 18 else None)
        assert r["selected"] == baseline and not r["changed"]
    assert s.close("validate")["state"] == "activated"
    assert s.summary()["active"]["selected"] == other
    for i in range(24, 30):
        r = process(tmp_path, lab, s, i, rules={"M5.S.1": 1} if i == 24 else None,
                    bad=i == 29 and baseline == B)
        assert r["changed"] == (i != 24)
        assert r["selected"] == (baseline if i == 24 else other)
    result = s.close("reuse")
    assert result["state"] == ("rolled_back" if baseline == B else "replicated")
    assert len(result["gains_in_reuse"]) == (4 if baseline == B else 5)
    assert result["costs"]["monitor_cpu_s"] == 15.
    summary = lab.Study(tmp_path, baseline).summary()
    assert summary["complete"] and not summary["pending"]
    assert summary["active"]["selected"] == (baseline if baseline == B else other)
    assert summary["costs"]["physical_cpu_s"] == 30*5. + (11*2+6*2+5*2+1)*3.
    assert summary["costs"]["study_cpu_s"] == 51.
    assert result["rejected"] == ({"Q00034": ["no_gain", "setup_tns", "setup_wns"]}
                                    if baseline == B else {})


def test_real_control70_dispatch_and_partial_receipts(lab, tmp_path):
    b = base(tmp_path, 0)
    t = b["tag"]
    s = lab.Study(tmp_path)
    p = s.plan(t)
    for k in (B, A):
        opts = f.h.operator(f.env(tmp_path, parents=[b["parent"]], STRATEGY="fixed",
                                  BASELINE=k, STATE=str(tmp_path / (k + ".db"))))
        ctl = f.c.Controller(opts)
        ticket = f.begin(ctl, parent=b["parent"])
        x = arm(lab, tmp_path, p, b, k, ticket=ticket)
        r = lab.Study(tmp_path).settle(t, {k:x})
        assert r["complete"] == (k == A)
        assert r == s.settle(t, {k:x})
        assert ctl.audit()["usable"] == 1
    assert s.plan(t) == p and s.summary()["costs"]["physical_cpu_s"] == 11.
    with pytest.raises(ValueError, match="incomplete"):
        s.close("discover")
    with pytest.raises(ValueError, match="changed baseline"):
        lab.Study(tmp_path, B).plan(t)



@pytest.mark.parametrize("why", ("failed", "missing", "late", "slow"))
def test_non_votes_are_billed_without_imputed_quality(lab, tmp_path, why):
    b = base(tmp_path, 0)
    s = lab.Study(tmp_path)
    p = s.plan(b["tag"])
    arms = {k: arm(lab, tmp_path, p, b, k, **{why: k == B}) for k in (A, B)}
    result = s.settle(b["tag"], arms)
    witness = result["arms"][B]
    if why == "slow":
        assert result["verdict"] == "blocked" and result["reasons"] == ["more_expensive"]
    else:
        assert result["verdict"] == "unconfirmed"
        assert witness["gain"] is witness["closed"] is None
    assert s.summary()["costs"]["physical_cpu_s"] == (12. if why == "slow" else 11.)


@pytest.mark.parametrize("point", ("command", "mapping", "binding", "history", "clock", "restored"))
def test_no_vote_from_rebound_evidence(lab, tmp_path, point):
    b = base(tmp_path, 0)
    t = b["tag"]
    s = lab.Study(tmp_path)
    p = s.plan(t)
    earlier = arm(lab, tmp_path, p, b, A)
    x = arm(lab, tmp_path, p, b, B)
    r = x["structural"]
    if point == "command":
        x["calls"][0]["command_id"] = earlier["calls"][0]["command_id"]
    elif point == "mapping":
        r["files"]["rsi55.tcl"] = earlier["structural"]["files"]["rsi55.tcl"]
    elif point == "binding":
        r["assets74"]["version"] = "6"*64
        r["control70"]["receipt"] = ev.digest({k:v for k,v in r.items() if k != "control70"})
    elif point == "history":
        x["begin"] = 98.
    elif point == "clock":
        r["original_clock"]["clock_port"] = "changed"
    else:
        x["restored"] = False
    x = repeat(x)
    save(tmp_path / "readings" / t / "leader/result.json", x)
    with pytest.raises(ValueError):
        s.settle(t, {A:earlier, B:x})
    assert s.summary()["pending"] == [t]
    assert not s.summary()["rows"][t]["arms"]


def test_guard_against_retroactive_assignment(lab, tmp_path):
    b = base(tmp_path, 0)
    s = lab.Study(tmp_path)
    (tmp_path / "readings" / b["tag"] / "leader").mkdir()
    with pytest.raises(ValueError, match="already started"):
        s.plan(b["tag"])


def test_duplicated_sources_future_phases_and_acceptance_are_excluded(lab, tmp_path):
    s = lab.Study(tmp_path)
    t = base(tmp_path, 0)["tag"]
    s.plan(t)
    with pytest.raises(ValueError, match="family"):
        s.plan(base(tmp_path, 1, family="FAMILY_0")["tag"])
    with pytest.raises(ValueError, match="RTL"):
        s.plan(base(tmp_path, 2, rtl=["source", 0])["tag"])
    with pytest.raises(ValueError, match="wrong phase"):
        s.plan(base(tmp_path, 12)["tag"])
    with pytest.raises(ValueError, match="out of scope"):
        s.plan(base(tmp_path, 30)["tag"])
    assert s.summary()["pending"] == [t]


def test_support_must_match_mechanism_and_costs_survive_fixed_fallback(lab, tmp_path):
    s = lab.Study(tmp_path)
    for i in range(12):
        process(tmp_path, lab, s, i, rules={"M7.S.1": 1} if i == 0 else None,
                skipped="failed" if i > 1 else None)
    result = s.close("discover")
    assert len(result["wins"]) == 2 and result["state"] == "no_proposal"
    assert result["costs"]["study_cpu_s"] == 6.
    for i in range(12, 24):
        r = process(tmp_path, lab, s, i)
        assert r["verdict"] == "fixed" and r["candidate"] is None and set(r["arms"]) == {A}
    assert not s.close("validate")["next_version"]


def test_five_validation_wins_do_not_activate_a_policy(lab, tmp_path):
    s = lab.Study(tmp_path)
    for i in range(12):
        process(tmp_path, lab, s, i, skipped="failed" if i >= 2 else None)
    assert s.close("discover")["state"] == "proposed"
    for i in range(12, 24):
        process(tmp_path, lab, s, i, skipped="clean" if i >= 17 else None)
    result = s.close("validate")
    assert result["state"] == "rejected" and len(result["wins"]) == 5
    assert result["restored"] == model.anchor(A)["proof"]
    assert process(tmp_path, lab, s, 24)["candidate"] is None


def test_changed_input_after_close_fails_new_controller_audit(lab, tmp_path):
    s = lab.Study(tmp_path)
    for i in range(12):
        process(tmp_path, lab, s, i, skipped="clean")
    s.close("discover")
    file = tmp_path / "registration/Q00005.json"
    file.write_text(file.read_text() + "\n")
    with pytest.raises(ValueError, match="execution envelope"):
        lab.Study(tmp_path).summary()


def test_not_authorized_to_bind_twice_or_after_execution(lab, tmp_path):
    b = base(tmp_path, 0)
    s = lab.Study(tmp_path)
    p = s.plan(b["tag"])
    r = dict(status="skipped", applied=False, signoff64=dict(key=A, source=p["source"]))
    with pytest.raises(ValueError):
        lab.bind(p, B, r)
    with pytest.raises(ValueError):
        lab.bind(p, A, dict(r, candidate={}))
    lab.bind(p, A, r)
    with pytest.raises(ValueError):
        lab.bind(p, A, r)



def test_post_seal_arm_substitution_cannot_be_ignored(lab, tmp_path):
    row = process(tmp_path, lab, lab.Study(tmp_path), 0)
    path = tmp_path / "readings" / row["tag"] / "leader/result.json"
    v = json.loads(path.read_bytes())
    v["cpu"] += 5
    save(path, repeat(v))
    with pytest.raises(ValueError, match="worker result changed"):
        lab.Study(tmp_path).summary()


def test_lost_full_closure_vetoes_an_apparent_saving():
    rows = {A:dict(status="accepted", closed=True, gain=.55, cpu_s=100., wall_s=200.),
            B:dict(status="accepted", closed=False, gain=.51, cpu_s=1., wall_s=1.)}
    assert model.compare(A, B, {}, rows, {}) == ("regression", ["lost_closure"])


def test_historical_structural_receipts_cannot_train_r74(lab):
    """Optional replay against a host-pinned R63 export. Never call Study.settle."""
    from collections import Counter
    import os
    from math import fsum

    root = os.environ.get("R2G_TEST_R63_ARCHIVE")
    if not root:
        pytest.skip("requires a locally pinned R63 archive")
    root = Path(root)
    panel = (root/"matrix.json").read_bytes()
    assert sha256(panel).hexdigest() == "cb9f2a0196153cdab40805a892d5560ed53c16e487feafc17ca32defba0ea979"
    costs, counts = [], Counter()
    for row in json.loads(panel):
        if not row["arms"]:
            continue
        directory = root / "readings" / row["tag"]
        b = json.loads((directory / "base/result.json").read_bytes())
        model.audit.sealed(b)
        model.audit.signed(b["parent"], b["signed"], b["audit"], period_ps=b["clock"])
        assert b["calls"][-1]["sha256"] == b["audit"]["log"]
        for key, folder in lab.GROUPS.items():
            x = json.loads((directory / folder / "result.json").read_bytes())
            model.audit.sealed(x)
            assert x["proof"] == row["arms"][key]["paid"]["receipt"]
            model.ctl._price(x["cpu"], x["calls"])
            trial = x["structural"]
            if trial.get("files"):
                path = Path(x["path"]).parents[3] / "readings" / row["tag"] / folder
                assert trial["files"]["rsi55.tcl"] == lab._mapping(key, path/"orfs/flow/scripts/synth.tcl")
            if x["status"] != "failed":
                assert model.verify_arm({}, key, b, x) is None
            counts[x["status"]] += 1
            costs.append(x["cpu"])
    assert counts == dict(screened=18, eligible=7, rejected=4, failed=5)
    assert fsum(costs) == pytest.approx(93862.809245, abs=.000001)
