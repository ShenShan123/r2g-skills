"""Synthetic, unitless OpenSTA excerpts. Never launch EDA or invoke a model."""
import json

import pytest

from r2g_agent.harness_diagnosis33 import diagnose


def path(kind="max", *, slack=None, cell="ANDx2_ASAP7_75t_R", levels=2, slew=2,
         gate=3, wire=1, width=2, launch=3, capture=3, credit=1):
    if slack is None:
        slack = -8 if kind == "max" else 1
    verdict = "VIOLATED" if slack < 0 else "MET"
    rows = [
        "=============", "finish report_checks -path_delay " + kind,
        "---------------", "Startpoint: src (rising edge-triggered flip-flop clocked by clk)",
        "Endpoint: dst (rising edge-triggered flip-flop clocked by clk)",
        "Path Group: clk", "Path Type: " + kind, "",
        "Fanout   Cap    Slew   Delay    Time   Description", "-------------------",
        "0.00 0.00 clock clk (rise edge)",
        "91 4 3 0 0 ^ clock_driver/Y (BUFx2_ASAP7_75t_R)",
        f"2 {launch} {launch} ^ src/CLK (DFFHQNx1_ASAP7_75t_R)",
        f"1 2 4 5 {launch + 5} ^ src/Q (DFFHQNx1_ASAP7_75t_R)",
    ]
    t = launch + 5
    for j in range(levels):
        t += wire
        rows.extend([f"n{j} (net)", f"3 {wire} {t} v u{j}/A ({cell})"])
        t += gate
        rows.append(f"{width} 1 {slew} {gate} {t} ^ u{j}/Y ({cell})")
    t += wire
    rows.extend([f"3 {wire} {t} ^ dst/D (DFFHQNx1_ASAP7_75t_R)", f"{t} data arrival time",
                 "100 100 clock clk (rise edge)", "52 3 2 0 100 ^ capture/Y (BUFx2_ASAP7_75t_R)",
                 f"2 {capture} {100 + capture} ^ dst/CLK (DFFHQNx1_ASAP7_75t_R)",
                 f"{credit} {100 + capture + credit} clock reconvergence pessimism",
                 f"{t + slack} data required time", f"{slack} slack ({verdict})", ""])
    return "\n".join(rows)


def check(text, mechanism, action=None):
    answer = diagnose(text)
    json.dumps(answer, allow_nan=False)
    assert answer["mechanism"] == mechanism, answer
    assert answer["recommendation"]["action"] == action
    assert answer["recommendation"]["allow_auto_apply"] is False
    return answer["evidence"]


@pytest.mark.parametrize("params,expected,action", [
    (dict(wire=5), "interconnect", "place"),
    (dict(width=16), "high_fanout", "light"),
    (dict(levels=8), "logic_depth", "speed"),
    (dict(levels=7), "unknown", None),
    (dict(levels=12,cell="BUFx2_ASAP7_75t_R"), "unknown", None),
    (dict(levels=1,gate=18,slew=15,cell="AND2x1_ASAP7_75t_R"), "weak_drive", "light"),
    (dict(levels=1,gate=18,slew=15,cell="AND2x12_ASAP7_75t_R"), "unknown", None),
    (dict(levels=1,gate=18,slew=2,cell="AND2x1_ASAP7_75t_R"), "unknown", None),
    (dict(launch=11,capture=4), "clock_skew", "cts"),
    (dict(launch=11,capture=4,credit=5), "unknown", None),
    (dict(launch=4,capture=11), "unknown", None),
    (dict(slack=5), "clean", None),
    (dict(slack=0), "clean", None),
])
def test_hypotheses(params, expected, action):
    check(path(**params) + path("min"), expected, action)


def test_expanded_clocks_excluded_from_data_arcs_and_fanout():
    e = check(path("min") + path(), "unknown")
    assert (e["startpoint"], e["endpoint"], e["clock_group"]) == ("src", "dst", "clk")
    assert (e["cell_delay"], e["net_delay"]) == (11, 3)
    assert (e["logic_depth"], e["max_fanout"]) == (2, 2)
    assert e["max_fanout_pin"] == "u0/Y"
    assert e["local_skew"] == -1 and e["wire_fraction"] == round(3/14, 6)


