"""A/B treatment isolation: a signoff arm B may credit its candidate only for interventions it really made.

2026-12-20 final review, finding 1: arm B set only R2G_FIX_RANK_FIRST (a preference). With a user POST_GLOBAL_ROUTE_TCL,
`asap7_gate_gap_close` was ineligible, selection fell through to `asap7_gate_pad1_um`, B cleaned, and the judge recorded
a win for gap_close. Now B runs with R2G_AB_TREATMENT (diagnose --ab-treatment: the candidate or STOP, never a fallback;
--apply refuses any other id), every fix_log row is tagged with the arm repeat, and the judge vetoes a decisive verdict
unless every B repeat landed exactly the candidate (_ab_treatment_unverified). Live fallback and backend arms unchanged.
"""
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
for rel in ("knowledge", "scripts/loop", "scripts/flow", "scripts/reports"):
    sys.path.insert(0, str(ROOT / rel))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import diagnose_signoff_fix as D                       # noqa: E402
import engineer_loop as E                              # noqa: E402
import recipe_lifecycle                                # noqa: E402
from test_asap7_ab_registration import round_          # noqa: E402,F401  (fixture: fresh store + eligible subjects)

TARGET, FALLBACK = "asap7_gate_gap_close", "asap7_gate_pad1_um"
DIAG = ROOT / "scripts" / "reports" / "diagnose_signoff_fix.py"
GATE = {"GATE.S.3": {"count": 3}}


@pytest.fixture
def scratch_env(tmp_path, monkeypatch):
    env = {"R2G_KNOWLEDGE_DB": str(tmp_path / "cli_k.sqlite"), "R2G_KNOWLEDGE_DIR": str(tmp_path),
           "R2G_HEURISTICS_PATH": str(tmp_path / "noheur.json"), "R2G_JOURNAL_DB": str(tmp_path / "cli_j.sqlite")}
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    for k in ("R2G_REPAIR_ACTION_POLICY_FILE", "R2G_FIX_EXCLUDE", "R2G_AB_TREATMENT", "R2G_AB_ARM_ID"):
        monkeypatch.delenv(k, raising=False)
    return env


def gate_project(path: Path, *, user_hook: bool) -> Path:
    (path / "constraints").mkdir(parents=True)
    (path / "reports").mkdir()
    lines = ["export DESIGN_NAME = top", "export PLATFORM = asap7", f"export SC_LEF = {D.ASAP7_SIDE_SAFE_SC_LEF}"]
    if user_hook:
        (path / "user_hook.tcl").write_text("# design-owned hook\n")
        lines.append(f"export POST_GLOBAL_ROUTE_TCL = {path / 'user_hook.tcl'}")
    (path / "constraints" / "config.mk").write_text("\n".join(lines) + "\n")
    (path / "reports" / "drc.json").write_text(json.dumps(dict(status="fail", categories=GATE, total_violations=3)))
    return path


def cli(proj: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-B", str(DIAG), str(proj), "--check", "drc", *args],
                          capture_output=True, text=True, env=dict(os.environ))


# ---- selection and apply (real diagnose CLI) -----------------------------------------------------------------------

def test_strict_treatment_stops_instead_of_falling_back(tmp_path, scratch_env):
    proj = gate_project(tmp_path / "p", user_hook=True)
    assert cli(proj, "--rank-first", TARGET, "--next").stdout.split()[0] == FALLBACK     # live fallback preserved
    out = cli(proj, "--ab-treatment", TARGET, "--next").stdout
    assert out.split("\t")[0] == "STOP" and f"ab_treatment_unavailable:{TARGET}" in out


def test_strict_treatment_selects_the_eligible_candidate(tmp_path, scratch_env):
    proj = gate_project(tmp_path / "p", user_hook=False)
    assert cli(proj, "--ab-treatment", TARGET, "--next").stdout.split()[0] == TARGET


def test_strict_treatment_refuses_to_apply_another_recipe(tmp_path, scratch_env):
    proj = gate_project(tmp_path / "p", user_hook=True)
    cfg = proj / "constraints" / "config.mk"
    before = cfg.read_bytes()
    r = cli(proj, "--ab-treatment", TARGET, "--apply", FALLBACK)
    assert r.returncode == 7 and json.loads(r.stdout.splitlines()[0])["status"] == "ab_treatment_mismatch"
    assert cfg.read_bytes() == before


def test_no_second_recipe_after_the_candidate(tmp_path, scratch_env):
    """fix_signoff excludes every tried strategy on later iterations; strict mode then STOPs, never a second recipe."""
    proj = gate_project(tmp_path / "p", user_hook=False)
    assert cli(proj, "--ab-treatment", TARGET, "--apply", TARGET).returncode == 0
    nxt = cli(proj, "--ab-treatment", TARGET, "--exclude", TARGET, "--next").stdout
    assert nxt.split("\t")[0] == "STOP"
    assert cli(proj, "--exclude", TARGET, "--next").stdout.split("\t")[0] != TARGET      # live keeps going


