"""No inference providers, EDA executables or on-disk stores are used."""
from copy import deepcopy
import json

import pytest

from r2g_agent import harness_model38 as m


def model(rev="v1", scope="asap7", effort=1):
    return m.profile("tool-free", "fixed", rev, m.ev.digest(scope), {"effort":effort})


def row(i):
    metrics = dict(lvs="CORRECT", setup_tns=-20, setup_wns=-10, setup_violating_endpoints=3,
                   period=100, hold_wns=1, drc_violations=0, drc_rules={})
    stages = {s:{"tns":-20} for s in ("place", "cts", "grt", "finish")}
    return dict(item=dict(id=f"Private{i}", family=f"Family{i}", synth_cells=200+i,
                          baseline_metrics=metrics), nets=1, stages=stages, config=m.ev.digest(["config",i]),
                top=f"PrivateTop{i}", files={"local.v":m.ev.digest(["source",i])})


def receipts(rows, seconds=20):
    paid = {}
    for index, r in enumerate(rows):
        case = r["item"]["id"]
        key = m.ev.digest(case)
        a = dict(case=case, arm="area", abc="1", ok=True, seconds=seconds, tns=-20., wns=-10.,
                 hold=0., cells=50, area=100, core=110, die=150, config=key, canonical=key, worker=m.archive.SCREEN,
                 sdc=key, synth_sdc=key, src=r["config"], mapped=key, log=key,
                 files={"1_synth.json":key, "2_1_floorplan.json":key})
        paid[case+"/area"] = a
        paid[case+"/speed"] = dict(a, arm="speed", abc="0", tns=-15. if index % 4 == 0 else -20.)
    return paid


def provider(choices="SKKK", **override):
    return lambda text: dict(dict(profile=model(), input_tokens=100, output_tokens=30,
                 text=json.dumps({f"r{i+1:02d}":c for i,c in enumerate(choices)})), **override)


@pytest.fixture
def batch():
    training = [row(i) for i in range(6)]
    g = m.learn(training, receipts(training, 1))
    splits = dict(selection=[row(i) for i in range(6,10)], validation=[row(i) for i in range(10,14)])
    paid = receipts(splits["selection"] + splits["validation"])
    rec = {s:{a:m.trial(rows,a,profile=model(),guides=g,invoke=provider(c))
              for a,c in zip(m.ARMS,("SSSS","KKKK","SKKK"))} for s,rows in splits.items()}
    return dict(splits=splits, receipts=paid, records=rec, guides=g, profile=model())


def fresh(batch):
    return m.reassess(**batch, historical=False, pinned=True)


def route(batch, assessment, **changes):
    kw = dict(rows=[row(i) for i in range(15,19)], assessment=assessment, profile=model(),
              expected=m.ev.digest(assessment), guides=batch["guides"], invoke=provider())
    return m.serve(**dict(kw, **changes))


def test_explicit_positive_path_and_discovery_only(batch):
    report = fresh(batch)
    assert report["advisory"] == report["candidate"] == "revised"
    assert report["net_after_comparison_s"] > 0 and not report["promotion_authorized"]
    assert report["costs"]["input_tokens"] == 600 and report["costs"]["usd"] is None
    assert route(batch, report)["try_speed"] == [True, False, False, False]
    for arm in m.ARMS:
        rows = batch["splits"]["selection"]
        text = m.packet(rows, arm, batch["guides"])
        assert not any(x in text for x in ("Private", "Family", "local.v", "r05", rows[0]["config"]))
        assert ("Previous independent designs" in text) == (arm == "current")
        assert ("2/6 speed" in text) == (arm == "revised")


@pytest.mark.parametrize("changed",[model("v2"),model(scope="sky130"),model(effort=2)])
def test_invalidated_without_spend(batch, changed):
    report = fresh(batch)
    for kw in [dict(profile=changed),dict(rows=batch["splits"]["validation"]),dict(expected=m.ev.digest("stale")),
               dict(guides=dict(batch["guides"],training_speed_s=3.)),dict(rows=[row(100)])]:
        assert all(route(batch, report, invoke=lambda _:pytest.fail("unexpected inference"), **kw)["try_speed"])
    with pytest.raises(ValueError):
        m.reassess(**dict(batch,profile=changed))


