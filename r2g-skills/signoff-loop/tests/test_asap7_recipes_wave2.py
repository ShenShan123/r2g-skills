"""ASAP7 recipes integrated 2026-12-16 from the recipes_dev waves (experiments/asap7_batch_20261214): the XOR2x1
pin-window LEF (M1.S.2), the GATE.S.3 gap closer, the Calibre merged-output-ports LVS hook, and the CTS-abort
recoveries (RSZ-0060 hold buffer cap, ODB-0445 NDR undo). Each is offered only when its precondition holds."""
import hashlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "reports"))
sys.path.insert(0, str(ROOT / "scripts" / "loop"))
sys.path.insert(0, str(ROOT / "knowledge"))
import diagnose_signoff_fix as D  # noqa: E402

SIDE = {"SC_LEF": D.ASAP7_SIDE_SAFE_SC_LEF}


def drc(*rules):
    return {"status": "fail", "total_violations": 3 * len(rules),
            "categories": {r: {"count": 3, "description": r} for r in rules}}


def plan(drc_json, **cfg):
    p = D.build_plan(drc_json, {}, {"PLATFORM": "asap7", **cfg}, check="drc")
    return [s["id"] for s in p["strategies"]], p


# ---- DRC: M1.S.2 -----------------------------------------------------------------------------------------------

def test_xorpw_asset_is_the_recorded_one_and_hooks_ship():
    assert hashlib.sha256(Path(D.ASAP7_V1_XOR_SIDE_SAFE_SC_LEF).read_bytes()).hexdigest().startswith("841c51f6ab6047f8")
    for h in ("gap_close.tcl", "keep_port_bufs.tcl", "hb_hold.tcl"):
        assert (ROOT / "scripts" / "flow" / "orfs_hooks" / h).is_file()


def test_m1s2_on_side_safe_gets_the_xor_pinwin_lef():
    got, p = plan(drc("M1.S.2"), **SIDE)
    assert got == ["asap7_m1_xor_pinwin"]
    s = p["strategies"][0]
    assert s["config_edits"] == {"SC_LEF": D.ASAP7_V1_XOR_SIDE_SAFE_SC_LEF}
    assert s["requires_ab_promotion"] and s["rerun_from"] == "synth"


def test_m1s2_also_follows_the_v1_lef_and_is_never_offered_twice():
    assert plan(drc("M1.S.2"), SC_LEF=D.ASAP7_V1_SIDE_SAFE_SC_LEF)[0] == ["asap7_m1_xor_pinwin"]
    assert plan(drc("M1.S.2"), SC_LEF=D.ASAP7_V1_XOR_SIDE_SAFE_SC_LEF)[0] == []
    # Mixed V1 + M1: the promoted V1 recipe (plain obsbloat10) and the gated XOR candidate are separate alternatives.
    got, p = plan(drc("M1.S.2", "V1.S.1"), **SIDE)
    assert got == ["asap7_v1_obs_bloat", "asap7_m1_xor_pinwin"]
    assert p["strategies"][0]["config_edits"] == {"SC_LEF": D.ASAP7_V1_SIDE_SAFE_SC_LEF}


def test_m1s2_on_the_edge_window_route_is_a_residual():
    got, p = plan(drc("M1.S.2"))                                   # the patch was measured on side-safe only
    assert got == [] and p["status"] == "residual" and "M1EOL" in p["residual_reason"]


# ---- DRC: GATE.S.3 gap closer ------------------------------------------------------------------------------------

def test_gap_close_is_an_ab_gated_alternative_on_side_safe_pad0():
    got, p = plan(drc("GATE.S.3"), **SIDE)
    assert got == ["asap7_gate_pad1_um", "asap7_gate_gap_close"]
    s = p["strategies"][1]
    assert s["requires_ab_promotion"] and s["override_keys"] == ["TECH_LEF"]
    assert s["config_edits"] == {"POST_GLOBAL_ROUTE_TCL": D.ASAP7_GAP_CLOSE_HOOK, "R2G_GAP_MODE": "even",
                                 "TECH_LEF": D.ASAP7_UM_TECH_LEF}


@pytest.mark.parametrize("cfg", [
    {"CELL_PAD_IN_SITES_DETAIL_PLACEMENT": "1"},        # refuted at padding (previous batch, pad 2)
    {"POST_GLOBAL_ROUTE_TCL": "/x/other.tcl"},          # never displace a hook the design already wires
    {"SC_LEF": "/x/asap7sc7p5t_R_edge_pin_window.lef"},  # measured on the side-safe route only
])
def test_gap_close_preconditions(cfg):
    got, _ = plan(drc("GATE.S.3"), **{**SIDE, **cfg})
    assert "asap7_gate_gap_close" not in got


# ---- LVS: merged output ports (Calibre) --------------------------------------------------------------------------

REPORT = """
                    #     INCORRECT     #
  Error:    Different numbers of ports.
 Ports:            {l}       {s}    *
 Nets:            3298      3337    *
"""


def lvs(tmp_path, l, s, **kw):
    rpt = tmp_path / "mask.lvs.rep"
    rpt.write_text(REPORT.format(l=l, s=s))
    return {"status": "fail", "tool": "calibre", "mismatch_class": "calibre_lvs_incorrect",
            "log_info": {"tool": "calibre", "report_file": str(rpt)}, **kw}


