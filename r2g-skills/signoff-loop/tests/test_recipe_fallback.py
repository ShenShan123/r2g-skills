"""Exercise the real signoff driver and planner with isolated evidence and stub EDA commands."""
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

import diagnose_signoff_fix as planner
import engineer_loop
import learned_recipes
import symptom


DRIVER = Path(__file__).resolve().parents[1] / "scripts/flow/fix_signoff.sh"
PAD = "asap7_gate_pad1_um"
UM = "asap7_upper_metal_skip"


def _drc(*rules):
    return dict(status="fail", total_violations=len(rules), categories={k: {"count": 1} for k in rules})


def _stub(path, body):
    path.write_text("#!/bin/sh\nset -eu\n" + body + "\n")
    path.chmod(0o700)
    return str(path)


def _case(tmp_path, drc):
    (tmp_path / "reports").mkdir(exist_ok=True)
    (tmp_path / "reports/drc.json").write_text(json.dumps(drc))
    log = tmp_path / "reports/fix_log.jsonl"
    start = log.stat().st_size if log.exists() else 0
    (tmp_path / "constraints").mkdir(exist_ok=True)
    config = tmp_path / "constraints/config.mk"
    if not config.exists():
        config.write_text("export DESIGN_NAME = top\nexport PLATFORM = asap7\n"
                          f"export SC_LEF = {planner.ASAP7_SIDE_SAFE_SC_LEF}\n"
                          "export POST_GLOBAL_ROUTE_TCL = user_hook.tcl\n")
    # _env.sh otherwise discovers a system checkout and replaces FLOW_DIR.
    (tmp_path / "flow/platforms/asap7").mkdir(parents=True, exist_ok=True)
    (tmp_path / "flow/Makefile").touch()
    env = dict(PATH=f"{Path(sys.executable).parent}:/usr/bin:/bin", HOME=str(tmp_path),
               ORFS_ROOT=str(tmp_path),
               PYTHONDONTWRITEBYTECODE="1", R2G_IGNORE_ENV_LOCAL="1", R2G_JOURNAL="0",
               R2G_KNOWLEDGE_DB=str(tmp_path / "k.sqlite"), R2G_JOURNAL_DB=str(tmp_path / "j.sqlite"),
               R2G_HEURISTICS_PATH=str(tmp_path / "heuristics.json"),
               R2G_RUN_ORFS=_stub(tmp_path / "reflow", 'echo ran >> "$1/flows"'),
               R2G_RUN_DRC="/bin/true", R2G_RUN_LVS="/bin/true", R2G_RUN_RCX="/bin/true",
               R2G_EXTRACT_LVS="/bin/true", R2G_EXTRACT_ROUTE="/bin/true",
               R2G_EXTRACT_PPA="/bin/true", R2G_CHECK_TIMING="/bin/true",
               R2G_EXTRACT_DRC=_stub(tmp_path / "extract", """echo '{"status":"clean","total_violations":0}' > "$2" """))
    return env, config, log, start


def _session(tmp_path, drc, *, max_iters=1, **overrides):
    env, config, log, start = _case(tmp_path, drc)
    result = subprocess.run(["bash", str(DRIVER), str(tmp_path), "asap7", "--check", "drc", "--max-iters", str(max_iters)],
                            text=True, capture_output=True, env={**env, **overrides})
    assert result.returncode in (0, 2), result.stdout + result.stderr
    return [json.loads(line) for line in log.read_bytes()[start:].splitlines()], config.read_text()


def _run(tmp_path, drc, **overrides):
    [row], config = _session(tmp_path, drc, **overrides)
    return row, config


@pytest.fixture
def learned_case(tmp_path):
    drc = _drc("M5.S.4")
    sig = symptom.canonical_signature("drc", "M5.S.4", symptom.predicates_for("drc", drc))
    rec = learned_recipes.distill(dict(
        platform="asap7", outcome="dual_clean", symptom=(sig, symptom.symptom_id(sig)),
        delta=dict(edits={"FILL_CELLS": "FILLERxp5_ASAP7_75t_R"}, assets={}, rejected=[])))["recipe"]
    with sqlite3.connect(tmp_path / "k.sqlite") as db:
        for donor in ("a", "b"):
            learned_recipes.record(db, rec, donor, donor, {})
        yield db, drc, "learned:" + rec["recipe_id"]


