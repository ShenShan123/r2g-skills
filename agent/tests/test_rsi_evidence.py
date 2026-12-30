"""Small signed-export fixtures. No private archives, ORFS or model calls."""
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
import json

import pytest

from r2g_agent import rsi_evidence as evidence


UM, LVT, MAP = "asap7_upper_metal_skip", "asap7_vt_swap_lvt", "backend_aware_synth_retune"
A, C, D = UM + "+" + LVT, LVT + "+" + MAP, UM + "+" + LVT + "+" + MAP


def hashed(text):
    return sha256(text.encode()).hexdigest()


def reading(extra=None):
    # A and C retain the same LVT base. Completing their interaction requires D.
    rows = [("", 2, -100), (A, 0, -40), (LVT, 1, -45), (C, 1, -35)]
    rows.extend(extra or [])
    d = dict(case="D1", family=hashed("family"), receipt=hashed("receipt"),
             branches={}, ledger={}, physical={}, offers=[], scores={},
             model_calls=0, harness_build="dev", cores=4,
             caps=dict(run_flow=len(rows)-1, run_signoff=len(rows)-1, wall_seconds=200),
             applied_period=["100"], agent_eda_seconds=(len(rows)-1)*11,
             verification_eda_seconds=0, default_action=LVT)
    for i, (name, count, tns) in enumerate(rows, 1):
        rid = f"RUN_{i:03}"
        m = dict(lvs="clean", drc_violations=count, drc_rules={"M5.S.4": count} if count else {},
                 setup_tns=tns, setup_wns=min(1, tns/2), setup_violating_endpoints=2 if tns else 0,
                 hold_tns=0, hold_wns=2, hold_violating_endpoints=0)
        d["ledger"][rid] = dict(metrics=m, b_complete=True, flow_verified=True,
                                environment=hashed("env"), sdc=hashed("sdc"),
                                gds=hashed("gds"+rid), sta=hashed("sta"+rid), report=hashed("drc"+rid))
        d["scores"][rid] = evidence.grade(d["ledger"]["RUN_001"]["metrics"], m)
        p = d["physical"][rid] = dict(area=10, core=20, die=30, power=.1, leakage=.001)
        if name:
            p["abc"] = "speed" if MAP in name else "area"
            offer = dict(parent="RUN_001", recipes=name.split("+"), key=hashed(name),
                         route="joint" if UM in name else "timing_first",
                         candidate=True, targeted_drc=1, priority=.5)
            d["offers"].append(offer)
            d["branches"][rid] = dict(deepcopy(offer), config_hash=hashed("cfg"+name),
                                      flow_seconds=10, signoff_seconds=1)
    d["delivered_run"] = max(d["scores"], key=d["scores"].get)
    return d


def archive(folder, d, **additional):
    rows = {"artifacts/D1/readings.json": d, **additional}
    lines = []
    for name, obj in rows.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(obj)
        path.write_text(text)
        lines.append(f"{hashed(text)}  ./{name}\n")
    (folder / "SHA256SUMS").write_text("".join(lines))
    return folder


@pytest.mark.parametrize("pointer, value", [
    ("signoff_incident", True), ("sdc_unchanged", False), ("platform_unchanged", False),
    ("bound_to_layout", False), ("rtl_changed", True), ("rtl_added", True), ("model_calls", False),
    ("caps.run_signoff", float("nan")), ("caps.wall_seconds", 1), ("caps.run_flow", 2),
    ("agent_eda_seconds", 80), ("verification_eda_seconds", -1), ("branches.RUN_004.flow_seconds", .1),
    ("branches.RUN_003.signoff_seconds", 10**400), ("ledger.RUN_003.missing_signoff", True),
    ("ledger.RUN_002.metrics.setup_wns", -99), ("ledger.RUN_002.metrics.lvs", "bad"),
    ("ledger.RUN_003.b_complete", False), ("ledger.RUN_003.sdc", hashed("different")),
    ("branches.RUN_004.route", "drc_first"), ("branches.RUN_004.candidate", False),
    ("branches.RUN_004.candidate", 1), ("branches.RUN_004.targeted_drc", True),
    ("baseline_signoff_s", -1),
    ("branches.RUN_004.targeted_drc", 10), ("branches.RUN_004.priority", .001),
    ("physical.RUN_004.abc", "area"), ("physical.RUN_002.leakage", -1),
    ("default_action", C), ("scores.RUN_001", False), ("delivered_run", "RUN_004"),
    ("prefix_features", {"overlap": -1}),
])
def test_conflicting_export_is_not_admitted(pointer, value):
    d = reading()
    ref = d
    *fields, key = pointer.split(".")
    for field in fields:
        ref = ref[field]
    ref[key] = value
    with pytest.raises(ValueError):
        evidence.parse(d)


def test_factual_contrasts_without_menu_do_not_imply_future_offers():
    d = reading()
    for k in ("physical", "offers", "default_action", "scores", "applied_period"):
        del d[k]
    sample = evidence.parse(d)
    assert not sample.prefix.offers and not sample.prefix.default
    assert sample.best(LVT).action == A
    diff = next(r for r in evidence.effects(sample) if r["before"] == A and r["after"] == C)
    assert diff["oriented_delta"] == {"drc_violations": -1, "setup_tns": 5, "hold_tns": 0}
    assert diff["regressions"] == ["drc_violations"]