def test_replay_and_unpinned_never_serve(batch):
    for report in [m.reassess(**batch),m.reassess(**batch,historical=False),m.reassess(**batch,pinned=True)]:
        assert report["advisory"] is None
        assert route(batch, report, invoke=lambda _:pytest.fail("unexpected inference"))["record"] is None


@pytest.mark.parametrize("key",["files","case","family","top"])
def test_reject_overlap(batch,key):
    x,y=[batch["splits"][s][0] for s in m.SPLITS]
    if key in ("case","family"):
        k="id" if key=="case" else key
        y["item"][k]=x["item"][k]
    else:
        y[key]=x[key]
    with pytest.raises(ValueError,match="related development"):
        fresh(batch)


@pytest.mark.parametrize("mode",["late","partial","failed","all_equal","miss","cost","no_positive"])
def test_no_promotion_on_one_loss_or_missing_evidence(batch, mode):
    rec=batch["records"]["validation"]
    if mode=="late":
        batch["receipts"]["Private10/speed"]["seconds"]=m.timing.EARLY + 1
    elif mode=="partial":
        del rec["current"]
    elif mode=="failed":
        rec["bare"]=m.trial(batch["splits"]["validation"],"bare",profile=model(),
                            guides=batch["guides"], invoke=lambda _:1/0)
    elif mode=="all_equal":
        for v in rec.values():
            v["choices"]="SKKK"
    elif mode=="miss":
        rec["revised"]["choices"]="KKKK"
    elif mode=="cost":
        rec["bare"]["seconds"]=2000.
    else:
        batch["receipts"]["Private10/speed"]["tns"]=-20.
    result=fresh(batch)
    assert not result["advisory"] and result["reasons"]
    if mode=="failed":
        assert result["costs"]["calls"]==6 and result["costs"]["usage_missing"]==1
    if mode=="partial":
        assert result["costs"]["calls"]==5
    if mode=="miss":
        assert result["candidate"]=="revised" and "failed_validation" in result["reasons"]


@pytest.mark.parametrize("changes",[
    {"input_tokens":False},{"output_tokens":m.MAX_OUTPUT+1},{"input_tokens":m.MAX_INPUT+1},
    {"usd":-1},{"cached_tokens":105},{"profile":model("different")},{"text":"private error"},
    {"text":'{"r01":"K","r02":"S","r03":"S","r04":"K","r01":"K"}'},{"text":"{}"}])
def test_malformed_response_reverts_to_host_without_storing_text(batch,changes):
    result=route(batch,fresh(batch),invoke=provider(**changes))
    assert all(result["try_speed"]) and not result["record"]["ok"]
    assert "text" not in result["record"] and "private error" not in str(result)


def test_bind_receipts_to_actual_inputs(batch):
    report = fresh(batch)
    altered = deepcopy(report)
    altered["advisory"] = "bare"
    assert all(route(batch, altered, expected=m.ev.digest(report))["try_speed"])
    batch["splits"]["selection"][0]["nets"] = 42
    with pytest.raises(ValueError,match="stale request"):
        fresh(batch)


def test_unauthorized_prose_or_negative_costs_never_sent(batch):
    for key, value in (("training_speed_s", -1000), ("examples", [{"features":["leak"]*10,"eligible":True}]*6)):
        with pytest.raises(ValueError):
            m.trial(batch["splits"]["selection"],"current",profile=model(),
                    guides=dict(batch["guides"],**{key:value}),invoke=lambda _:pytest.fail("inference"))


def test_early_metrics_must_be_paired(batch):
    batch["receipts"]["Private7/speed"]["sdc"]=m.ev.digest("changed")
    with pytest.raises(ValueError,match="pairing"):
        fresh(batch)


