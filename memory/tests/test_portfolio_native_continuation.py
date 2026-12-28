"""Exercise the whole online decision boundary using a local provider double."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
from test_t2_agent_runtime import fake_runtime
from portfolio_card import PortfolioCard
from t2_tehm_flexible_memory import FlexibleMemory
from t2_agent_dispatch import IntegrityStop
import t2_agent_runtime as R
import engineer_options as options


def adapter(h, project, env):
    m = FlexibleMemory.__new__(FlexibleMemory)
    m.H, m.project, m.env = h, project, env
    m.experience_disabled = False
    m.route_state = None
    m.guidance_active = False
    m.current_situation = lambda: {}
    def route(*args):
        m.route_state = {'knowledge_route':'NO_SKILL','no_skill_reason':'NO_MATCH'}
    m.route_knowledge = route
    m.native_action = lambda: pytest.fail('no signed-off setup for local execution')
    m.agent_context = lambda *a: pytest.fail('unexpected second memory channel')
    return PortfolioCard(m, {})


def physical(error='DPL-0036', run='RUN_1'):
    data = dict(status='MEASURED_NATIVE_FAILURE', run=run, error=error, utilization_pct='80')
    if error=='DPL-0036':
        return dict(data, stage='cts', cts_legalization='after_clock_tree')
    return dict(data, stage='route', routing_congestion=dict(total_overflow=7))


def task():
    return dict(platform='sky130hd',allowlist={'CORE_UTILIZATION':dict(min=5,max=90)})


def test_intrinsic_failure_does_not_require_signoff(tmp_path, monkeypatch):
    h,env,_,_=fake_runtime(tmp_path,monkeypatch,[])
    m=adapter(h,tmp_path,env)
    last=dict(execution_recovery='PARTIAL_VERIFIED',partial_execution={},final_layout=False,continuation_only=True)
    m.observe_current(last)
    m.bind_repair_context(None,last)
    assert m.next_option(record=True) is None
    assert m.native_action() is None
    assert not m.menu and 'judged_run' not in last
    with pytest.raises(IntegrityStop):
        m.binding({'id':'unbound'})


@pytest.mark.parametrize('error',['DPL-0036','GRT-0116','GRT-0232'])
def test_recovery_then_second_turn_is_advice_only(tmp_path, monkeypatch, error):
    reply=json.dumps(dict(operation='repair',arguments=dict(set={'CORE_UTILIZATION':'65'},rerun_from='floorplan')))
    stop=json.dumps(dict(operation='stop',arguments=dict(reason='no further candidate')))
    h,env,calls,events=fake_runtime(tmp_path,monkeypatch,[reply,stop])
    (tmp_path/'manifest.json').write_text(json.dumps(task()))
    env['R2G_INCREMENTAL_SIGNOFF']='1'
    proof={'run_dir':str(tmp_path/'backend/RUN_2'),'status':'KNOWN_INCOMPLETE','full_clean':True}
    last=dict(accepted=False,final_layout=False,partial_execution=proof,continuation_only=True,
              execution_recovery='PARTIAL_VERIFIED')
    rec=iter([None,last])
    monkeypatch.setattr(R.T,'recover_execution',lambda *a:next(rec))
    monkeypatch.setattr(R.F,'read_bound_failure',lambda p,b:(physical(error,Path(b['run_dir']).name),{'proof':b}))
    monkeypatch.setattr(R.F,'capture',lambda *a:(physical(error,'RUN_2'),{'proof':proof}))
    monkeypatch.setattr(R.T,'partial_execution_proof',lambda *a,**kw:proof if kw.get('full_clean') else first)
    monkeypatch.setattr(R.T,'public_task_contract',lambda m:m)
    monkeypatch.setattr(R,'execute_candidate',lambda *a,**kw:dict(status='FAILED_NATIVE',
        rolled_back=True,flow_launched=True,flow_rc=2,attempt_observation=physical('GRT-0116','RUN_trial')))
    send=R.D.OnlineGateway.call
    def serialize(self,messages,prefix,**kw):
        Path(str(prefix)+'.try0.request.json').write_text(json.dumps({'messages':messages}))
        return send(self,messages,prefix,**kw)
    monkeypatch.setattr(R.D.OnlineGateway,'call',serialize)
    m=adapter(h,tmp_path,env)
    first=dict(proof,run_dir=str(tmp_path/'backend/RUN_1'),full_clean=False)
    initial=dict(accepted=False,final_layout=False,judged_run='RUN_1',native_failure_receipt={'proof':first})
    result=R.run(h,tmp_path,'TM0',env,'unused',initial,None,m)
    assert result['stop_reason']=='agent_stop' and len(calls)==2
    assert 'judged_run' not in result['last'] and result['last']['accepted'] is False
    for i,messages in enumerate(calls,1):
        data=json.loads(messages[-1]['content'].removeprefix('Current evidence:\n'))
        assert data['task_contract']==task()
        assert data['experience_mode']=='experience_assisted'
        assert 'local_trials' not in messages[0]['content']
        assert data['current_physical_failure']['run']==f'RUN_{i}'
        assert data['engineering_physical_reference']['authority']=='optional_reference'
        assert not data['available_repair_actions']
    def rows(kind):
        return [v for k,v in events if k==kind]
    assert [r['mode'] for r in rows('memory_prompt_mode')]==['experience_assisted']*2
    assert [r['route'] for r in rows('dynamic_route')]==['reference']*2
    assert [r['experience_present'] for r in rows('repair_route') if r['choice']=='online_llm']==[True]*2
    receipts=rows('engineering_skill_consumption')
    assert len(receipts)==2
    assert receipts[-1]['physical_run']=='RUN_2' and receipts[-1]['judged_run'] is None
    assert all(r['context_bytes']>0 and r['serialized_request_present'] for r in receipts)
    turns=rows('experience_omission')
    assert len(turns)==2 and all(t['counts']['reference_shown']==1 and t['counts']['executed']==0 for t in turns)
    assert not rows('engineering_trial_charge')
    changed=json.loads(json.dumps(calls[-1]))
    data['engineering_physical_reference']['id']='other'
    changed[-1]['content']='Current evidence:\n'+json.dumps(data)
    with pytest.raises(IntegrityStop):
        m.consume(changed, tmp_path/'agent-decision-2')


def test_refuse_malformed_incremental_feedback():
    current=physical('GRT-0232')
    for n in (None,0,-1,True,'7'):
        current['routing_congestion']['total_overflow']=n
        assert options.physical_reference(current,task()) is None
    assert options.physical_reference(physical('GRT-0232'),task())['id']=='routing_overflow_guided'


@pytest.mark.parametrize('start,trial,marker', [
    ('DPL-0036','GRT-0116','CTS'),
    ('GRT-0116','GRT-0232','incremental'),
])
def test_only_verified_progress_changes_the_advice(start,trial,marker):
    current=physical(start)
    before=options.physical_reference(current,task())
    attempt=physical(trial,'RUN_failed')
    history=dict(rolled_back=True,attempt_result_before_rollback=attempt,
                 current_state_after_recovery=current,native_trial_verified=True)
    revised=options.physical_reference(current,task(),history)
    assert 'rolled back' in revised['guidance'] and marker in revised['guidance']
    assert {**revised,'guidance':before['guidance']}==before
    for bad in [dict(rolled_back=False), dict(native_trial_verified=False),
                dict(current_state_after_recovery=physical(start,'RUN_stale')),
                dict(attempt_result_before_rollback=physical(trial,current['run'])),
                dict(attempt_result_before_rollback=dict(attempt,status='UNKNOWN')),
                dict(attempt_result_before_rollback=dict(attempt,routing_congestion={'total_overflow':False}))]:
        assert options.physical_reference(current,task(),{**history,**bad})==before


def test_physical_inputs_changed_during_decision(tmp_path,monkeypatch):
    h,env,calls,events=fake_runtime(tmp_path,monkeypatch,[json.dumps(
        dict(operation='repair',arguments=dict(set={'CORE_UTILIZATION':'65'},rerun_from='floorplan')))])
    (tmp_path/'manifest.json').write_text(json.dumps(task()))
    env['R2G_INCREMENTAL_SIGNOFF']='1'
    proof=dict(run_dir=str(tmp_path/'backend/RUN_1'),effective_config_sha256='one')
    live=iter([proof, dict(proof,effective_config_sha256='changed')])
    monkeypatch.setattr(R.T,'partial_execution_proof',lambda *a,**kw:next(live))
    monkeypatch.setattr(R.T,'public_task_contract',lambda m:m)
    monkeypatch.setattr(R.F,'read_bound_failure',lambda p,b:(physical(),{'proof':b}))
    monkeypatch.setattr(R,'execute_candidate',lambda *a,**kw:pytest.fail('stale proposal executed'))
    with pytest.raises(IntegrityStop,match='physical failure evidence changed'):
        R.run(h,tmp_path,'NB',env,'unused',dict(accepted=False,final_layout=False,
              native_failure_receipt={'proof':proof}),None)
    assert len(calls)==1
