"""Synthetic tests. The enrollment and rule are locked before targets exist."""
from dataclasses import replace
import json
from types import SimpleNamespace

import pytest

from r2g_agent import rsi_challenge as ch, rsi_develop as dev, rsi_evidence as ev
from r2g_agent import rsi_policy as pol, rsi_controller as controller
from r2g_agent.cli import main
from test_rsi_develop import C, B, h, measured, save


def _make_panel(folder, data):
    save(folder, data)
    fresh = folder/"data/fresh.json"
    with (folder/"SHA256SUMS").open("a") as out:
        out.write(f"\n{ch._file_id(fresh)}  data/fresh.json\n")


@pytest.fixture
def run(tmp_path, monkeypatch):
    train = save(tmp_path/"dev", [measured(i, i < 4) for i in range(8)])
    source = tmp_path/"model"
    report = dev.develop([train], source)
    key = report["candidates"][0]["versions"][-1]["digest"]
    root = tmp_path/"new"
    (root/"data").mkdir(parents=True)
    cohort = root/"data/fresh.json"
    ids = [f"D{i}" for i in range(10, 18)]
    cohort.write_text(json.dumps([[150, t, t, ["UM"], t] for t in ids]))
    split = tmp_path/"split"
    split.write_text(json.dumps(dict(validation=["secret"], protected=[])))
    monkeypatch.setattr(ev, "ASAP7_SPLIT", ch._file_id(split))
    protocol = root/"data/protocol.md"
    protocol.write_text("all siblings")
    plan = ch.freeze(source, key, [train], cohort, protocol, split)
    def row(tag):
        return dict(case=tag, family=tag, files={f"{tag}.v": h(tag)}, top=tag)
    origins = tmp_path/"origins"
    origins.write_text(json.dumps(dict(old=[row(f"D{i}") for i in range(8)], fresh=[row(t) for t in ids])))
    return SimpleNamespace(plan=plan, store=source/"candidates", root=root, cohort=cohort,
                           protocol=protocol, origins=origins, split=split, train=train)


def test_locked_selection_and_matched_results(run):
    p = run.plan
    _make_panel(run.root, [measured(i, i < 16) for i in range(10, 18)])
    result = ch.evaluate(p, run.root, run.store, origins=run.origins)
    new = result["summary"]["frozen"]
    assert new["wins"] == new["changes"] == 6
    assert new["ties"] == 2 and new["seconds"] == 176
    assert new["zero_harm_upper95"] == pytest.approx(1-.05**(1/6))
    assert new["sign_p_one_sided"] == pytest.approx(1/64)
    assert result["summary"]["stop"]["seconds"] == 88
    assert result["ledger"]["measured_branch_seconds"] == 264
    assert result["additional_measured_probe_seconds"] == 88
    assert result["disposition"] == "independent_review_required"
    assert not result["promotion_authorized"] and not result["votes"]
    for win in (True, False):
        prefix = ev.parse(measured(10, win, count=5)).prefix
        assert ch.selections(prefix, p, run.store)["frozen"] == C
        assert ch.selections(replace(prefix, scope=h("different")), p, run.store) is None


def test_missing_control_and_failed_ledger_block_approval(run):
    d = measured(11)
    d["ledger"]["RUN_003"]["b_complete"] = False
    _make_panel(run.root, [measured(10), d])
    result = ch.evaluate(run.plan, run.root, run.store)
    assert result["matched"] == 1 and result["enrolled"] == 8
    assert result["ledger"]["measured_branch_seconds"] == 66
    assert result["additional_measured_probe_seconds"] == 22
    assert {"incomplete", "origins_unchecked"} <= set(result["veto"])
    assert not result["break_even_future_designs_if_repeated"]


def test_alias_sensitivity_does_not_rewrite_primary(run):
    _make_panel(run.root, [measured(i, i < 16) for i in range(10, 18)])
    src = ch._read(run.origins)
    src["fresh"][0]["files"] = {"lib/D1/foo.v": h("new")}
    run.origins.write_text(json.dumps(src))
    result = ch.evaluate(run.plan, run.root, run.store, origins=run.origins)
    assert result["origin_flags"] == {"D10": ["shared_folder/D1"]}
    assert result["summary"]["frozen"]["wins"] == 6
    assert result["source_sensitivity"]["frozen"]["wins"] == 5
    assert "source_sensitivity/fewer_than_six_wins" in result["veto"]