def test_clock_edge_requirement():
    report = path(launch=15) + path("min")
    for r in (report.replace("clock clk", "clock virtual_clk"),
              report.replace("100 100 clock clk", "100 100 clock c2"),
              report.replace("100 100 clock clk (rise edge)", "100 100 clock clk (fall edge)")):
        assert check(r,"unknown")["local_skew"] is None


def test_io_path_has_no_local_clock_skew():
    report = path(launch=15).replace("dst/D (DFFHQNx1_ASAP7_75t_R)", "dst (out)")
    report = report.replace("2 3 103 ^ dst/CLK (DFFHQNx1_ASAP7_75t_R)", "0 100 clock network delay (ideal)")
    assert check(report + path("min"),"unknown")["local_skew"] is None


@pytest.mark.parametrize("hold", [
    path("min",slack=-.4), path("min",slack=-.01).replace("-0.01 slack","-0.00 slack"),
    path("min") + "hold violation count 3\n",
])
def test_hold_always_dominates_setup(hold):
    e=check(path(width=27)+hold,"hold_risk")
    assert e["hold_endpoint"]=="dst"


def test_use_worst_path_and_ignore_auxiliary_tables():
    t = path("min") + path(slack=-2,width=28) + path(slack=-3,levels=12)
    t += path(slack=-19,width=77).replace("-path_delay max","-unconstrained")
    t += path("min",slack=-9).replace("-path_delay min","-path_delay min reg to reg")
    e=check(t.replace("\n","\r\n"),"logic_depth","speed")
    assert e["setup_slack"] == -3 and e["hold_slack"] == 1


@pytest.mark.parametrize("text",[
    "", "No paths found.", "tns max 0.00\nwns max 0.00", path("min"), path(width=88),
    path("min")+path(slack=5)+"setup violation count 1\n",
    path("min")+path(slack=5)+"tns max -1.72\n",
    path("min")+path(slack=5)+"wns max -0.27\n",
    path("min")+path(width=27)+"worst slack max -9\n",
    path("min")+path(width=27).replace("27 1 2", "27 1 missing"),

    path("min")+path(slack=5).replace("Fanout","Load"),
    path("min")+path(slack=5).replace("5 slack","-5 slack"),
    path("min")+path(slack=5).replace("5 slack","1e999 slack"),
    path("min")+path(width=28).replace("u0/Y","u0/Y lost_output"),
    path("min")+path(width=28).replace("Path Type: max","Path Type: min"),
    path("min")+path(width=28).replace("finish report_checks","global route report_checks"),
    path("min")+path(width=28).replace("data required time","omitted"),
    path("min")+path(width=28).replace("slack (VIOLATED)", "truncated"),
    path("min")+path(width=28).replace("src/Q","unrelated/Q"),
])
def test_missing_or_inconsistent_evidence(text):
    check(text,"unknown")


def test_bad_input():
    with pytest.raises(ValueError):
        diagnose(None)

def test_virtual_io_path_uses_only_data_delay():
    report = """Startpoint: inp (input port clocked by virtual_clk)
Endpoint: outp (output port clocked by virtual_clk)
Path Group: virtual_clk
Path Type: max
Fanout Cap Slew Delay Time Description
0.00 0.00 clock virtual_clk (rise edge)
0.00 0.00 clock network delay (ideal)
10.00 10.00 ^ input external delay
1 0.25 0.00 0.00 10.00 ^ inp (in)
0.00 0.30 10.30 ^ gl/A (BUFx1_ASAP7_75t_R)
1 0.25 0.10 0.30 10.60 ^ gl/Y (BUFx1_ASAP7_75t_R)
1.00 0.40 11.00 ^ outp (out)
11.00 data arrival time
14.00 14.00 clock virtual_clk (rise edge)
0.00 14.00 clock network delay (ideal)
-4.00 10.00 output external delay
10.00 data required time
-1.00 slack (VIOLATED)
"""
    report += path("min").split("finish report_checks -path_delay min")[-1]
    e=check(report, "interconnect", "place")
    assert (e["net_delay"], e["cell_delay"], e["logic_depth"]) == (.7, .3, 0)
    assert e["local_skew"] is None
