from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
from asap7_slew_loads import tcl_suffix, verify


STA = """Found 3 unannotated drivers.
 clkload8/Y
 u1/SN
 unused[0]
Found 0 partially unannotated drivers.
STA_AUDIT_DONE
"""
COVERAGE = STA + """PIN clkload8/Y BUFx1 OUTPUT NONE 0 0 NONE
INPUT clkload8/A clk
PIN u1/SN HAxp5 OUTPUT n0 1 0 NONE
INPUT u1/A d1
INPUT u1/B d2
PIN unused[0] PORT INPUT unused[0] 0 1 NONE
COVERAGE_DONE
"""
SPEF = """*NAME_MAP
*1 clkload8
*2 u1
*3 clk
*4 d1
*5 d2
*D_NET *3 0.0001
*I *1:A I
*END
*D_NET *4 0.0001
*I *2:A I
*END
*D_NET *5 0.0001
*I *2:B I
*END
"""


def test_verified_loads(tmp_path):
    spef = tmp_path/'test.spef'
    spef.write_text(SPEF)
    ff = STA.replace(' clkload8/Y\n u1/SN', ' u1/SN\n clkload8/Y')
    script = tcl_suffix(STA, ff)
    assert 'set pins {clkload8/Y u1/SN unused[0]}' in script and script.endswith('puts COVERAGE_DONE\n')
    result = verify(STA, ff, COVERAGE, spef)
    assert result['total'] == result['related_input_pins_in_spef'] == 3
    assert result['ports'] == ['unused[0]'] and result['clock_load_inputs_in_spef'] == 1
    assert result['other_loads'] == result['partial'] == result['wire_count'] == 0


@pytest.mark.parametrize('bad', [
    STA + STA, STA.replace('0 partially', '1 partially'), STA.replace('3 unannotated', '4 unannotated'),
    STA.replace('u1/SN', 'u2/SN'), STA.replace('u1/SN', 'clkload8/Y'), STA.replace('u1/SN', 'x};exit;{')
])
def test_bad_driver_lists(bad):
    with pytest.raises(ValueError):
        tcl_suffix(STA, bad)
    if 'u2/SN' not in bad:
        with pytest.raises(ValueError):
            tcl_suffix(bad, bad)


@pytest.mark.parametrize('old,new', [
    ('COVERAGE_DONE', ''), ('0 1 NONE', '1 1 NONE'), ('1 0 NONE', '1 0 PRESENT'),
    ('n0 1 0', 'n0 2 0'), ('NONE 0 0', 'n0 0 0'), ('INPUT u1/B d2', ''),
    ('INPUT u1/A d1', 'INPUT u1/A d1\nINPUT u1/A d1'), ('PIN u1/SN', 'PIN u3/SN'),
    ('HAxp5', 'FAx1'), ('HAxp5', 'other'), (' clkload8/Y\n', ' clkload9/Y\n')
])
def test_unverified_loads(tmp_path, old, new):
    spef = tmp_path/'test.spef'
    spef.write_text(SPEF)
    with pytest.raises(ValueError):
        verify(STA, STA, COVERAGE.replace(old, new), spef)


@pytest.mark.parametrize('old,new', [
    ('*I *2:A I', '*I *2:A O'), ('*I *2:A I', ''), ('*5 d2', '*5 n0'),
    ('*4 d1', '*4 other'), ('*1 clkload8', '*1 clkload9'), ('*4 d1', '*4 d1\n*4 d1'),
    ('*I *2:B I', '*I *2:B I\n*I *2:B I')
])
def test_mismatched_spef(tmp_path, old, new):
    spef = tmp_path/'test.spef'
    spef.write_text(SPEF.replace(old, new))
    with pytest.raises(ValueError):
        verify(STA, STA, COVERAGE, spef)
