"""Platform-native timing in SDC/legacy fields and true ns in reports.

Temporary JSON/SDC fixtures only. No physical tool, service, or real RKB.
"""
import json
import math
import os
import sys

import pytest

import build_diagnosis as diag
import check_timing as gate
import diagnose_signoff_fix as fix


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


def project(root, platform="asap7", *, sdc="set clk_period 582.14", **timing):
    cfg = root/"constraints"
    cfg.mkdir(exist_ok=True, parents=True)
    if platform:
        (cfg/"config.mk").write_text(f"export PLATFORM = {platform}\nexport CORE_UTILIZATION = 40\n")
    (cfg/"constraint.sdc").write_text(sdc+"\n")
    write(root/"reports/ppa.json", {"summary":{"timing":timing}})
    return root


def check(root, monkeypatch, capsys, *args, code=0):
    before = (root/"constraints/constraint.sdc").read_bytes()
    monkeypatch.setattr(sys, "argv", ["check_timing.py", str(root), *args])
    with pytest.raises(SystemExit) as stopped:
        gate.main()
    assert stopped.value.code == code
    assert (root/"constraints/constraint.sdc").read_bytes() == before
    data = json.loads((root/"reports/timing_check.json").read_text())
    json.dumps(data, allow_nan=False)
    return data, capsys.readouterr().out


def test_fixed_clock_ps_does_not_become_a_relaxable_constraint(tmp_path, monkeypatch, capsys):
    p = project(tmp_path, sdc="set _per 582.14", setup_wns=5.59147, setup_tns=0,
                hold_wns=18.462, hold_tns=0, setup_violation_count=0)
    r, out = check(p, monkeypatch, capsys)
    assert r["tier"] == "clean" and r["wns"] == r["wns_ns"] == 5.59147
    assert r["clock_period"] is r["clock_period_ns"] is None
    assert r["time_unit_ns"] == .001 and r["time_unit"] == "ps"
    assert r["normalized_ns"]["wns"] == pytest.approx(.00559147)
    assert r["normalized_ns"]["hold_wns"] == pytest.approx(.018462)
    assert r["normalized_ns"]["clock_period"] is None
    assert "5.5915 ps" in r["message"] and "0.0000 ps" in out
    assert " ns" not in r["message"] + out
    assert diag.detect_issues("", p) == []


def test_native_ps_retained_by_clock_edits_and_diagnosis(tmp_path, monkeypatch, capsys):
    p = project(tmp_path, setup_wns=-31.5, setup_tns=-1790., hold_wns=-1., hold_tns=-1.)
    r, out = check(p, monkeypatch, capsys)
    assert r["tier"] == "minor" and r["auto_fixable"]
    assert r["clock_period"] == r["clock_period_ns"] == 582.14
    assert r["wns"] == r["wns_ns"] == -31.5
    assert r["normalized_ns"] == pytest.approx(dict(wns=-.0315, tns=-1.79, hold_wns=-.001,
        hold_tns=-.001, clock_period=.58214, suggested_clock_period=.615))
    assert r["suggested_clock_period"] == 615.
    assert "615.0 ps" in r["message"] and "TNS = -1790.0000 ps" in out
    assert " ns" not in out + r["message"]
    plan = fix._timing_plan(r, dict(PLATFORM="asap7"), set(), fmax_mode=True, fmax_winner=582.14)
    relax, = [s for s in plan["strategies"] if s["id"] == "period_relax"]
    assert float(relax["sdc_edits"]["CLOCK_PERIOD"]) == 644.322
    issue, = diag.detect_issues("", p)
    assert issue["kind"] == "minor_setup_violation"
    assert "-0.0315 ns" in issue["summary"] and "-1.7900 ns" in issue["summary"]


@pytest.mark.parametrize("platform", ["sky130hd", "gf180", "nangate45", None])
def test_legacy_ns_and_unmarked_platforms(tmp_path, platform, monkeypatch, capsys):
    p = project(tmp_path, platform, setup_wns=-.0315, setup_tns=-1.79, hold_tns=-.011)
    r, out = check(p, monkeypatch, capsys)
    assert r["tier"] == "minor" and r["time_unit_ns"] == 1.
    assert r["normalized_ns"]["wns"] == r["wns_ns"] == -.0315
    assert "-0.0315 ns" in out and "-1.7900 ns" in r["message"]
    assert [i["kind"] for i in diag.detect_issues("", p)] == [
        "minor_setup_violation", "hold_timing_violations"]


