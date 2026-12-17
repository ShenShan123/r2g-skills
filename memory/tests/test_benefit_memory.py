"""Counterexample adapter tests; synthetic gains are not physical evidence."""
import json
from pathlib import Path
from types import SimpleNamespace
import pytest

import benefit_memory as B
from conditional_selector import action_key,Selection
from tehm.retrieval.adaptive_route import Metric,VERSION


class Gateway:
    def __init__(self,choice='NO_MEMORY',remaining=3):self.choice=choice;self.n=remaining;self.calls=[]
    def remaining(self):return self.n
    def call(self,messages,prefix,**kwargs):
        assert self.n>0;self.n-=1;self.calls.append((messages,kwargs))
        return json.dumps({'choice':self.choice}),{'prompt_tokens':100,'completion_tokens':5}


class Native:
    def __init__(self,p,actions,failures=('floorplan:PDN-0185',),recent_failures=0,decision_model=None):
        self.actions=actions;self.events=[];self.current_state='bound';self.selection=None;self.forced=None
        (p/'constraints').mkdir();(p/'constraints/config.mk').write_text('export CORE_UTILIZATION = 20\n')
        registration = {'adaptive_route_policy': VERSION}
        if decision_model is not None:
            registration['adaptive_route_decision_model'] = decision_model
        (p/'registration.json').write_text(json.dumps(registration))
        if recent_failures:
            (p/'reports').mkdir()
            rows=[]
            for i in range(recent_failures):
                rows.append({'type':'memory_candidate','execution':{'status':'FAILED_NATIVE',
                    'flow_launched':True,'rolled_back':True,'journal_ref':{'action_id':f'test:{i}'},
                    'verdict':{'native_failure_receipt':{'schema':'agent-native-infeasibility-v1',
                        'proof':{'status':'KNOWN_INCOMPLETE'},'accounting':{'passed':True},
                        'flow_outcome':{'rc':2,'timeout':False,'budget_stop':False}}}}})
            (p/'reports/resource_ledger.jsonl').write_text(''.join(json.dumps(x)+'\n' for x in rows))
        self.base=SimpleNamespace(project=p,root=p,env={},native_failures=recent_failures,
            current_situation=lambda:{'check':'orfs_stage','error_code':'PDN-0185'})
        self.last_plan={'tehm_v2':{'state':{'failures':list(failures),'signature':'floorplan:PDN-0185'}}}
        self.cached={'proofs':{a['id']:{'source_groups':['synthetic_A','synthetic_B']} for a in actions}}
    def state_key(self):return self.current_state
    def eligible_menu(self):return self.actions
    def validate(self,a,state):return self.current_state==state and a in self.actions
    def event(self,kind,data):self.events.append((kind,data))
    def native_action(self):
        if self.selection and self.selection.mode=='LOCAL':
            assert self.validate(self.selection.action,self.current_state)
            return self.selection.action
        if self.selection and self.selection.mode in ('REFERENCE', 'NO_MEMORY'):
            return None
        return None if not self.actions else self.actions[0]


def make(tmp_path,monkeypatch,actions=None,decision_model=True,**kwargs):
    actions=actions if actions is not None else [
        {'id':'a','config_edits':{'CORE_UTILIZATION':'17'},'rerun_from':'floorplan','recheck':'route'},
        {'id':'b','config_edits':{'CORE_UTILIZATION':'14'},'rerun_from':'floorplan','recheck':'route'}]
    native=Native(tmp_path,actions,decision_model=decision_model,**kwargs)
    monkeypatch.setattr(B,'load_geometry',lambda *args:{'status':'BOUND','width_um':27.17,
        'strap_width_um':28.5,'offset_um':2,'utilization':20})
    return native,B.BenefitAwareMemory(native)


def metric(value,unit='fraction'):
    return Metric(value,value,unit,'synthetic_matched_context',('test_only',),True,'whole_task')


def test_real_style_simple_same_family_uses_cheap_order_and_retains_all(tmp_path,monkeypatch):
    n,r=make(tmp_path,monkeypatch,decision_model=False);g=Gateway();r.prepare_choice(g)
    assert g.calls==[] and r.native_action()['id']=='b'
    event=next(x for kind,x in n.events if kind=='benefit_protected_route')
    assert set(event['plan']['frontier_ids'])=={'a','b'} and event['qualified_candidates_retained']==2
    assert set(event['plan']['unknown_gain_ids'])=={'a','b'}


