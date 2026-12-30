"""Paired evaluation contracts using synthetic, sealed worker-shaped measurements."""
from copy import deepcopy

import pytest

from test_pipeline33 import snapshot
from test_timing36 import obs
from r2g_agent import (harness_physical as ph, harness_pipeline33 as native, harness_probe36 as probe,
                       harness_reuse33 as cache, harness_review38 as review,
                       harness_rsi38 as rsi, harness_timing36 as timing, rsi_evidence as ev)


def signed(family, run=0, tns=-20):
    fields = {k: ev.digest([family, k, run]) for k in ("sta", "spef", "path_report")}
    return dict(snapshot(run, tns), **fields, strict=tns == 0, geometry={"core": 1, "die": 2},
                rtl={"rtl/a.v": ev.digest(["rtl", family])},
                sdc=ev.digest("clock"), applied=ev.digest("effective"))


def arm(family, card, *, tns=-10, seconds=10, ordinal=0):
    parent = signed(family)
    evolved = card is not None
    version = card["version"] if evolved else rsi.BASE
    ctx = cache.context(top="dut", stage="4_cts", sources=parent["rtl"], sdc=parent["applied"],
                        tools={"openroad": ph.TOOLS["binary"], "kit": timing.digest(probe.KIT)},
                        options={"platform": "asap7", "run": parent["run"]})
    manifest = dict(schema="r2g-checkpoint-33-v1", context=ctx,
                    files={"4_cts.sdc": ctx["sdc"], "4_cts.odb": ev.digest(["odb", family])})
    retired = card["retire"] if evolved else []
    programs = timing.programs(parent["metrics"])
    options = {k: timing.digest(v) for k, v in programs.items() if k != "sizing" and k not in retired}
    trials = {k: dict(rc=0, program=d, source=cache.digest(manifest), seconds=.5, before=obs(),
                      after=obs(-10, -5) if k == "light" else obs()) for k, d in options.items()}
    receipt = dict(denied=[], manifest=manifest, trials=trials,
                   plan=timing.choose(parent["metrics"], trials))
    if evolved:
        receipt["evolution"] = dict(version=version, schedule=card["schedule"], scope=card["scope"],
                                    omitted=retired[:], options=options)
    candidate = signed(family, 2 if evolved else 1, tns)
    record = dict(original=parent, physical=deepcopy(parent), cts_trials=receipt, refinement="light",
                  candidate=candidate, decision=native.decide(parent, parent, candidate),
                  selected=candidate["run"], accepted=True, improved=True, closed=tns == 0,
                  timing_closed=tns == 0, timing_outcome="accepted", promotion_authorized=False)
    return dict(family=family, version=version, record=record, limit=90, start=100+100*ordinal,
                seconds=seconds, cpu=seconds*2, ordinal=ordinal)


def pair(family, card, *, reverse=False, **kwargs):
    return [arm(family, None, ordinal=int(reverse)),
            arm(family, card, ordinal=int(not reverse), **kwargs)]


@pytest.fixture
def card():
    body = dict(schema=rsi.SCHEMA, scope=rsi.scope(), parent=rsi.BASE,
                training=[ev.digest(i) for i in range(3)], retire=["pin_first"], scripts=[],
                schedule="off", rejections=[], evidence=ev.digest("training"))
    return dict(body, version=ev.digest(body))


def experiment(card, *, future=100, **kwargs):
    ids = [ev.digest(i) for i in range(3, 9)]
    inventory = {f: list(signed(f)["rtl"].values()) for f in card["training"] + ids}
    plan = review.freeze(card, ids[:3], ids[3:], paid_seconds=12, future=future, sources=inventory)
    pairs = {f: pair(f, card, reverse=i % 2, **kwargs) for i, f in enumerate(ids)}
    return plan, pairs


def assess(card, plan, pairs, *, pins=None, **kwargs):
    if pins is None:
        pins = {k: ev.digest(v) for k, v in pairs.items()}
    return review.decide(card, plan, pairs, expected=plan["digest"], receipts=pins, **kwargs)


def test_only_fully_paid_savings_can_select_an_equivalent_repair(card):
    plan, pairs = experiment(card, seconds=8, future=30)
    result = assess(card, plan, pairs)
    assert result["status"] == "development_only" and not result["production_authorized"]
    assert result["selected"] == card["version"]
    assert (result["extra_s"], result["minimum_payback_jobs"]) == (12 + 6*8, 30)
    assert all(g["repeatable_cost"] and not g["quality"] for g in result["gates"].values())
    short, _ = experiment(card, seconds=8, future=29)
    assert assess(card, short, pairs)["status"] == "defer"