@pytest.mark.parametrize("improved", [True, False])
def test_exclusion_keeps_learned_fallback_available_through_apply(tmp_path, learned_case, improved):
    db, drc, strategy = learned_case
    # Only the excluded UM recipe would otherwise be eligible. Selection and apply
    # recompute the plan in different processes, both must see that exclusion.
    options = {} if improved else {"R2G_EXTRACT_DRC": "/bin/true"}
    row, cfg = _run(tmp_path, drc, R2G_FIX_EXCLUDE=UM, **options)
    assert row["strategy"] == strategy
    assert row["verdict"] == ("cleared" if improved else "no_improvement")
    assert "export FILL_CELLS = FILLERxp5_ASAP7_75t_R" in cfg
    assert (tmp_path / "flows").read_text() == "ran\n"
    expected = "reuse_success" if improved else "reuse_failure"
    assert db.execute("SELECT kind FROM learned_recipe_evidence WHERE kind != 'distilled'").fetchall() == [(expected,)]


@pytest.mark.parametrize("rc", [4, 5])
def test_apply_refused_keeps_audit_event_without_learned_failure(tmp_path, learned_case, rc):
    db, drc, strategy = learned_case
    reject = _stub(tmp_path / "reject", f"""
case "$*" in
  *--next*) exec "{planner.__file__}" "$@" ;;
  *--apply*) echo '{{"status":"precondition_failed"}}'; exit {rc} ;;
esac""")
    row, _ = _run(tmp_path, drc, max_iters=2, R2G_FIX_EXCLUDE=UM, R2G_DIAGNOSE=reject)
    assert row["strategy"] == strategy and row["verdict"] == "apply_failed"
    assert not (tmp_path / "flows").exists()
    assert db.execute("SELECT kind FROM learned_recipe_evidence WHERE kind != 'distilled'").fetchall() == []


def test_excluded_padding_combo_leaves_independent_upper_metal_repair(tmp_path):
    row, cfg = _run(tmp_path, _drc("GATE.S.3", "M5.S.4"), R2G_FIX_EXCLUDE=PAD)
    assert row["strategy"] == UM and row["verdict"] == "cleared"
    assert planner.ASAP7_UM_TECH_LEF in cfg and "CELL_PAD_IN_SITES_DETAIL_PLACEMENT" not in cfg
    assert "export POST_GLOBAL_ROUTE_TCL = user_hook.tcl" in cfg


@pytest.mark.parametrize("rules,excluded", [(("GATE.S.3",), [PAD]), (("GATE.S.3", "M5.S.4"), [PAD, UM])])
def test_upper_metal_fallback_requires_an_eligible_violation(rules, excluded):
    plan = planner.build_plan(_drc(*rules), {}, {"PLATFORM": "asap7"}, exclude=excluded)
    assert not plan["strategies"]


@pytest.mark.parametrize("gate", [{"lifecycle_status": "shadow"}, {"dead_here": 2}])
def test_gated_padding_keeps_the_independent_um_offer(monkeypatch, gate):
    monkeypatch.delenv("R2G_FIX_RETRY_DEAD", raising=False)
    cfg = {"PLATFORM": "asap7", "SC_LEF": planner.ASAP7_SIDE_SAFE_SC_LEF}
    plan = planner.build_plan(_drc("GATE.S.3", "M5.S.4", "M6.S.1"), {}, cfg)
    pad = planner._live_auto_strategy(plan)
    assert pad["id"] == PAD
    pad.update(gate)
    pick = planner._live_auto_strategy(plan)
    assert pick is not None
    assert pick["id"] == UM and pick["config_edits"] == {"TECH_LEF": planner.ASAP7_UM_TECH_LEF}
    pick["lifecycle_status"] = "shadow"
    assert planner._live_auto_strategy(plan) is None


