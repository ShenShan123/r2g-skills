"""ASAP7 public references use current evidence and no cross-platform history."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
import bound_signoff
from compact_engineer_request import messages
from engineer_binding import bind_public_engineer
import engineer_executor as ex
from engineer_options import asap7_timing_reference, physical_reference, reference_stage
from repair_context import path_evidence
import skill_observation
from t2_agent_dispatch import IntegrityStop
import t2_attempt_feedback as feedback
from t2a_envelope import check_config
from t2a_runtime import public_task_contract


def task(**changes):
    knobs = dict(ROUTING_LAYER_ADJUSTMENT=dict(type='number',min=0,max=.7),
                 SETUP_SLACK_MARGIN=dict(type='enum',values=['0','0.2']),
                 R2G_PIN_AVOID={}, ADDER_MAP_FILE={}, ABC_AREA=dict(type='enum',values=['0','1']))
    data = dict(ex.ASAP7_PROFILE, expected_clock_period_ns=5, allowlist=knobs,
                immutable=dict(knobs=[],files={}), initial_config={}, routing_policy='explicit-hook-v1')
    return ex.configure({**data,**changes})


@pytest.mark.parametrize('key,bad', [('primary_vt','SLVT'),('corner','WC'),('lib_model','CCS'),
    ('sta_time_unit','1ns'),('expected_clock_period_ns',0),('expected_clock_period_ns',.0011),
    ('initial_mapping','table2-stock-area-v1')])
def test_wrong_profile_rejected(key,bad):
    with pytest.raises(ValueError):
        task(**{key:bad})


def test_contract_scoped_to_real_ps():
    m = task(expected_clock_period_ns=.5)
    assert ex.period(m)=='500' and m['allowlist'][ex.ABC]['values']==['400','450','500']
    assert ex.period(task(expected_clock_period_ns=.005)) == '5'
    assert check_config(m,{'SETUP_SLACK_MARGIN':'200'})['ok']
    assert not check_config(m,{'SETUP_SLACK_MARGIN':'0.2'})['ok']
    assert not check_config(m,{ex.ABC:'4500'})['ok']
    for k in ('R2G_PIN_AVOID','ADDER_MAP_FILE','R2G_FA_MODE','R2G_USE_BOOTH'):
        assert k not in m['allowlist']
    assert reference_stage('cts',{'SETUP_SLACK_MARGIN':'200'},m)=='floorplan'
    assert '500 ps' in public_task_contract(m)['tool_contract']
    sky = ex.configure(dict(platform='sky130hd', expected_clock_period_ns=5, allowlist={}))
    assert ex.period(sky)=='5000' and sky['engineer_executor']==ex.VERSION


def test_asap7_route_bound_to_platform_not_make_default():
    m = task()
    cfg = {'ROUTING_LAYER_ADJUSTMENT':dict(origin='file',value='0.5')}
    stock = 'source /flow/platforms/asap7/fastroute.tcl\n'
    assert feedback.route_fraction(stock,cfg,m)==.25
    assert feedback.route_fraction(stock.replace('asap7','sky130hd'),cfg,m) is None
    assert feedback.route_fraction(stock,cfg,dict(m,primary_vt='LVT')) is None
    override = 'source /flow/scripts/r2g_fastroute.tcl\nR2G_ROUTE_ADJUSTMENT 0.12\n'
    cfg['ROUTING_LAYER_ADJUSTMENT']=dict(origin='command line',value='0.12')
    assert feedback.route_fraction(override,cfg,m)==.12
    assert feedback.route_fraction(stock,cfg,m) is None


def test_rvt_path_units_and_pins():
    report = """Startpoint: r0