@pytest.mark.parametrize('setting', [None, False])
def test_unresolved_selection_uses_repair_without_a_decision_call(tmp_path, monkeypatch, setting):
    native, memory = make(tmp_path, monkeypatch, recent_failures=1, decision_model=setting)
    gateway = Gateway()
    memory.prepare_choice(gateway)
    assert gateway.remaining() == 3 and not gateway.calls
    assert native.selection == Selection('REFERENCE', 'decision_model_disabled')
    assert memory.native_action() is None


def test_high_gain_candidate_is_in_model_menu_even_if_cheap_score_is_lower(tmp_path,monkeypatch):
    n,r=make(tmp_path,monkeypatch)
    def profiles(a,state):
        high=a['id']=='a'
        return {'gain':metric(.9 if high else .2),
                'costs':{k:metric(4 if high else 1,k) for k in ['online_tokens','flows','wall_s','area_growth']}}
    r.profile_provider=profiles;g=Gateway('LOCAL:'+action_key(n.actions[0]));r.prepare_choice(g)
    assert len(g.calls)==1 and r.native_action()['id']=='a'
    state=json.loads(g.calls[0][0][1]['content'])
    assert len([x for x in state['options'] if x.startswith('LOCAL:')])==2
    assert 'a' in state['observation']['protected_ids']


def test_hard_single_candidate_can_choose_no_memory_before_trial(tmp_path,monkeypatch):
    actions=[{'id':'only','config_edits':{'CORE_UTILIZATION':'14'},'rerun_from':'floorplan','recheck':'route'}]
    n,r=make(tmp_path,monkeypatch,actions,recent_failures=1);g=Gateway();r.prepare_choice(g)
    assert len(g.calls)==1 and n.selection.mode=='NO_MEMORY'
    assert set(json.loads(g.calls[0][0][1]['content'])['options'])=={'NO_MEMORY','LOCAL:'+action_key(actions[0])}


def test_no_qualified_memory_never_adds_a_judge_call_for_hard_task(tmp_path,monkeypatch):
    n,r=make(tmp_path,monkeypatch,[],failures=('setup','drv'),recent_failures=3)
    g=Gateway();r.prepare_choice(g);assert g.calls==[] and n.selection is None


def test_state_change_requires_replan_even_after_cheap_choice(tmp_path,monkeypatch):
    n,r=make(tmp_path,monkeypatch);r.prepare_choice(Gateway());n.current_state='changed'
    with pytest.raises(Exception,match='Replan'):r.native_action()


def test_registration_is_explicit(tmp_path,monkeypatch):
    n,r=make(tmp_path,monkeypatch);(tmp_path/'registration.json').write_text('{}')
    with pytest.raises(Exception,match='registration'):B.BenefitAwareMemory(n)


def test_short_menu_omits_verbose_metadata_but_preserves_selected_full_action(tmp_path,monkeypatch):
    n,r=make(tmp_path,monkeypatch,recent_failures=1)
    n.actions[0]['large_unrelated_metadata']='not-for-prompt'*1000
    g=Gateway('LOCAL:'+action_key(n.actions[0]));r.prepare_choice(g)
    assert 'not-for-prompt' not in str(g.calls[0][0])
    assert r.native_action()==n.actions[0] and 'large_unrelated_metadata' in r.native_action()


def test_last_call_kept_for_solver(tmp_path,monkeypatch):
    n,r=make(tmp_path,monkeypatch,recent_failures=1);g=Gateway(remaining=1);r.prepare_choice(g)
    assert g.calls==[] and n.selection is None


def test_policy_failure_counter_or_technical_stop_is_not_measured_difficulty(tmp_path,monkeypatch):
    n,r=make(tmp_path,monkeypatch);n.base.native_failures=99
    (tmp_path/'reports').mkdir()
    (tmp_path/'reports/resource_ledger.jsonl').write_text(json.dumps({'type':'memory_candidate',
        'execution':{'status':'UNVERIFIED','flow_launched':True,'rolled_back':True,
        'journal_ref':{'action_id':'technical'},'verdict':{'acceptance':{'unknown':['LVS']}}}})+'\n')
    g=Gateway();r.prepare_choice(g);assert g.calls==[] and n.selection.mode=='LOCAL'