def lvs_ids(lvs_json, **cfg):
    return [s["id"] for s in D.build_plan({}, lvs_json, {"PLATFORM": "asap7", **cfg}, check="lvs")["strategies"]]


def test_fewer_layout_ports_gets_keep_port_buffers(tmp_path):
    p = D.build_plan({}, lvs(tmp_path, 379, 418), {"PLATFORM": "asap7"}, check="lvs")
    s = p["strategies"][0]
    assert s["id"] == "lvs_keep_port_buffers" and s["requires_ab_promotion"]
    assert s["config_edits"] == {"PRE_GLOBAL_PLACE_TCL": str(D.KEEP_PORT_BUFS_HOOK)}
    assert s["lvs_evidence"] == {"layout_ports": 379, "source_ports": 418, "report": str(tmp_path / "mask.lvs.rep")}


def test_more_layout_ports_is_not_this_mechanism(tmp_path):
    # unused inputs (C02544: 919 vs 917) and case-colliding port names (C03797: CLK/clk, 6 vs 5)
    assert "lvs_keep_port_buffers" not in lvs_ids(lvs(tmp_path, 919, 917))
    assert "lvs_keep_port_buffers" not in lvs_ids(lvs(tmp_path, 6, 5))


def test_keep_port_buffers_preconditions(tmp_path):
    assert "lvs_keep_port_buffers" not in lvs_ids(lvs(tmp_path, 379, 418), PRE_GLOBAL_PLACE_TCL="/x/h.tcl")
    netgen = {**lvs(tmp_path, 379, 418), "tool": "netgen", "mismatch_class": "top_pin_mismatch"}
    assert "lvs_keep_port_buffers" not in lvs_ids(netgen)


# ---- CTS aborts (engineer_loop) ----------------------------------------------------------------------------------

@pytest.fixture
def E():
    import engineer_loop
    return engineer_loop


def project(tmp_path, log, cfg="export PLATFORM = asap7\n"):
    run = tmp_path / "backend" / "RUN_1"
    (run / "logs").mkdir(parents=True)
    (run / "flow.log").write_text(log)
    (run / "stage_log.jsonl").write_text('{"stage": "cts", "status": 2}\n')
    (tmp_path / "constraints").mkdir()
    (tmp_path / "constraints" / "config.mk").write_text(cfg)
    return {"project_path": str(tmp_path)}


def test_rsz0060_gets_the_hold_buffer_recovery(tmp_path, E):
    e = project(tmp_path, "[INFO RSZ-0032] Inserted 1517 hold buffers.\n[ERROR RSZ-0060] Max buffer count reached.\n")
    assert E._cts_abort_signature(e) == "RSZ-0060"
    assert E._apply_cts_recovery(e, "RSZ-0060") == "cts_hold_buffer_cap"
    cfg = (tmp_path / "constraints" / "config.mk").read_text()
    assert f"export PRE_CTS_TCL = {E.HB_HOLD_HOOK}" in cfg and "R2G_MAX_BUFFER_PERCENT = 50" in cfg
    run = tmp_path / "backend" / "RUN_1"
    E._record_cts_fix(e, "cts_hold_buffer_cap", "RSZ-0060", outcome="cleared", before_run=run,
                      retry_run=run.with_name("RUN_2"), why="cts_passed")
    row = json.loads((tmp_path / "reports" / "fix_log.jsonl").read_text().splitlines()[-1])
    assert (row["check"], row["violation_class"], row["strategy"], row["after"]) == \
        ("orfs_stage", "cts", "cts_hold_buffer_cap", 0)
    assert (row["before_run"], row["retry_run"], row["recovery_kind"]) == ("RUN_1", "RUN_2", "fixed_rule")


def test_odb0445_gets_no_ndr_and_keeps_the_stock_cts_args(tmp_path, E):
    e = project(tmp_path, "[ERROR ODB-0445] cannot undo\n")
    assert E._cts_abort_signature(e) == "ODB-0445"
    assert E._apply_cts_recovery(e, "ODB-0445") == "cts_no_ndr"
    assert ("export CTS_ARGS = -sink_clustering_enable -repair_clock_nets -apply_ndr none"
            in (tmp_path / "constraints" / "config.mk").read_text())


def test_cts_recovery_never_overwrites_a_design_knob(tmp_path, E):
    e = project(tmp_path, "[ERROR RSZ-0060] Max buffer count reached.\n",
                cfg="export PRE_CTS_TCL = /x/mine.tcl\nexport CTS_BUF_DISTANCE = 60\n")
    assert E._apply_cts_recovery(e, "RSZ-0060") is None
    assert E._apply_cts_recovery(e, "ODB-0445") is None


def test_other_cts_failures_have_no_signature(tmp_path, E):
    assert E._cts_abort_signature(project(tmp_path, "Segmentation fault in TritonCTS\n")) is None


def test_cts_recovery_is_wired_before_the_cts_crash_label():
    src = (ROOT / "scripts" / "loop" / "engineer_loop.py").read_text()
    assert src.index("cts_sig = (_cts_abort_signature(entry, cts_run)") < src.index('reason = "cts_crash"')
