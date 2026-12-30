"""No experimental checkout, model or EDA job needed."""
from dataclasses import replace
from hashlib import sha256
import json

import pytest

from r2g_agent import rsi_transfer as t


def _sha(name):
    return sha256(name.encode()).hexdigest()


def _dataset(count=7):
    data = dict(arms={}, designs={}, rows={})
    names = sorted({name for pair in t._PAIRS.values() for name in pair})
    for arm in names:
        workers = 10 if arm == t._REF else 4 if arm == "d_stack_drc" else 2
        data["arms"][arm] = dict(cores=4, workers=workers, tools=_sha("tools"))
    for i in range(count):
        case = "C" + str(i)
        data["designs"][case] = dict(family=_sha("family" + str(i)))
        for arm in names:
            if arm not in (*t._PAIRS["stack"], *t._PAIRS["gate" if i % 2 else "m1"]):
                continue
            key = arm + "/" + case
            improved = arm in {pair[1] for pair in t._PAIRS.values()}
            data["rows"][key] = dict(
                cells=100 + i, status="pass", stage="final", A=True, B=True, B_stopped=False,
                n=0 if improved else 3, rules={} if improved else {"M5.S.4": 3},
                lvs="CORRECT", drc="clean" if improved else "violations",
                setup_tns=-9 if improved else -10, setup_wns=-1, hold_tns=0, hold_wns=1,
                flow_s=12, sign_s=3, sdc=_sha(case), env=[_sha(str(j)) for j in range(3)],
                **{k: _sha(key + k) for k in ("result", "report", "sta", "gds")})
    return data


def test_guard_and_posthoc_use_only_visible_information():
    data = _dataset()
    data["rows"]["d_stack_drc/C1"]["setup_tns"] = -10.1
    result = t._study(data, ["stack"], set())
    decision = result["primary"]["decisions"]["C1"]
    assert decision["choices"]["guarded_from_left"] == 1
    assert "C1" not in decision["donors"]
    assert result["primary"]["summary"]["guarded_from_left"]["delivered_adverse_vs_root"] == 1
    before = result["primary"]["summary"]["right"]
    after = result["posthoc_root_pareto_fixed_choices"]["right"]
    assert after["delivered_adverse_vs_root"] == 0
    assert after["drc_clean"] == before["drc_clean"] - 1
    assert before["branch_seconds"] == after["branch_seconds"] == 105
    data["rows"]["d_stack_drc/C1"].update(setup_tns=-95, flow_s=900)
    new = t._study(data, ["stack"], set())
    assert decision == new["primary"]["decisions"]["C1"]


def test_donor_families_are_unique_and_never_cross_panels():
    rows, _ = t._panel(_dataset(10), "stack", set())
    first = rows[0].query
    duplicate = replace(rows[1], query=replace(rows[1].query, case="other"))
    target = replace(rows[0], query=replace(first, case="different"))
    wrong_panel = replace(duplicate, query=replace(duplicate.query, family="new", panel="gate"))
    pool = [duplicate, target, wrong_panel] + rows
    picked = t._neighbors(first, pool)
    assert len(picked) == len({r.query.family for r in picked}) == 5
    assert all(r.query.panel == first.panel and r.query.family != first.family for r in picked)
    assert t._neighbors(first, pool[::-1]) == picked
    assert t._selection(first, [duplicate] * 8, .001)["choices"]["guarded_from_left"] == 0


def test_cost_price_and_influential_family_guard():
    data = _dataset(4)
    data["rows"]["d_stack_drc/C1"]["flow_s"] = 700
    data["rows"]["d_stack_drc/C2"]["flow_s"] = 400
    rows, _ = t._panel(data, "stack", set())
    dec = t._selection(rows[0].query, rows, .001)
    assert dec["choices"]["nearest"] == 1
    assert dec["vetoes"]["guarded_from_left"] == ["fragile"]
    assert dec["choices"]["guarded_from_left"] == 0
    assert t._selection(rows[0].query, rows, 0)["choices"]["guarded_from_left"] == 1
    assert t._selection(rows[0].query, rows, .002)["choices"]["nearest"] == 0


