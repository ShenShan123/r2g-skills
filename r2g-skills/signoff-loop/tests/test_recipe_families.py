"""Recipe families: the same repair written differently is grouped into one testable hypothesis
(knowledge/recipe_families.py, 2026-12-03). A family is never evidence: admission stays with
learned_recipes.retrieve, fed only by real reuse outcomes."""
from __future__ import annotations

import json
import sqlite3

import learned_recipes as lr
import recipe_families as rf

TIE_A = """# keep tie cells off the core boundary
set block [ord::get_db_block]
foreach inst [$block getInsts] {
  if {[string match "TIE*" [[$inst getMaster] getName]]} {
    $inst setPlacementStatus PLACED
    $inst setLocation [expr {$cx + 540}] $cy
  }
}
detailed_placement
"""
# the same repair by another author: other variable names, other comment, other numbers
TIE_B = """# move the tiehi/tielo instances inward, then legalize
set blk [ord::get_db_block]
foreach i [$blk getInsts] {
  set m [[$i getMaster] getName]
  if {[string match "TIE*" $m]} {
    $i setPlacementStatus PLACED
    $i setLocation [expr {$x0 + 1080}] $y0
  }
}
detailed_placement
"""
ROWS = """set block [ord::get_db_block]
foreach row [$block getRows] {
  if {[lindex [$row getOrigin] 1] == $ymin} { odb::dbRow_destroy $row }
}
cut_rows -halo_width_x 2
"""
SIG = {"check": "drc", "class": "GATE.S.3", "predicates": {}}


def _recipe(edits, assets=None, platform="asap7", sig=SIG):
    sid = lr._symptom.symptom_id(sig)
    return {"recipe_id": lr.recipe_id(platform, sid, edits, assets or {}), "symptom_id": sid, "signature": sig,
            "platform": platform, "strategy": {"config_edits": edits, "rerun_from": lr.rerun_stage(edits),
                                               "recheck": "drc", "rationale": "t"}, "assets": assets or {}}


def _cand(recipe, design, unit=None):
    return {"recipe": recipe, "design": design, "unit": unit or "repo_" + design}


def test_hook_vocabulary_ignores_names_comments_and_numbers():
    va, vb = rf.hook_vocabulary(TIE_A), rf.hook_vocabulary(TIE_B)
    assert {"getInsts", "setLocation", "setPlacementStatus", "detailed_placement", "ord::get_db_block"} <= va & vb
    assert not ({"block", "inst", "blk", "cx", "x0"} & (va | vb))          # the scripts' own variables
    assert "keep" not in va and "inward" not in vb                         # comments
    assert rf._jaccard(va, vb) >= 0.8 and rf._jaccard(va, rf.hook_vocabulary(ROWS)) < 0.5


def test_same_repair_under_different_text_is_one_family():
    a = _recipe({"POST_DETAIL_PLACE_TCL": "@asset:tie_interior.tcl"}, {"tie_interior.tcl": TIE_A})
    b = _recipe({"POST_CTS_TCL": "@asset:ties_in.tcl"}, {"ties_in.tcl": TIE_B})
    c = _recipe({"POST_TAPCELL_TCL": "@asset:rows.tcl"}, {"rows.tcl": ROWS})
    assert len({a["recipe_id"], b["recipe_id"], c["recipe_id"]}) == 3      # content-addressed: all distinct
    fams = rf.families([_cand(a, "d1"), _cand(b, "d2"), _cand(c, "d3")])
    assert [len(f["members"]) for f in fams] == [2, 1]
    assert fams[0]["units"] == 2 and fams[0]["classes"] == ["GATE.S.3"]
    assert {m["recipe_id"] for m in fams[0]["members"]} == {a["recipe_id"], b["recipe_id"]}


def test_list_valued_knobs_compare_as_sets_and_values_matter():
    a = _recipe({"FILL_CELLS": "FILLERxp5 FILLER"})
    b = _recipe({"FILL_CELLS": "FILLER  FILLERxp5"})
    lo, hi = _recipe({"PLACE_DENSITY": "0.05"}), _recipe({"PLACE_DENSITY": "0.85"})
    fams = rf.families([_cand(a, "d1"), _cand(b, "d2"), _cand(lo, "d3"), _cand(hi, "d4")])
    assert sorted(len(f["members"]) for f in fams) == [1, 1, 2]            # the two densities are different fixes
    assert rf.similarity(rf.features(a), rf.features(b)) == 1.0


