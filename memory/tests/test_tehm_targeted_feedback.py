import copy,hashlib,json,sys
from pathlib import Path
from types import SimpleNamespace
import pytest
sys.path[:0]=[str(Path(__file__).parents[1]/'scripts'),str(Path(__file__).parents[1])]
from test_tehm_flexible_memory import case,select
from t2_tehm_scoped_view import load_settings,digest
from t2_tehm_targeted_view import render
import t2_attempt_feedback as F


def test_native_congestion_feedback_binds_final_table_and_largest_layer():
    log = '''
[WARNING GPL-0302] Target density 0.6000 is too low for the available free area.
Automatically adjusting to uniform density 0.8800.
[INFO GRT-0096] Final congestion report:
Layer Resource Demand Usage (%) Max H / Max V / Total Congestion
met1 100 90 90.00% 3 / 1 / 5
met2 120 121 100.83% 6 / 10 / 12
Total 220 211 95.91% 9 / 11 / 17
[ERROR GRT-0116] Global routing finished with congestion.
'''
    metrics = F.placement_routing_metrics(log,'GRT-0116')
    assert metrics['last_density_adjustment'] == {'requested':.60,'uniform_lower_bound':.88}
    assert metrics['routing_congestion'] == dict(capacity=220,demand=211,total_overflow=17,
                                                 largest_layer_overflow={'met2':12,'met1':5})
    bad = log.replace('9 / 11 / 17','9 / 11 / 47')
    assert 'routing_congestion' not in F.placement_routing_metrics(bad,'GRT-0116')
    assert 'routing_congestion' not in F.placement_routing_metrics(log,'DPL-0036')


def test_native_cts_skill_distinguishes_legalization_phases():
    from engineer_options import physical_reference
    start = 'clock_tree_synthesis -sink_clustering_enable\ndetailed_placement\n'
    error = '[ERROR DPL-0036] Detailed placement failed inside DPL.\n'
    post_repair = ('repair_timing -repair_tns 100\n[INFO RSZ-0040] Inserted 82 buffers.\n'
                   'detailed_placement\n')
    manifest = dict(platform='sky130hd',allowlist={k:{} for k in
                    ('CORE_UTILIZATION','TNS_END_PERCENT','SKIP_CTS_REPAIR_TIMING')})
    current = dict(status='MEASURED_NATIVE_FAILURE',stage='cts',error='DPL-0036',utilization_pct='80')
    first = physical_reference({**current,**F.cts_legalization_metrics(start+error)},manifest)
    assert first['id']=='cts_clock_tree_legalization'
    assert [x['key'] for x in first['options']]==['CORE_UTILIZATION']
    facts = F.cts_legalization_metrics(start+post_repair+error)
    assert facts==dict(cts_legalization='after_timing_repair',cts_repair_tns_pct=100,
                       cts_repair_inserted_buffers=82)
    second = physical_reference({**current,**facts},manifest)
    assert second['id']=='cts_post_repair_legalization'
    assert second['options'][0]==dict(key='TNS_END_PERCENT',direction='decrease',rerun_from='floorplan')
    assert 'SKIP_CTS_REPAIR_TIMING' not in str(second)
    assert physical_reference(current,manifest) is None
    assert physical_reference({**current,**facts,'stage':'place'},manifest) is None


def test_native_route_skill_omits_matched_no_ops_and_unavailable_knobs():
    from engineer_options import physical_reference
    manifest = dict(platform='sky130hd',allowlist={k:{} for k in
        ('CORE_UTILIZATION','PLACE_DENSITY','GPL_ROUTABILITY_DRIVEN','ROUTING_LAYER_ADJUSTMENT')})
    current = dict(status='MEASURED_NATIVE_FAILURE',stage='route',error='GRT-0116',
                   routing_congestion={'total_overflow':27},utilization_pct='80',
                   last_density_adjustment={'requested':.6,'uniform_lower_bound':.88},
                   routability_driven=True,routing_hook_sourced='fastroute.tcl')
    reference = physical_reference(current,manifest)
    assert reference['id']=='routing_overflow_guided' and reference['authority']=='optional_reference'
    assert [x['key'] for x in reference['options']]==['CORE_UTILIZATION']
    assert 'FastRoute hook' in reference['guidance']
    fixed = dict(current,fixed_floorplan=True)
    assert physical_reference(fixed,manifest)['options']==[]
    assert physical_reference(dict(current,routing_congestion=None),manifest) is None

