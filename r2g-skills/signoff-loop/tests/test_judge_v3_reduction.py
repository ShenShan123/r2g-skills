"""2026-12-13 judge v3: timing and DRC A/B trials are judged on how much of the
violation the recipe removes, not on whether the arm reaches zero (user decision; the
planned experiments compare the degree of violation reduction).

Locks:
  - judge_reduction_ex: win only when the LCB of the fraction removed clears the noise
    floor, loss only when the recipe credibly INCREASES the violation, else inconclusive;
  - a jittery control raises the floor (z * its coefficient of variation);
  - samples without a measured magnitude (every pre-v3 stored trial, every non-timing/
    non-DRC check) and a control with no violation keep the pass/fail judge unchanged;
  - _arm_metric measures timing as -TNS on a COMPLETED flow, DRC as the target-class count
    on a definitively-run DRC, and None otherwise;
  - a v2 timing/DRC inconclusive no longer counts toward the re-plan cap, other checks do;
  - every timing strategy id the diagnoser emits is routed as a timing strategy.
"""
import json
import re
from pathlib import Path

import ab_runner
import engineer_loop
import knowledge_db


def _conn(tmp_path):
    c = knowledge_db.connect(tmp_path / "knowledge.sqlite")
    knowledge_db.ensure_schema(c)
    return c


def _t(v, ok=False):
    return {"is_success": ok, "violation": v, "violation_kind": "timing:tns_ns", "wall_s": 100.0}


# ── judge_reduction_ex ───────────────────────────────────────────────────────

def test_large_reduction_without_closure_wins():
    # TNS 10 ns -> ~2 ns: neither arm meets timing, the recipe removed ~80 %.
    assert ab_runner.judge_repeated_ex([_t(10.0), _t(10.4)], [_t(2.0), _t(2.3)]) == (
        "win", "reduction_lcb")


def test_reduction_within_noise_is_inconclusive():
    assert ab_runner.judge_repeated_ex([_t(10.0), _t(10.2)], [_t(9.6), _t(9.4)]) == (
        "inconclusive", "reduction_within_noise")


def test_credible_increase_is_loss():
    assert ab_runner.judge_repeated_ex([_t(10.0), _t(10.1)], [_t(14.0), _t(14.5)]) == (
        "loss", "increase_ucb")


def test_jittery_control_raises_the_floor():
    # control repeats 10 and 20 ns (cv 0.47): a ~23 % mean reduction is not credible.
    a, b = [_t(10.0), _t(20.0)], [_t(11.0), _t(12.0)]
    assert ab_runner.judge_repeated_ex(a, b) == ("inconclusive", "reduction_within_noise")


def test_noisy_recipe_arm_uses_its_lcb():
    # mean reduction 50 %, but repeats at 100 % and 0 %: LCB = 0 -> not credible.
    assert ab_runner.judge_repeated_ex([_t(10.0), _t(10.0)], [_t(0.0), _t(10.0)]) == (
        "inconclusive", "reduction_within_noise")


def test_full_closure_is_a_full_reduction():
    assert ab_runner.judge_repeated_ex([_t(5.0)], [_t(0.0, ok=True)]) == ("win", "reduction_lcb")


def test_floor_env_override(monkeypatch):
    monkeypatch.setenv("R2G_AB_REDUCTION_FLOOR", "0.5")
    # 40 % removed clears the default 10 % floor but not a 50 % one.
    assert ab_runner.judge_repeated_ex([_t(10.0)], [_t(6.0)]) == (
        "inconclusive", "reduction_within_noise")
    monkeypatch.delenv("R2G_AB_REDUCTION_FLOOR")
    assert ab_runner.judge_repeated_ex([_t(10.0)], [_t(6.0)]) == ("win", "reduction_lcb")


def test_legacy_samples_keep_the_pass_fail_judge():
    a = [{"is_success": False, "wall_s": 70.0}]
    b = [{"is_success": False, "wall_s": 75.0}]
    assert ab_runner.judge_repeated_ex(a, b) == ("inconclusive", "both_arms_never_succeed")
    assert ab_runner.reduction_summary(a, b) is None


