"""Development-only integration tests. Synthetic records are never imported by the CLI."""
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path

import pytest

from r2g_agent import rsi_policy as pol, rsi_evidence as ev
from r2g_agent import rsi_patches as patches, rsi_develop as dev
from r2g_agent import rsi_controller as controller
from r2g_agent.cli import main

B = "asap7_vt_swap_lvt"
A = "asap7_upper_metal_skip+" + B
C = B + "+backend_aware_synth_retune"


def h(x):
    return sha256(str(x).encode()).hexdigest()


def measured(i, win=True, *, count=None):
    case = f"D{i}"
    d = dict(case=case, family=h(case), receipt=h(case+"file"), branches={}, ledger={}, offers=[],
             model_calls=0, harness_build="dev", cores=4, caps=dict(run_flow=3, run_signoff=3, wall_seconds=100),
             agent_eda_seconds=33, verification_eda_seconds=0, default_action=B, applied_period=["100"])
    for j, (label, n, tns) in enumerate([("", 1, -100), (A, 0, -50), (B, 0, -50),
                                         (C, 0 if win else 1, -15 if win else -75)], 1):
        rid = f"RUN_{j:03}"
        m = dict(drc_violations=n, drc_rules={"M5.S.4": n} if n else {}, lvs="clean",
                 setup_tns=tns, setup_wns=tns/2, setup_violating_endpoints=count or (5 if win else 40),
                 hold_tns=0, hold_wns=1, hold_violating_endpoints=0)
        d["ledger"][rid] = dict(sdc=h(case+"sdc"), report=h(case+rid+"r"), sta=h(case+rid+"s"),
                                environment=h("env"), b_complete=True, flow_verified=True,
                                metrics=m, gds=h(case+rid))
        if label:
            item = dict(parent=ev.ROOT, recipes=label.split("+"), candidate=True, priority=.5,
                        route="joint" if label == A else "timing_first", key=h(label), targeted_drc=1)
            d["offers"].append(item)
            d["branches"][rid] = dict(item, config_hash=h("cfg"+label), flow_seconds=10., signoff_seconds=1.)
    d["delivered_run"] = "RUN_004" if win else ev.FIRST
    return d


def save(folder, data):
    lines = []
    for d in data:
        name = "artifacts/" + d["case"] + "/readings.json"
        path = folder/name
        path.parent.mkdir(parents=True)
        raw = json.dumps(d)
        path.write_text(raw)
        lines.append(f"{h(raw)}  {name}")
    (folder/"SHA256SUMS").write_text(chr(10).join(lines))
    return folder


def donors():
    return [ev.parse(measured(i, i < 4)) for i in range(8)]


def test_nested_learning_does_not_depend_on_target_labels():
    train = donors()
    a = ev.parse(measured(10, True, count=7))
    b = ev.parse(measured(10, False, count=7))
    assert a.prefix == b.prefix
    p = a.prefix
    one = pol.decide(p, [a] + train)
    assert pol.decide(p, [b] + train) == one
    assert one["editor"] == "endpoints" and one["guarded"] == C
    assert one["action"] == C and one["guard"]["wins"] == 4
    assert one["lineage"][0]["fewer_adverse_attempts"] == 4
    assert p.family not in one["evidence"]
    assert {e["outcome"] for e in one["examples"][:2]} == {"positive", "negative"}
    assert all(e["family"] != p.family for e in one["examples"])
    assert pol.decide(replace(p, features={}), train)["guarded"] == B
    assert pol.decide(replace(p, remaining_s=2), train)["reason"] == "insufficient_headroom"
    assert pol.decide(replace(p, remaining_s=0), train)["reason"] == "budget"


def test_unsupported_or_weak_never_changes_delivery():
    train = donors()
    p = ev.parse(measured(22)).prefix
    assert pol.decide(replace(p, scope=h("other")), train)["action"] == B
    assert pol.decide(replace(p, offers=(B,)), train)["action"] == B
    assert pol.decide(p, train[:2])["guarded"] == B
    assert pol.decide(p, train[:1] * 10)["action"] == B
    assert not pol.decide(p, train[:2])["guard"]["allow_development"]
    held = replace(p, m=dict(p.m, hold_tns=-1))
    assert pol.choose(held, pol.fit(train), train)[0] == B
    unknown = replace(train[0], arms={k: v for k, v in train[0].arms.items() if k != C})
    assert pol.outcome(unknown, C) is None
    assert not pol.fit([unknown, *train[1:]]).action
    assert pol.evaluate([unknown, *train[1:]], price=.001, rounds=4)["unknown"] == 1


