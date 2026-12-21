"""Cold-start A/B scheduling of the 2026-12-16 gated ASAP7 candidates (2026-12-20 cross-review).

`asap7_m1_xor_pinwin`, `asap7_gate_gap_close` and `lvs_keep_port_buffers` carry requires_ab_promotion, so they never run
live before a trial and can never earn fix_events evidence on their own. Unregistered, a fresh enqueue PARKED all three
("no application path") before subject selection: zero arms. This drives the REAL enqueue -> plan_arms_for_candidates
-> plan_trial path against a fresh store with eligible on-disk subjects owned by the round's ledger.
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for rel in ("knowledge", "scripts/loop", "scripts/flow", "scripts/reports"):
    sys.path.insert(0, str(ROOT / rel))
import engineer_loop as E          # noqa: E402
import knowledge_db                # noqa: E402
import recipe_lifecycle            # noqa: E402

GATED = {"asap7_m1_xor_pinwin": "drc", "asap7_gate_gap_close": "drc", "lvs_keep_port_buffers": "lvs"}


@pytest.fixture
def round_(tmp_path, monkeypatch):
    monkeypatch.setenv("R2G_JOURNAL_DB", str(tmp_path / "journal.sqlite"))
    monkeypatch.delenv("R2G_FIX_EXCLUDE", raising=False)
    conn = knowledge_db.connect(tmp_path / "k.sqlite")
    knowledge_db.ensure_schema(conn)
    led = E.Ledger(tmp_path / "ledger.jsonl")

    def subjects(symptom_id, check):
        conn.execute("INSERT OR IGNORE INTO symptoms (symptom_id, check_type, class, predicates_json, "
                     "symptom_schema_version, first_seen) VALUES (?,?,?,?,?,?)",
                     (symptom_id, check, "asap7_rule", "{}", 1, "2026-12-20T00:00:00Z"))
        for i in range(2):
            proj = tmp_path / f"{symptom_id}_d{i}__asap7"
            (proj / "constraints").mkdir(parents=True)
            (proj / "src").mkdir()
            (proj / "src" / "top.v").write_text("module top; endmodule\n")
            (proj / "constraints" / "top.sdc").write_text("create_clock -period 1 [get_ports clk]\n")
            (proj / "constraints" / "config.mk").write_text(
                f"export DESIGN_NAME = top\nexport PLATFORM = asap7\nexport VERILOG_FILES = {proj}/src/top.v\n"
                f"export SDC_FILE = {proj}/constraints/top.sdc\n")
            rid = f"r_{proj.name}"
            conn.execute("INSERT INTO runs (run_id, project_path, design_name, platform, design_class, cell_count, "
                         "orfs_status, lvs_status, ingested_at) VALUES (?,?,?,?,?,?,?,?,?)",
                         (rid, str(proj), proj.name, "asap7", "logic/small", 1000 + i, "pass",
                          "clean" if check == "drc" else None, "2026-12-20T00:00:00Z"))
            conn.execute("INSERT INTO run_violations (run_id, symptom_id, platform, design_family, snapshot_ts) "
                         "VALUES (?,?,?,?,?)", (rid, symptom_id, "asap7", proj.name, "2026-12-20T00:00:00Z"))
            led.add(dict(project_path=str(proj), platform="asap7", design=proj.name))
        conn.commit()

    return conn, led, subjects


def test_cold_start_gated_candidates_get_planned_arms(round_):
    conn, led, subjects = round_
    keys = []
    for i, (strategy, check) in enumerate(GATED.items()):
        sid = f"coldstart{i:08d}"
        subjects(sid, check)
        key = dict(symptom_id=sid, design_class="logic/small", platform="asap7", strategy=strategy)
        assert recipe_lifecycle.enqueue_candidate(conn, **key)
        keys.append(key)
    for strategy in GATED:                                   # fresh store: no evidence for any of them
        assert not conn.execute("SELECT 1 FROM fix_events WHERE strategy=?", (strategy,)).fetchone()
    appended = E.plan_arms_for_candidates(led, conn, n_ab_designs=2, repeats=1)
    arms = [e for e in led.entries() if e.get("kind") == "ab_arm"]
    for key in keys:
        mine = [a for a in arms if a.get("strategy") == key["strategy"]]
        assert {a["arm"] for a in mine} == {"A", "B"}, key["strategy"]
        assert len(mine) == 4                                # 2 subjects x 2 arms x 1 repeat
        assert recipe_lifecycle.get_status(conn, **key) != "parked"
        assert {a.get("check") for a in mine} == {"both"}     # DRC/LVS signoff fixer: arms diverge by strategy
    assert appended == 12


def test_unknown_strategy_is_still_parked(round_):
    conn, led, subjects = round_
    subjects("unknown000000001", "drc")
    key = dict(symptom_id="unknown000000001", design_class="logic/small", platform="asap7",
               strategy="asap7_fabricated_recipe")
    assert recipe_lifecycle.enqueue_candidate(conn, **key)
    assert E.plan_arms_for_candidates(led, conn, n_ab_designs=2, repeats=1) == 0
    assert recipe_lifecycle.get_status(conn, **key) == "parked"


@pytest.mark.parametrize("strategy", ["cts_hold_buffer_cap", "cts_no_ndr"])
def test_cts_fixed_recovery_rules_are_parked_not_planned(round_, strategy):
    conn, led, subjects = round_
    subjects("ctsrule000000001", "orfs_stage")
    key = dict(symptom_id="ctsrule000000001", design_class="logic/small", platform="asap7", strategy=strategy)
    assert recipe_lifecycle.enqueue_candidate(conn, **key)
    assert E.plan_arms_for_candidates(led, conn, n_ab_designs=2, repeats=1) == 0
    assert recipe_lifecycle.get_status(conn, **key) == "parked"
    reason = conn.execute("SELECT * FROM recipe_status WHERE strategy=?", (strategy,)).fetchone()
    assert "fixed_recovery_rule" in [str(v) for v in reason]


def test_registry_covers_every_gated_planner_candidate():
    """Every requires_ab_promotion strategy the ASAP7 planner can emit must be executable by the A/B loop."""
    import diagnose_signoff_fix as D
    cfg = dict(PLATFORM="asap7", SC_LEF=D.ASAP7_SIDE_SAFE_SC_LEF)
    drc = dict(status="fail", total_violations=4,
               categories={r: {"count": 1} for r in ("M1.S.2", "GATE.S.3", "V1.S.1", "M6.S.5")})
    gated = {s["id"] for s in D.build_plan(drc, {}, cfg)["strategies"] if s.get("requires_ab_promotion")}
    assert gated == {"asap7_m1_xor_pinwin", "asap7_gate_gap_close"}
    assert gated | {"lvs_keep_port_buffers"} <= E._KNOWN_APPLY_STRATEGIES
    assert not (E._FIXED_RECOVERY_STRATEGIES & E._KNOWN_APPLY_STRATEGIES)