@pytest.mark.parametrize("treatment", [None, UM])
def test_no_second_tech_lef_after_apply_on_mixed_markers(tmp_path, treatment):
    # Even with the exact same residual markers, the accepted TECH_LEF is not tried twice.
    options = {"R2G_AB_TREATMENT": treatment, "R2G_AB_ARM_ID": "test"} if treatment else {}
    rows, cfg = _session(tmp_path, _drc("GATE.S.3", "M5.S.4"), max_iters=2,
                         R2G_EXTRACT_DRC="/bin/true", R2G_FIX_EXCLUDE="asap7_gate_pad2", **options)
    assert [r["strategy"] for r in rows] == [treatment or PAD, "none"]
    assert rows[0]["verdict"] == "no_improvement" and rows[1]["verdict"].startswith("stop_")
    assert cfg.count(planner.ASAP7_UM_TECH_LEF) == 1
    assert ("CELL_PAD_IN_SITES_DETAIL_PLACEMENT" in cfg) == (treatment is None)
    assert "export POST_GLOBAL_ROUTE_TCL = user_hook.tcl" in cfg
    assert (tmp_path / "flows").read_text() == "ran\n"


def test_mixed_um_control_measures_reset_baseline_without_a_bundle(tmp_path):
    drc = _drc("GATE.S.3", "M5.S.4")
    env, config, log, _ = _case(tmp_path, drc)
    (tmp_path / "reports/lvs.json").write_text('{"status":"clean","mismatch_count":0}')
    baseline = config.read_text()
    config.write_text(planner.apply_edits(baseline, {"TECH_LEF": planner.ASAP7_UM_TECH_LEF},
                                          override_keys={"TECH_LEF"}))
    engineer_loop._reset_arm_config_baseline(tmp_path, strategy=UM)
    assert config.read_text() == baseline
    # An ordinary exclusion is scoped to one ID. The actual control must run
    # zero iterations since this eligible bundle would also install the UM LEF.
    plan = planner.build_plan(drc, {}, planner.parse_config(baseline), exclude=[UM])
    assert planner._live_auto_strategy(plan)["id"] == PAD
    with patch.dict(os.environ, env, clear=True):
        rc = engineer_loop._run_fix(dict(project_path=str(tmp_path), platform="asap7",
                                          check="both", kind="ab_arm", arm="A", strategy=UM))
    assert rc == 2
    assert log.read_text() == ""
    assert config.read_text() == baseline and not (tmp_path / "flows").exists()


@pytest.mark.parametrize("recipe", [PAD, "asap7_gate_gap_close"])
def test_stacked_bundle_only_records_new_knobs_in_both_logs(tmp_path, recipe):
    platform = tmp_path / "flow/platforms/asap7"
    platform.mkdir(parents=True)
    (platform / "config.mk").write_text("export TECH_LEF = stock.lef\n")
    env = dict(R2G_JOURNAL="1")
    first, cfg = _run(tmp_path, _drc("M5.S.4"), **env)
    assert first["strategy"] == UM and "override export TECH_LEF" in cfg
    expected = {"CELL_PAD_IN_SITES_DETAIL_PLACEMENT"}
    if recipe != PAD:
        (tmp_path / "constraints/config.mk").write_text(cfg.replace("export POST_GLOBAL_ROUTE_TCL = user_hook.tcl\n", ""))
        env.update(R2G_AB_TREATMENT=recipe, R2G_AB_ARM_ID="gap")
        expected = {"POST_GLOBAL_ROUTE_TCL", "R2G_GAP_MODE"}
    second, cfg = _run(tmp_path, _drc("GATE.S.3"), **env)
    assert second["strategy"] == recipe and "override export TECH_LEF" in cfg
    assert set(json.loads(second["config_delta"])) == expected
    with sqlite3.connect(tmp_path / "j.sqlite") as db:
        rows = db.execute("SELECT payload_json FROM actions WHERE action_type='config_knob_delta'")
        knobs = [json.loads(row[0])["knob"] for row in rows]
    assert sorted(knobs) == sorted(expected | {"TECH_LEF"})