def test_a_knob_and_a_script_never_merge_nor_do_platforms_or_checks():
    hook = _recipe({"POST_DETAIL_PLACE_TCL": "@asset:t.tcl"}, {"t.tcl": TIE_A})
    knob = _recipe({"CELL_PAD_IN_SITES_DETAIL_PLACEMENT": "2"})
    other_platform = _recipe({"POST_DETAIL_PLACE_TCL": "@asset:t.tcl"}, {"t.tcl": TIE_B}, platform="sky130hd")
    other_check = _recipe({"POST_DETAIL_PLACE_TCL": "@asset:t.tcl"}, {"t.tcl": TIE_B},
                          sig={"check": "lvs", "class": "x", "predicates": {}})
    fams = rf.families([_cand(hook, "d1"), _cand(knob, "d2"), _cand(other_platform, "d3"), _cand(other_check, "d4")])
    assert all(len(f["members"]) == 1 for f in fams) and len(fams) == 4


def test_representative_is_central_then_smallest():
    small = _recipe({"POST_DETAIL_PLACE_TCL": "@asset:t.tcl"}, {"t.tcl": TIE_A})
    big = _recipe({"POST_DETAIL_PLACE_TCL": "@asset:t.tcl", "CELL_PAD_IN_SITES_DETAIL_PLACEMENT": "0"},
                  {"t.tcl": TIE_A})
    fams = rf.families([_cand(big, "d1"), _cand(small, "d2")])
    assert len(fams) == 1 and fams[0]["representative"] == small["recipe_id"]


def test_validation_plan_targets_other_units_only():
    a = _recipe({"POST_DETAIL_PLACE_TCL": "@asset:t.tcl"}, {"t.tcl": TIE_A})
    b = _recipe({"POST_CTS_TCL": "@asset:u.tcl"}, {"u.tcl": TIE_B})
    lone = _recipe({"PLACE_DENSITY": "0.4"})
    cands = [_cand(a, "d1", "repoA"), _cand(b, "d2", "repoA"), _cand(b, "d3", "repoB"), _cand(b, "d4", "repoC"),
             _cand(lone, "d5")]
    fams = rf.families(cands)
    plan = rf.validation_plan(fams, targets=5)
    assert len(plan) == 1                                                  # a single-member family predicts nothing
    p = plan[0]
    rep_units = next(m["units"] for m in fams[0]["members"] if m["recipe_id"] == p["representative"])
    assert all(t["unit"] not in rep_units for t in p["run_on"])            # never "validated" on its own unit
    assert len({t["unit"] for t in p["run_on"]}) == len(p["run_on"])       # one design per unit
    # one design per unit even with room for more
    assert rf.validation_plan(fams, targets=1)[0]["run_on"].__len__() == 1


def test_a_family_is_not_evidence_admission_needs_real_outcomes(tmp_path):
    """Grouping changes nothing in the DB; only record_use() of a real run can admit the representative."""
    a = _recipe({"POST_DETAIL_PLACE_TCL": "@asset:t.tcl"}, {"t.tcl": TIE_A})
    b = _recipe({"POST_CTS_TCL": "@asset:u.tcl"}, {"u.tcl": TIE_B})
    conn = sqlite3.connect(tmp_path / "k.sqlite")
    lr.record(conn, a, "d1", "repoA", {})
    lr.record(conn, b, "d2", "repoB", {})
    plan = rf.validation_plan(rf.families([_cand(a, "d1", "repoA"), _cand(b, "d2", "repoB")]))
    assert plan and lr.retrieve(conn, a["symptom_id"], "asap7") == []      # two units in the family, none admitted
    rep = plan[0]["representative"]
    target = plan[0]["run_on"][0]
    lr.record_use(conn, rep, target["design"], target["unit"], False, {"run": "live"})
    assert lr.retrieve(conn, a["symptom_id"], "asap7") == []               # a refuted prediction admits nothing
    lr.record_use(conn, rep, target["design"], target["unit"], True, {"run": "live"})
    got = lr.retrieve(conn, a["symptom_id"], "asap7")
    assert [r["recipe_id"] for r in got] == [rep] and got[0]["reuse_success"] == 1