def test_harm_is_a_veto_even_with_enough_wins_and_positive_net(run):
    rows = [measured(i) for i in range(10, 18)]
    d = rows[-1]
    m = d["ledger"]["RUN_003"]["metrics"]
    m.update(setup_tns=-1, setup_wns=-1)
    d["delivered_run"] = "RUN_003"
    _make_panel(run.root, rows)
    result = ch.evaluate(run.plan, run.root, run.store, origins=run.origins)
    assert "primary/delivery_loss" in result["veto"]
    assert result["summary"]["frozen"]["wins"] == 7
    assert result["summary"]["frozen"]["net"] > 0
    assert result["break_even_future_designs_if_repeated"] is None


def test_small_action_set_distinguishes_missed_wins_from_unmeasured_joint(run):
    a, b, c = measured(10), measured(11), measured(12)
    for d in (a, b):
        d["ledger"]["RUN_004"]["metrics"].update(drc_rules={"M5.S.4": 1}, drc_violations=1)
        d["delivered_run"] = ev.FIRST
    b["ledger"]["RUN_004"]["metrics"].update(hold_wns=-1, hold_tns=-1, hold_violating_endpoints=1)
    _make_panel(run.root, [a, b, c])
    result = ch.evaluate(run.plan, run.root, run.store)
    stats = result["posthoc_opportunity"]
    assert stats["better_choice_available"] == 1 and stats["reopens_drc"] == 2
    assert stats["blocked_by_drc"] == ["D10"]
    x, y, z = result["rows"][:3]
    gap = x["opportunity"]["missing_comparison"]
    assert not gap["observed"] and not gap["offered"] and not gap["execution_authorized"]
    assert gap["effect"] is None and len(gap["recipe_set"]) == 3
    assert y["opportunity"]["zero_drc_at_same_sta"] is None
    assert z["opportunity"]["available_gain"] > 0
    assert x["choices"] == y["choices"] == z["choices"]


@pytest.mark.parametrize("field", ["cohort", "protocol", "digest", "train", "candidate"])
def test_challenge_refuses_changed_material(run, field):
    target = measured(11)
    if field == "train":
        target["ledger"]["RUN_001"]["gds"] = measured(1)["ledger"]["RUN_001"]["gds"]
    _make_panel(run.root, [target])
    if field == "digest":
        run.plan["approved_for_development"] = False
        run.plan["price_per_second"] = 0
    if field == "candidate":
        (run.store/run.plan["candidate"]/"selector.tcl").write_text("return 0")
    if field in ("cohort", "protocol"):
        getattr(run, field).write_text("changed")
    with pytest.raises(ValueError):
        ch.evaluate(run.plan, run.root, run.store, origins=run.origins)


@pytest.mark.parametrize("name", ["D1", "secret", "D11"])
def test_no_reuse_of_known_families(run, name):
    rows = ch._read(run.cohort)
    rows[0][2] = name
    run.cohort.write_text(json.dumps(rows))
    with pytest.raises(ValueError, match="repeated"):
        ch.freeze(run.store.parent, run.plan["candidate"], [run.train], run.cohort, run.protocol, run.split)


def test_cli_does_not_overwrite(run):
    _make_panel(run.root, [measured(10)])
    out = run.root/"locked.json"
    args = ["rsi", "freeze", "--source", str(run.store.parent), "--candidate", run.plan["candidate"],
            "--training", str(run.train), "--cohort", str(run.cohort), "--split", str(run.split),
            "--protocol", str(run.protocol), "--output", str(out)]
    assert main(args) == 0
    with pytest.raises(SystemExit):
        main(args)
    assert main(["rsi", "challenge", "--archive", str(run.root), "--plan", str(out),
                 "--candidates", str(run.store), "--origins", str(run.origins),
                 "--output", str(run.root/"result.json")]) == 0
    assert not ch._verified(run.root/"result.json")["promotion_authorized"]