@pytest.mark.parametrize("already_override", [True, False])
def test_same_value_override_is_preserved_and_its_addition_is_a_real_delta(tmp_path, already_override):
    drc = _drc("GATE.S.3")
    _, config, _, _ = _case(tmp_path, drc)
    platform = tmp_path / "flow/platforms/asap7"
    if not already_override:
        (platform / "config.mk").write_text("export TECH_LEF = stock.lef\n")
    config.write_text(planner.apply_edits(config.read_text(), {"TECH_LEF": planner.ASAP7_UM_TECH_LEF},
                                          override_keys={"TECH_LEF"} if already_override else ()))
    row, cfg = _run(tmp_path, drc)
    assert row["strategy"] == PAD and "override export TECH_LEF" in cfg
    assert ("TECH_LEF" in json.loads(row["config_delta"])) == (not already_override)


@pytest.mark.parametrize("platform_op,design_prefix,needs_fix", [
    ("=", "", True), (":=", "", True), ("=", "override ", False),
    ("?=", "", False), (None, "", True),
])
def test_handwritten_um_must_survive_platform_assignment(tmp_path, platform_op, design_prefix, needs_fix):
    drc = _drc("M5.S.4")
    env, config, _, _ = _case(tmp_path, drc)
    platform = tmp_path / "flow/platforms/asap7/config.mk"
    if platform_op:
        platform.write_text(f"export TECH_LEF {platform_op} stock.lef\n")
    target = planner.ASAP7_UM_TECH_LEF
    config.write_text(config.read_text() + f"{design_prefix}export TECH_LEF = {target}\n")
    edits = {"TECH_LEF": target}
    with patch.dict(os.environ, env, clear=True):
        cfg = planner.parse_config(config.read_text())
        assert cfg["TECH_LEF"] == target
        assert planner._applied(cfg, edits) == (not needs_fix)
        plan = planner.build_plan(drc, {}, cfg)
        assert [s["id"] for s in plan["strategies"]] == ([UM] if needs_fix else [])
    baseline = engineer_loop._arm_knob_digest(tmp_path)
    row, after = _run(tmp_path, drc, R2G_JOURNAL="1")
    assert (engineer_loop._arm_knob_digest(tmp_path) != baseline) == needs_fix
    assert row["strategy"] == (UM if needs_fix else "none")
    assert json.loads(row["config_delta"]) == (edits if needs_fix else {})
    assert (tmp_path / "flows").exists() == needs_fix
    if needs_fix:
        assert f"override export TECH_LEF = {target}" in after
        with sqlite3.connect(tmp_path / "j.sqlite") as db:
            rows = db.execute("SELECT payload_json FROM actions WHERE action_type='config_knob_delta'")
            assert [json.loads(payload)["knob"] for payload, in rows] == ["TECH_LEF"]
    with patch.dict(os.environ, env, clear=True):
        assert not planner.build_plan(drc, {}, planner.parse_config(after))["strategies"]


def test_um_respects_existing_override_even_without_platform_config(tmp_path):
    drc = _drc("M5.S.4")
    _, config, _, _ = _case(tmp_path, drc)
    config.write_text(config.read_text() + "override export TECH_LEF = stock.lef\n")
    baseline = engineer_loop._arm_knob_digest(tmp_path)
    # A lower-priority assignment changes neither the active LEF nor the arm digest.
    target = planner.ASAP7_UM_TECH_LEF
    config.write_text(config.read_text() + f"export TECH_LEF = {target}\n")
    assert engineer_loop._arm_knob_digest(tmp_path) == baseline
    assert planner.parse_config(config.read_text())["TECH_LEF"] == "stock.lef"
    row, after = _run(tmp_path, drc)
    assert row["strategy"] == UM and f"override export TECH_LEF = {target}" in after
    assert json.loads(row["config_delta"]) == {"TECH_LEF": target}
    assert planner.parse_config(after)["TECH_LEF"] == target
    assert engineer_loop._arm_knob_digest(tmp_path) != baseline