@pytest.mark.parametrize("tns,seconds,expected", [
    (-10, 10, "defer"), (-10, 9.6, "defer"), (-5, 10, "development_only"),
    (-5, 11, "defer"), (-12, 5, "reject")])
def test_equal_quality_costs_and_quality_regressions(card, tns, seconds, expected):
    plan, pairs = experiment(card, tns=tns, seconds=seconds)
    result = assess(card, plan, pairs)
    assert result["status"] == expected
    assert result["selected"] == (card["version"] if expected == "development_only" else rsi.BASE)


def test_rollback_on_one_later_loss_even_with_other_wins(card):
    plan, pairs = experiment(card, tns=-4)
    loss = pair(ev.digest("new"), card, tns=-12, seconds=5)
    result = assess(card, plan, pairs, previously_active=True, observed=[loss])
    assert result["status"] == "rollback" and result["selected"] == rsi.BASE
    assert result["blocked"] == [ev.digest(loss)]


def test_worse_endpoint_count_vetoes_better_tns(card):
    plan, pairs = experiment(card, tns=-4)
    control, candidate = pairs[plan["holdout"][0]]
    r = control["record"]
    r["candidate"]["metrics"]["setup_violating_endpoints"] = 1
    r["decision"] = native.decide(r["original"], r["physical"], r["candidate"])
    row = review.compare(control, candidate, version=card["version"])
    assert row["delta"] > 0 and not row["improved"]
    assert "setup_violating_endpoints" in row["risks"]
    assert assess(card, plan, pairs)["status"] == "reject"


def test_missing_family_may_not_be_reclassified_as_monitor(card):
    plan, pairs = experiment(card, tns=-5)
    key = plan["holdout"][0]
    missing = pairs.pop(key)
    result = assess(card, plan, pairs)
    assert result["missing"] == [key] and result["status"] == "defer"
    with pytest.raises(ValueError):
        assess(card, plan, pairs, observed=[missing])


def test_cheap_runs_without_intervention_do_not_supply_votes(card):
    plan, pairs = experiment(card, seconds=5)
    arms = pairs[plan["holdout"][0]]
    for trial in arms:
        r = trial["record"]
        for k in ("candidate", "decision", "cts_trials"):
            del r[k]
        r.update(timing_outcome="not_attempted", accepted=False, improved=False,
                 selected=r["original"]["run"], refinement=None)
    row = review.compare(*arms, version=card["version"])
    assert not row["active"] and row["score"] == row["control"] == 0
    assert assess(card, plan, pairs)["status"] == "defer"


@pytest.mark.parametrize("outcome", ["rejected", "screened"])
def test_costly_discarded_candidate_scores_only_its_preserved_layout(card, outcome):
    before, after = pair(ev.digest("case"), card, tns=-1)
    r = after["record"]
    r.update(timing_outcome=outcome, selected=r["original"]["run"], accepted=False,
             improved=False)
    if outcome == "rejected":
        r["candidate"]["metrics"]["power"] = 1.1
        r["decision"] = native.decide(r["original"], r["physical"], r["candidate"])
    else:
        del r["candidate"]
        r["timing_screen"] = dict(skipped_signoff=True, risks=["power"])
        r["decision"] = dict(accepted=False, risks=["power"], screened=True,
                             score=None, gain=0., closed=False)
    row = review.compare(before, after, version=card["version"])
    assert row["score"] == 0 and row["loss"] and row["seconds"][1] == after["seconds"]


def test_lost_strict_signoff_vetoes_equal_physical_metrics(card):
    family = ev.digest("case")
    before = arm(family, None, tns=0)
    after = arm(family, card, tns=0, ordinal=1)
    after["record"]["candidate"]["strict"] = False
    after["record"]["closed"] = False
    row = review.compare(before, after, version=card["version"])
    assert "lost_strict" in row["risks"] and not row["identical"]


@pytest.mark.parametrize("which", ["family", "rtl", "overlap", "incomplete"])
def test_no_split_or_source_contamination(card, which):
    plan, _ = experiment(card)
    selection, holdout, files = plan["selection"], plan["holdout"], plan["sources"]
    if which == "family":
        holdout[0] = card["training"][0]
    elif which == "rtl":
        files[holdout[0]] = files[card["training"][0]]
    elif which == "overlap":
        files[holdout[0]] = files[selection[1]]
    else:
        del files[holdout[1]]
    with pytest.raises(ValueError):
        review.freeze(card, selection, holdout, paid_seconds=0, future=10, sources=files)


@pytest.mark.parametrize("fault", ["null", "no_light", "wrong_action", "checkpoint", "signoff",
                                   "constraint", "deadline", "unpaid", "tamper", "failed"])
