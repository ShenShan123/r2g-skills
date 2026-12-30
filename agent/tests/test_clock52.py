"""Only an explicit, applied clock may explain a falling-only timing report."""
import pytest

from r2g_agent import harness_branch50 as branch


SDC = """# Created by write_sdc
current_design unit
create_clock -name core_clk -period 125.0000 [get_ports {pixel_clk}]
set_clock_uncertainty -setup 6.2500 core_clk
set_clock_uncertainty -hold 20.0000 core_clk
set_propagated_clock [get_clocks {core_clk}]
set_input_delay 18.7500 -clock [get_clocks {core_clk}] -add_delay [get_ports {button[0]}]
set_output_delay 18.7500 -clock [get_clocks {core_clk}] -add_delay [get_ports {out}]
"""
MIN = """Path Group: core_clk
Path Type: min
   62.50   62.50   clock core_clk (fall edge)
    0.00   62.50   clock source latency
   62.50   62.50   clock core_clk (fall edge)
"""
MAX = """Path Group: core_clk
Path Type: max
   62.50   62.50   clock core_clk (fall edge)
  187.50  187.50   clock core_clk (fall edge)
"""


def _read(tmp_path, sdc=SDC, rpt=MIN+MAX, period=125., pinned=None):
    folder = tmp_path/"results"
    folder.mkdir(exist_ok=True)
    (folder/"6_final.sdc").write_text(sdc)
    digest = branch.ph._sha((sdc if pinned is None else pinned).encode())
    return branch._clock_edges(tmp_path, {"applied": digest}, rpt, period)


def test_original_rise_grid_unchanged(tmp_path):
    text = "  0.00  0.00  clock core_clk (rise edge)\n 125.00 125.00 clock core_clk (rise edge)\n"
    assert branch._clock_edges(tmp_path, {}, text+text, 125.) == {"edges_ps": [0., 125.]}


def test_falling_grid_comes_from_applied_clock(tmp_path):
    assert _read(tmp_path) == dict(edges_ps=[0., 125.], fall_edges_ps=[62.5, 187.5],
                                   clock_port="pixel_clk", applied=branch.ph._sha(SDC.encode()))
    # The report rounds to two digits. The period itself must match exactly.
    sdc = SDC.replace("125.0000", "125.0100")
    report = MAX.replace("187.50", "187.52")
    assert _read(tmp_path, sdc, report, 125.01)["edges_ps"] == [0., 125.01]
    with pytest.raises(ValueError):
        _read(tmp_path, sdc, report, 125.)


@pytest.mark.parametrize("period", [None, 0, 100, float("nan"), True])
def test_pinned_period_required(tmp_path, period):
    with pytest.raises(ValueError):
        _read(tmp_path, period=period)


@pytest.mark.parametrize("sdc", [
    SDC.replace("125.0000", "250.0000"),
    SDC.replace("core_clk", "other"),
    SDC.replace("-period", "-waveform {0 62.5} -period"),
    SDC.replace("pixel_clk", "clk_a clk_b"),
    SDC.replace("[get_ports {pixel_clk}]", ""),
    SDC.replace("create_clock", "create_generated_clock"),
    SDC+SDC.splitlines()[2]+"\n",
    SDC+"create_clock -name other -period 125.0000 [get_ports {aux}]\n",
    SDC+"create_generated_clock -divide_by 2 -source [get_ports clk] [get_pins q]\n",
    SDC.replace("pixel_clk}]", "pixel_clk}]; source extra.tcl"),
    SDC.replace("current_design", "# swallow next command\\\ncurrent_design"),
    SDC+"set_false_path -through foo\n",
    SDC+"source other.sdc\n",
])
def test_reject_clock_changes_or_unknown_tcl(tmp_path, sdc):
    with pytest.raises(ValueError):
        _read(tmp_path, sdc)


def test_applied_hash_bound(tmp_path):
    with pytest.raises(ValueError, match="artifact mismatch"):
        _read(tmp_path, SDC.replace("pixel_clk", "second_port"), pinned=SDC)


@pytest.mark.parametrize("rpt", [
    MIN, MAX.splitlines()[2]+"\n"+MAX.splitlines()[3], MIN.replace("62.50", "187.50")+MAX,
    MAX.replace("187.50", "187.49"), MAX.replace("62.50", "0.00"),
    MAX.replace("62.50", "63.50").replace("187.50", "188.50"),
    MAX.replace("187.50", "187.51", 1), MAX.replace("clock core_clk", "clock other"),
    MAX.replace("Path Group: core_clk", "Path Group: other"), MAX+MIN.replace("fall", "riseX"),
    "\n".join(MAX.splitlines()[:-1])+"\n"+MIN,
    MAX+" 12.00 12.00 clock extra_clk (rise edge)\n",
])
def test_reject_unbound_or_malformed_timing_paths(tmp_path, rpt):
    with pytest.raises(ValueError):
        _read(tmp_path, rpt=rpt)


def test_first_signoff_applies_the_unrounded_clock_tolerance():
    from r2g_agent.harness_checkpoint52 import applied_period
    def sdc(n):return f"create_clock -name core_clk -period {n} [get_ports {{clk}}]\n".encode()
    assert applied_period(sdc('125.0000'),125)==125
    assert applied_period(sdc('8705.3105'),8705.31)==8705.3105
    with pytest.raises(ValueError):applied_period(sdc('1225.4397'),1225.44)
    with pytest.raises(ValueError):applied_period(sdc('125.0000')*2,125)