def test_inapplicable_reference_removes_donor_values_and_success_endorsements():
    a=case();cards=select(a);original=copy.deepcopy(cards);tok,budget=load_settings()
    g={'status':'ESTIMATED_INSUFFICIENT','current_width_um':17.48,'minimum_strap_width_um':28.5}
    text,ids,receipt=render(cards,a['situation'],tok,budget,geometry_by_card={digest(cards[0]):g})
    body=json.loads(text)
    assert body['kind']=='current_applicability_caution'
    for field in ['observed_action','observed_before','family_outcomes','positive_family_sources','current_values']:
        assert field not in body
    assert 'CORE_UTILIZATION' not in text and 'not proof' in text
    assert body['current_dimensions_um']=={'current_width_um':17.48,'minimum_strap_width_um':28.5}
    assert tok.count(text)<=512 and ids==[cards[0]['family_id']]
    assert receipt['audit_card']==original[0] and cards==original

@pytest.mark.parametrize('status',['UNKNOWN','ESTIMATED_POSSIBLE'])
def test_other_estimates_do_not_erase_observations_or_promote_authority(status):
    a=case();cards=select(a);tok,budget=load_settings()
    text,_,_=render(cards,a['situation'],tok,budget,geometry_by_card={digest(cards[0]):{'status':status}})
    assert json.loads(text)['observed_action']==cards[0]['examples'][0]['after']
    assert json.loads(text)['authority']=='reference_only; target_success UNKNOWN'

def test_geometry_never_applies_to_unrelated_card_and_no_card_means_no_injection():
    a=case();cards=select(a);tok,budget=load_settings()
    text,_,_=render(cards,a['situation'],tok,budget,geometry_by_card={'unrelated':{'status':'ESTIMATED_INSUFFICIENT'}})
    assert 'observed_action' in json.loads(text)
    assert render([],a['situation'],tok,budget)[0]==''

def evidence(tmp_path,*,width='19.00',util='17',action='agent#1'):
    p=tmp_path/'project';r=p/'backend/RUN_attempt';r.mkdir(parents=True)
    (p/'manifest.json').write_text('{}');manifest=hashlib.sha256(b'{}').hexdigest()
    flow=f'[ERROR PDN-0185] Insufficient width ({width} um) for total strap width 28.5 um and offset 2 um\n'
    stages=json.dumps({'stage':'floorplan','status':2})+'\n'
    (r/'flow.log').write_text(flow);(r/'stage_log.jsonl').write_text(stages)
    (r/'r2g_action.json').write_text(json.dumps({'action_id':action}))
    (r/'effective-config.json').write_text(json.dumps({'status':'PASS','errors':[],
        'run_dir':str(r),'project_config_sha256':'attempt_config','manifest_sha256':manifest,
        'effective':{'CORE_UTILIZATION':{'value':util}}}))
    proof={'status':'KNOWN_INCOMPLETE','run_dir':str(r),'error_code':'PDN-0185','failed_stage':'floorplan',
        'flow_log_sha256':hashlib.sha256(flow.encode()).hexdigest(),
        'stage_log_sha256':hashlib.sha256(stages.encode()).hexdigest(),
        'config_sha256':'attempt_config','manifest_sha256':manifest}
    return p,r,proof

@pytest.mark.parametrize('fault',['none','missing','log_changed','wrong_config','wrong_stage','duplicate_width'])
def test_bound_measurements_fail_closed_on_stale_or_ambiguous_evidence(tmp_path,fault):
    p,r,proof=evidence(tmp_path)
    if fault=='missing':(r/'flow.log').unlink()
    if fault=='log_changed':(r/'flow.log').write_text('changed')
    if fault=='wrong_config':
        f=r/'effective-config.json';c=json.loads(f.read_text());c['project_config_sha256']='another';f.write_text(json.dumps(c))
    if fault=='wrong_stage':proof['failed_stage']='route'
    if fault=='duplicate_width':
        f=r/'flow.log';f.write_text(f.read_text()+f.read_text().replace('19.00','25.00'))
        proof['flow_log_sha256']=hashlib.sha256(f.read_bytes()).hexdigest()
    observed,_=F.read_bound_failure(p,proof)
    if fault=='none':assert observed['dimensions_um']['width']==19.0 and observed['utilization_pct']=='17'
    elif fault=='duplicate_width':assert 'dimensions_um' not in observed
    else:assert observed['status']=='UNKNOWN'

