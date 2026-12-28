"""One platform policy for both arms. The unedited platform hook must stay intact."""
from pathlib import Path
import shutil
import subprocess
import sys
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from engineer_orfs import prepare_overlay as overlay
import engineer_executor as executor

STOCK = '''set_global_routing_layer_adjustment $::env(MIN_ROUTING_LAYER)-$::env(MAX_ROUTING_LAYER) 0.2
set_routing_layers -clock $::env(MIN_CLK_ROUTING_LAYER)-$::env(MAX_ROUTING_LAYER)
set_routing_layers -signal $::env(MIN_ROUTING_LAYER)-$::env(MAX_ROUTING_LAYER)
'''


@pytest.mark.parametrize('text', [STOCK*2, STOCK.replace('0.2','[get_value]'), '', STOCK+'source other.tcl\n'])
def test_unrecognized_hook_stops_preparation(text):
    with pytest.raises(ValueError):
        overlay.parameterized_route(text)


def test_parameterized_hook_real_tcl(tmp_path):
    if not shutil.which('tclsh'):
        pytest.skip('Tcl is not installed')
    source=tmp_path/'check.tcl'
    source.write_text('''proc set_global_routing_layer_adjustment {layers adj} {puts "router $layers $adj"}
proc set_routing_layers {kind layers} {puts "$kind $layers"}
set ::env(MIN_ROUTING_LAYER) met1
set ::env(MAX_ROUTING_LAYER) met5
set ::env(MIN_CLK_ROUTING_LAYER) met2
set ::env(ROUTING_LAYER_ADJUSTMENT) 0.10
'''+overlay.parameterized_route(STOCK))
    lines=subprocess.check_output(['tclsh',str(source)],text=True).splitlines()
    assert lines==['router met1-met5 0.10','-clock met2-met5','-signal met1-met5','R2G_ROUTE_ADJUSTMENT 0.10']


@pytest.mark.parametrize('origin', ['file','command line'])
def test_only_explicit_edit_activates_hook(tmp_path,origin):
    args=['make','--no-print-directory','-f','-']
    if origin=='command line':
        args.append('ROUTING_LAYER_ADJUSTMENT=0.10')
    fragment='''SCRIPTS_DIR:=/test
FASTROUTE_TCL:=/stock/fastroute.tcl
ROUTING_LAYER_ADJUSTMENT?=0.5
'''+overlay.ROUTING_RULE+'''
all:
\t@echo $(FASTROUTE_TCL)
'''
    path=subprocess.check_output(args,cwd=tmp_path,input=fragment,text=True).strip()
    assert path==('/test/r2g_fastroute.tcl' if origin=='command line' else '/stock/fastroute.tcl')


def test_receipt_requires_actual_command():
    marker='source /test/r2g_fastroute.tcl\nR2G_ROUTE_ADJUSTMENT 0.10\n'
    orig='source /stock/fastroute.tcl\n'
    cfg={'origin':'command line','value':'0.10'}
    assert executor.route_receipt(marker,cfg)=='0.10'
    assert executor.route_receipt(orig,dict(origin='file',value='0.5')) is None
    for text in (marker*2,marker.replace('0.10','0.2'),orig,'',orig+marker,marker.replace('0.10','0.10 extra')):
        with pytest.raises(ValueError):
            executor.route_receipt(text,cfg)
    with pytest.raises(ValueError):
        executor.route_receipt(marker,dict(origin='file', value='0.10'))


def task():
    return {'platform':'sky130hd','routing_policy':'explicit-hook-v1',
            'allowlist':{'ROUTING_LAYER_ADJUSTMENT':{'type':'number','min':0,'max':0.7}}}


def test_capacity_observation_requires_bound_hook_and_configuration():
    import t2_attempt_feedback as fb
    key='ROUTING_LAYER_ADJUSTMENT'
    stock='source /stock/fastroute.tcl\n'
    overlay='source /copy/r2g_fastroute.tcl\nR2G_ROUTE_ADJUSTMENT 0.1\n'
    cfg={key:dict(value='0.5',origin='file')}
    assert fb.route_fraction(stock, cfg, task())==0.2
    assert fb.route_fraction(stock, cfg, {}) is None
    assert fb.route_fraction('', cfg, task()) is None
    assert fb.route_fraction(overlay, cfg, task()) is None
    cfg[key]=dict(value='0.1',origin='command line')
    assert fb.route_fraction(stock, cfg, task()) is None
    assert fb.route_fraction(overlay, cfg, task())==0.1
    assert fb.route_fraction(overlay*2, cfg, task()) is None
    assert fb.route_fraction(overlay, {}, task()) is None