def test_conflicting_rank_first_and_treatment_is_an_error(tmp_path, scratch_env):
    proj = gate_project(tmp_path / "p", user_hook=False)
    assert cli(proj, "--rank-first", FALLBACK, "--ab-treatment", TARGET, "--next").returncode == 2


def test_fix_signoff_threads_the_treatment_into_selection_apply_and_the_log():
    src = (ROOT / "scripts" / "flow" / "fix_signoff.sh").read_text()
    assert src.count('${R2G_AB_TREATMENT:+--ab-treatment "$R2G_AB_TREATMENT"}') == 2
    assert '--ab-treatment "$R2G_AB_TREATMENT"} --next' in src
    assert '--ab-treatment "$R2G_AB_TREATMENT"} --apply "$sid"' in src
    assert 'o["ab_arm"]=os.environ["R2G_AB_ARM_ID"]' in src


# ---- arm environment ----------------------------------------------------------------------------------------------

def _captured_env(monkeypatch, entry):
    calls = []
    monkeypatch.setattr(E.subprocess, "run",
                        lambda argv, **kw: calls.append((argv, kw.get("env") or {})) or
                        subprocess.CompletedProcess(argv, 0))
    E._run_fix(entry)
    return calls


def test_only_the_treatment_arm_carries_the_binding(monkeypatch):
    monkeypatch.setenv("R2G_AB_TREATMENT", "leaked")
    monkeypatch.setenv("R2G_AB_ARM_ID", "leaked")
    base = {"project_path": "/p", "platform": "asap7", "check": "both", "strategy": TARGET}
    b = _captured_env(monkeypatch, {**base, "kind": "ab_arm", "arm": "B", "design": "d_abB_x_0"})
    assert (b[0][1]["R2G_AB_TREATMENT"], b[0][1]["R2G_AB_ARM_ID"]) == (TARGET, "d_abB_x_0")
    for entry in ({**base, "kind": "ab_arm", "arm": "A", "design": "d_abA_x_0"}, {**base, "design": "live"}):
        env = _captured_env(monkeypatch, entry)[0][1]
        assert "R2G_AB_TREATMENT" not in env and "R2G_AB_ARM_ID" not in env


# ---- the judge ----------------------------------------------------------------------------------------------------

def plan_gate_trials(conn, led, subjects, repeats=1):
    sid = "isolate000000001"
    subjects(sid, "drc")
    conn.execute("UPDATE symptoms SET class='GATE.S.3' WHERE symptom_id=?", (sid,))
    conn.commit()
    for e in led.entries():
        with (Path(e["project_path"]) / "constraints" / "config.mk").open("a") as f:
            f.write(f"export SC_LEF = {D.ASAP7_SIDE_SAFE_SC_LEF}\n")
    key = dict(symptom_id=sid, design_class="logic/small", platform="asap7", strategy=TARGET)
    assert recipe_lifecycle.enqueue_candidate(conn, **key)
    assert E.plan_arms_for_candidates(led, conn, n_ab_designs=2, repeats=repeats) == 4 * repeats
    return [e for e in led.entries() if e.get("kind") == "ab_arm"]