def test_stopping_never_counts_unsigned_or_repeated_control():
    p = ev.parse(measured(40, False)).prefix
    train = [ev.parse(measured(i, False)) for i in range(7)]
    assert pol.decide(p, train, price=.001)["guarded"] == ""
    assert pol.decide(p, train[:5], price=.001)["guarded"] == B
    assert pol.decide(p, train[:6], price=.001)["guarded"] == B
    assert pol.decide(p, train + [ev.parse(measured(99))], price=.001)["guarded"] == B
    assert pol.decide(p, [train[0]] * 10, price=.001)["guarded"] == B
    assert pol.decide(p, train, stop=False, price=.001)["action"] == B


def test_actual_time_prices_and_regression_veto():
    train = donors()[:4]
    def expensive(s):
        return replace(s, arms=dict(s.arms, **{C: replace(s.arms[C], seconds=40.)}))
    high = [expensive(s) for s in train]
    assert pol.fit(high, price=0.).action == C
    assert not pol.fit(high, price=.1).action
    assert not pol.guard(high, "", .1)["allow_development"]
    # A's score cannot mask a win previously delivered by the second action.
    s = train[0]
    loss = replace(s, arms=dict(s.arms, **{B: replace(s.arms[B], score=1.)}))
    assert not pol.fit([loss, *train[1:]]).action
    assert "delivery_loss" in pol.guard([loss, *train[1:]], "", .001)["veto"]


def test_controller_selects_only_offered_plan_and_shadow_preserves_control():
    measurement = measured(55)
    prefix = ev.parse(measurement).prefix
    plans = measurement["offers"][1:]
    original = plans[0]
    for apply in [False, True]:
        picked, decision = controller.second_slot(prefix, donors(), original, plans, apply=apply)
        assert picked == plans[int(apply)]
        assert decision["context_plan"]["route"] == "timing"
        assert decision["promotion_authorized"] is False
        assert decision["shadow"] is not apply
    for wrong in [plans[:-1], [*plans, original], [original, dict(plans[1], parent="another")]]:
        with pytest.raises(ValueError):
            controller.second_slot(prefix, donors(), original, wrong, apply=True)


def test_cli_immutable_rebuild_and_reversible_editor(tmp_path):
    data = [measured(i, i < 4) for i in range(8)]
    src = save(tmp_path/"archive", data)
    reports = []
    for run in ("output-a", "output-b"):
        out = tmp_path/run
        args = ["rsi", "develop", "--archive", str(src), "--output", str(out)]
        assert main(args) == 0
        with pytest.raises(SystemExit):
            main(args)
        report = json.loads((out/"report.json").read_text())
        reports.append(report)
        assert report["validation"]["matched"] == 8
        assert report["validation"]["independent_promotion_votes"] == 0
        candidate, = report["candidates"]
        first, child = candidate["versions"]
        assert first["editor"] == "" and child["editor"] == "endpoints"
        assert patches.rollback(out/"candidates", child["digest"])["digest"] == first["digest"]
        assert child["digest"] == candidate["review_digest"]
        assert report["acquisition"]["requests"][0]["kind"] == "negative_transfer"
        assert all(set(g["families"]) == {r["family"] for r in data}
                   for g in report["acquisition"]["requests"])
    assert reports[0] == reports[1]


def test_archive_injection_never_executes_a_search(tmp_path, monkeypatch):
    src = save(tmp_path/"src", [measured(0)])
    report = dev.develop([src], tmp_path/"out")
    report["acquisition"]["requests"][0]["context"] = "injected"
    filename = tmp_path/"tamper.json"
    filename.write_text(json.dumps(report))
    monkeypatch.setattr(dev.acquire, "search_acquisition", lambda *a, **k: pytest.fail("unexpected"))
    with pytest.raises(SystemExit, match="changed"):
        main(["rsi", "acquire", "--report", str(filename)])


@pytest.mark.parametrize("field,bad", [("rounds", -1), ("price", float("nan")), ("price", -.5)])
def test_cli_rejects_bad_config_and_leaves_no_partial_report(tmp_path, field, bad):
    src = save(tmp_path/"src", [measured(0)])
    with pytest.raises(ValueError):
        dev.develop([src], tmp_path/"out", **{field: bad})
    assert not (tmp_path/"out").exists()