def test_missing_magnitude_on_one_arm_falls_back():
    # an aborted recipe repeat has no comparable timing -> the whole trial is pass/fail.
    a, b = [_t(10.0)], [{"is_success": False, "violation": None,
                        "violation_kind": "timing:tns_ns"}]
    assert ab_runner.judge_repeated_ex(a, b) == ("inconclusive", "both_arms_never_succeed")


def test_mixed_kinds_fall_back():
    a = [_t(10.0)]
    b = [{"is_success": False, "violation": 1.0, "violation_kind": "drc:all"}]
    assert ab_runner.judge_reduction_ex(a, b) is None


def test_clean_control_falls_back_to_cost_tiebreak():
    a = [_t(0.0, ok=True) | {"wall_s": 1000.0}, _t(0.0, ok=True) | {"wall_s": 1010.0}]
    b = [_t(0.0, ok=True) | {"wall_s": 100.0}, _t(0.0, ok=True) | {"wall_s": 105.0}]
    assert ab_runner.judge_repeated_ex(a, b) == ("win", "cost_tiebreak")


def test_reduction_summary_numbers():
    s = ab_runner.reduction_summary([_t(10.0), _t(10.0)], [_t(4.0), _t(2.0)])
    assert s["kind"] == "timing:tns_ns" and s["control_mean"] == 10.0
    assert s["recipe_mean"] == 3.0 and abs(s["fraction_removed"] - 0.7) < 1e-9


def test_reconcile_keeps_a_stored_pre_v3_verdict():
    mj = json.dumps({"A_samples": [{"is_success": False, "wall_s": 1.0}],
                     "B_samples": [{"is_success": False, "wall_s": 1.0}]})
    assert ab_runner._recompute_verdict(mj, "inconclusive") == "inconclusive"


# ── _arm_metric magnitudes ───────────────────────────────────────────────────