def test_source_fingerprints_hide_paths_and_prevent_leakage(tmp_path):
    owner = ev.Origin.from_case(dict(top="First", source_sha256={"IP/secret/path/f.v": h("source")}))
    other = ev.Origin.from_case(dict(top="second", source_sha256={"another/module.v": h("source")}))
    assert "secret" not in str(owner.as_record()) and ev.Origin.read(owner.as_record()) == owner
    a = measured(1)
    b = measured(2)
    a["origin"], b["origin"] = owner.as_record(), other.as_record()
    assert not pol.comparable([ev.parse(a)], ev.parse(b).prefix)
    archive = save(tmp_path/"mixed", [a, b, measured(3)])
    samples, stats = ev.load_archives([archive])
    assert [s.prefix.case for s in samples] == ["D3"]
    assert len(stats["excluded"]) == 2 and stats["measured_branch_seconds"] == 99
    with pytest.raises(ValueError, match="reserved"):
        controller.DevelopmentController([save(tmp_path/"owner", [a])],
            dict(unit="other", platform="asap7", arch_gds=h("root"), id="D4"), "dev", 4,
            reserved={h("secret")})
    result = dev.develop([save(tmp_path/"one", [a, measured(4)])], tmp_path/"out", exclude=["secret"])
    assert result["ledger"]["reserved"] == ["D1"]


def test_synth_size_not_placement_and_fail_closed(tmp_path):
    (tmp_path/"logs").mkdir()
    path = tmp_path/"logs/1_synth.json"
    assert controller._synth_cells(tmp_path) is None
    for count in [0, True, -9]:
        path.write_text(json.dumps({"synth__design__instance__count": count}))
        with pytest.raises(ValueError):
            controller._synth_cells(tmp_path)
    path.write_text(json.dumps({"synth__design__instance__count": 120}))
    assert controller._synth_cells(tmp_path) == 120
    d = dict(measured(2), synth_cells=120)
    assert ev.parse(d).prefix.features["cells"] == 120
    with pytest.raises(ValueError, match="synthesis"):
        ev.parse(d, 122)


def test_out_of_support_does_not_change_guarded_action():
    train = [ev.parse(measured(i), 100+i) for i in range(8)]
    p = ev.parse(measured(44), 101).prefix
    assert pol.decide(p, train)["guarded"] == C
    for name, value in (("cells", 1500), ("wns_period", .99)):
        q = replace(p, features=dict(p.features, **{name: value}))
        result = pol.decide(q, train)
        assert result["action"] == C and result["guarded"] == B
        assert "outside_"+name in result["guard"]["veto"]
    assert pol.decide(ev.parse(measured(44)).prefix, train)["guarded"] == B


def test_replay_counterexamples_only_veto_no_positive_training(tmp_path):
    train = save(tmp_path/"train", [measured(i) for i in range(5)])
    bad = measured(15, False, count=5)
    panel = save(tmp_path/"veto", [bad])
    a = dev.develop([train], tmp_path/"a")
    b = dev.develop([train], tmp_path/"b", veto_archives=[panel])
    old, new = a["candidates"][0], b["candidates"][0]
    assert old["versions"] == new["versions"]
    assert old["review_digest"] and not new["review_digest"]
    assert new["audit"]["wins"] == old["audit"]["wins"]
    assert new["audit"]["counterexamples"][0]["case"] == "D15"
    assert b["ledger"]["veto_only"]["measured_branch_seconds"] == 33
    assert b["ledger"]["veto_only"]["votes"] == 0
    assert all("D15" not in e["plan"]["evidence"] and h("D15") not in e["plan"]["evidence"]
               for e in b["evidence"])
    assert all(h("D15") in r["families"] for r in b["acquisition"]["requests"])
    for source in [train, save(tmp_path/"samefamily", [dict(measured(40), family=h("D0"))])]:
        with pytest.raises(ValueError, match="overlaps"):
            dev.develop([train], tmp_path/"fail", veto_archives=[source])
    with pytest.raises(ValueError, match="reserved"):
        dev.develop([train], tmp_path/"fail", veto_archives=[panel], exclude=["D15"])