@pytest.mark.parametrize("wns,tns,tier", [
    (-2000., -10000., "minor"), (-2001., -10000., "moderate"),
    (-5000., -100000., "moderate"), (-5001., -100000., "severe"),
    (-2., -100001., "severe"), (-1., -10001., "moderate"),
])
def test_gate_boundaries_options_and_numerical_suggestions(tmp_path, monkeypatch, capsys, wns, tns, tier):
    p = project(tmp_path, setup_wns=wns, setup_tns=tns)
    r, out = check(p, monkeypatch, capsys, code=int(tier != "minor"))
    assert r["tier"] == tier and r["thresholds"]["wns_moderate"] == -2000
    assert " ps" in r["message"] and " ns" not in r["message"] + out
    for opt in r["options"]:
        if opt["action"] in ("increase_clock_period", "adjust_both"):
            assert " ps" in opt["description"] and " ns" not in opt["description"]
        if opt["action"] == "increase_clock_period":
            factor = 1.5 if tier == "moderate" else 2.
            assert opt["new_value"] == math.ceil((582.14 + abs(wns)*factor)*2)/2


def test_custom_thresholds_and_hold_note_in_native_ps(tmp_path, monkeypatch, capsys):
    p = project(tmp_path, setup_wns=0., setup_tns=0., hold_wns=-3., hold_tns=-13.)
    r, out = check(p, monkeypatch, capsys, "--wns-threshold", "-.5", "--tns-threshold", "-3")
    assert r["tier"] == "clean" and r["thresholds"]["wns_moderate"] == -500
    assert r["thresholds"]["tns_moderate"] == -3000
    assert "hold_wns=-3.0000 ps" in out and "hold_tns=-13.0000 ps" in out
    issue, = diag.detect_issues("", p)
    assert issue["kind"] == "hold_timing_violations" and "-0.0130 ns" in issue["summary"]


@pytest.mark.parametrize("field,bad", [
    ("setup_wns", True), ("setup_wns", float("nan")), ("setup_wns", float("inf")),
    ("setup_wns", -1e39), ("setup_tns", float("-inf")), ("setup_tns", "0"),
    ("setup_tns", True), ("hold_tns", float("nan")), ("hold_wns", False),
    ("time_unit_ns", 1.), ("time_unit_ns", False), ("time_unit_ns", 0.),
    ("time_unit_ns", float("nan")), ("time_unit_ns", ".001")
])
def test_malformed_measurements_do_not_become_clean(tmp_path, monkeypatch, capsys, field, bad):
    timing = dict(setup_wns=1., setup_tns=0.)
    timing[field] = bad
    p = project(tmp_path, **timing)
    r, out = check(p, monkeypatch, capsys, code=1)
    assert r["tier"] == "unknown" and r["wns"] is r["tns"] is None
    assert "PASSED" not in out and "normalized_ns" not in r
    assert not diag.detect_issues("", p)


def test_unconstrained_before_scaling_and_no_sentinel_in_display(tmp_path, monkeypatch, capsys):
    # Smaller than 1e30 once converted. It must still be caught before conversion.
    p = project(tmp_path, setup_wns=1e31, setup_tns=0., hold_wns=1e39)
    r, out = check(p, monkeypatch, capsys, code=1)
    assert r["tier"] == "unconstrained" and r["wns"] == 1e31
    assert r["normalized_ns"]["wns"] is r["normalized_ns"]["hold_wns"] is None
    assert "1e+31" not in r["message"] + out and "unconstrained" in out
    issue, = diag.detect_issues("", p)
    assert issue["kind"] == "unconstrained_timing"


def test_missing_optional_tns_and_subpicosecond_rounding(tmp_path, monkeypatch, capsys):
    p = project(tmp_path, setup_wns=-.00001)
    r, out = check(p, monkeypatch, capsys)
    assert r["tier"] == "minor" and r["tns"] is r["normalized_ns"]["tns"] is None
    assert "N/A ps" not in out + r["message"] and "TNS = N/A" in out
    assert "-0.0000 ps" not in out and "-1e-05 ps" in out