def test_skipping_a_costly_design_can_lose_a_repair_and_returning_to_root_is_not_free():
    data = _dataset(4)
    for case in ("C1", "C2", "C3"):
        data["rows"]["d_stack_drc/" + case].update(flow_s=2800, setup_tns=-12)
    report = t._study(data, ["stack"], set())
    summary = report["primary"]["summary"]
    assert summary["nearest"]["vs"]["right"]["effects"]["net"]["positive"] >= 2
    assert summary["nearest"]["vs"]["right"]["effects"]["score"]["negative"] == 1
    assert summary["nearest"]["drc_clean"] == 0 and summary["right"]["drc_clean"] == 1
    costly = report["records"]["C1"]["outcomes"][1]
    assert costly["kept"] and costly["seconds"] == 2803
    assert costly["metrics"]["drc_violations"] == 3 and costly["raw_metrics"]["drc_violations"] == 0


@pytest.mark.parametrize("change,reason", [
    (dict(B=False), "incomplete signing"), (dict(env=[_sha("wrong")] * 3), "different signoff environment"),
    (dict(sdc=_sha("wrong")), "different constraints"), (dict(sign_s=0), "incomplete signing"),
    (dict(flow_s=-1), "invalid historical cost"), (dict(gds=_sha("screen1/C1gds")), "repeated artifact"),
    (dict(status="fail"), "ambiguous failure"),
])
def test_excluded_assignments_remain_visible(change, reason):
    data = _dataset(2)
    data["rows"]["d_gate_pad1_um/C1"].update(change)
    rows, membership = t._panel(data, "gate", set())
    assert not rows and membership["assigned"] == 1 and membership["reasons"] == {reason: 1}


def test_failed_arms_charged_and_missing_sibling_is_not_a_trial():
    data = _dataset()
    data["rows"]["d_gate_pad1_um/C1"] = dict(status="fail", stage="cts", sign_s=0, flow_s=43,
                                             sdc=_sha("C1"), result=_sha("failure"))
    del data["rows"]["d_gap_even_um/C3"]
    rows, membership = t._panel(data, "gate", {_sha("family5")})
    assert membership["reasons"] == {"missing sibling": 1, "reserved": 1}
    assert len(rows) == 1 and rows[0].outcomes[0]["failed"] and rows[0].outcomes[0]["kept"]
    total = t._evaluate(rows, .001)["summary"]["left"]
    assert total["failures"] == 1 and total["branch_seconds"] == 43
    assert total["including_screen_seconds"] == 58 and total["family_mean_score"] == 0
    data["arms"]["d_gate_pad1_um"]["workers"] = 3
    assert t._panel(data, "gate", set())[1]["reasons"]["different workers"] >= 1


def test_sealed_inputs_family_weighting_cost_and_overlap(tmp_path, monkeypatch):
    data = _dataset(6)
    data["designs"]["C1"]["family"] = _sha("family0")
    for i in (0, 1):
        data["rows"][f"d_stack_drc/C{i}"]["setup_tns"] = -30
    history, split, fresh = (tmp_path / f for f in ("history", "split", "fresh"))
    history.write_text(json.dumps(data))
    split.write_text(json.dumps(dict(validation=["family2"], protected=["family3"])))
    fresh.write_text(json.dumps([[42, "C1", "family0"], [130, "unknown", "family3"]]))
    with pytest.raises(ValueError, match="unrecognized"):
        t.transfer(history, split)
    monkeypatch.setattr(t.hist, "HISTORY_SHA256", _sha(history.read_text()))
    with pytest.raises(ValueError, match="split"):
        t.transfer(history, split)
    monkeypatch.setattr(t.ev, "ASAP7_SPLIT", _sha(split.read_text()))
    report = t.transfer(history, split, fresh=fresh)
    assert report["votes"] == 0 and not report["promotion_authorized"]
    assert report["stack"]["families"] == 3 and report["stack"]["cases"] == 4
    static = report["stack"]["primary"]["summary"]["right"]
    assert static["family_mean_score"] == pytest.approx(.505 * 2 / 3)
    assert static["failures"] == 0 and static["branch_seconds"] == 60
    assert report["ledger"]["used_seconds"] == 4 * 4 * 15
    assert report["ledger"]["archive_seconds"] == 6 * 4 * 15
    assert report["ledger"]["overlapping_cases"] == 4
    overlap = report["prospective_overlap"]
    assert overlap["panel_families"]["stack"] == [_sha("family0")]
    assert overlap["reserved_families"] == [_sha("family3")]
    assert overlap["archive_cases"] == ["C1"]
    assert report["stack"] == t.transfer(history, split)["stack"]