@pytest.mark.parametrize("bare_s, winner", [(25., "revised"), (17., "bare"), (21.5, None)])
def test_choose_by_net_savings_including_inference(batch, bare_s, winner):
    from r2g_agent import harness_delivery38 as delivery
    # Bare skips one additional 20 s EDA action, but inference can erase the saving.
    for records in batch["records"].values():
        records["bare"].update(choices="SKKK", seconds=bare_s)
        records["revised"].update(choices="SSKK", seconds=.5)
        records["current"].update(choices="KKKK", seconds=.6)
    training = [row(i) for i in range(6)]
    policy = delivery.tournament(training, receipts(training, 1), batch["splits"],
                                 batch["receipts"], batch["records"], profile=model(),
                                 historical=False, pinned=True)
    assert policy["assessment"]["advisory"] == winner
    assert policy["active"] == (winner or "always_try")
    if winner is None:
        assert "inconclusive_selection" in policy["assessment"]["reasons"]


@pytest.mark.parametrize("action", ["unpaid_speed", "light", "paid_speed"])
def test_batch_never_blocks_a_peer_at_its_reservation(batch, action):
    rows = [row(i) for i in range(15, 20)]
    opts = [dict(budget=500) for _ in rows]
    opts[-1]["budget"] = 420 if action == "unpaid_speed" else 240
    if action == "light":
        opts[-1]["light_ready"] = True
    if action == "paid_speed":
        paid = receipts(rows)
        opts[-1]["screen"] = {k:paid["Private19/"+k] for k in ("area", "speed")}
    base = [m.timing.propose(t, **opt) for t, opt in zip(rows, opts)]
    assert base[-1]["action"] and base[-1]["reserve_s"] == opts[-1]["budget"]
    report = fresh(batch)
    result = m.route(rows, opts, inference_budget_s=10, profile=model(), guides=batch["guides"],
                     invoke=lambda _:pytest.fail("peer would lose a paid or authorized action"),
                     assessment=report, expected=m.ev.digest(report))
    assert result["plans"] == base and result["charged_s"] == 0.
    assert result["record"] is None and not result["advised"]


def test_actual_host_planner_respects_protected_paid_and_other_actions(batch):
    rows=[row(i) for i in range(15,23)]
    paid=receipts(rows)
    opts=[dict(budget=500) for r in rows]
    opts[4]["protected"]=True
    opts[5]["screen"]={k:paid["Private20/"+k] for k in ("area","speed")}
    opts[6]["light_ready"]=True
    # This design could not afford its 420 s action even without inference.
    opts[7]["budget"]=419
    report=fresh(batch)
    outcome=m.route(rows,opts,inference_budget_s=10,profile=model(),guides=batch["guides"],
                    invoke=provider(),assessment=report,expected=m.ev.digest(report))
    plans=outcome["plans"]
    assert outcome["advised"] == [0,1,2,3]
    assert [p["reason"] for p in plans] == [
        "needs_paired_check", "defer_optional_speed", "defer_optional_speed", "defer_optional_speed",
        "keep_incumbent", "early_rejection", "cheap_first", "budget"]
    assert plans[6]["action"] == "light" and all(not p["promotion_authorized"] for p in plans)
    assert all(plans[i]["action"] is None and plans[i]["recipe"] is None for i in (1,2,3))


def test_host_debits_late_call_and_discards_recommendation(batch,monkeypatch):
    rows=[row(i) for i in range(15,19)]
    opts=[dict(budget=500) for _ in rows]
    assert not m.route(rows,opts,inference_budget_s=0)["advised"]
    report=fresh(batch)
    clock=iter([0,0,11,11])
    monkeypatch.setattr(m,"monotonic",lambda:next(clock))
    outcome=m.route(rows,opts,inference_budget_s=10,profile=model(),guides=batch["guides"],
                    invoke=provider(),assessment=report,expected=m.ev.digest(report))
    assert outcome["charged_s"] == 11 and outcome["reason"] == "inference_timeout"
    assert all(p["action"] == "speed" for p in outcome["plans"])
