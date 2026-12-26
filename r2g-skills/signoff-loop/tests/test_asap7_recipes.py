"""ASAP7 repair recipes in the DRC plan: eligibility from the current Calibre rule families, chain order, no repeats."""
import hashlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "reports"))
import diagnose_signoff_fix as D  # noqa: E402


def drc(*rules, status="fail"):
    return {"status": status, "total_violations": 3 * len(rules),
            "categories": {r: {"count": 3, "description": r} for r in rules}}


def ids(drc_json, **cfg):
    plan = D.build_plan(drc_json, {}, {"PLATFORM": "asap7", **cfg}, check="drc")
    return [s["id"] for s in plan["strategies"]], plan


def test_upper_metal_only():
    assert ids(drc("M5.S.4", "M6.S.5"))[0] == ["asap7_upper_metal_skip"]


def test_gate_with_upper_metal_prefers_the_combo_and_keeps_the_fallback():
    got, _ = ids(drc("GATE.S.3", "M5.S.4"))
    assert got == ["asap7_gate_pad1_um", "asap7_upper_metal_skip"]


def test_gate_um_v1_offers_combo_then_independent_repairs():
    assert ids(drc("GATE.S.3", "M7.S.4", "V1.S.1"))[0] == [
        "asap7_gate_pad1_um", "asap7_upper_metal_skip", "asap7_v1_obs_bloat"]


def test_chain_after_combo_offers_only_whats_left_and_never_repeats():
    after_combo = {"CELL_PAD_IN_SITES_DETAIL_PLACEMENT": "1", "TECH_LEF": D.ASAP7_UM_TECH_LEF}
    assert ids(drc("GATE.S.3", "V1.S.1"), **after_combo)[0] == ["asap7_v1_obs_bloat", "asap7_gate_pad2"]
    after_v1 = {**after_combo, "SC_LEF": D.ASAP7_V1_SC_LEF}
    assert ids(drc("GATE.S.3"), **after_v1)[0] == ["asap7_gate_pad2"]
    got, plan = ids(drc("GATE.S.3"), **{**after_v1, "CELL_PAD_IN_SITES_DETAIL_PLACEMENT": "2"})
    assert got == [] and plan["status"] == "residual" and "GATE" in plan["residual_reason"]


def test_upper_metal_offered_even_when_padding_already_present():
    assert ids(drc("M5.S.4"), CELL_PAD_IN_SITES_DETAIL_PLACEMENT="1")[0] == ["asap7_upper_metal_skip"]


def test_family_without_recipe_is_an_explicit_residual():
    got, plan = ids(drc("M1.S.6"))
    assert got == [] and plan["status"] == "residual" and "OTHER" in plan["residual_reason"]


def test_excluded_recipe_is_not_offered():
    plan = D.build_plan(drc("M5.S.4"), {}, {"PLATFORM": "asap7"}, check="drc", exclude={"asap7_upper_metal_skip"})
    assert plan["strategies"] == []


def test_drc_timeout_stays_a_tooling_residual():
    plan = D.build_plan(drc("GATE.S.3", status="timeout"), {}, {"PLATFORM": "asap7"}, check="drc")
    assert plan["strategies"] == [] and "timeout" in plan["residual_reason"]


def test_other_platforms_unchanged():
    plan = D.build_plan(drc("m3.2"), {}, {"PLATFORM": "sky130hd", "CORE_UTILIZATION": "40"}, check="drc")
    assert [s["id"] for s in plan["strategies"]] == ["density_relief"]


@pytest.mark.parametrize("rel,prefix", [
    ("asap7_tech_asym.lef", "c1cc22f0895272b4"), ("asap7sc7p5t_R_edge_pin_window.lef", "f26bfe2b12d36dc3"),
    ("pdn_m1m2m3.tcl", "6b65d4a7978f4e83"), ("recipes/asap7_tech_um_skip.lef", "b85075d3d0911598"),
    ("recipes/asap7sc7p5t_R_pin_window_obsbloat10.lef", "246c07f581b82297"),
    # the side-safe pair (stock-OpenROAD pin-access route, 2026-11-25): tools/side_safe_pins.py over the two above
    ("asap7sc7p5t_R_side_safe_pin_window.lef", "0a8f0f1e39717ffe"),
    ("recipes/asap7sc7p5t_R_side_safe_obsbloat10.lef", "8db4e11f17064503")])
def test_shipped_assets_match_the_recorded_runs(rel, prefix):
    assert hashlib.sha256((D.ASAP7_ASSETS / rel).read_bytes()).hexdigest().startswith(prefix)


def test_recipe_paths_point_at_shipped_files():
    assert Path(D.ASAP7_UM_TECH_LEF).is_file() and Path(D.ASAP7_V1_SC_LEF).is_file()