def finish_and_judge(conn, led, arms, b_log, *, b_clean=True, a_clean=False, wave=""):
    """b_log(arm_entry) -> list of fix_log rows for that B repeat, or None for no log file."""
    for i, e in enumerate(arms):
        proj = Path(e["project_path"])
        (proj / "reports").mkdir(exist_ok=True)
        b = e["arm"] == "B"
        if b:
            e["ab_fix_session_id"] = f"{wave}session-{i}"
            rows = b_log(e)
            if rows is not None:
                (proj / "reports" / "fix_log.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        clean = b_clean if b else a_clean
        drc = "clean" if clean else "fail"
        rid = f"{wave}arm{i}"
        conn.execute("INSERT INTO runs (run_id, project_path, platform, orfs_status, drc_status, lvs_status, "
                     "ingested_at, fix_iters_to_clean, total_elapsed_s) VALUES (?,?,'asap7','pass',?,'clean',"
                     "'2026-12-20T12:00:00Z',?,100)", (rid, str(proj), drc, int(b)))
        conn.execute("INSERT INTO run_violations (run_id, platform, drc_status, drc_categories_json, lvs_status) "
                     "VALUES (?,'asap7',?,?,'clean')", (rid, drc, json.dumps({} if clean else GATE)))
        conn.commit()
        led.set_state(e["design"], "clean" if clean else "escalated",
                      ab_run_id=rid, ab_fix_session_id=e.get("ab_fix_session_id"))
    with patch.object(E, "_tool_versions_map", return_value={}):
        E.judge_finished_trials(led, conn)
    out = []
    for verdict, mj in conn.execute("SELECT verdict, metrics_json FROM ab_trials ORDER BY rowid"):
        out.append((verdict, json.loads(mj).get("reason") or ""))
    return out


def row(e, strategy, verdict="cleared", tag=True):
    r = {"iter": 1, "strategy": strategy, "check": "drc", "violation_class": "GATE.S.3", "verdict": verdict}
    if tag:
        r.update(ab_arm=e["design"], ab_treatment=TARGET, fix_session_id=e["ab_fix_session_id"])
    return r


def test_exact_treatment_still_wins(round_):
    conn, led, subjects = round_
    arms = plan_gate_trials(conn, led, subjects)
    res = finish_and_judge(conn, led, arms, lambda e: [row(e, TARGET)])
    assert [v for v, _ in res] == ["win", "win"]


@pytest.mark.parametrize("case,expect", [
    ("fallback", "treatment_unrelated"),            # the user-hook scenario: pad1_um applied instead
    ("second_recipe", "treatment_unrelated"),       # target, then an unrelated recipe on a later iteration
    ("stop_only", "treatment_missing"),             # strict STOP: the candidate was ineligible
    ("apply_failed", "treatment_missing"),          # attempted but never landed
    ("no_log", "treatment_log_missing"),
    ("untagged", "treatment_log_missing"),          # legacy arm without the binding
    ("foreign_tag", "treatment_log_missing"),       # rows belong to a different repeat
])
def test_unverified_treatment_never_yields_a_decisive_verdict(round_, case, expect):
    conn, led, subjects = round_
    arms = plan_gate_trials(conn, led, subjects)
    logs = {
        "fallback": lambda e: [row(e, FALLBACK)],
        "second_recipe": lambda e: [row(e, TARGET, "no_improvement"), {**row(e, FALLBACK), "iter": 2}],
        "stop_only": lambda e: [row(e, "none", f"stop_fail")],
        "apply_failed": lambda e: [row(e, TARGET, "apply_failed")],
        "no_log": lambda e: None,
        "untagged": lambda e: [row(e, TARGET, tag=False)],
        "foreign_tag": lambda e: [{**row(e, TARGET), "ab_arm": "some_other_arm"}],
    }[case]
    res = finish_and_judge(conn, led, arms, logs)
    assert res and all(v == "inconclusive" and r.startswith(expect) for v, r in res), res


def test_an_ineligible_candidate_is_never_demoted(round_):
    """B stopped (no fallback) and both arms still fail: no loss may be recorded against the candidate."""
    conn, led, subjects = round_
    arms = plan_gate_trials(conn, led, subjects)
    res = finish_and_judge(conn, led, arms, lambda e: [row(e, "none", "stop_fail")], b_clean=False)
    assert all(v != "loss" for v, _ in res), res
    st = recipe_lifecycle.get_status(conn, symptom_id="isolate000000001", design_class="logic/small",
                                     platform="asap7", strategy=TARGET)
    assert st not in ("shadow", "demoted")


def test_one_contaminated_repeat_invalidates_its_trial(round_):
    conn, led, subjects = round_
    arms = plan_gate_trials(conn, led, subjects, repeats=2)
    bad = next(e for e in arms if e["arm"] == "B")["design"]            # ONE repeat of ONE subject's B arm

    def logs(e):
        return [row(e, TARGET), {**row(e, FALLBACK), "iter": 2}] if e["design"] == bad else [row(e, TARGET)]

    verdicts = sorted(v for v, _ in finish_and_judge(conn, led, arms, logs))
    assert verdicts == ["inconclusive", "win"]                           # only the contaminated subject's trial


def test_backend_arms_are_not_subject_to_the_fix_log_check(tmp_path):
    e = {"design": "d_abB_r_0", "project_path": str(tmp_path)}
    for check in E.BACKEND_ABORT_ARM_CHECKS:
        assert E._ab_treatment_unverified([e], "route_relief", check) is None
    assert E._ab_treatment_unverified([e], "route_relief", "both").startswith("treatment_log_missing")


def test_user_hook_scenario_end_to_end(round_, scratch_env):
    """Final review reproduction: planned gap_close arms, a user POST_GLOBAL_ROUTE_TCL, the REAL CLI selection/apply
    in the treatment arm, synthetic checker outcomes (A fails GATE.S.3, B clean) -> previously 2 wins for gap_close."""
    conn, led, subjects = round_
    arms = plan_gate_trials(conn, led, subjects)
    for e in arms:
        with (Path(e["project_path"]) / "constraints" / "config.mk").open("a") as f:
            f.write(f"export POST_GLOBAL_ROUTE_TCL = {Path(e['project_path']) / 'user_hook.tcl'}\n")

    def b_log(e):
        proj = Path(e["project_path"])
        (proj / "reports" / "drc.json").write_text(json.dumps(dict(status="fail", categories=GATE,
                                                                   total_violations=3)))
        cfg_before = (proj / "constraints" / "config.mk").read_bytes()
        nxt = subprocess.run([sys.executable, "-B", str(DIAG), str(proj), "--check", "drc",
                              "--ab-treatment", TARGET, "--next"], capture_output=True, text=True).stdout
        sid = nxt.split("\t")[0]
        assert sid == "STOP"                                              # no fallback to pad1_um
        assert (proj / "constraints" / "config.mk").read_bytes() == cfg_before
        return [row(e, "none", "stop_fail")]

    res = finish_and_judge(conn, led, arms, b_log)
    assert [v for v, _ in res] == ["inconclusive", "inconclusive"]


@pytest.mark.parametrize("bad", [
    {"verdict": "regression"}, {"global_regressions": ["route_regression:0->14"]},
    {"verdict": "recheck_unparsed"}, {"verdict": "rerun_failed_rc2"}, {"verdict": "recipe_no_effect"},
    {"verdict": "no_improvement"}, {"verdict": None}, {"verdict": "unknown"},
    {"ab_treatment": FALLBACK}, {"fix_session_id": "other-session"},
])
def test_rejected_or_unverified_action_cannot_win(round_, bad):
    conn, led, subjects = round_
    arms = plan_gate_trials(conn, led, subjects)
    outcomes = finish_and_judge(conn, led, arms, lambda e: [{**row(e, TARGET), **bad}])
    assert [v for v, _ in outcomes] == ["inconclusive", "inconclusive"]
    assert conn.execute("SELECT DISTINCT status FROM recipe_status").fetchall() == [("candidate",)]


def test_replan_with_only_stops_ignores_previous_action(round_):
    conn, led, subjects = round_
    arms = plan_gate_trials(conn, led, subjects)

    def previous_action(e):
        return [{**row(e, TARGET), "fix_session_id": "older-launch"}, row(e, "none", "stop_clean")]

    outcomes = finish_and_judge(conn, led, arms, previous_action)
    assert len(outcomes) == 2 and all(v == "inconclusive" and reason.startswith("treatment_missing")
                                      for v, reason in outcomes)


def test_stale_rows_do_not_poison_a_real_repeat(round_):
    conn, led, subjects = round_
    arms = plan_gate_trials(conn, led, subjects)

    def current_action(e):
        return [{**row(e, FALLBACK), "fix_session_id": "older-launch"},
                row(e, TARGET, "applied"), row(e, "none", "stop_clean")]

    outcomes = finish_and_judge(conn, led, arms, current_action)
    assert [v for v, _ in outcomes] == ["win", "win"]
    for (raw,) in conn.execute("SELECT metrics_json FROM ab_trials"):
        sample = json.loads(raw)["B_samples"][0]
        assert sample["fix_session_id"].startswith("session-") and sample["run_id"].startswith("arm")


def test_pending_drops_previous_evidence_but_terminal_reload_retains_it(tmp_path):
    ledger = E.Ledger(tmp_path / "attempts.jsonl")
    entry = dict(design="design_abB", kind="ab_arm", arm="B", strategy=TARGET)
    ledger.add(entry)
    bound = dict(ab_run_id="r1", ab_fix_session_id="s1", ab_session_error="regression")
    ledger.set_state(entry["design"], "escalated", **bound)
    ledger = E.Ledger(ledger.path)
    assert bound.items() <= ledger.get(entry["design"]).items()
    ledger.add(entry)
    assert not set(bound).intersection(ledger.pending()[0])
    ledger.set_state(entry["design"], "fixing", **bound)
    assert ledger.reclaim_orphans() == [entry["design"]]
    for state in (ledger, E.Ledger(ledger.path)):
        assert not set(bound).intersection(state.pending()[0])


def test_actual_launch_persists_session_and_uses_bound_run_after_restart(round_, monkeypatch):
    conn, led, subjects = round_
    arms = plan_gate_trials(conn, led, subjects)
    monkeypatch.setattr(E, "_run_flow", lambda e: 0)
    monkeypatch.setattr(E, "_journal_ab_launch", lambda e: None)
    monkeypatch.setattr(E, "_tool_versions_map", lambda: {})
    monkeypatch.setattr(E, "_ingest", lambda e: "used_" + e["design"])
    monkeypatch.setattr(E, "_signoff_status", lambda e: {})
    monkeypatch.setattr(E, "_all_signoff_clean", lambda status: False)

    def signoff(cmd, env):
        if "R2G_AB_FIX_SESSION_ID" in env:
            sid = env["R2G_AB_FIX_SESSION_ID"]
            arm = env["R2G_AB_ARM_ID"]
            reports = Path(led.get(arm)["project_path"]) / "reports"
            reports.mkdir(exist_ok=True)
            (reports / "fix_session_compare.json").write_text(json.dumps(
                {"fix_session_id": sid, "comparison": {"regressions": []}}))
            r = row(dict(design=arm, ab_fix_session_id=sid), TARGET)
            (reports / "fix_log.jsonl").write_text(json.dumps(r) + "\n")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(E.subprocess, "run", signoff)
    for e in arms:
        E.process_one(led, e, None)
        for i, prefix in enumerate(("used_", "unrelated_")):
            rid = prefix + e["design"]
            clean = (e["arm"] == "B") == (i == 0)
            drc = "clean" if clean else "fail"
            conn.execute("INSERT INTO runs (run_id, project_path, platform, orfs_status, drc_status, lvs_status,"
                         " ingested_at, total_elapsed_s) VALUES (?,?,'asap7','pass',?,'clean',?,100)",
                         (rid, e["project_path"], drc, f"2026-12-20T12:0{i}:00Z"))
            conn.execute("INSERT INTO run_violations (run_id, platform, drc_status, drc_categories_json) "
                         "VALUES (?,'asap7',?,?)", (rid, drc, json.dumps({} if clean else GATE)))
    conn.commit()
    E.judge_finished_trials(E.Ledger(led.path), conn)
    results = conn.execute("SELECT verdict, arm_a_run_id, arm_b_run_id FROM ab_trials").fetchall()
    assert len(results) == 2
    for verdict, a_id, b_id in results:
        assert verdict == "win" and a_id.startswith("used_") and b_id.startswith("used_")


def test_timing_check_cannot_erase_original_session_regression(tmp_path, monkeypatch):
    reports = tmp_path / "reports"
    reports.mkdir()
    entry = dict(kind="ab_arm", arm="B", design="d", strategy="period_relax", check="timing",
                 project_path=str(tmp_path), platform="asap7")
    sessions = []

    def run(cmd, env):
        sid = env.get("R2G_AB_FIX_SESSION_ID")
        if sid:
            sessions.append(sid)
            (reports / "fix_log.jsonl").write_text(json.dumps({
                "strategy": "period_relax", "ab_treatment": "period_relax", "ab_arm": "d",
                "fix_session_id": sid, "verdict": "cleared"}))
        (reports / "fix_session_compare.json").write_text(json.dumps({
            "fix_session_id": sid or "checker", "comparison": {"regressions": ["route"] if sid else []}}))
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(E.subprocess, "run", run)
    for _ in range(2):
        E._run_fix(entry)
        assert entry["ab_fix_session_id"] == sessions[-1]
        veto = E._ab_treatment_unverified([entry], "period_relax", "timing", win=True)
        assert veto.startswith("treatment_session_regression")
        assert E._ab_treatment_unverified([entry], "period_relax", "timing") is None
    assert len(set(sessions)) == 2


@pytest.mark.parametrize("failed_arm", ["A", "B"])
def test_failed_ingest_cannot_borrow_the_previous_run(round_, monkeypatch, failed_arm):
    conn, led, subjects = round_
    arms = plan_gate_trials(conn, led, subjects)
    # Leave an older, decisive pair in the store, then simulate a missing ingest
    # for one side of the new trial. No pair has two measurable arms.
    with patch.object(E, "judge_finished_trials"):
        finish_and_judge(conn, led, arms, lambda e: [row(e, TARGET)])
    for e in arms:
        if e["arm"] == failed_arm:
            led.set_state(e["design"], "escalated", ab_run_id=None)
    monkeypatch.setattr(E, "_tool_versions_map", lambda: {})
    E.judge_finished_trials(E.Ledger(led.path), conn)
    assert conn.execute("SELECT COUNT(*) FROM ab_trials").fetchone() == (0,)


def test_measured_non_improvement_can_still_support_a_loss(tmp_path):
    entry = dict(design="repeat", project_path=str(tmp_path), ab_fix_session_id="fresh")
    (tmp_path / "reports").mkdir()
    (tmp_path / "reports/fix_log.jsonl").write_text(json.dumps(row(entry, TARGET, "no_improvement")) + "\n")
    assert E._ab_treatment_unverified([entry], TARGET, "both") is None
    assert E._ab_treatment_unverified([entry], TARGET, "both", win=True).startswith("treatment_no_gain")


@pytest.mark.parametrize("action,error", [
    ("no_improvement", "regression"), ("cleared", "regression"),
    ("antenna_nonconverged", None), ("antenna_nonconverged", "regression"),
])
@pytest.mark.parametrize("favors_b", [False, True])
def test_retained_negative_evidence_only_supports_losses(round_, action, error, favors_b):
    import ab_runner
    conn, led, subjects = round_
    arms = plan_gate_trials(conn, led, subjects)

    def log(e):
        e["ab_session_error"] = error
        return [row(e, TARGET, action)]

    res = finish_and_judge(conn, led, arms, log, a_clean=not favors_b, b_clean=favors_b)
    expected = "inconclusive" if favors_b else "loss"
    assert [v for v, _ in res] == [expected, expected]
    for mj, in conn.execute("SELECT metrics_json FROM ab_trials"):
        m = json.loads(mj)
        reason = "treatment_session_regression:" if error else "treatment_no_gain:"
        assert m["win_veto"].startswith(reason)
        assert not m["veto"]
        assert ab_runner._recompute_verdict(mj, expected) == expected
        # Simulate a changed measurement that would give B a numeric win.
        m.update(A_samples=[{"is_success": False}], B_samples=[{"is_success": True}])
        assert ab_runner._recompute_verdict(json.dumps(m), expected) == "inconclusive"
        m["A_samples"], m["B_samples"] = m["B_samples"], m["A_samples"]
        assert ab_runner._recompute_verdict(json.dumps(m), expected) == "loss"
    status = "candidate" if favors_b else "shadow"
    assert conn.execute("SELECT DISTINCT status FROM recipe_status").fetchall() == [(status,)]


@pytest.mark.parametrize("bad", ["stop", "rollback", "global", "unverified", "no_log", "unrelated"])
def test_regression_never_excuses_invalid_repeat_on_loss(round_, bad):
    conn, led, subjects = round_
    arms = plan_gate_trials(conn, led, subjects, repeats=2)

    def log(e):
        e["ab_session_error"] = "regression"
        if not e["repeat"]:
            return [row(e, TARGET, "no_improvement")]
        if bad == "unverified":
            e["ab_session_error"] = "unverified"
        return {"stop": [row(e, "none", "stop_fail")], "rollback": [row(e, TARGET, "regression")],
                "global": [{**row(e, TARGET), "global_regressions": ["route"]}],
                "unverified": [row(e, TARGET)], "no_log": None, "unrelated": [row(e, FALLBACK)]}[bad]

    res = finish_and_judge(conn, led, arms, log, a_clean=True, b_clean=False)
    assert [v for v, _ in res] == ["inconclusive", "inconclusive"]
    assert all(reason.startswith("treatment_") and "session_regression" not in reason for _, reason in res)


def _other_subjects(conn, subjects, key):
    subjects("another000000001", "drc")
    conn.execute("UPDATE run_violations SET symptom_id=? WHERE symptom_id='another000000001'",
                 (key["symptom_id"],))
    conn.execute("UPDATE runs SET cell_count=5000 WHERE design_name LIKE 'another%'")
    conn.commit()


@pytest.mark.parametrize("extra", ["immediate", "later", "new_generation", "other_key"])
def test_stops_are_bounded_per_subject_and_do_not_exhaust_recipe(round_, extra):
    conn, led, subjects = round_
    arms = plan_gate_trials(conn, led, subjects, repeats=2)
    key = arms[0]["ab_key"]
    for wave in range(1 if extra == "immediate" else 2):
        if wave:
            assert E.plan_arms_for_candidates(led, conn, repeats=2) == 8
            arms = [e for e in led.pending() if e.get("kind") == "ab_arm"]
        finish_and_judge(conn, led, arms, lambda e: [row(e, "none", "stop_fail")], wave=str(wave))
        assert not E._ab_coverage_gap(conn, key)
        led = E.Ledger(led.path)
    if extra != "immediate":
        assert E.plan_arms_for_candidates(led, conn, repeats=1) == 0
        assert recipe_lifecycle.get_status(conn, **key) == "candidate"
    if extra == "new_generation":
        conn.execute("UPDATE recipe_status SET generation=COALESCE(generation,0)+1")
        conn.commit()
    elif extra == "other_key":
        assert recipe_lifecycle.enqueue_candidate(conn, **{**key, "strategy": "asap7_m1_xor_pinwin"})
    else:
        _other_subjects(conn, subjects, key)
        led = E.Ledger(led.path)  # subjects() registered the new paths on the original handle
    assert E.plan_arms_for_candidates(led, conn, repeats=1) == 4
    selected = [e for e in led.pending() if e.get("kind") == "ab_arm"]
    assert len(selected) == 4
    if extra in ("immediate", "later"):
        assert all(e["design"].startswith("another") for e in selected)
    if extra == "other_key":
        assert all(e["strategy"] == "asap7_m1_xor_pinwin" for e in selected)
        return
    # Fresh subjects can still produce real votes after the STOPs.
    res = finish_and_judge(conn, led, selected, lambda e: [row(e, TARGET)], wave="fresh")
    assert [v for v, _ in res[-2:]] == ["win", "win"]


def test_retries_stay_inside_current_ledger_and_real_ties_still_count(round_):
    conn, led, subjects = round_
    arms = plan_gate_trials(conn, led, subjects)
    key = arms[0]["ab_key"]
    finish_and_judge(conn, led, arms, lambda e: [row(e, "none", "stop_fail")])
    # Retire one normal entry while its historical B arm and run remain on disk.
    normal = next(e for e in led.entries() if e["kind"] == "normal")
    led.add({**normal, "kind": "retired"})
    assert E.plan_arms_for_candidates(led, conn, repeats=1) == 0
    assert not E._ab_coverage_gap(conn, key)
    for i in range(E.AB_INCONCLUSIVE_MAX):
        conn.execute("INSERT INTO ab_trials (symptom_id, design_class, platform, strategy, "
                     "verdict, metrics_json, ts) VALUES (?,?,?,?,?,?,?)",
                     (key["symptom_id"], key["design_class"], key["platform"], key["strategy"],
                      "inconclusive", json.dumps({"judge_version": 3, "reason": "tie"}),
                      "2026-12-20T12:00:00Z"))
        assert E._ab_coverage_gap(conn, key) == (i + 1 == E.AB_INCONCLUSIVE_MAX)


def test_one_fresh_subject_is_not_crowded_out_by_two_cheaper_retries(round_):
    conn, led, subjects = round_
    arms = plan_gate_trials(conn, led, subjects)
    finish_and_judge(conn, led, arms, lambda e: [row(e, "none", "stop_fail")])
    _other_subjects(conn, subjects, arms[0]["ab_key"])
    extra = [e for e in led.entries() if e["design"].startswith("another")]
    led.add({**extra[-1], "kind": "retired"})
    assert E.plan_arms_for_candidates(led, conn, repeats=1) == 4
    selected = [e for e in led.pending() if e.get("arm") == "B"]
    assert len(selected) == 2
    assert {e["design"].rsplit("_abB_", 1)[0] for e in selected} == {
        extra[0]["design"], "isolate000000001_d0__asap7"}


@pytest.mark.parametrize("outcome,reason", [
    ("stop", "treatment_missing"), ("regression", "treatment_rollback"),
    ("apply_failed", "treatment_missing"),
])
@pytest.mark.parametrize("batch,repeats", [(2, 2), (20, 1)])
def test_treatment_veto_budget_bounds_whole_pool(round_, tmp_path, outcome, reason, batch, repeats):
    conn, led, subjects = round_
    arms = plan_gate_trials(conn, led, subjects, repeats=repeats)
    key = arms[0]["ab_key"]
    for i in range(4):
        sid = f"pool{i:012d}"
        subjects(sid, "drc")
        conn.execute("UPDATE run_violations SET symptom_id=? WHERE symptom_id=?", (key["symptom_id"], sid))
    conn.commit()

    def logs(e):
        stop = row(e, "none", "stop_fail")
        return [stop] if outcome == "stop" else [row(e, TARGET, outcome), stop]

    flows = 0
    for wave in range(3):
        flows += len(arms)
        finish_and_judge(conn, led, arms, logs, wave=f"w{wave}")
        led = E.Ledger(led.path)
        n = E.plan_arms_for_candidates(led, conn, n_ab_designs=batch, repeats=repeats)
        if not n:
            break
        arms = [e for e in led.pending() if e.get("kind") == "ab_arm"]
        assert n == len(arms)
    assert n == 0
    assert flows == 6 * 2 * repeats
    assert conn.execute("SELECT COUNT(*) FROM ab_trials").fetchone() == (6,)
    assert not E._ab_coverage_gap(conn, key)
    assert recipe_lifecycle.get_status(conn, **key) == "candidate"
    # A fresh ledger in the same store must not start another sweep.
    fresh = E.Ledger(tmp_path / "new-round.jsonl")
    for e in led.entries():
        if e["kind"] == "normal":
            fresh.add(e)
    assert E.plan_arms_for_candidates(fresh, conn, repeats=1) == 0
    alerts = conn.execute("SELECT reason, notes FROM escalations WHERE status='open'").fetchall()
    assert len(alerts) == 1 and alerts[0][0] == "ab_treatment_ineligible"
    details = json.loads(alerts[0][1])
    assert details["recipe_generation"] == E._recipe_generation(conn, key)
    assert len(details["treatment_vetoes"]) == 6
    assert all(r.startswith(reason + ":") for r in details["treatment_vetoes"])
    # A relearned recipe gets its own budget even on the old ledger.
    conn.execute("UPDATE recipe_status SET generation=COALESCE(generation,0)+1")
    conn.commit()
    assert E.plan_arms_for_candidates(led, conn, repeats=1) == 4


def test_unfinished_batch_does_not_reserve_new_subjects_on_restart(round_):
    conn, led, subjects = round_
    arms = plan_gate_trials(conn, led, subjects)
    _other_subjects(conn, subjects, arms[0]["ab_key"])
    resumed = E.Ledger(led.path)
    assert E.plan_arms_for_candidates(resumed, conn, n_ab_designs=4, repeats=1) == 0
    assert {e["design"] for e in resumed.pending() if e["kind"] == "ab_arm"} == {
        e["design"] for e in arms}


@pytest.mark.parametrize("valid", ["win", "loss", "inconclusive"])
def test_only_valid_comparisons_reset_the_generation_budget(round_, valid):
    conn, led, subjects = round_
    arms = plan_gate_trials(conn, led, subjects)
    key = arms[0]["ab_key"]
    gen = E._recipe_generation(conn, key)
    finish_and_judge(conn, led, arms, lambda e: [row(e, "none", "stop_fail")])

    def add(verdict="inconclusive", **metrics):
        conn.execute("INSERT INTO ab_trials (symptom_id, design_class, platform, strategy, "
                     "verdict, metrics_json, ts) VALUES (?,?,?,?,?,?,?)",
                     (key["symptom_id"], key["design_class"], key["platform"], key["strategy"],
                      verdict, json.dumps({"provenance_complete": True, **metrics}), "2026-12-20T12:00:00Z"))

    add(veto="treatment_missing:legacy")
    add(recipe_generation=99, veto="treatment_missing:foreign")
    add(recipe_generation=gen, veto="control_intervened")
    add(recipe_generation=gen, provenance_complete=False)
    add(recipe_generation=gen, veto="treatment_incomplete_pair")
    assert len(E._ab_treatment_streak(conn, key, gen)) == 3
    for field in key:
        assert not E._ab_treatment_streak(conn, {**key, field: "other"}, gen)
    # A win restriction is dormant on a real loss or tie.
    add(valid, recipe_generation=gen, reason="numeric_result",
        win_veto="treatment_no_gain:arm" if valid != "win" else None)
    assert E._ab_treatment_streak(conn, key, gen) == []
    add(recipe_generation=gen, veto="treatment_missing:new")
    assert E._ab_treatment_streak(conn, key, gen) == ["treatment_missing:new"]


def test_incomplete_ledger_write_cannot_award_partial_repeat_win(round_):
    conn, led, subjects = round_
    arms = plan_gate_trials(conn, led, subjects, repeats=2)
    # Simulate a crash just before writing the first subject's second B repeat.
    lines = led.path.read_text().splitlines()
    cutoff = next(i for i, line in enumerate(lines) if json.loads(line).get("design") == arms[3]["design"])
    led.path.write_text("\n".join(lines[:cutoff]) + "\n")
    led = E.Ledger(led.path)
    partial = [e for e in led.pending() if e["kind"] == "ab_arm"]
    assert [e["arm"] for e in partial] == ["A", "A", "B"]
    assert finish_and_judge(conn, led, partial, lambda e: [row(e, TARGET)]) == []
    assert E.plan_arms_for_candidates(led, conn, repeats=2) == 8
    assert len([e for e in led.pending() if e["kind"] == "ab_arm"]) == 8


def test_crash_after_trial_insert_does_not_permanently_block_a_recipe(round_):
    conn, led, subjects = round_
    arms = plan_gate_trials(conn, led, subjects)
    finish_and_judge(conn, led, arms, lambda e: [row(e, "none", "stop_fail")])
    # The trial and A's judged event are durable, but the last B marker was lost.
    lines = led.path.read_text().splitlines()
    assert json.loads(lines[-1])["judged"]
    led.path.write_text("\n".join(lines[:-1]) + "\n")
    led = E.Ledger(led.path)
    assert E.plan_arms_for_candidates(led, conn, repeats=1) == 4
    assert conn.execute("SELECT COUNT(*) FROM ab_trials").fetchone() == (2,)
    assert not any(e.get("ab_cancelled") or e.get("ab_run_id") for e in led.pending())