def test_veto_coverage_action_predicate_and_stop():
    train = [ev.parse(measured(i, i < 4)) for i in range(8)]
    p = ev.parse(measured(60)).prefix
    adverse = ev.parse(measured(40, False, count=5))
    unrelated = ev.parse(measured(41, False, count=40))
    assert pol.decide(p, train, veto=[adverse])["guarded"] == B
    assert pol.decide(p, train, veto=[unrelated])["guarded"] == C
    assert pol.decide(p, train, veto=[ev.parse(measured(60, False, count=5))])["guarded"] == C
    assert pol.decide(p, [], veto=train)["guarded"] == B
    losing = [ev.parse(measured(i, False)) for i in range(7)]
    q = ev.parse(measured(89, False)).prefix
    old = measured(40, False)
    old["ledger"]["RUN_003"]["metrics"].update(setup_tns=-5, setup_wns=-3)
    old["delivered_run"] = "RUN_003"
    decision = pol.decide(q, losing, price=.001, veto=[ev.parse(old)])
    assert decision["action"] == "" and decision["guarded"] == B
    assert "prior_counterexample" in decision["guard"]["veto"]


@pytest.mark.parametrize("quarantine", [False, True])
def test_live_alias_of_a_counterexample_cannot_evade_veto(tmp_path, quarantine):
    src = dict(top="ip", source_sha256={"lib/ip.v": h("ip")})
    train = [measured(i) for i in range(5)]
    old = measured(11, False, count=5)
    old["origin"] = ev.Origin.from_case(src).as_record()
    if quarantine:
        train[0]["origin"] = old["origin"]
    case = dict(unit="renamed", id="asap7_D12", platform="asap7", arch_gds=h("gds"), **src)
    with pytest.raises(ValueError, match="target found"):
        controller.DevelopmentController([save(tmp_path/"train", train)], case, "dev", 4,
                                         apply=True, veto_archives=[save(tmp_path/"panel", [old])])



def test_timeline_never_uses_unrevealed_outcomes(run):
    from r2g_agent import rsi_timeline
    (run.root/"plan.json").write_text(json.dumps(run.plan))
    (run.root/"origins.json").write_bytes(run.origins.read_bytes())
    rows = [measured(i) for i in range(10, 18)]
    _make_panel(run.root, rows)
    first = rsi_timeline.timeline([run.train], [run.root], run.store)
    # Change a future outcome on the same observed prefix.
    rows[-1] = measured(17, False, count=5)
    (run.root/"artifacts").rename(run.root/"first-archive")
    _make_panel(run.root, rows)
    second = rsi_timeline.timeline([run.train], [run.root], run.store)
    fwd = second["ordered"]["rows"]
    assert first["ordered"]["rows"][:-1] == fwd[:-1]
    assert first["ordered"]["rows"][-1]["choices"] == fwd[-1]["choices"]
    assert all(row["case"] not in row["history_cases"] for row in fwd)
    assert all(row["choices"]["veto_only"] == C for row in fwd)
    assert second["reversed"]["rows"][1]["choices"]["veto_only"] == B
    assert "sign_p_one_sided" not in second["ordered"]["summary"]["refit"]
    assert second["measured_seconds"] == 8*33 and not second["votes"]
    with pytest.raises(ValueError, match="duplicate"):
        rsi_timeline.timeline([run.train], [run.root, run.root], run.store)


@pytest.mark.parametrize("signal", ["directory", "top", "file", "wrong_training_family"])
def test_pinned_origins_prevent_vendored_training_reuse(run, signal):
    train, _ = ev.load_archives([run.train])
    src = ch._read(run.origins)
    if signal == "directory":
        src["fresh"][0]["files"] = {"lib/d1/foo.v": h("new")}
    elif signal == "top":
        src["fresh"][0]["top"] = "d1"
    elif signal == "file":
        src["fresh"][0]["files"] = {"lib/foo.v": h("D1")}
    else:
        src["old"][1]["family"] = "other"
    run.origins.write_text(json.dumps(src))
    origins = run.root/"origins.json"
    origins.write_bytes(run.origins.read_bytes())
    _make_panel(run.root, [measured(10), measured(11)])
    with pytest.raises(ValueError, match="unpinned"):
        ev.load_veto_archive([run.root], train)
    with (run.root/"SHA256SUMS").open("a") as f:
        f.write(ch._file_id(origins)+"  origins.json\n")
    if signal == "wrong_training_family":
        with pytest.raises(ValueError, match="source history"):
            ev.load_veto_archive([run.root], train)
        return
    valid, ledger = ev.load_veto_archive([run.root], train)
    assert ledger["source_quarantine"] == ["D10"]
    assert [s.prefix.case for s in valid] == ["D11"]
    assert ledger["measured_branch_seconds"] == 66


