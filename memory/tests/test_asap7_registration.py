import sys
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
import asap7_platform as ap
import t2a_envelope as env


def sample(root):
    (root/'rtl').mkdir()
    (root/'constraints').mkdir()
    (root/'rtl/main.v').write_text('module main(input clk); endmodule')
    (root/'constraints/constraint.sdc').write_text(ap.one_clock('main','clk',5))
    return ap.manifest(root, 'main', 'clk', 5, 80)


def test_ps_ns_are_independent_of_mapping(tmp_path):
    m=sample(tmp_path)
    assert m['sta_time_unit']=='1ps' and m['expected_clock_period_ns']==5
    allow=m['allowlist']
    assert allow['ABC_CLOCK_PERIOD_IN_PS']['values']==['4000','4500','5000']
    assert allow['SETUP_SLACK_MARGIN']['values']==['0','200']
    assert set(allow['MAX_ROUTING_LAYER']['values'])=={'M4','M5','M6','M7'}
    assert not {'R2G_PIN_AVOID','ADDER_MAP_FILE','SKIP_ANTENNA_REPAIR'} & allow.keys()
    def ok(**k):
        return env.check_config(m,{**m['initial_config'],**k},project=tmp_path)['ok']
    assert ok(ABC_CLOCK_PERIOD_IN_PS='4500') and ok(ROUTING_LAYER_ADJUSTMENT='0.1')
    for key,val in [('CORNER','TC'),('ABC_CLOCK_PERIOD_IN_PS','5'),('PLATFORM','sky130hd'),
                    ('MAX_ROUTING_LAYER','met4'),('SETUP_SLACK_MARGIN','0.2'),('ASAP7_USE_VT','LVT')]:
        assert not ok(**{key:val})
    (tmp_path/'constraints/constraint.sdc').write_text(ap.one_clock('main','clk',0.31))
    assert not ok()
    with pytest.raises(ValueError):
        ap.manifest(tmp_path,'main','clk',5,80)


@pytest.mark.parametrize('value',[-1,0,True,'NaN','0.31002',float('inf')])
def test_unrepresentable_clock(value):
    with pytest.raises(ValueError):
        ap.one_clock('gcd','clk',value)


def test_controlled_design_inputs(tmp_path):
    assert 'set clk_period 310\n' in ap.one_clock('gcd','clk',0.31)
    with pytest.raises(ValueError):
        ap.one_clock('gcd','a b',5)
    sample(tmp_path)
    (tmp_path/'rtl/alias.v').symlink_to(tmp_path/'rtl/main.v')
    with pytest.raises(ValueError):
        ap.manifest(tmp_path,'main','clk',5,80)


def test_formal_gate_ignores_experimental_override(tmp_path,monkeypatch):
    monkeypatch.setenv('R2G_ALLOW_UNSUPPORTED_PLATFORM','1')
    scope=ap.capability(tmp_path)
    assert not scope['strict_signoff_ready'] and not scope['formal_launch_allowed']
    with pytest.raises(ValueError):
        ap.require_formal(scope)


def test_legacy_ns_manifest_rejects_asap7_before_clock_inference(tmp_path):
    import t2a_task_manifests as old
    m = sample(tmp_path)
    cfg = tmp_path/'constraints/config.mk'
    cfg.write_text(ap.config_text(m['initial_config']))
    task = dict(project=str(tmp_path),config_sha256=old.Q.digest(cfg),
                sdc_sha256=old.Q.digest(tmp_path/'constraints/constraint.sdc'))
    with pytest.raises(ValueError, match='ASAP7'):
        old.task_manifest(tmp_path,task)


def test_preserve_legacy_clock_without_inventing_io_delays(tmp_path):
    sample(tmp_path)
    sdc = ap.one_clock('main','aclk',5,legacy_u80=True)
    assert 'set clk_period 5000' in sdc and 'set clk_port_name aclk' in sdc
    assert 'core_clk' in sdc and 'set_clock_uncertainty 0.0' in sdc
    assert 'set_input_delay' not in sdc and 'set_output_delay' not in sdc
    assert 'virtual' not in sdc
    (tmp_path/'constraints/constraint.sdc').write_text(sdc)
    with pytest.raises(ValueError):
        ap.manifest(tmp_path,'main','aclk',5,80)
    m=ap.manifest(tmp_path,'main','aclk',5,80,legacy_u80=True)
    assert m['initial_config']['ABC_AREA']=='1'
    assert m['initial_config']['SYNTH_MEMORY_MAX_BITS']=='131072'
    assert m['initial_config']['ABC_CLOCK_PERIOD_IN_PS']=='5000'
    assert 'SYNTH_MEMORY_MAX_BITS' in m['immutable']['knobs']
    assert m['clock_port']=='aclk'
    with pytest.raises(ValueError):
        ap.manifest(tmp_path,'main','aclk',5,65,legacy_u80=True)
