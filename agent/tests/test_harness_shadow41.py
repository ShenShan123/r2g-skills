"""R41 tests. Prefix-only predictions, partial feedback and audit denominators."""
from copy import deepcopy

import pytest

from test_harness_review38 import arm
from r2g_agent import harness_shadow41 as sh, harness_price41 as price, rsi_evidence as ev


def sample(case, *, outcome="accepted", tns=-10):
    trace = arm(ev.digest(case.casefold()), None, tns=tns)
    rec = trace["record"]
    m = rec["candidate"]["metrics"]
    sta = rec["candidate"]["sta"]
    observed = {k:v for k,v in m.items() if k.startswith(("setup_", "hold_")) or k in ("area","power","leakage")}
    if outcome != "accepted":
        reasons = ["setup_tns"] if outcome == "regression" else ["insufficient_signoff_budget"]
        if outcome == "regression":
            observed["setup_tns"] = -21.
        del rec["candidate"]
        rec.update(selected=rec["physical"]["run"], accepted=False, improved=False, timing_outcome="screened",
                   decision=dict(risks=reasons))
    rec["timing_screen"] = dict(sta=sta, observed=observed, skipped_signoff=outcome != "accepted")
    rec["estimated_route_and_drc_s"] = 30.
    return trace


def measure(case, outcome="accepted", model=None, tns=-10):
    trace = sample(case, outcome=outcome, tns=tns)
    return sh.assess(trace, case=case, family=case, model=model, route_s=4)


def prefix(case):
    rec = sample(case)["record"]
    return rec["physical"], rec["cts_trials"]


def priced(case, tns):
    trace = sample(case, tns=tns)
    return price.annotate(sh.assess(trace, case=case, family=case, route_s=3), trace)


def test_prefix_forecast_ignores_all_later_information():
    m = sh.fit([measure("A"),measure("B")])
    win, lost = [measure("C", mode, m) for mode in ("accepted","regression")]
    assert win["verdict"] == lost["verdict"]
    assert win["verdict"]["prediction"] == "helpful"
    assert win["actual"] != lost["actual"]
    assert lost["routed_tns_ps"] == -21 and lost["retained_tns_ps"] == -20
    assert lost["signed_candidate_tns_ps"] is None


def test_no_inferred_loss_for_missing_signoff():
    r = measure("a", "unaudited")
    assert r["actual"] == "unknown" and r["routed_tns_ps"] == -10
    assert not sh.fit([r])["bins"]


def test_single_purchased_route_cannot_increase_support_by_reuse():
    r = measure("A")
    with pytest.raises(ValueError):
        sh.fit([r,dict(r,family="fake")])
    with pytest.raises(ValueError):
        sh.fit([r,dict(r,case="rerun")])
    with pytest.raises(ValueError):
        sh.summarize([r,r], enrolled=["A"])
    m = sh.fit([r])
    assert sh.predict(*prefix("A"), model=m)["reason"] == "already_seen"
    assert sh.predict(*prefix("B"), model=m)["reason"] == "sparse"


def test_conflict_in_one_bucket_returns_uncertainty():
    m = sh.fit([measure("x"),measure("y","regression")])
    r = sh.predict(*prefix("z"), model=m)
    assert r["reason"] == "conflict" and r["suggestion"] == "baseline" and r["risk"] == .5


def test_miss_veto_even_if_other_routes_waste_time():
    m = sh.fit([measure(x,"regression") for x in ("A","B")])
    rows = [measure("c", model=m), measure("d","regression", m)]
    s = sh.summarize(rows, enrolled=["c","d","e"])
    assert s["missing"] == ["e"] and s["shadow"]["missed"] == ["c"]
    assert s["shadow"]["status"] == "revoke" and s["shadow"]["potential_route_s"] == 4
    assert not s["shadow"]["skip_authorized"] and s["extra_physical_runs"] == 0
    assert s["shadow_executed"]["wall_s"] == s["baseline"]["wall_s"]


def test_no_win_denominator_cannot_earn_eligibility():
    s = sh.summarize([measure("Q","regression")], enrolled=["Q"])
    assert s["shadow"]["miss_fraction"] is None and s["shadow"]["status"] == "defer"
    assert s["ranked_nonwin_auc"] is None


def test_cheap_threshold_misses_small_gain():
    trial = sample("t")
    probe = trial["record"]["cts_trials"]
    probe["trials"]["light"]["after"]["setup_tns"] = -19.85
    probe["plan"].update(gain=.0075, eligible={"light":.0075})
    row = sh.assess(trial, case="t", family="t", route_s=5)
    summary = sh.summarize([row], enrolled=["t"])
    assert summary["cts_1pct"]["missed"] == ["t"] and not summary["shadow"]["missed"]