def test_only_suggest_reduction_on_supported_pressure_and_measured_headroom():
    from engineer_options import physical_reference
    knob='ROUTING_LAYER_ADJUSTMENT'
    t=task()
    r=dict(status='MEASURED_NATIVE_FAILURE',run='RUN_B',stage='route',error='GRT-0116',
           routing_congestion={'total_overflow':25},routing_capacity_reduction=0.2)
    def moves(state,manifest=t,trans=None):
        card=physical_reference(state,manifest,trans)
        assert card['authority']=='optional_reference'
        return [o for o in card['options'] if o['key']==knob]
    assert moves(r)==[dict(key=knob,direction='decrease',rerun_from='floorplan')]
    for x in (None,0,-1,True,1.0,float('nan')):
        assert not moves(dict(r,routing_capacity_reduction=x))
    assert not moves(r,dict(t,routing_policy=None))
    assert not moves(r,dict(t,immutable={'knobs':[knob]}))
    cts=dict(status='MEASURED_NATIVE_FAILURE',run='RUN_A',stage='cts',
             error='DPL-0036',cts_legalization='after_clock_tree')
    transition=dict(native_trial_verified=True,rolled_back=True,
                    current_state_after_recovery=cts,attempt_result_before_rollback=r)
    assert moves(cts,t,transition)==moves(r)
    assert not moves(cts,t,dict(transition,native_trial_verified=False))
    assert not moves(cts,t,dict(transition,current_state_after_recovery={}))
    assert moves(cts)==[]


def test_compact_current_state_without_discarding_trial_or_changing_evidence():
    import copy, json
    from compact_engineer_request import messages
    state={'run':'RUN_A','status':'MEASURED_NATIVE_FAILURE','error':'DPL-0036','stage':'cts'}
    t=dict(current_state_after_recovery=state,attempt_result_before_rollback=dict(state,run='RUN_B'),
           rolled_back=True)
    obs=dict(current_physical_failure=state,last_execution_transition=t,
             config_knobs={'VERILOG_INCLUDE_DIRS':'/host/data/rtl','PLACE_DENSITY':'0.75'},
             task_contract=task(),engineering_physical_reference={'original':'unchanged'})
    original=copy.deepcopy(obs)
    def view():
        result=messages('sky130hd', obs, [], None, bound_routing=True)
        assert 'capacity' in result[0]['content']
        return json.loads(result[-1]['content'].splitlines()[1])
    rendered=view()
    assert rendered['last_execution_transition']['current_state_after_recovery']=='see current_physical_failure'
    assert rendered['last_execution_transition']['attempt_result_before_rollback']==t['attempt_result_before_rollback']
    assert rendered['engineering_physical_reference']==obs['engineering_physical_reference']
    assert rendered['task_contract']==obs['task_contract']
    assert rendered['config_knobs']=={'PLACE_DENSITY':'0.75'}
    assert obs==original
    t['current_state_after_recovery']=dict(state,run='RUN_C')
    assert view()['last_execution_transition']==t


def test_external_fastroute_with_same_name_is_not_the_pinned_hook(tmp_path):
    home=tmp_path/'flow'
    for rel,origin in [('platforms/sky130hd/fastroute.tcl','file'),('scripts/r2g_fastroute.tcl','command line')]:
        pinned=home/rel
        pinned.parent.mkdir(parents=True)
        pinned.write_text('# platform')
        other=tmp_path/pinned.name
        other.write_text('# unrecognized')
        marker='R2G_ROUTE_ADJUSTMENT 0.10\n' if origin=='command line' else ''
        cfg=dict(value='0.10',origin=origin)
        executor.route_receipt(f'source {pinned}\n'+marker,cfg,flow_home=home)
        with pytest.raises(ValueError):
            executor.route_receipt(f'source {other}\n'+marker,cfg,flow_home=home)