def _run(conn, rid, pp, **kv):
    cols = {"run_id": rid, "project_path": pp, "ingested_at": "2026-12-13T00:00:00Z",
            "platform": "nangate45", "orfs_status": "pass", "total_elapsed_s": 100.0}
    cols.update(kv)
    conn.execute(f"INSERT INTO runs ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                 tuple(cols.values()))
    conn.commit()


def test_timing_arm_violation_is_negative_tns(tmp_path):
    conn = _conn(tmp_path)
    _run(conn, "t1", "/p/a", wns_ns=-0.4, tns_ns=-12.5, timing_tier="fail")
    m = engineer_loop._arm_metric(conn, "/p/a", timing=True)
    assert m["violation"] == 12.5 and m["violation_kind"] == "timing:tns_ns"
    assert m["is_success"] is False


def test_timing_met_reads_zero_and_aborted_flow_reads_none(tmp_path):
    conn = _conn(tmp_path)
    _run(conn, "t2", "/p/met", wns_ns=0.01, tns_ns=None, timing_tier="clean")
    _run(conn, "t3", "/p/abort", orfs_status="fail", wns_ns=None, tns_ns=None)
    assert engineer_loop._arm_metric(conn, "/p/met", timing=True)["violation"] == 0.0
    assert engineer_loop._arm_metric(conn, "/p/abort", timing=True)["violation"] is None


def test_timing_tns_falls_back_to_ppa(tmp_path):
    conn = _conn(tmp_path)
    proj = tmp_path / "arm"
    (proj / "reports").mkdir(parents=True)
    (proj / "reports" / "ppa.json").write_text(
        json.dumps({"summary": {"timing": {"setup_wns": -0.2, "setup_tns": -3.0}}}))
    _run(conn, "t4", str(proj), wns_ns=-0.2, tns_ns=None, timing_tier="fail")
    assert engineer_loop._arm_metric(conn, str(proj), timing=True)["violation"] == 3.0


def test_drc_arm_violation_counts_the_target_class(tmp_path):
    conn = _conn(tmp_path)
    _run(conn, "d1", "/p/d1", drc_status="fail", drc_violations=40)
    conn.execute("INSERT INTO run_violations (run_id, platform, drc_status, drc_categories_json)"
                 " VALUES (?,?,?,?)", ("d1", "nangate45", "fail",
                                       json.dumps({"METAL5_ANTENNA": {"count": 7},
                                                   "density": {"count": 33}})))
    conn.commit()
    m = engineer_loop._arm_metric(conn, "/p/d1", target=("drc", "METAL5_ANTENNA"))
    assert m["violation"] == 7.0 and m["violation_kind"] == "drc:METAL5_ANTENNA"
    m = engineer_loop._arm_metric(conn, "/p/d1", target=("drc", None))
    assert m["violation"] == 40.0 and m["violation_kind"] == "drc:all"


def test_drc_clean_is_zero_and_unrun_drc_is_none(tmp_path):
    conn = _conn(tmp_path)
    _run(conn, "d2", "/p/clean", drc_status="clean")
    _run(conn, "d3", "/p/skipped", drc_status="skipped")
    assert engineer_loop._arm_metric(conn, "/p/clean", target=("drc", "X"))["violation"] == 0.0
    assert engineer_loop._arm_metric(conn, "/p/skipped", target=("drc", "X"))["violation"] is None


def test_lvs_arm_carries_no_magnitude(tmp_path):
    conn = _conn(tmp_path)
    _run(conn, "l1", "/p/l1", lvs_status="fail")
    m = engineer_loop._arm_metric(conn, "/p/l1", target=("lvs", "generic"))
    assert m["violation"] is None and m["violation_kind"] is None


# ── re-plan cap ──────────────────────────────────────────────────────────────

def _trial(conn, key, verdict, metrics):
    conn.execute(
        "INSERT INTO ab_trials (symptom_id, design_class, platform, strategy, "
        "verdict, metrics_json, ts) VALUES (?,?,?,?,?,?,?)",
        (key["symptom_id"], key["design_class"], key["platform"],
         key["strategy"], verdict, json.dumps(metrics), "2026-12-13T00:00:00Z"))
    conn.commit()


def test_v2_timing_inconclusives_do_not_cap(tmp_path):
    conn = _conn(tmp_path)
    key = {"symptom_id": "st", "design_class": "c/large", "platform": "nangate45",
           "strategy": "drop_adder_map"}
    for _ in range(engineer_loop.AB_INCONCLUSIVE_MAX + 2):
        _trial(conn, key, "inconclusive", {"judge_version": 2, "target": None,
                                           "reason": "both_arms_never_succeed"})
    assert engineer_loop._ab_coverage_gap(conn, key) is False


def test_v2_drc_inconclusives_do_not_cap_but_v3_ones_do(tmp_path):
    conn = _conn(tmp_path)
    key = {"symptom_id": "sd", "design_class": "c/small", "platform": "sky130hd",
           "strategy": "antenna_diode_repair"}
    for _ in range(engineer_loop.AB_INCONCLUSIVE_MAX):
        _trial(conn, key, "inconclusive", {"judge_version": 2,
                                           "target": {"check": "drc", "class": "A"}})
    assert engineer_loop._ab_coverage_gap(conn, key) is False
    for _ in range(engineer_loop.AB_INCONCLUSIVE_MAX):
        _trial(conn, key, "inconclusive", {"judge_version": 3,
                                           "reason": "reduction_within_noise"})
    assert engineer_loop._ab_coverage_gap(conn, key) is True


def test_v2_lvs_inconclusives_still_cap(tmp_path):
    conn = _conn(tmp_path)
    key = {"symptom_id": "sl", "design_class": "c/small", "platform": "sky130hd",
           "strategy": "lvs_rerun"}
    for _ in range(engineer_loop.AB_INCONCLUSIVE_MAX):
        _trial(conn, key, "inconclusive", {"judge_version": 2,
                                           "target": {"check": "lvs", "class": "generic"}})
    assert engineer_loop._ab_coverage_gap(conn, key) is True


# ── routing ──────────────────────────────────────────────────────────────────

def test_every_diagnosed_timing_strategy_is_routed_as_timing():
    src = (Path(engineer_loop.__file__).resolve().parents[1] / "reports"
           / "diagnose_signoff_fix.py").read_text()
    body = src[src.index("def _mechanism_timing_strategies"):]
    body = body[:body.index("\ndef _strategy_policy_failure")]
    ids = set(re.findall(r'"id":\s*"([a-z0-9_]+)"', body))
    assert {"drop_adder_map", "asap7_vt_swap_lvt", "period_relax"} <= ids
    missing = ids - engineer_loop._TIMING_STRATEGIES
    assert not missing, f"timing strategies routed to the DRC/LVS fixer: {sorted(missing)}"