@pytest.mark.parametrize('owner',['correct','wrong','duplicate'])
def test_attempt_requires_its_own_unique_action_owner(tmp_path,monkeypatch,owner):
    p,r,proof=evidence(tmp_path)
    monkeypatch.setattr(F.T,'partial_execution_proof',lambda *a,**kw:proof)
    if owner=='duplicate':
        r2=p/'backend/RUN_other';r2.mkdir();(r2/'r2g_action.json').write_text(json.dumps({'action_id':'agent#1'}))
    row={};F.record_attempt(p,{},row,action_id='agent#2' if owner=='wrong' else 'agent#1')
    assert row['attempt_observation']['status']==('MEASURED_NATIVE_FAILURE' if owner=='correct' else 'UNKNOWN')

def test_attempt_snapshot_is_not_replaced_with_current_restoration(tmp_path,monkeypatch):
    p,r,proof=evidence(tmp_path)
    monkeypatch.setattr(F.T,'partial_execution_proof',lambda *a,**kw:proof)
    row={'flow_launched':True,'rolled_back':True};F.record_attempt(p,{},row,action_id='agent#1')
    original=copy.deepcopy(row)
    monkeypatch.setattr(F,'capture',lambda *a:({'status':'MEASURED_NATIVE_FAILURE','run':'RUN_recovery',
        'dimensions_um':{'width':17.48},'utilization_pct':'20'},{'proof':'recovery'}))
    public,audit=F.feedback(p,{},[{'sequence':1,'execution':row}])
    assert public['attempt_result_before_rollback']['dimensions_um']['width']==19.0
    assert public['current_state_after_recovery']['dimensions_um']['width']==17.48
    assert public['rolled_back'] is True and row==original
    model_row=F.history_row({'execution':row})
    assert 'attempt_evidence' not in model_row['execution'] and 'attempt_observation' not in model_row['execution']

def test_actual_executor_captures_before_restore(tmp_path,monkeypatch):
    import t2_agent_runtime as R
    p=tmp_path; (p/'constraints').mkdir();cfg=p/'constraints/config.mk';cfg.write_text('export CORE_UTILIZATION = 20\n')
    monkeypatch.setitem(sys.modules,'result_vector',SimpleNamespace(capture=lambda p:{},compare=lambda *a:{'unknowns':[],'regressions':[]}))
    monkeypatch.setattr(R.T,'snapshot_state',lambda *a,**kw:tmp_path/'snapshot')
    monkeypatch.setattr(R.J,'begin',lambda *a:{'action_id':'agent#1'})
    monkeypatch.setattr(R.J,'finish',lambda *a:None)
    monkeypatch.setattr(R.T,'candidate_execution_identity',lambda *a:None)
    monkeypatch.setattr(R.T,'restore',lambda *a,**kw:cfg.write_text('export CORE_UTILIZATION = 20\n'))
    monkeypatch.setattr(R.E,'check_config',lambda *a,**kw:{'ok':True})
    monkeypatch.setattr(R.AV,'attach_failure',lambda p,e,v:{**v,'native_failure_receipt':{'bound':True}})
    def record(p,env,row,**kw):
        row['attempt_observation']={'util':R.E.effective_config(cfg.read_text())['CORE_UTILIZATION'],'width':19.0}
    monkeypatch.setattr(R.F,'record_attempt',record)
    def apply(*a,**kw):cfg.write_text('export CORE_UTILIZATION = 17\n');return 'floorplan',{}
    h=SimpleNamespace(SKILL=p,FLOW=p,CFG={'platform':'nangate45'},_task_failure=lambda p:('orfs_stage','PDN-0185',1),
        apply_llm=apply,run=lambda cmd,*a:2 if 'run_orfs.sh' in str(cmd[1]) else 0,
        final_verdict=lambda *a:{'accepted':False,'acceptance':{},'envelope':{'status':'PASS'}})
    row=R.execute_candidate(h,p,{}, {},'{}',{},1,{})
    assert row['rolled_back'] and row['attempt_observation']=={'util':'17','width':19.0}
    assert R.E.effective_config(cfg.read_text())['CORE_UTILIZATION']=='20'