def test_damaged_or_incomplete_evidence_cannot_win(card, fault):
    before, after = pair(ev.digest("case"), card)
    r = after["record"]
    cts = r["cts_trials"]
    if fault == "null":
        r["cts_trials"] = None
    elif fault == "no_light":
        del cts["trials"]["light"]
    elif fault == "wrong_action":
        r["refinement"] = "adaptive"
    elif fault == "checkpoint":
        cts["manifest"]["files"]["4_cts.odb"] = ev.digest("another database")
        for row in cts["trials"].values():
            row["source"] = cache.digest(cts["manifest"])
    elif fault == "signoff":
        r["candidate"]["metrics"]["lvs"] = "failed"
    elif fault == "constraint":
        r["candidate"]["applied"] = ev.digest("relaxed")
    elif fault == "deadline":
        after["seconds"] = after["limit"] + 1
    elif fault == "unpaid":
        cts["trials"]["light"]["seconds"] = 20
    elif fault == "tamper":
        r["decision"]["accepted"] = False
    else:
        cts["trials"]["light"]["rc"] = 1
    with pytest.raises(ValueError):
        review.compare(before, after, version=card["version"])


@pytest.mark.parametrize("change", ["seconds", "pin", "plan", "ordinal", "concurrent", "swap"])
def test_host_seals_order_cost_and_family_assignment(card, change):
    plan, pairs = experiment(card, seconds=8)
    family, other = plan["selection"][:2]
    a, b = pairs[family]
    pins = None
    if change in ("seconds", "pin"):
        pins = {k: ev.digest(v) for k, v in pairs.items()}
        if change == "seconds":
            b["seconds"] -= .01
        else:
            del pins[family]
    elif change == "plan":
        plan["future"] += 1
    elif change == "ordinal":
        b["ordinal"] = a["ordinal"]
    elif change == "concurrent":
        b["start"] = a["start"]
    else:
        pairs[family], pairs[other] = pairs[other], pairs[family]
    with pytest.raises(ValueError):
        assess(card, plan, pairs, pins=pins)


def test_idle_savings_cannot_pay_for_the_evaluation(card):
    # Three genuinely cheaper repairs plus a fourth, unchanged task in each
    # split. A faster idle run must still be charged but never earn credit.
    plan, pairs = experiment(card, seconds=8)
    for i, split in enumerate(review.SPLITS):
        family = ev.digest(["idle", i])
        plan[split].append(family)
        plan["sources"][family] = list(signed(family)["rtl"].values())
        pairs[family] = pair(family, card, seconds=2)
        for side in pairs[family]:
            root = side["record"]["original"]
            side["record"] = dict(original=root, physical=deepcopy(root), selected=root["run"],
                                  timing_outcome="not_attempted", accepted=False, improved=False,
                                  closed=False, promotion_authorized=False)
    plan = review.freeze(card, plan["selection"], plan["holdout"], paid_seconds=12,
                         future=40, sources=plan["sources"])
    result = assess(card, plan, pairs)
    for gate in result["gates"].values():
        assert (gate["acted"], gate["saved"], gate["credited"]) == (3, 14, 6)
    assert result["extra_s"] == 12 + 6*8 + 2*2
    assert result["minimum_payback_jobs"] == 43  # ceil(64 / (6 / 4))
    assert result["status"] == "defer"


def test_inactive_quality_noise_does_not_vote_and_regressions_still_veto(card):
    plan, pairs = experiment(card)
    rows = [review.compare(*pairs[f], version=card["version"]) for f in plan["selection"]]
    rows[0] = review.compare(*pair(rows[0]["family"], card, tns=-7), version=card["version"])
    idle = review.compare(*pair(ev.digest("idle"), card, tns=-6), version=card["version"])
    gate = review._split(rows + [dict(idle, active=False)])
    assert gate["acted"] == 3 and gate["wins"] == 1 and not gate["passes"]
    idle_loss = review.compare(*pair(ev.digest("loss"), card, tns=-14), version=card["version"])
    gate = review._split(rows + [idle, dict(idle_loss, active=False)])
    assert gate["quality"] and not gate["passes"] and gate["unsafe"] == [idle_loss["family"]]


def test_retiring_nothing_cannot_claim_any_runtime_gain(card):
    untouched = dict(card, retire=[])
    del untouched["version"]
    untouched["version"] = ev.digest(untouched)
    plan, pairs = experiment(untouched, seconds=5)
    result = assess(untouched, plan, pairs)
    assert result["status"] == "defer" and result["minimum_payback_jobs"] is None
    for gate in result["gates"].values():
        assert gate["acted"] == gate["credited"] == 0 and gate["median_ratio"] is None
        assert gate["saved"] > 0 and not gate["repeatable_cost"]


