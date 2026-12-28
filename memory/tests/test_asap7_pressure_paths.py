from pathlib import Path
import sys
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
from asap7_pressure_paths import envelope


def entry(rr,ir,ro,io):
    return dict(rr_ps=rr,ir_ps=ir,ro_ps=ro,io_ps=io,setup_ps=min(x for x in (rr,ir,ro,io) if x is not None))


def test_external_path_can_limit_period():
    fit=envelope(5000,entry(1200,600,3800,2000))
    assert (fit['stress_ps'],fit['control_ps'])==(4037,4463)
    assert fit['limiting_class']=='ir'
    assert envelope(5000,entry(1200,3200,3200,420))['minimum_ps']==4300


def test_missing_path_is_not_exact_zero():
    a=envelope(5000,entry(400,360,500,None))
    assert a['minimum_ps']==4600 and a['limiting_class']=='rr'
    assert 'io' not in a['bounds_ps']


@pytest.mark.parametrize('bad',[dict(rr_ps=None),dict(ir_ps=float('nan')),dict(setup_ps=-100),
                                 dict(ro_ps=1e39)])
def test_invalid_estimate_rejected(bad):
    with pytest.raises(ValueError):
        envelope(5000,{**entry(100,150,200,300),**bad})


def test_ff_and_ss_checked_against_own_reference():
    from asap7_pressure_paths import check_prediction
    base={('A','FF'):entry(1800,1700,2700,None),('A','SS'):entry(1200,1000,2000,None)}
    row=dict(design='A',corner='FF',period_ps=4000,measurement=entry(800,900,1900,None))
    assert check_prediction(base,row)<1e-6
    with pytest.raises(ValueError):
        check_prediction(base,{**row,'corner':'SS'})