def test_bad_reply_never_invents_a_candidate_or_retries(tmp_path,monkeypatch):
    n,r=make(tmp_path,monkeypatch,recent_failures=1)
    g=Gateway('LOCAL:invented');r.prepare_choice(g)
    assert n.selection.mode=='BASE' and len(g.calls)==1
    r.prepare_choice(g);assert len(g.calls)==1


def test_unknown_request_stays_technical_and_never_retries(tmp_path,monkeypatch):
    n,r=make(tmp_path,monkeypatch,recent_failures=1)
    class Unknown(Gateway):
        def call(self,*args,**kwargs):super().call(*args,**kwargs);raise RuntimeError('UNKNOWN usage')
    g=Unknown()
    with pytest.raises(RuntimeError,match='UNKNOWN'):r.prepare_choice(g)
    r.prepare_choice(g);assert len(g.calls)==1


def test_real_gateway_counts_analysis_and_solving_in_same_three_calls(tmp_path,monkeypatch):
    from t2_agent_dispatch import OnlineGateway,OnlineAllowanceSpent
    n,r=make(tmp_path,monkeypatch,recent_failures=1)
    budget=tmp_path/'budget.json';budget.write_text(json.dumps({'policy':'online_requests_only_v1','caps':{'llm_requests':3},'reserve':{}}))
    monkeypatch.setenv('R2G_BUDGET_FILE',str(budget));monkeypatch.setenv('R2G_REQUIRE_LLM_BUDGET','1')
    calls=[]
    def ledger(p,command,*args):return (0,json.dumps({'llm_requests':3-len(calls)})) if command=='remaining' else (0,'{}')
    def provider(*a,**kw):calls.append(kw);return '{"choice":"NO_MEMORY"}',{'prompt_tokens':100,'completion_tokens':5}
    g=OnlineGateway(SimpleNamespace(_ledger=ledger,llm_call=provider),tmp_path,'NO_REAL_PROVIDER')
    r.prepare_choice(g)
    for i in range(2):g.call([],tmp_path/f'repair{i}',purpose='repair',candidate_generating=True)
    with pytest.raises(OnlineAllowanceSpent):g.call([],tmp_path/'fourth',purpose='repair',candidate_generating=True)
    assert len(calls)==3 and r.repair_request_limit is None


def test_actual_host_accepts_opt_in_adapter_and_all_three_solver_calls(tmp_path,monkeypatch):
    import t2_agent_runtime as R
    n,r=make(tmp_path,monkeypatch,actions=[])
    (tmp_path/'manifest.json').write_text('{}')
    H=SimpleNamespace(CFG={'platform':'nangate45'},executable_knobs=lambda m:[],observation=lambda p:{})
    card='{"reference":"bounded relevant advice"}'
    n.agent_context=lambda *args:card;n.consume=lambda *args:None;n.observe_decision=lambda *args:None
    g=Gateway();monkeypatch.setattr(R.D,'OnlineGateway',lambda *args:g)
    monkeypatch.setattr(R.T,'recover_execution',lambda *args:None)
    monkeypatch.setattr(R.T,'event',lambda *args:None)
    monkeypatch.setattr(R.T,'public_task_contract',lambda *args:{})
    monkeypatch.setattr(R.F,'feedback',lambda *args:(None,{}))
    monkeypatch.setattr(R.F,'history_row',lambda *args:{})
    monkeypatch.setattr(R,'PublicTools',lambda *args:SimpleNamespace(discover=lambda:[]))
    result=R.run(H,tmp_path,'TM0',{'R2G_TASK_MANIFEST':str(tmp_path/'manifest.json')},
                 'NO_PROVIDER',{'accepted':False},lambda *args:None,memory=r)
    assert result['stop_reason']=='online_allowance_spent' and len(g.calls)==3
    assert all(card in str(call[0]) for call in g.calls)