def test_cli_writes_families_and_plan(tmp_path, capsys):
    a = _recipe({"POST_DETAIL_PLACE_TCL": "@asset:t.tcl"}, {"t.tcl": TIE_A})
    b = _recipe({"POST_CTS_TCL": "@asset:u.tcl"}, {"u.tcl": TIE_B})
    src = tmp_path / "c.json"
    src.write_text(json.dumps([_cand(a, "d1"), _cand(b, "d2")]))
    assert rf.main([str(src), "--out", str(tmp_path / "f.json")]) == 0
    res = json.loads((tmp_path / "f.json").read_text())
    assert res["distinct_recipes"] == 2 and len(res["families"]) == 1 and len(res["validation_plan"]) == 1
    assert "2 distinct recipes -> 1 families; 1 worth a validation run" in capsys.readouterr().out


def test_candidates_come_straight_from_the_knowledge_db(tmp_path, capsys):
    a = _recipe({"POST_DETAIL_PLACE_TCL": "@asset:t.tcl"}, {"t.tcl": TIE_A})
    b = _recipe({"POST_CTS_TCL": "@asset:u.tcl"}, {"u.tcl": TIE_B})
    db = tmp_path / "k.sqlite"
    conn = sqlite3.connect(db)
    lr.record(conn, a, "d1", "repoA", {}); lr.record(conn, b, "d2", "repoB", {}); lr.record(conn, b, "d3", "repoC", {})
    lr.record_use(conn, b["recipe_id"], "d9", "repoZ", True, {})          # a reuse row is not a distilled candidate
    got = rf.from_db(conn)
    conn.close()
    assert sorted((c["recipe"]["recipe_id"], c["design"], c["unit"]) for c in got) == sorted(
        [(a["recipe_id"], "d1", "repoA"), (b["recipe_id"], "d2", "repoB"), (b["recipe_id"], "d3", "repoC")])
    assert rf.main([str(db)]) == 0 and "2 distinct recipes -> 1 families" in capsys.readouterr().out
    assert rf.from_db(sqlite3.connect(tmp_path / "empty.sqlite")) == []    # a store that never learned: nothing


def test_a_family_of_three_units_puts_its_representative_on_trial(tmp_path, monkeypatch):
    """The relaxed gate: no single text verified twice, but the same repair verified on 3 independent units."""
    TIE_C = TIE_B.replace("blk", "theblock").replace("1080", "810")
    a = _recipe({"POST_DETAIL_PLACE_TCL": "@asset:t.tcl"}, {"t.tcl": TIE_A})
    b = _recipe({"POST_CTS_TCL": "@asset:u.tcl"}, {"u.tcl": TIE_B})
    c = _recipe({"POST_DETAIL_PLACE_TCL": "@asset:v.tcl"}, {"v.tcl": TIE_C})
    conn = sqlite3.connect(tmp_path / "k.sqlite")
    for r, d, u in ((a, "d1", "repoA"), (b, "d2", "repoB"), (c, "d3", "repoC")):
        lr.record(conn, r, d, u, {})
    got = lr.retrieve(conn, a["symptom_id"], "asap7")
    assert len(got) == 1 and got[0]["admitted_by"] == "family_trial" and got[0]["family_units"] == 3
    rep = got[0]["recipe_id"]
    # off switch, and the caller's own unit never counts towards its own family
    assert lr.retrieve(conn, a["symptom_id"], "asap7", families=False) == []
    monkeypatch.setenv("R2G_LEARNED_FAMILIES", "0")
    assert lr.retrieve(conn, a["symptom_id"], "asap7") == []
    monkeypatch.delenv("R2G_LEARNED_FAMILIES")
    assert lr.retrieve(conn, a["symptom_id"], "asap7", exclude_units=["repoA"]) == []
    # judged by its own reuse record: one net failure tolerated, two withdraw it, a success brings it back
    lr.record_use(conn, rep, "x1", "repoX", False, {})
    assert lr.retrieve(conn, a["symptom_id"], "asap7")
    lr.record_use(conn, rep, "x2", "repoY", False, {})
    assert lr.retrieve(conn, a["symptom_id"], "asap7") == []
    lr.record_use(conn, rep, "x3", "repoZ", True, {})
    assert lr.retrieve(conn, a["symptom_id"], "asap7")[0]["recipe_id"] == rep
    # enough reuse successes promote it to validated through the unchanged rule
    lr.record_use(conn, rep, "x4", "repoW", True, {})
    lr.record_use(conn, rep, "x5", "repoV", True, {})
    assert lr.retrieve(conn, a["symptom_id"], "asap7")[0]["admitted_by"] == "validated"


