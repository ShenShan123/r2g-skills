"""Strictly matched history contrasts. No external reports or EDA required."""
from copy import deepcopy
from hashlib import sha256
import json

import pytest

from r2g_agent import rsi_history as audit


def fingerprint(key):
    return sha256(key.encode()).hexdigest()


def sample():
    arms = ("screen1", "d_gate_pad1", "d_gate_pad1_um", "d_gap_even", "d_gap_even_um")
    data = dict(arms={}, rows={}, designs={"C1": {"family": fingerprint("family")}})
    for arm, n, t, h in zip(arms, (1, 7, 1, 9, 0), (-10, -20, -10, -10, -5), (0, 0, 0, 0, -1)):
        data["arms"][arm] = dict(cores=4, workers=10 if arm == "screen1" else 2,
                                 tools=fingerprint("tools"))
        data["rows"][arm + "/C1"] = dict(
            status="pass", stage="final", A=True, B=True, B_stopped=False,
            n=n, rules={"M5.S.4": n}, lvs="CORRECT", drc="violations" if n else "clean",
            setup_tns=t, hold_tns=h, setup_wns=-1, hold_wns=h, flow_s=10.1, sign_s=2.5,
            sdc=fingerprint("clock"), env=[fingerprint(str(i)) for i in range(3)],
            **{k: fingerprint(k+arm) for k in ("result", "report", "sta", "gds")})
    return data


def contrast(data):
    return audit._contrast(data, *audit._CONTRASTS["gap_vs_pad1_by_um"])


def test_method_switch_is_not_a_standalone_um_interaction():
    data = sample()
    result = contrast(data)
    assert result["families"] == result["matched"] == 1
    assert result["rows"][0]["delta"] == {"drc_reduction": 3, "setup_tns_ps": -5, "hold_tns_ps": -1}
    assert result["rows"][0]["recorded_arm_s"] == 50.4
    pair = audit._contrast(data, *audit._CONTRASTS["um_with_pad1"])
    assert pair["rows"][0]["delta"] == {"drc_reduction": 6, "setup_tns_ps": 10, "hold_tns_ps": 0}
    data["arms"].update({k: data["arms"]["d_gate_pad1"] for k in ("ctl_UM", "d_um_skip")})
    missing = audit._contrast(data, *audit._CONTRASTS["pad1_x_um"])
    assert missing["status"] == "unknown" and missing["effects"] == {}
    assert missing["reasons"] == {"missing:ctl_UM": 1, "missing:d_um_skip": 1}
    assert missing["rows"][0]["recorded_arm_s"] == 25.2


@pytest.mark.parametrize("field,bad,reason", [
    ("B", False, "drc_b_incomplete"), ("B_stopped", True, "drc_b_incomplete"),
    ("A", False, "drc_a_incomplete"), ("lvs", "INCORRECT", "lvs_not_clean"),
    ("status", "fail", "flow_failed"), ("rules", {}, "invalid_histogram"),
    ("setup_tns", float("nan"), "invalid_setup"), ("hold_wns", -1, "invalid_hold"),
    ("gds", "", "missing_provenance"), ("sdc", fingerprint("different"), "changed_sdc"),
    ("env", [fingerprint("different")]*3, "changed_environment"), ("env", [], "missing_environment"),
])
def test_incomplete_or_incomparable_runs_still_cost_time(field, bad, reason):
    data = sample()
    data["rows"]["d_gate_pad1/C1"][field] = bad
    result = contrast(data)
    assert result["status"] == "unknown" and not result["effects"]
    assert reason in " ".join(result["reasons"])
    assert result["rows"][0]["recorded_arm_s"] == 50.4


def test_reference_and_execution_environment_must_also_match():
    data = sample()
    data["rows"]["screen1/C1"]["B"] = False
    data["arms"]["d_gate_pad1_um"]["tools"] = fingerprint("other")
    data["arms"]["d_gate_pad1"]["workers"] = 3
    data["arms"]["d_gap_even"]["cores"] = 16
    data["rows"]["d_gap_even/C1"]["report"] = data["rows"]["d_gate_pad1/C1"]["report"]
    result = contrast(data)
    assert result["arms_complete"] == 1 and result["matched"] == 0
    assert set(result["reasons"]) == {"changed_tools", "changed_cores", "changed_workers",
                                      "screen1:drc_b_incomplete", "repeated_artifact"}


def test_same_family_cannot_dominate_effect_counts():
    data = sample()
    data["designs"]["C2"] = dict(data["designs"]["C1"])
    for arm in data["arms"]:
        row = deepcopy(data["rows"][arm+"/C1"])
        for k in ("gds", "report", "result", "sta"):
            row[k] = fingerprint("C2"+k+arm)
        data["rows"][arm+"/C2"] = row
    data["rows"]["d_gap_even/C2"].update(n=3, rules={"M5.S.4": 3})
    result = contrast(data)
    assert result["matched"] == 2 and result["families"] == 1
    assert result["effects"]["drc_reduction"] == dict(positive=0, zero=1, negative=0, median=0)


def test_archive_binding_and_all_run_costs_once(tmp_path, monkeypatch):
    data = sample()
    data["rows"]["d_gate_pad1/C1"]["B"] = False
    archive = tmp_path / "history18.json"
    archive.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="unrecognized"):
        audit.audit_history(archive)
    monkeypatch.setattr(audit, "HISTORY_SHA256", sha256(archive.read_bytes()).hexdigest())
    monkeypatch.setattr(audit, "_CONTRASTS", {k: audit._CONTRASTS[k] for k in
                                            ("um_with_gap_even", "um_with_pad1", "gap_vs_pad1_by_um")})
    result = audit.audit_history(archive)
    assert result["development_only"] and result["votes"] == 0
    assert result["ledger"] == dict(rows=5, families=1, flow_s=50.5, sign_s=12.5, total_s=63,
                                    complete=4, excluded=1, excluded_s=12.6, reasons={"drc_b_incomplete": 1})
    assert json.loads(json.dumps(result, allow_nan=False)) == result