@pytest.mark.parametrize("op,applied", [("=", False), (":=", False), ("?=", True), ("+=", True)])
def test_all_edited_keys_must_survive_the_platform(tmp_path, monkeypatch, op, applied):
    platform = tmp_path / "platforms/example"
    platform.mkdir(parents=True)
    monkeypatch.setattr(planner, "_find_flow_dir", lambda: str(tmp_path))
    (platform / "config.mk").write_text(f"export SOME_KNOB {op} stock\n")
    text = "export PLATFORM = example\nexport KEEP = y\nexport SOME_KNOB = chosen\n"
    edits = {"KEEP": "y", "SOME_KNOB": "chosen"}
    assert planner._applied(planner.parse_config(text), edits) is applied
    assert planner._applied(planner.parse_config(text + "override export SOME_KNOB = chosen\n"), edits)


@pytest.mark.parametrize("platform,applied", [("gf180", False), ("nangate45", False), ("sky130hd", True)])
def test_missing_config_preserves_known_dont_use_semantics(monkeypatch, platform, applied):
    monkeypatch.setattr(planner, "_find_flow_dir", lambda: None)
    cfg = planner.parse_config(f"export PLATFORM = {platform}\nexport DONT_USE_CELLS = MYCELL\n")
    assert planner.platform_assigned_keys(platform) is None
    assert planner._applied(cfg, {"DONT_USE_CELLS": "MYCELL"}) is applied


@pytest.mark.parametrize("source", ["design", "platform"])
def test_shadowed_padding_skips_bundle_before_reflow_and_keeps_independent_um(tmp_path, source):
    drc = _drc("GATE.S.3", "M5.S.4")
    env, config, _, _ = _case(tmp_path, drc)
    pad = "CELL_PAD_IN_SITES_DETAIL_PLACEMENT"
    if source == "design":
        config.write_text(config.read_text() + f"override export {pad} = 0\n")
    else:
        (tmp_path / "flow/platforms/asap7/config.mk").write_text(f"export {pad} := 0\n")
    before = config.read_text()
    # Direct apply must not write the runnable half of an impossible bundle.
    result = subprocess.run([sys.executable, planner.__file__, str(tmp_path), "--check", "drc",
                             "--apply", PAD], env=env, capture_output=True, text=True)
    assert result.returncode == 4
    assert json.loads(result.stdout)["unmet"] == ["config_edit_shadowed:" + pad]
    assert config.read_text() == before
    row, cfg = _run(tmp_path, drc, R2G_AB_TREATMENT=PAD, R2G_AB_ARM_ID="restricted")
    assert row["strategy"] == "none" and cfg == before
    assert not (tmp_path / "flows").exists()
    row, cfg = _run(tmp_path, drc)
    assert row["strategy"] == UM
    assert json.loads(row["config_delta"]) == {"TECH_LEF": planner.ASAP7_UM_TECH_LEF}
    assert f"{pad} = 1" not in cfg


def test_default_assignment_is_not_a_treatment(tmp_path):
    drc = _drc("M5.S.4")
    _, config, _, _ = _case(tmp_path, drc)
    (tmp_path / "flow/platforms/asap7/config.mk").write_text("export TECH_LEF ?= default.lef\n")
    config.write_text(config.read_text() + "export TECH_LEF = stock.lef\n")
    baseline = engineer_loop._arm_knob_digest(tmp_path)
    config.write_text(config.read_text() + f"export TECH_LEF ?= {planner.ASAP7_UM_TECH_LEF}\n")
    assert engineer_loop._arm_knob_digest(tmp_path) == baseline
    assert planner.parse_config(config.read_text())["TECH_LEF"] == "stock.lef"
    row, after = _run(tmp_path, drc)
    assert row["strategy"] == UM
    assert planner.parse_config(after)["TECH_LEF"] == planner.ASAP7_UM_TECH_LEF


def test_shadowed_learned_edit_skips_rerun_and_reuse_evidence(tmp_path, learned_case):
    db, drc, _ = learned_case
    _, config, _, _ = _case(tmp_path, drc)
    config.write_text(config.read_text() + "override export FILL_CELLS = USER_CELL\n")
    before = config.read_text()
    row, after = _run(tmp_path, drc, R2G_FIX_EXCLUDE=UM)
    assert row["strategy"] == "none" and after == before
    assert not (tmp_path / "flows").exists()
    assert db.execute("SELECT kind FROM learned_recipe_evidence WHERE kind != 'distilled'").fetchall() == []