@pytest.mark.parametrize("damage", ["stale_source", "nan", "unknown_action", "changed_model"])
def test_invalid_prefix_is_inert(damage):
    parent, packet = prefix("z")
    model = sh.fit([measure("x"),measure("y")])
    if damage == "stale_source":
        packet["trials"]["light"]["source"] = "different"
    if damage == "nan":
        packet["plan"]["gain"] = float("nan")
    if damage == "unknown_action":
        packet["plan"]["selection"] = "other"
    if damage == "changed_model":
        model["bins"].clear()
    result = sh.predict(parent, packet, model=model)
    assert result["suggestion"] == "baseline" and not result["skip_authorized"]
    assert result["reason"] == "invalid_prefix"


@pytest.mark.parametrize("mutation", ["cost", "family", "values"])
def test_wrong_observations_rejected(mutation):
    trace = sample("t")
    if mutation == "values":
        trace["record"]["timing_screen"]["observed"]["setup_tns"] = -55.
    with pytest.raises(ValueError):
        sh.assess(trace, case="t", family="other" if mutation == "family" else "t",
                  route_s=100 if mutation == "cost" else 3)


@pytest.mark.parametrize("inherited", [True,False])
def test_setup_only_estimate_identifies_hold_conflict_without_altering_evidence(inherited):
    parent, packet = prefix("Z")
    if inherited:
        for trial in packet["trials"].values():
            trial["before"].update(hold_tns=-1, hold_wns=-1)
    packet["trials"]["light"]["after"].update(hold_tns=-15, hold_wns=-3)
    packet["plan"].update(selection=None, gain=None, eligible={})
    original = deepcopy(packet)
    result = price.estimate(parent, packet, route_estimate_s=12, family="Z")
    t = result["trials"]["light"]
    assert result["signed_hold_tns_ps"] == 0 and result["reason"] == "setup_blocked_by_hold_proxy"
    assert t["hold_conflict"] == ("inherited" if inherited else "introduced")
    assert t["hold_loss_exceeds_setup_gain"] and packet == original and not result["skip_authorized"]


def test_calibration_predicts_on_matching_evidence_and_prices_only_known_cost():
    model = price.calibrate([priced("X", -8), priced("Y",-4)])
    def ask(name, seconds, remaining=None):
        return price.estimate(*prefix(name), family=name, model=model,
                              route_estimate_s=seconds, remaining_s=remaining)
    result = ask("Z",120)
    assert result["support"] == 2 and result["gain"] == pytest.approx(.7)
    assert result["pct_per_estimated_hour"] == pytest.approx(2100)
    assert ask("Z", 240)["pct_per_estimated_hour"] == pytest.approx(1050)
    assert ask("X", 60)["reason"] == "already_seen"
    assert ask("Z", None)["reason"] == "unknown_cost"
    assert ask("Z", 120, 115)["reason"] == "over_budget"


def test_changed_tool_or_script_never_inherits_qualification():
    model = price.calibrate([priced("A",-7),priced("B",-11)])
    parent, packet = prefix("T")
    packet["trials"]["light"]["program"] = ev.digest("changed")
    r = price.estimate(parent, packet, route_estimate_s=40, family="T", model=model)
    assert r["support"] == 0 and r["gain"] is None


def test_seen_family_cannot_be_disguised_by_fresh_rtl():
    a,b = measure("X"),measure("Y")
    priors = sh.fit([a,b])
    parent, packet = prefix("Z")
    assert sh.predict(parent,packet,model=priors,family="X")["reason"] == "already_seen"


def test_shadow_never_authorizes_even_when_every_skip_was_safe():
    model = sh.fit([measure("X", "regression"), measure("Y", "regression")])
    first = measure("A", "regression", model=model)
    second = measure("B")
    check = sh.summarize([first,second],enrolled=["A","B"])["shadow"]
    assert not check["skip_authorized"] and check["status"] == "needs_paired_validation"


def test_hold_trigger_does_not_pass_as_valid_selection():
    parent, packet = prefix("Z")
    packet["trials"]["light"]["after"]["hold_wns"] = -1
    assert sh.predict(parent,packet)["reason"] == "invalid_prefix"
    assert price.estimate(parent,packet,family="z",route_estimate_s=1)["gain"] is None