def test_decision_input_bound_to_prefix_only():
    a = evidence.parse(reading())
    d = reading([(D, 0, -1)])
    d["ledger"]["RUN_002"]["metrics"]["later_winner"] = D
    b = evidence.parse(d)
    d["ledger"]["RUN_002"]["metrics"]["drc_rules"]["M5.S.4"] = 1
    assert a.prefix.m == b.prefix.m
    assert a.prefix.features == b.prefix.features
    assert b.best(D).action == D and D not in a.prefix.offers
    kwargs = dict(case="D1", family=a.prefix.family, layout=a.prefix.layout,
                  environment=hashed("env"), build="dev", cores=4,
                  baseline=a.arms[""].m, first=a.arms[A], offers=[LVT], default=LVT, remaining_s=5)
    p = evidence.make_prefix(**kwargs)
    assert p.context == "UM|setup"
    for changes in (dict(offers=["bogus"], default="bogus"),
                    dict(first=replace(a.arms[A], action=LVT+"+"+LVT))):
        with pytest.raises(ValueError):
            evidence.make_prefix(**{**kwargs, **changes})


def test_missing_controls_are_not_synergy():
    rows = evidence.interactions(evidence.parse(reading()))
    assert len(rows) == 3 and all(x["status"] == "missing_control" and not x["delta"] for x in rows)
    assert {tuple(r["pair"]): r["controls"] for r in rows} == {
        (UM, LVT): dict(left="missing", right="observed", joint="observed"),
        (LVT, MAP): dict(left="observed", right="missing", joint="observed"),
        (UM, MAP): dict(left="observed", right="observed", joint="missing"),
    }


@pytest.mark.parametrize("count, tns, expected", [
    (0, -20, "synergy"), (1, -30, "conflict"), (0, -30, "neutral"), (1, -20, "mixed"),
])
def test_same_layout_four_arm_interaction(count, tns, expected):
    d = reading([(D, count, tns)])
    row, = (r for r in evidence.interactions(evidence.parse(d)) if r["base"] == LVT)
    assert row["status"] == expected
    assert row["delta"] == {"setup_tns": tns+30, "hold_tns": 0, "drc_violations": -count}


def test_action_order_cannot_be_rearranged_for_factorial():
    d = reading([(LVT + "+" + UM + "+" + MAP, 0, -20)])
    row, = (r for r in evidence.interactions(evidence.parse(d)) if r["base"] == LVT)
    assert row["controls"]["joint"] == "incompatible_order" and row["delta"] == {}


def test_overlap_is_not_a_repair_loss_when_both_singles_are_dominated():
    # Additive prediction is -30 ps. -32 ps is better than each
    # individual intervention (-40 and -35 ps), with no more DRC.
    d = reading([(D, 0, -32)])
    row, = (r for r in evidence.interactions(evidence.parse(d)) if r["base"] == LVT)
    assert row["delta"]["setup_tns"] == -2
    assert row["status"] == "overlap" and not row["joint_losses"]
    assert not any(row["losses_against_single"].values())


def test_dedup_quarantine_and_charge_malformed_duplicate(tmp_path):
    d = reading()
    a = archive(tmp_path / "a", d)
    rows, meta = evidence.load_archives([a, a])
    assert len(rows) == 1 and meta["measured_branch_seconds"] == 33
    d["ledger"]["RUN_003"]["missing_signoff"] = True
    b = archive(tmp_path / "b", d)
    for paths in ([a, b], [b, a]):
        rows, meta = evidence.load_archives(paths)
        assert not rows and len(meta["excluded"]) == 2
        assert meta["measured_branch_seconds"] == 66 and not meta["promotion_authorized"]


def test_forged_aggregate_or_bad_cost_cannot_undercharge(tmp_path):
    d = reading()
    d["branches"]["RUN_003"]["flow_seconds"] = 1
    rows, meta = evidence.load_archives([archive(tmp_path / "low", d)])
    assert not rows and meta["unknown_cost_runs"] == 1 and meta["measured_branch_seconds"] == 33
    d["branches"]["RUN_003"]["flow_seconds"] = 10**500
    rows, meta = evidence.load_archives([archive(tmp_path / "high", d)])
    assert not rows and meta["unknown_cost_runs"] == 1 and meta["measured_branch_seconds"] == 33


def test_conflicting_extra_metadata_of_exact_copy(tmp_path):
    d = reading()
    one = archive(tmp_path / "a", d, **{"data/fresh.json": [[123, "D1", "family"]]})
    two = archive(tmp_path / "b", d, **{"data/fresh.json": [[124, "D1", "family"]]})
    rows, meta = evidence.load_archives([one, two])
    assert not rows and meta["measured_branch_seconds"] == 33
    archive(tmp_path / "c", d, **{"data/fresh.json": [[123, "D1", "family"], [124, "D1", "other"]]})
    with pytest.raises(ValueError, match="conflicting family"):
        evidence.load_archives([tmp_path / "c"])