def test_v1_recipe_keeps_the_pin_access_route_of_the_design():
    """A design routed by the stock OpenROAD (side-safe cell LEF) gets the side-safe V1 LEF: the
    edge-window one would trade V1.S.1 for V0.M1.AUX.3 / M1.S.6 there."""
    got, plan = ids(drc("V1.S.1"), SC_LEF=D.ASAP7_SIDE_SAFE_SC_LEF)
    assert got == ["asap7_v1_obs_bloat"]
    # The promoted V1 recipe keeps the side-safe obsbloat10 LEF it was validated with; the XOR2x1 (M1.S.2) variant is
    # offered only by the A/B-gated asap7_m1_xor_pinwin candidate (2026-12-20; test_asap7_recipe_interactions).
    assert plan["strategies"][0]["config_edits"] == {"SC_LEF": D.ASAP7_V1_SIDE_SAFE_SC_LEF}
    for other in ({}, {"SC_LEF": str(D.ASAP7_ASSETS / "asap7sc7p5t_R_edge_pin_window.lef")}):
        _, plan = ids(drc("V1.S.1"), **other)
        assert plan["strategies"][0]["config_edits"] == {"SC_LEF": D.ASAP7_V1_SC_LEF}
    for done in (D.ASAP7_V1_SC_LEF, D.ASAP7_V1_SIDE_SAFE_SC_LEF, D.ASAP7_V1_XOR_SIDE_SAFE_SC_LEF):  # never twice
        assert ids(drc("V1.S.1"), SC_LEF=done)[0] == []
    assert Path(D.ASAP7_SIDE_SAFE_SC_LEF).is_file() and Path(D.ASAP7_V1_SIDE_SAFE_SC_LEF).is_file()


def test_tech_lef_recipes_are_written_with_override(tmp_path):
    """The asap7 platform config assigns TECH_LEF with a plain `=` after the design config, and the
    frozen apparatus sets it with `override`: a recipe's plain `export TECH_LEF` would be ignored by
    make and the repair would reflow the same router LEF. Both TECH_LEF recipes declare the override,
    and the applied config's LAST TECH_LEF assignment is the recipe's, as `override export`."""
    for rules, sid in ((("M5.S.4",), "asap7_upper_metal_skip"), (("GATE.S.3",), "asap7_gate_pad1_um")):
        _, plan = ids(drc(*rules))
        strat = next(s for s in plan["strategies"] if s["id"] == sid)
        assert strat["override_keys"] == ["TECH_LEF"]
        frozen = ("export PLATFORM = asap7\n# r2g-asap7-apparatus\n"
                  "override export TECH_LEF = /assets/asap7_tech_asym.lef\n")
        out = D.apply_edits(frozen, strat["config_edits"], override_keys={"TECH_LEF"})
        last = [l for l in out.splitlines() if "TECH_LEF" in l][-1]
        assert last == "override export TECH_LEF = " + D.ASAP7_UM_TECH_LEF
        assert D.parse_config(out)["TECH_LEF"] == D.ASAP7_UM_TECH_LEF
    assert "TECH_LEF" in D.assigned_keys_from_text("export TECH_LEF                = $(PLATFORM_DIR)/lef/t.lef\n")
    assert "SC_LEF" not in D.assigned_keys_from_text("export SC_LEF                  ?= $(PLATFORM_DIR)/lef/s.lef\n")


def test_lef_swapping_recipes_rerun_from_synth():
    """ORFS bakes the LEFs into 1_synth.odb; a LEF swap resumed from floorplan either does nothing or
    breaks the resumed run's lineage. Only the padding-only recipe may resume from floorplan."""
    seen = {}
    for rules, cfg in ((("GATE.S.3", "M5.S.4", "V1.S.1"), {}), (("M5.S.4",), {}),
                       (("GATE.S.3",), {"CELL_PAD_IN_SITES_DETAIL_PLACEMENT": "1", "TECH_LEF": D.ASAP7_UM_TECH_LEF})):
        for s_ in ids(drc(*rules), **cfg)[1]["strategies"]:
            seen[s_["id"]] = s_
    assert set(seen) == {"asap7_gate_pad1_um", "asap7_upper_metal_skip", "asap7_v1_obs_bloat", "asap7_gate_pad2"}
    for sid, s_ in seen.items():
        swaps_lef = any(k in s_["config_edits"] for k in ("TECH_LEF", "SC_LEF"))
        assert s_["rerun_from"] == ("synth" if swaps_lef else "floorplan"), sid


def test_an_accepted_override_survives_the_next_stacked_fix():
    """apply_edits rewrites the whole auto block. A key that was written `override export` must stay
    one when a later fix (with no override keys of its own) is stacked, or the earlier accepted
    repair is silently undone. A key the NEW edit sets again follows the new edit's own declaration."""
    base = "export PLATFORM = asap7\noverride export TECH_LEF = /assets/asap7_tech_asym.lef\n"
    one = D.apply_edits(base, {"TECH_LEF": D.ASAP7_UM_TECH_LEF}, override_keys={"TECH_LEF"})
    two = D.apply_edits(one, {"SC_LEF": D.ASAP7_V1_SIDE_SAFE_SC_LEF})            # the V1 recipe, stacked
    block = two[two.index(D.BLOCK_START):]
    assert "override export TECH_LEF = " + D.ASAP7_UM_TECH_LEF in block
    assert "\nexport SC_LEF = " + D.ASAP7_V1_SIDE_SAFE_SC_LEF in block
    three = D.apply_edits(two, {"CELL_PAD_IN_SITES_DETAIL_PLACEMENT": "2"})
    assert "override export TECH_LEF = " + D.ASAP7_UM_TECH_LEF in three
    assert three.count("TECH_LEF") == 2                                         # the frozen line + the block
    # re-setting the key without declaring an override writes what was asked for
    plain = D.apply_edits(two, {"TECH_LEF": "/x.lef"})
    assert "\nexport TECH_LEF = /x.lef" in plain[plain.index(D.BLOCK_START):]