def test_inject_marks_a_trial_recipe(tmp_path):
    TIE_C = TIE_B.replace("blk", "theblock")
    recs = [_recipe({"POST_DETAIL_PLACE_TCL": "@asset:t.tcl"}, {"t.tcl": t}) for t in (TIE_A, TIE_B, TIE_C)]
    conn = sqlite3.connect(tmp_path / "k.sqlite")
    for i, r in enumerate(recs):
        lr.record(conn, r, "d%d" % i, "repo%d" % i, {})
    proj = tmp_path / "p"; proj.mkdir()
    plan = lr.inject({"strategies": []}, proj, platform="asap7", sid=recs[0]["symptom_id"], conn=conn,
                     live_pick=lambda p: None, report_status="fail")
    st = plan["strategies"][0]
    assert st["learned_evidence"]["admitted_by"] == "family_trial" and st["candidate_attempt_authorized"] is True


def test_knob_family_representative_is_the_consensus_core():
    core = _recipe({"IO_PLACER_V": "Metal2"})
    extra = _recipe({"IO_PLACER_V": "Metal2", "GPL_TIMING_DRIVEN": "0"})
    other = _recipe({"IO_PLACER_V": "Metal2", "IO_PLACER_H": "Metal3"})
    fams = rf.families([_cand(core, "d1"), _cand(extra, "d2"), _cand(other, "d3")], threshold=0.3)
    assert len(fams) == 1 and fams[0]["representative"] == core["recipe_id"]


def test_a_trial_that_restates_a_validated_recipe_is_not_offered(tmp_path):
    TIE_C = TIE_B.replace("blk", "theblock")
    trial = [_recipe({"POST_DETAIL_PLACE_TCL": "@asset:t.tcl"}, {"t.tcl": t}) for t in (TIE_B, TIE_C)]
    trial.append(_recipe({"POST_CTS_TCL": "@asset:w.tcl"}, {"w.tcl": TIE_B + "\\nputs done\\n"}))
    val = _recipe({"POST_CTS_TCL": "@asset:v.tcl"}, {"v.tcl": TIE_A})
    conn = sqlite3.connect(tmp_path / "k.sqlite")
    for i, r in enumerate(trial):
        lr.record(conn, r, "t%d" % i, "repoT%d" % i, {})
    got = lr.retrieve(conn, val["symptom_id"], "asap7")
    assert [g["admitted_by"] for g in got] == ["family_trial"]             # no validated recipe yet: the trial runs
    lr.record(conn, val, "v1", "repoV1", {}); lr.record(conn, val, "v2", "repoV2", {})
    got = lr.retrieve(conn, val["symptom_id"], "asap7")
    assert [g["recipe_id"] for g in got] == [val["recipe_id"]]             # the same idea, validated: only that one


def test_progress_failures_do_not_withdraw_a_stepping_stone(tmp_path):
    TIE_C = TIE_B.replace("blk", "theblock")
    recs = [_recipe({"POST_DETAIL_PLACE_TCL": "@asset:t.tcl"}, {"t.tcl": t}) for t in (TIE_A, TIE_B, TIE_C)]
    conn = sqlite3.connect(tmp_path / "k.sqlite")
    for i, r in enumerate(recs):
        lr.record(conn, r, "d%d" % i, "repo%d" % i, {})
    rep = lr.retrieve(conn, recs[0]["symptom_id"], "asap7")[0]["recipe_id"]
    for k in range(4):                                   # cleared its symptom every time, design moved on
        lr.record_use(conn, rep, "p%d" % k, "repoP%d" % k, False, {}, progress=True,
                      next_symptom={"check": "lvs", "class": "top_pin_mismatch"})
    got = lr.retrieve(conn, recs[0]["symptom_id"], "asap7")
    assert got and got[0]["recipe_id"] == rep and got[0]["reuse_failure"] == 0
    for k in range(2):                                   # real refutations still withdraw it
        lr.record_use(conn, rep, "f%d" % k, "repoF%d" % k, False, {})
    assert lr.retrieve(conn, recs[0]["symptom_id"], "asap7") == []