Endpoint: r1
Path Type: max
r0/QN (DFFHQNx1_ASAP7_75t_R)
1 1 2 33.4 39.4 ^ fa/SN (FAx1_ASAP7_75t_R)
1 1 2 20.0 59.4 ^ b/Y (BUFx2_ASAP7_75t_R)
1 1 2 17.1 76.5 ^ n/Y (AND2x2_ASAP7_75t_R)
data arrival time
slack (VIOLATED)
"""
    result = path_evidence(report,asap7=True)
    assert result['sum_arcs']==1 and result['sum_delay_ns']==.0334 and result['logic_delay_ns']==.0505
    assert path_evidence(report) is None
    assert path_evidence(report.replace('_75t_R','_75t_L'),asap7=True) is None


def test_optional_advice_no_registry_or_native_authority(tmp_path,monkeypatch):
    m = task()
    path = tmp_path/'manifest.json'
    path.write_text(json.dumps(m))
    env = dict(ORFS_ROOT=str(tmp_path),R2G_TASK_MANIFEST=str(path),R2G_INCREMENTAL_SIGNOFF='1',
               R2G_RUN_BOUND_SIGNOFF='1',R2G_ENGINEER_EXECUTOR=ex.ASAP7_VERSION)
    host = SimpleNamespace(_ledger=lambda *a:(0,None))
    for key,value in [('TEHM_DB','foreign'), ('R2G_ENGINEER_EXECUTOR',ex.VERSION), ('R2G_INCREMENTAL_SIGNOFF','0')]:
        with pytest.raises(IntegrityStop):
            bind_public_engineer(host,tmp_path,dict(env,**{key:value}))
    mem = bind_public_engineer(host,tmp_path,env)
    assert not any(hasattr(mem,k) for k in ('native_action','apply_reference_tool','engineering_delegation'))
    monkeypatch.setattr(skill_observation,'load_registry',lambda:pytest.fail('Foreign registry read'))
    signoff = dict(status='FAIL',unknown_checks=[],post_cts=True,failed_checks=['A6_setup'],timing_ns={'setup_wns':-1.})
    assert skill_observation.select(tmp_path,m,signoff,dict(envelope=dict(status='PASS'))) is None
    state = dict(status='MEASURED_NATIVE_FAILURE',stage='route',error='GRT-0116',run='RUN_1',
                 routing_congestion={'total_overflow':24},routing_capacity_reduction=.25)
    monkeypatch.setattr(feedback,'read_bound_failure',lambda *args:(state,{}))
    mem.bind_repair_context(None,dict(partial_execution={'run_dir':'RUN_1'}))
    observation = dict(current_physical_failure=state)
    assert mem.agent_context(observation,None)==''
    note = observation['public_engineering_reference']
    assert note['authority']=='optional_reference' and 'tool_id' not in note
    assert 'orfs-asap7-fastroute' in mem.note['source_ids'] and 'sky130' not in str(mem.note)
    assert note['options']==[dict(key='ROUTING_LAYER_ADJUSTMENT',direction='decrease',rerun_from='floorplan')]
    rendered = messages('asap7',observation,[],None,bound_routing=True)
    assert 'stock 0.25' in rendered[0]['content']
    with pytest.raises(IntegrityStop):
        mem.consume(rendered,tmp_path/'request')
    (tmp_path/'request.try0.request.json').write_text(json.dumps(dict(messages=rendered)))
    mem.consume(rendered,tmp_path/'request')
    observation['current_physical_failure']=dict(state,run='RUN_foreign')
    mem.agent_context(observation,None)
    assert 'public_engineering_reference' not in observation
    assert physical_reference(dict(state,routing_congestion={}),m) is None


def test_setup_margin_requires_observed_command_and_permission(tmp_path,monkeypatch):
    m = task()
    run = tmp_path/'backend/RUN_1'
    (run/'logs').mkdir(parents=True)
    (tmp_path/'constraints').mkdir()
    (tmp_path/'constraints/config.mk').write_text('')
    (run/'stage_log.jsonl').write_text('\n'.join(json.dumps(dict(stage=s,status=0)) for s in ('cts','finish')))
    val = dict(SETUP_SLACK_MARGIN=dict(origin='file',value='0'))
    (run/'effective-config.json').write_text(json.dumps(dict(effective=val)))
    obs = dict(status='MEASURED_SIGNOFF',run='RUN_1',failed_checks=['A6_setup'],setup_wns=-.12)
    monkeypatch.setattr(bound_signoff,'read_transition',lambda *args:(obs,dict(run='RUN_1')))
    v = dict(judged_run='RUN_1',envelope=dict(status='PASS'))
    def lookup():
        return asap7_timing_reference(tmp_path,m,v,{},tmp_path)
    assert lookup() is None
    (run/'logs/4_1_cts.log').write_text('repair_timing -setup_margin 0 -repair_tns 100\n')
    assert lookup()['options']==[dict(key='SETUP_SLACK_MARGIN',unit='ps',value='200',rerun_from='floorplan')]
    m['immutable']['knobs']=['SETUP_SLACK_MARGIN']
    assert lookup() is None


def test_public_adapter_entire_decision_loop(tmp_path,monkeypatch):
    import t2_agent_runtime as runtime
    from compact_engineer_request import PAIRED_PROMPT
    path = tmp_path/'manifest.json'
    path.write_text(json.dumps(task()))
    env = dict(ORFS_ROOT=str(tmp_path),R2G_TASK_MANIFEST=str(path),R2G_INCREMENTAL_SIGNOFF='1',
               R2G_RUN_BOUND_SIGNOFF='1',R2G_ENGINEER_EXECUTOR=ex.ASAP7_VERSION,
               R2G_ROUTE_POLICY='explicit-hook-v1',R2G_PAIRED_PROMPT=PAIRED_PROMPT)
    host = SimpleNamespace(CFG={'platform':'asap7'}, observation=lambda project:{})
    events = []
    class FakeGateway:
        def __init__(self,*args): pass
        def remaining(self):return 3
        def call(self,messages,prefix,**kwargs):
            assert 'cts_clock_tree_legalization' in messages[-1]['content']
            assert 'local_trials' not in messages[0]['content']
            Path(str(prefix)+'.try0.request.json').write_text(json.dumps(dict(messages=messages)))
            return '{"operation":"stop","arguments":{"reason":"stop offline"}}',{}
    proof = dict(run_dir='RUN_A')
    state = dict(status='MEASURED_NATIVE_FAILURE',stage='cts',error='DPL-0036',run='RUN_A',
                 cts_legalization='after_clock_tree',utilization_pct='80')
    monkeypatch.setattr(runtime.D,'OnlineGateway',FakeGateway)
    monkeypatch.setattr(runtime.T,'event',lambda h,p,k,v:events.append((k,v)))
    monkeypatch.setattr(runtime.T,'recover_execution',lambda *args:None)
    monkeypatch.setattr(runtime.T,'partial_execution_proof',lambda *a,**kw:proof)
    monkeypatch.setattr(feedback,'read_bound_failure',lambda *args:(state,{}))
    monkeypatch.setattr(runtime,'PublicTools',lambda *a: SimpleNamespace(discover=lambda:[]))
    result = runtime.run(host,tmp_path,'TM0',env,'unused',dict(accepted=False,partial_execution=proof),
                         lambda p:None, memory=bind_public_engineer(host,tmp_path,env))
    assert result['stop_reason']=='agent_stop'
    assert dict(events)['public_engineering_consumption']['selected_skill']=='cts_clock_tree_legalization'


def test_unqualified_deck_timing_only(tmp_path):
    import hashlib
    import subprocess
    from engineer_options import asap7_offline_reference
    root = Path(__file__).resolve().parents[2]/'r2g-skills/signoff-loop/scripts'
    def put(path,data):
        path.parent.mkdir(exist_ok=True,parents=True)
        path.write_text(json.dumps(data) if not isinstance(data,str) else data)
        return hashlib.sha256(path.read_bytes()).hexdigest()
    p = tmp_path
    config = put(p/'constraints/config.mk','export PLATFORM = asap7\n')
    sdc = put(p/'constraints/constraint.sdc','set clk_period 5000\ncreate_clock -period $clk_period [get_ports clk]\n')
    rtl = put(p/'rtl/test.v','module test; endmodule')
    m = task(initial_config={'PLATFORM':'asap7'},immutable=dict(knobs=['PLATFORM'],
             files={'constraints/constraint.sdc':'sha256:'+sdc,'rtl/test.v':'sha256:'+rtl}))
    sha = put(p/'manifest.json',m)
    run = p/'backend/RUN_1'
    put(run/'stage_log.jsonl',dict(stage='finish',status=0))
    put(run/'run-meta.json',dict(platform='asap7',run_tag=run.name))
    put(run/'effective-config.json',dict(status='PASS',run_dir=str(run),errors=[],manifest_sha256=sha,
        project_config_sha256=config,executed_config_sha256=config))
    put(run/'logs/6_report.json',dict(finish__timing__setup__ws=-23,finish__timing__setup__tns=-81,
        finish__timing__hold__ws=18,finish__timing__hold__tns=0,finish__timing__drv__max_slew=0,
        finish__timing__drv__max_cap=0,finish__timing__drv__setup_violation_count=4))
    for cmd in [['extract/extract_ppa.py',p,p/'reports/ppa.json'],['reports/check_timing.py',p],
                ['reports/acceptance_check.py',p,'--expected-clock-period','5']]:
        proc = subprocess.run([sys.executable,'-B',root/cmd[0],*cmd[1:]],capture_output=True)
        assert proc.returncode == (1 if cmd[0]=='reports/check_timing.py' else 0), proc.stderr
    timing = json.loads((p/'reports/timing_check.json').read_bytes())
    assert timing['fixed_clock'] is True and timing['auto_fixable'] is False
    a = json.loads((p/'reports/acceptance.json').read_bytes())
    a['checks'] = {k:v['result'] for k,v in a['checks'].items()}
    v = dict(technical_signoff='unqualified_asap7_signoff',accepted=False,final_layout=True,judged_run=run.name,
             acceptance=a)
    result = asap7_offline_reference(p,m,v)
    assert result['status']=='VERIFIED_TIMING_ONLY' and result['timing_ns']['setup_wns']==-.023
    assert result['reference']['id']=='cts_setup_resizer' and result['automatic_execution'] is False
    assert 'A2_drc_full_deck' in result['unknown_checks'] and 'accepted' not in result
    assert asap7_offline_reference(p,m,dict(v,judged_run='RUN_other')) is None
    put(p/'rtl/test.v','module changed; endmodule')
    assert asap7_offline_reference(p,m,v) is None


def test_no_advice_to_lower_values_already_at_floor():
    m=task()
    m['allowlist'].update(CORE_UTILIZATION=dict(type='number',min=5,max=90),
                          TNS_END_PERCENT=dict(type='number',min=10,max=100))
    state=dict(status='MEASURED_NATIVE_FAILURE',stage='cts',error='DPL-0036',
               cts_legalization='after_timing_repair',cts_repair_inserted_buffers=2,
               cts_repair_tns_pct=10,utilization_pct='5')
    assert physical_reference(state,m)['options']==[]
    state.update(cts_repair_tns_pct=100,utilization_pct='80')
    assert {x['key'] for x in physical_reference(state,m)['options']}=={'CORE_UTILIZATION','TNS_END_PERCENT'}


GPL_STOP = """global_placement -density 0.9 -timing_driven
[INFO GPL-0035] Pin density area adjust: 4.696 um^2
[INFO GPL-0016] Core area: 46.291 um^2
[INFO GPL-0014] Region name: top-level.
[INFO GPL-0015] Region area: 46.291 um^2
[INFO GPL-0017] Fixed instances area: 1.458 um^2
[INFO GPL-0018] Movable instances area: 45.797 um^2
[INFO GPL-0019] Utilization: 102.149 %
[INFO GPL-0020] Standard cells area: 45.797 um^2
[INFO GPL-0021] Large instances area: 0.000 um^2
[ERROR GPL-0301] Utilization 102.149 % exceeds 100%.
ERROR: Stage 'place' failed (exit code 2)
"""


def test_gpl_infeasibility_requires_consistent_active_placement():
    from tehm.adapters.r2g_evidence import native_failure_matches
    assert native_failure_matches('place','GPL-0301',GPL_STOP)
    assert not native_failure_matches('cts','GPL-0301',GPL_STOP)
    for bad in [GPL_STOP.replace('102.149','99.7'),GPL_STOP.replace('102.149','120.1',1),
                GPL_STOP.replace('45.797','7.000'), GPL_STOP.replace('global_placement','unrelated'),
                GPL_STOP.replace('[ERROR','global_placement -density 0.85\n[ERROR'),
                GPL_STOP.replace('top-level.', 'partition.'),
                GPL_STOP.replace('Region area: 46.291','Region area: 44.000'),
                GPL_STOP+'Killed\n', GPL_STOP*2]:
        assert not native_failure_matches('place','GPL-0301',bad)


def test_gpl_reference_requires_editable_util_and_measured_excess():
    state=dict(stage='place',error='GPL-0301',status='MEASURED_NATIVE_FAILURE',utilization_pct='80',
               **feedback.placement_routing_metrics(GPL_STOP,'GPL-0301'))
    assert state['placement_overflow']['utilization_pct']==102.149
    man=task()
    man['allowlist']['CORE_UTILIZATION']=dict(type='number',min=5,max=90)
    note=physical_reference(state,man)
    assert note['authority']=='optional_reference'
    assert note['options']==[dict(key='CORE_UTILIZATION',direction='decrease',rerun_from='floorplan')]
    for bad in [dict(fixed_floorplan=True),dict(utilization_pct='5'),dict(placement_overflow={})]:
        assert physical_reference({**state,**bad},man) is None