def test_controller_exports_bound_evidence_and_charges_bad_measurement(tmp_path, monkeypatch):
    # The archived runner is optional in a clean public installation.
    directory = Path(__file__).resolve().parents[2] / "experiments/bare_agent"
    if not (directory/"run_bare.py").exists():
        pytest.skip("development archive required")
    monkeypatch.syspath_prepend(str(directory))
    import branch_policy
    import run_bare
    import evolution_cost
    from types import SimpleNamespace

    data = measured(120)
    first = tmp_path/"backend"/ev.ROOT
    signs = {}
    for rid, entry in data["ledger"].items():
        r = first.parent/rid
        (r/"results").mkdir(parents=True)
        (r/"results"/"6_final.gds").write_text("layout-"+rid)
        (r/"6_final.sdc").write_text("create_clock -period 100 clk")
        (r/"6_report.json").write_text(json.dumps(entry["metrics"]))
        report = tmp_path/"signoff_runs"/rid/"signoff.json"
        report.parent.mkdir(parents=True)
        m = entry["metrics"]
        signs[rid] = dict(drc_results=m["drc_violations"], drc_violations=m["drc_rules"],
                          drc="violations" if m["drc_violations"] else "clean", lvs="CORRECT",
                          drc_group_a={"complete": True}, drc_group_b={"complete": True},
                          deck_drc_sha256=h("drc"), deck_lvs_sha256=h("lvs"),
                          inputs=dict(pex_library_sha256=h("pex"), original_gds_sha256=h("layout-"+rid)))
        report.write_text(json.dumps(signs[rid]))
        if rid != ev.ROOT:
            (r/"config.mk").write_text("cfg "+rid)
            data["branches"][rid]["config_hash"] = branch_policy.digest("cfg "+rid)
    case = dict(unit="family120", platform="asap7", arch_gds=h("layout-"+ev.ROOT), id="asap7_D120")
    data.update(platform="asap7", platform_unchanged=True, sdc_unchanged=True, bound_to_layout=True,
                gds_sha256=h("layout-"+data["delivered_run"]), timing_weight=.55,
                stop_reason="flow_cap", disabled=[], reduction=dict(valid=True), rtl_added=[],
                rtl_changed=[], harness_baseline=dict(applied=run_bare.applied_constraints(first)))
    tools = SimpleNamespace(root=first, project=tmp_path, branches=data["branches"],
                            initial=data["ledger"][ev.ROOT]["metrics"],
                            run_metrics=lambda r: dict(data["ledger"][r.name]["metrics"], time_unit="ps"),
                            eligible_run=lambda r: True, _signoff_json=lambda r: signs[r.name],
                            branch_plans=lambda parent: {"plans": data["offers"][1:]})
    archive = tmp_path/"export"
    assert controller.collect_archive(tools, case, "dev", data, data["offers"], archive) == "recorded"
    samples, ledger = ev.load_archives([archive])
    assert len(samples) == 1 and ledger["measured_branch_seconds"] == 33
    assert samples[0].prefix.context == "UM|setup"
    callback = controller.DevelopmentController([archive], case, "dev", 4, apply=True)
    attempt = dict(tools.branches[ev.FIRST], run=ev.FIRST)
    picked, trace = callback(tools, first.parent/ev.FIRST, attempt, data["offers"][1], 300)
    assert picked == data["offers"][1] and not trace["evidence"]
    assert evolution_cost.environment(signs[ev.ROOT]) == json.loads(
        (archive/"artifacts/D120/readings.json").read_text())["ledger"][ev.ROOT]["environment"]
    (first.parent/"RUN_003/config.mk").write_text("tampered")
    bad = tmp_path/"bad"
    assert controller.collect_archive(tools, case, "dev", data, data["offers"], bad) == "cost_only"
    empty, ledger = ev.load_archives([bad])
    assert not empty and ledger["measured_branch_seconds"] == 33
    with pytest.raises(ValueError, match="incomplete"):
        controller.DevelopmentController([bad], case, "dev", 4)
    tools.branches.pop("RUN_004")
    attempts = [attempt, dict(tools.branches["RUN_003"], run="RUN_003")]
    assert controller.control_probe(tools, attempts, C, 80) == data["offers"][2]
    with pytest.raises(ValueError, match="room"):
        controller.control_probe(tools, attempts, C, 2)
    signs["RUN_003"]["drc_group_b"]["complete"] = False
    with pytest.raises(ValueError, match="incomplete"):
        controller.control_probe(tools, attempts, C, 80)

def test_reserved_family_not_used_for_learning(tmp_path):
    src = save(tmp_path/"archive", [measured(i) for i in range(4)])
    report = dev.develop([src], tmp_path/"out", exclude=["D1", h("D2")])
    assert report["ledger"]["reserved"] == ["D1", "D2"]
    assert report["ledger"]["measured_branch_seconds"] == 132
    assert len(report["evidence"]) == 2
    assert set(report["candidates"][0]["training_cases"]) == {"D0", "D3"}
    assert not report["candidates"][0]["review_digest"]