@pytest.mark.parametrize("relabel", [False, True])
def test_monitor_cannot_vote_twice_even_under_another_family(card, relabel):
    plan, pairs = experiment(card, tns=-4)
    loss = pair(ev.digest("later"), card, tns=-12)
    repeated = deepcopy(loss)
    if relabel:
        for arm_record in repeated:
            arm_record["family"] = ev.digest("renamed")
    with pytest.raises(ValueError, match="reused monitor"):
        assess(card, plan, pairs, observed=[loss, repeated], previously_active=True)


def test_updated_evaluator_requires_rejudging_even_identical_receipts(card, tmp_path, monkeypatch):
    from r2g_agent import harness_cycle38 as cycle
    plan, pairs = experiment(card, tns=-5)
    monkeypatch.setattr(cycle, "evidence", lambda *args: (pairs, []))
    args = dict(workspace=tmp_path, root=None, sources={}, plan=plan, card=card,
                expected=plan["digest"], receipts={k: ev.digest(v) for k, v in pairs.items()})
    old = cycle.advance(**args, head="")
    decision = old["entry"]["decision"]
    assert decision["status"] == "development_only" and decision["evaluator"] == review.rules_id()
    monkeypatch.setattr(review, "rules_id", lambda: ev.digest("new evaluator"))
    with pytest.raises(ValueError, match="stale review"):
        cycle.worker_options(card, decision, expected=ev.digest(decision))
    fresh = cycle.advance(**args, head=old["head"])
    assert fresh["head"] != old["head"] and fresh["entry"]["previous"] == old["head"]
    assert fresh["entry"]["decision"]["evaluator"] == review.rules_id()
    assert fresh["entry"]["receipts"] == old["entry"]["receipts"]
    assert cycle.advance(**args, head=fresh["head"])["head"] == fresh["head"]


def test_distinct_receipts_for_one_screen_are_not_two_counterexamples():
    from r2g_agent import harness_counterexample38 as memory

    def gate_trial(checkpoint, run, *, accepted=False):
        trial = arm(ev.digest("repeat"), None)
        r = trial["record"]
        cts = r["cts_trials"]
        cts["manifest"]["files"]["4_cts.odb"] = ev.digest(checkpoint)
        rows = cts["trials"]
        name = r["refinement"] = "path_gate_0"
        hook = "synthetic gate program"
        rows[name] = dict(rows["light"], program=timing.digest(hook), after=obs(-6, -3))
        for item in rows.values():
            item["source"] = cache.digest(cts["manifest"])
        cts["plan"] = timing.choose(r["physical"]["metrics"], rows, targets={name: hook})
        if not accepted:
            del r["candidate"]
            risks = ["setup_violating_endpoints"]
            r.update(seconds=5, accepted=False, improved=False, timing_outcome="screened",
                     selected=r["original"]["run"],
                     timing_screen=dict(skipped_signoff=True, run=run, sta=ev.digest("report"),
                                        observed=dict(r["physical"]["metrics"], setup_violating_endpoints=3),
                                        risks=risks),
                     decision=dict(accepted=False, risks=risks, screened=True, gain=0.,
                                   score=None, closed=False))
        return trial

    same_run = [gate_trial("cts-A", "RUN_1"), gate_trial("cts-B", "RUN_1")]
    assert not memory.mine(same_run)["items"]
    independent = [same_run[0], gate_trial("cts-B", "RUN_2")]
    assert len(memory.mine(independent)["items"]) == 1
    accepted = gate_trial("cts-C", "RUN_3", accepted=True)
    assert not memory.mine(independent + [accepted])["items"]


@pytest.mark.parametrize("fault",["clock","tool","before","phantom"])
def test_same_tampering_in_both_arms_still_fails(card,fault):
    p=pair(ev.digest("paired"),card)
    for a in p:
        r=a["record"]["cts_trials"]
        manifest=r["manifest"]
        if fault=="clock":
            manifest["files"]["4_cts.sdc"]=manifest["context"]["sdc"]=ev.digest("moved")
        elif fault=="tool":
            manifest["context"]["tools"]["openroad"]=ev.digest("other")
        elif fault=="before":
            v=r["trials"]["light"]
            v["before"]=dict(v["before"],setup_tns=-100.)
        else:
            r["plan"]["eligible"]["unmeasured"]=1.
        for x in r["trials"].values():
            x["source"]=cache.digest(manifest)
    with pytest.raises(ValueError):
        review.compare(*p,version=card["version"])