@pytest.mark.parametrize("legacy", [False, True])
def test_advisory_timing_fallback_converts_exactly_once(tmp_path, legacy):
    fields = dict(wns_ns=-31.5, tns_ns=-1790.) if legacy else dict(wns=-31.5, tns=-1790.)
    write(tmp_path/"reports/timing_check.json", dict(fields, time_unit_ns=.001,
          tier="minor", normalized_ns=dict(wns=-.0315, tns=-1.79)))
    issue, = diag.detect_issues("slack (VIOLATED)", tmp_path)
    assert issue["kind"] == "minor_setup_violation"
    assert "-0.0315 ns" in issue["summary"] and "-1.7900 ns" in issue["summary"]


def test_existing_or_newer_ppa_beats_conflicting_diagnostic(tmp_path):
    p = project(tmp_path, setup_wns=1., setup_tns=0.)
    tc = p/"reports/timing_check.json"
    write(tc, dict(wns=-7000., tns=-200000., tier="severe"))
    assert not diag.detect_issues("", p)
    write(p/"reports/ppa.json", {"summary":{}})
    os.utime(tc, (0,0))
    assert not diag.detect_issues("", p)


def test_portable_ppa_can_use_matching_report_scale(tmp_path):
    p = project(tmp_path, None, setup_wns=-31.5, setup_tns=-1790.)
    tc = p/"reports/timing_check.json"
    write(tc, dict(wns=-31.5, tns=-1790., time_unit_ns=.001))
    issue, = diag.detect_issues("", p)
    assert issue["kind"] == "minor_setup_violation"
    write(tc, dict(wns=-10., tns=-1790., time_unit_ns=.001))
    issue, = diag.detect_issues("", p)
    assert issue["kind"] == "severe_setup_violation"



@pytest.mark.parametrize("mark", [dict(time_unit="ps"), dict(time_unit_ns=.001)])
def test_declared_unit_without_config_uses_platform_scale(tmp_path, monkeypatch, capsys, mark):
    p = project(tmp_path, None, setup_wns=-32., setup_tns=-400., **mark)
    r, out = check(p, monkeypatch, capsys)
    assert r["tier"] == "minor" and "32.0000 ps" in out
    assert r["normalized_ns"]["tns"] == pytest.approx(-.4)
    assert diag.detect_issues("", p)[0]["kind"] == "minor_setup_violation"


def test_explicit_named_and_factor_units_must_agree(tmp_path, monkeypatch, capsys):
    p = project(tmp_path, None, setup_wns=-2.5, time_unit="ns", time_unit_ns=.001)
    r, _ = check(p, monkeypatch, capsys, code=1)
    assert r["tier"] == "unknown" and not diag.detect_issues("", p)


def test_no_invalid_json_or_unusable_clock_suggestion(tmp_path, monkeypatch, capsys):
    p = project(tmp_path, sdc="set clk_period 1..2", setup_wns=-5., setup_tns=-50.,
                setup_violation_count=float("nan"))
    r, _ = check(p, monkeypatch, capsys)
    assert r["clock_period_ns"] is None and r["suggested_clock_period"] is None
    assert r["violation_count"] == "N/A"


def test_nonsensical_thresholds_rejected_before_comparison(tmp_path, monkeypatch, capsys):
    p = project(tmp_path, setup_wns=-1.)
    monkeypatch.setattr(sys, "argv", ["check_timing.py", str(p), "--wns-threshold", "nan"])
    with pytest.raises(SystemExit) as stop:
        gate.main()
    assert stop.value.code == 2 and "finite" in capsys.readouterr().err


def test_stale_timing_fallback_never_overrides_current_failure(tmp_path):
    (tmp_path/"backend/RUN_new").mkdir(parents=True)
    write(tmp_path/"reports/timing_check.json", dict(run_tag="RUN_earlier", wns=2., tier="clean"))
    issue, = diag.detect_issues("slack (VIOLATED)", tmp_path)
    assert issue["kind"] == "timing_violation"


@pytest.mark.parametrize("wns,tns,hold,kinds", [
    (-2000., -100000., -10., ["minor_setup_violation"]),
    (-2000.01, -100000., -10., ["severe_setup_violation"]),
    (-2000., -100000.01, -10.01, ["severe_setup_violation", "hold_timing_violations"]),
    (0., 0., -10.01, ["hold_timing_violations"]),
])
def test_diagnosis_keeps_existing_nanosecond_boundaries(tmp_path, wns, tns, hold, kinds):
    p = project(tmp_path, setup_wns=wns, setup_tns=tns, hold_tns=hold)
    assert [i["kind"] for i in diag.detect_issues("", p)] == kinds
