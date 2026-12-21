"""Cross-check eligibility when the previous recipe changed another objective."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/reports"))
import diagnose_signoff_fix as planner


def plans(*rules, **extra):
    cfg = dict(PLATFORM="asap7", SC_LEF=planner.ASAP7_SIDE_SAFE_SC_LEF)
    cfg.update(extra)
    drc = dict(status="fail", categories={k: {"count": 1} for k in rules}, total_violations=len(rules))
    return planner.build_plan(drc, {}, cfg)


@pytest.mark.parametrize("rule", ["V1.S.1", "M1.S.2"])
def test_lvt_prevents_replacing_only_one_half_of_matched_libraries(rule):
    p = plans(rule, "M6.S.5", ASAP7_USE_VT=planner._ASAP7_RVT_SYNTH_LVT_PNR,
              ADDITIONAL_LEFS=planner.ASAP7_LVT_SIDE_SAFE_SC_LEF)
    assert [s["id"] for s in p["strategies"]] == ["asap7_upper_metal_skip"]
    assert len(p["blocked_recipes"]) == 1


@pytest.mark.parametrize("pad", ["0", "1"])
def test_inherited_hook_prevents_both_padding_strategies(pad):
    p = plans("GATE.S.3", POST_GLOBAL_ROUTE_TCL=planner.ASAP7_GAP_CLOSE_HOOK,
              CELL_PAD_IN_SITES_DETAIL_PLACEMENT=pad)
    assert not p["strategies"]


def test_xor_library_can_keep_the_verified_gap_stack_without_reapplying_xor():
    p = plans("V1.S.1", "M1.S.2", "GATE.S.3", SC_LEF=planner.ASAP7_V1_XOR_SIDE_SAFE_SC_LEF)
    assert all("SC_LEF" not in s["config_edits"] for s in p["strategies"])
    gap = next(s for s in p["strategies"] if s["id"] == "asap7_gate_gap_close")
    assert gap["config_edits"]["TECH_LEF"] == planner.ASAP7_UM_TECH_LEF
    assert gap["requires_ab_promotion"]


@pytest.mark.parametrize("rule", ["M1.S.2", "V1.S.1"])
def test_lvt_only_residual_identifies_the_blocked_recipe(rule):
    p = plans(rule, ASAP7_USE_VT=planner._ASAP7_RVT_SYNTH_LVT_PNR,
              ADDITIONAL_LEFS=planner.ASAP7_LVT_SIDE_SAFE_SC_LEF)
    assert p["status"] == "residual" and not p["strategies"]
    rid, reason = next(iter(p["blocked_recipes"].items()))
    assert rid in p["residual_reason"] and reason in p["residual_reason"]


# ---- XOR isolation (2026-12-20 cross-review) ---------------------------------------------------------------------
# The XOR-patched cell LEF is the A/B-gated asap7_m1_xor_pinwin candidate's edit. It must never reach a live run, or
# the control arm of its own trial, through the promoted V1 recipe -- whichever recipe is excluded or demoted.
import json
import os
import subprocess

V1, XOR = "asap7_v1_obs_bloat", "asap7_m1_xor_pinwin"


def live(tmp_path, *rules, exclude=()):
    drc = dict(status="fail", categories={k: {"count": 1} for k in rules}, total_violations=len(rules))
    p = planner.build_plan(drc, {}, dict(PLATFORM="asap7", SC_LEF=planner.ASAP7_SIDE_SAFE_SC_LEF), exclude=exclude)
    planner._annotate_live_gates(p, tmp_path, check="drc", sid="iso", design_class="*", platform="asap7",
                                 db_path=tmp_path / "k.sqlite")
    return p, planner._live_auto_strategy(p) or {}


def test_v1_recipe_writes_the_validated_side_safe_lef_never_the_xor_one():
    assert planner._asap7_v1_lef(dict(SC_LEF=planner.ASAP7_SIDE_SAFE_SC_LEF)) == planner.ASAP7_V1_SIDE_SAFE_SC_LEF
    assert planner._asap7_v1_lef({}) == planner.ASAP7_V1_SC_LEF
    v1 = next(s for s in plans("V1.S.1")["strategies"] if s["id"] == V1)
    assert v1["config_edits"] == {"SC_LEF": planner.ASAP7_V1_SIDE_SAFE_SC_LEF}
    assert not v1.get("requires_ab_promotion")                      # existing validation status preserved


@pytest.mark.parametrize("rules,exclude,offered,live_id,lef", [
    (("M1.S.2",), (), [XOR], None, None),                                         # gated: nothing live
    (("V1.S.1",), (), [V1], V1, "V1"),
    (("V1.S.1", "M1.S.2"), (), [V1, XOR], V1, "V1"),
    (("V1.S.1", "M1.S.2"), (XOR,), [V1], V1, "V1"),                               # control arm of the XOR trial
    (("V1.S.1", "M1.S.2"), (V1,), [XOR], None, None),                             # V1 excluded: XOR still offered,
])                                                                                #   still gated
def test_mixed_v1_m1_and_explicit_exclusions_never_go_live_with_the_xor_lef(tmp_path, rules, exclude, offered,
                                                                           live_id, lef):
    p, chosen = live(tmp_path, *rules, exclude=exclude)
    assert [s["id"] for s in p["strategies"]] == offered
    assert chosen.get("id") == live_id
    written = chosen.get("config_edits", {}).get("SC_LEF")
    assert written == ({"V1": planner.ASAP7_V1_SIDE_SAFE_SC_LEF}.get(lef))
    assert written != planner.ASAP7_V1_XOR_SIDE_SAFE_SC_LEF
    xor = next((s for s in p["strategies"] if s["id"] == XOR), None)
    if xor:
        assert xor["requires_ab_promotion"] and xor["config_edits"] == {"SC_LEF": planner.ASAP7_V1_XOR_SIDE_SAFE_SC_LEF}


def test_xor_is_still_offered_after_the_v1_recipe_was_applied():
    got = [s["id"] for s in plans("V1.S.1", "M1.S.2", SC_LEF=planner.ASAP7_V1_SIDE_SAFE_SC_LEF)["strategies"]]
    assert got == [XOR]


@pytest.mark.parametrize("exclude", [XOR, V1])
def test_cli_apply_with_an_exclusion_never_writes_the_xor_lef(tmp_path, exclude):
    proj = tmp_path / "p"
    (proj / "constraints").mkdir(parents=True)
    mk = proj / "constraints" / "config.mk"
    mk.write_text(f"export PLATFORM = asap7\nexport SC_LEF = {planner.ASAP7_SIDE_SAFE_SC_LEF}\n")
    (proj / "reports").mkdir()
    (proj / "reports" / "drc.json").write_text(json.dumps(dict(
        status="fail", total_violations=2, categories={"V1.S.1": {"count": 1}, "M1.S.2": {"count": 1}})))
    script = Path(planner.__file__)
    env = dict(os.environ, R2G_KNOWLEDGE_DB=str(tmp_path / "k.sqlite"), R2G_KNOWLEDGE_DIR=str(tmp_path),
               R2G_HEURISTICS_PATH=str(tmp_path / "none.json"), R2G_JOURNAL_DB=str(tmp_path / "j.sqlite"),
               PYTHONDONTWRITEBYTECODE="1")
    env.pop("R2G_FIX_EXCLUDE", None)
    base = [sys.executable, "-B", str(script), str(proj), "--check", "drc", "--exclude", exclude]
    nxt = subprocess.run(base + ["--next"], env=env, capture_output=True, text=True)
    assert nxt.returncode == 0, nxt.stderr[-400:]
    picked = nxt.stdout.split()[0] if nxt.stdout.strip() else "STOP"
    picked = "" if picked == "STOP" else picked
    assert picked == ("" if exclude == V1 else V1)                  # V1 excluded -> only the gated XOR remains
    if picked:
        app = subprocess.run(base + ["--apply", picked], env=env, capture_output=True, text=True)
        assert app.returncode == 0, app.stderr[-400:]
    text = mk.read_text()
    assert planner.ASAP7_V1_XOR_SIDE_SAFE_SC_LEF not in text
    if picked:
        assert planner.ASAP7_V1_SIDE_SAFE_SC_LEF in text