def test_freeze_refuses_mixed_archive_even_if_develop_filtered_it(run):
    source = run.root.parent/"filtered"
    report = dev.develop([run.train], source, exclude=["D7"])
    key = report["candidates"][0]["versions"][-1]["digest"]
    assert report["ledger"]["reserved"] == ["D7"]
    with pytest.raises(ValueError, match="reserved"):
        ch.freeze(source, key, [run.train], run.cohort, run.protocol, run.split)


def test_reserved_family_matches_case_insensitive_unit_and_vendored_folder(tmp_path, monkeypatch):
    split = tmp_path/"split.json"
    split.write_text(json.dumps(dict(validation=["Training_A"], protected=["OtherCore"])))
    monkeypatch.setattr(ev, "ASAP7_SPLIT", ch._file_id(split))
    held = ev.reserved_families(split)
    assert {h("Training_A"), h("training_a"), h("OtherCore"), h("othercore")} <= held
    assert ev.reserved_source({"unit": "training_A"}, held)
    assert ev.reserved_source(dict(unit="new", source_sha256={"rtl/OTHERCORE/a.v": h(1)}), held)
    assert not ev.reserved_source(dict(unit="new"), held)


def test_final_gate_rechecks_unseen_risks_without_credit():
    history = []
    for i, n in enumerate([5, 5, 5, 5, 9, 10, 10]):
        d = measured(i, i < 4, count=n)
        if i < 4:
            d["ledger"]["RUN_004"]["metrics"].update(setup_tns=-49, setup_wns=-20)
        elif i == 4:
            d["branches"]["RUN_004"]["flow_seconds"] = 4
            d["agent_eda_seconds"] = 27
        else:
            d["ledger"]["RUN_003"]["metrics"].update(setup_tns=-25, setup_wns=-10)
            d["delivered_run"] = "RUN_003"
        history.append(ev.parse(d))
    result = pol.decide(ev.parse(measured(23, count=9)).prefix, history, price=.001)
    assert result["action"] == C and result["guarded"] == B
    assert result["guard"]["wins"] == 4 and "added_risk" in result["guard"]["veto"]


def test_extra_cost_is_retained_even_for_incomplete_probe(tmp_path):
    row = measured(20)
    del row["branches"]["RUN_004"]["signoff_seconds"]
    samples, ledger = ev.load_archives([save(tmp_path, [row])])
    assert not samples
    assert ledger["beyond_second_seconds"] == 10
    assert ledger["incomplete_extra_branches"] == 1
    assert ledger["measured_branch_seconds"] == 33


def test_approved_future_rule_cannot_switch_outside_measured_range(run):
    p = ev.parse(measured(222), 180).prefix
    plan = dict(run.plan, approved_for_development=True, support={"cells": [100, 200], "wns_period": [.4,.6]})
    assert ch.selections(p, plan, run.store)["guarded"] == C
    far = ev.parse(measured(222), 1800).prefix
    assert ch.selections(far, plan, run.store)["guarded"] == B
    assert ch.selections(far, plan, run.store)["frozen"] == C


def test_nonmatching_large_donors_cannot_extend_rule_coverage():
    history = [ev.parse(measured(i, i < 4), 100 if i < 4 else 10000) for i in range(8)]
    p = ev.parse(measured(100), 9000).prefix
    result = pol.decide(p, history, price=.001)
    assert result["action"] == C and result["guarded"] == B
    assert result["guard"]["support"]["ranges"]["cells"] == [100, 100]
    assert "outside_cells" in result["guard"]["veto"]
    assert pol.decide(ev.parse(measured(101), 100).prefix, history, price=.001)["guarded"] == C
    large = replace(history[-1], prefix=replace(history[-1].prefix, offers=(B,)))
    assert pol.support_ranges([*history[:4], large], pol.Rule(),
                              stop_menu=p.offers)["cells"] == [100, 100]