def test_large_inner_folds_hold_out_entire_families_and_bound_work():
    train = [ev.parse(measured(i, win=(i % 3 == 0), count=i+1)) for i in range(30)]
    folds = list(pol._folds(train + [train[1]]))
    assert len(folds) == 5
    assert sum(len(targets) for _, targets in folds) == 31
    for available, targets in folds:
        assert not {s.prefix.family for s in available} & {s.prefix.family for s in targets}
    assert len(list(pol._gates(train, "endpoints"))) == 24
    assert pol.decide(train[0].prefix, train) == pol.decide(train[0].prefix, train[:])


def test_acquisition_waits_and_verifies_separately(tmp_path, monkeypatch, capsys):
    from r2g_agent import cli
    out = tmp_path/"out"
    src = save(tmp_path/"src", [measured(i) for i in range(3)])
    dev.develop([src], out)
    start = ["rsi", "acquire", "--report", str(out/"report.json")]
    checked = tmp_path/"measured.json"
    checked.write_text(json.dumps(dict(family="new", platform="asap7",
                                        metrics=measured(888)["ledger"][ev.ROOT]["metrics"])))
    assert main(start + ["--verify", str(checked)]) == 0
    assert json.loads(capsys.readouterr().out) == {"matches": True, "votes": 0}
    touched = []
    monkeypatch.setattr(cli, "_runtime", lambda: touched.append("runtime"))
    monkeypatch.setattr(dev.acquire, "start_acquisition", lambda *a, **kw: {"job_id": "chosen"})
    monkeypatch.setattr(cli, "_follow", lambda store, job, **kw: touched.append(job) or {"result": {"passed": 1}})
    assert main(start + ["--repository", "https://github.com/owner/approved"]) == 0
    assert touched == ["runtime", "chosen"]
    assert json.loads(capsys.readouterr().out)["needs_baseline_check"]


def test_repeated_joint_timing_conflict_vetoes_a_weighted_win():
    # Both individual fixes leave DRC, so they lose to the incumbent, yet
    # beat the combination on setup. Require replication before blocking.
    single = "backend_aware_synth_retune"

    def bad_pair(s):
        arms = dict(s.arms)
        for name, tns in [(B, -10), (single, -9)]:
            m = dict(arms[B].m, setup_tns=tns, setup_wns=tns/2,
                     drc_violations=1, drc_rules={"M5.S.4": 1})
            arms[name] = replace(s.arms[B], action=name, m=m,
                                 score=ev.grade(arms[""].m, m))
        return replace(s, arms=arms)

    one, two = donors()[:2]
    assert pol.fit([bad_pair(one), two]).action == C
    assert not pol.fit([bad_pair(one), bad_pair(two)]).action
    assert not pol.fit([bad_pair(one)] * 2).action


def test_sealed_split_protects_donors_targets_and_acquisition(tmp_path, monkeypatch):
    src = save(tmp_path/"archive", [measured(i) for i in range(5)])
    split = tmp_path/"split.json"
    split.write_text(json.dumps(dict(validation=["D0"], protected=["D1", "held"])))
    with pytest.raises(ValueError, match="changed"):
        ev.reserved_families(split)
    monkeypatch.setattr(ev, "ASAP7_SPLIT", h(split.read_text()))
    monkeypatch.setattr(dev, "ASAP7_SPLIT", ev.ASAP7_SPLIT)
    blocked = ev.reserved_families(split)
    report = dev.develop([src], tmp_path/"filtered", split=split)
    assert report["ledger"]["reserved"] == ["D0", "D1"]
    assert all(blocked <= set(r["families"]) for r in report["acquisition"]["requests"])
    case = dict(unit="live", platform="asap7", arch_gds=h("gds"), id="asap7_live")
    with pytest.raises(ValueError, match="reserved"):
        controller.DevelopmentController([src], case, "dev", 4, reserved=blocked)
    with pytest.raises(ValueError, match="reserved"):
        controller.DevelopmentController([src], case, "dev", 4, reserved={h("live")})


def test_descriptive_controls_require_every_measurement_and_never_guide_decisions():
    panel = donors()
    controls = {v["action"]: v for v in pol._uniform_controls(panel, .001)}
    assert set(controls) == {"", B, C}
    assert controls[C]["wins"] == 4 and controls[C]["cases"] == 8
    assert controls[""]["seconds"] == 88 and controls[B]["seconds"] == 176
    incomplete = replace(panel[0], arms={a: v for a, v in panel[0].arms.items() if a != C})
    assert C not in {c["action"] for c in pol._uniform_controls([incomplete, *panel[1:]], .001)}