@pytest.mark.parametrize('arm',['NB','TM0'])
def test_next_submitted_request_has_paired_task_feedback_for_both_arms(tmp_path,monkeypatch,arm):
    import t2_agent_runtime as R
    from test_t2_agent_runtime import fake_runtime
    repair=json.dumps({'operation':'repair','arguments':{'set':{'CORE_UTILIZATION':'17'},'rerun_from':'floorplan'}})
    h,env,calls,events=fake_runtime(tmp_path,monkeypatch,[repair,json.dumps({'operation':'stop','arguments':{'reason':'done'}})])
    attempt={'status':'MEASURED_NATIVE_FAILURE','run':'RUN_attempt','dimensions_um':{'width':19.0}}
    monkeypatch.setattr(R,'execute_candidate',lambda *a:{'status':'FAILED_NATIVE','flow_launched':True,'rolled_back':True,
        'attempt_observation':attempt,'attempt_evidence':{'private':'audit-only'},'verdict':{'accepted':False}})
    monkeypatch.setattr(F,'capture',lambda *a:({'status':'MEASURED_NATIVE_FAILURE','run':'RUN_restore','dimensions_um':{'width':17.48}},{}))
    memory=SimpleNamespace(agent_context=lambda *a:'') if arm=='TM0' else None
    result=R.run(h,tmp_path,arm,env,'not-a-key',{'accepted':False},lambda p:None,memory=memory)
    assert len(calls)==2 and result['stop_reason']=='agent_stop'
    latest=calls[1][-1]['content'];data=json.loads(latest.split('Current evidence:\n',1)[1])
    transition=data['last_execution_transition']
    assert transition['attempt_result_before_rollback']['dimensions_um']['width']==19.0
    assert transition['current_state_after_recovery']['dimensions_um']['width']==17.48
    assert 'audit-only' not in json.dumps(calls[1])
    assert 'last_execution_transition' not in json.loads(calls[0][-1]['content'].split('Current evidence:\n',1)[1])


def test_later_catalogue_cannot_reuse_an_older_candidate_as_latest_feedback():
    old={'execution':{'flow_launched':True,'attempt_observation':{'status':'MEASURED_NATIVE_FAILURE'}}}
    assert F.feedback(Path('/not-read'),{},[old,{'status':'CATALOGUE_RETURNED'}])==(None,None)


def test_v4_factory_keeps_old_registration_behavior(tmp_path,monkeypatch):
    import t2_agent_memories as M
    from t2_tehm_targeted_memory import TargetedMemory
    from t2_tehm_scoped_memory import ScopedMemory
    calls=[]
    monkeypatch.setattr(TargetedMemory,'__init__',lambda self,*a:calls.append('v4'))
    monkeypatch.setattr(ScopedMemory,'__init__',lambda self,*a:calls.append('v3'))
    (tmp_path/'registration.json').write_text(json.dumps({'tehm_consumer_policy':M.TM0_TARGETED_POLICY}))
    assert isinstance(M.make_memory(None,tmp_path,'TM0',tmp_path,{}),TargetedMemory)
    (tmp_path/'registration.json').write_text(json.dumps({'tehm_consumer_policy':M.TM0_SCOPED_POLICY}))
    assert type(M.make_memory(None,tmp_path,'TM0',tmp_path,{})) is ScopedMemory
    assert calls==['v4','v3']


def test_retained_result_does_not_claim_a_rollback_recovery(monkeypatch):
    monkeypatch.setattr(F,'capture',lambda *a:({'status':'UNKNOWN'},{}))
    public,_=F.feedback(Path('/not-read'),{},[{'execution':{'flow_launched':True,'rolled_back':False,'attempt_observation':{'status':'UNKNOWN'}}}])
    assert public['rolled_back'] is False and 'current_state_after_execution' in public
    assert 'current_state_after_recovery' not in public
