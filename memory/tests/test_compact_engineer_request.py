"""Offline payload, conditional authorization, and consumption checks."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
import compact_engineer_request as compact
import t2_agent_runtime as runtime
from engineering_pack import area_view
from portfolio_card import PortfolioCard
from t2_agent_dispatch import IntegrityStop


def evidence():
    metrics = {k: dict(ref=100, cap=.55, final=125, relative_change=.25)
               for k in ('stdcell', 'core', 'die')}
    areas = {k: dict(ref_stage='initial_2_1_floorplan',**v) for k,v in metrics.items()}
    return dict(
        available_repair_actions=[dict(source='public_r2g',tool_id='public@1')],
        task_quality_feedback=dict(status='PASS',reason=None,violations=[],unverified_area=[],area=metrics),
        task_contract=dict(allowlist={'ABC_AREA': {'type':'enum','values':['0','1']}},
                           immutable_knobs=['DESIGN_NAME'],
                           area={k: dict(ref=100,max_rel_increase=.55) for k in metrics}),
        area_budget=area_view(areas),current_signoff={'failed_checks':['A6_setup']},
        last_execution_transition={'rolled_back':True, 'setup_trajectory_ns':{'trial':-2,'before':-1}})


def parse(sent):
    return json.loads(sent[-1]['content'].removeprefix('Current evidence:\n').split('\nSelected historical memory:\n')[0])


def test_compact_never_edits_inputs_or_contract():
    o=evidence()
    original=deepcopy(o)
    sent=compact.messages('sky130hd',o,[],'reference')
    assert o==original
    expected=deepcopy(original)
    del expected['task_quality_feedback']['area']
    assert parse(sent)==expected
    assert sent[-1]['content'].endswith('\nSelected historical memory:\nreference')
    system=sent[0]['content']
    for token in ['THREE total','repair','catalogue','tool_id','stop','immutable_knobs','RTL, SDC or clock']:
        assert token in system


@pytest.mark.parametrize('fault',['cap','area','unknown','missing','violations','rounded'])
def test_inconsistent_or_unverified_areas_stay(fault):
    o=evidence()
    feedback=o['task_quality_feedback']
    if fault=='cap': o['task_contract']['area']['die']['max_rel_increase']=.15
    if fault=='area': o['area_budget']['core']['active_um2']=124
    if fault=='unknown': feedback['unverified_area']=['stdcell']
    if fault=='missing': del o['area_budget']
    if fault=='violations': feedback['violations']=[{'kind':'area_cap_exceeded'}]
    if fault=='rounded': feedback['area']['die']['final']=125.0001
    assert parse(compact.messages('sky130hd',o,[],''))==o


@pytest.mark.parametrize('case',['duplicate','different','decline','consent','bad','rejected','stage','rollback'])
def test_drop_only_redundant_plain_repair(case):
    args=dict(set={'ABC_AREA':'0'},unset=[],rerun_from='synth',rationale='a test')
    x=dict(flow_launched=True,rolled_back=True,status='FAILED',step_assessment={'effect':'mixed_setup'},
           edit=dict(args['set']),unset=[],rerun_from='synth',rollback={'reason':'area'})
    if case=='different': x['edit']['ABC_AREA']='1'
    if case=='decline': args['decline_tool_id']='a@b'
    if case=='consent': args['local_trials']=2
    if case=='rejected': x['flow_launched']=False
    if case=='stage': x['rerun_from']='place'
    if case=='rollback': x.pop('rollback')
    request=json.dumps(dict(operation='repair',arguments=args)) if case!='bad' else '{'
    t=[dict(role='assistant',content=request),dict(role='user',content=json.dumps({'sequence':1,'execution':x}))]
    original=deepcopy(t)
    sent=compact.messages('sky130hd',evidence(),t,'')
    assert sent[1:-1]==(original[1:] if case=='duplicate' else original)
    assert original==t


def test_signature_matches_written_body_and_detects_tampering(tmp_path):
    card=dict(source='engineer_experience',tool_id='engineer-reference@abc',set={'ABC_AREA':'0'})
    obs=evidence()
    obs['available_repair_actions'].append(card)
    m=PortfolioCard.__new__(PortfolioCard)
    m.base=SimpleNamespace(project=tmp_path)
    m.offers={card['tool_id']:{}}
    m.request_receipt={'context_sha256':sha256(json.dumps([card],sort_keys=True,separators=(',',':')).encode()).hexdigest()}
    events=[]
    m.event=lambda k,v: events.append((k,v))
    sent=compact.messages('sky130hd',obs,[],'')
    path=tmp_path/'payload.try0.request.json'
    path.write_text(json.dumps({'messages':sent}))
    m.consume(sent,tmp_path/'payload')
    assert events[-1][1]['serialized_request_present']
    card['set']['ABC_AREA']='1'
    with pytest.raises(IntegrityStop):
        m.consume(compact.messages('sky130hd',obs,[],''),tmp_path/'payload')
    path.write_text(json.dumps({'messages':sent[:-1]}))
    with pytest.raises(ValueError):
        m.consume(sent,tmp_path/'payload')


def test_only_compact_a_measured_native_failure():
    args=dict(set={'CORE_UTILIZATION':'70'},unset=[],rerun_from='floorplan')
    request=dict(role='assistant',content=json.dumps(dict(operation='repair',arguments=args)))
    outcome=dict(stage='route',error='GRT-0116',total_overflow=178)
    result=dict(status='FAILED_NATIVE',flow_launched=True,rolled_back=True,rerun_from='floorplan',
        edit=args['set'],unset=[],step_assessment={'effect':'unknown'},
        rollback={'reason':'FAILED_NATIVE','flow_rc':2},attempt_result_before_rollback=outcome)
    def feedback(**changes):
        return dict(role='user',content=json.dumps(dict(execution={**result,**changes})))
    assert compact._duplicate_request(request,feedback())
    for bad in [dict(rolled_back=False),dict(status='UNVERIFIED'),dict(rollback={'reason':'UNKNOWN'}),
                dict(edit={'CORE_UTILIZATION':'60'}),dict(attempt_result_before_rollback={}),
                dict(attempt_result_before_rollback={**outcome,'total_overflow':None})]:
        assert not compact._duplicate_request(request,feedback(**bad))
    duplicate=request['content'].replace('"70"', '"60", "CORE_UTILIZATION":"70"')
    assert not compact._duplicate_request(dict(request,content=duplicate),feedback())


def test_paired_nb_uses_identical_compact_contract_without_delegation(tmp_path,monkeypatch):
    from test_t2_agent_runtime import fake_runtime
    host,env,sent,_=fake_runtime(tmp_path,monkeypatch,[
        json.dumps(dict(operation='stop',arguments=dict(reason='test')))])
    env['R2G_PAIRED_PROMPT']='compact-contract-v1'
    monkeypatch.setattr(runtime.T,'public_task_contract',lambda *a:evidence()['task_contract'])
    runtime.run(host,tmp_path,'NB',env,'unused',dict(accepted=False),None)
    assert sent[0][0]['content']==compact.instructions(host.CFG['platform'])
    assert parse(sent[0])['task_contract']==evidence()['task_contract']


@pytest.mark.parametrize('version',['portfolio-v5','portfolio-v6','portfolio-v7','portfolio-v8','portfolio-v9','portfolio-v10','portfolio-v11','portfolio-v12','portfolio-v13','portfolio-v14'])
def test_runtime_opt_in_preserves_delegation_instructions(tmp_path,monkeypatch,version):
    manifest=tmp_path/'manifest.json'
    manifest.write_text('{}')
    sent=[]
    class Gateway:
        def __init__(self,*a): pass
        def remaining(self): return 3
        def call(self,messages,*args,**kwargs):
            sent.append(messages)
            return json.dumps(dict(operation='stop',arguments=dict(reason='test'))),{}
    monkeypatch.setattr(runtime.D,'OnlineGateway',Gateway)
    monkeypatch.setattr(runtime.T,'recover_execution',lambda *a:None)
    monkeypatch.setattr(runtime.T,'public_task_contract',lambda *a:evidence()['task_contract'])
    monkeypatch.setattr(runtime.T,'event',lambda *a:None)
    monkeypatch.setattr(runtime,'PublicTools',lambda *a:SimpleNamespace(discover=lambda:[]))
    monkeypatch.setattr(runtime.F,'feedback',lambda *a:(None,None))
    host=SimpleNamespace(CFG={'platform':'sky130hd'},observation=lambda p:{},
                         executable_knobs=lambda m:['ABC_AREA'])
    receipt=[]
    memory=SimpleNamespace(portfolio_policy=version,parameterized_reference=True,offer={'a':1},
                           engineering_delegation=SimpleNamespace(pending=0,left=7),
                           focus=lambda d:None,consume=lambda msgs,p:receipt.append(msgs),
                           agent_context=lambda o,g:'')
    runtime.run(host,tmp_path,'TM0',{'R2G_TASK_MANIFEST':str(manifest)},'unused',{'accepted':False},None,memory)
    assert sent==receipt and len(sent)==1
    prompt=sent[0][0]['content']
    assert ('Allowed edit knobs: ABC_AREA.' in prompt)==(version=='portfolio-v5')
    assert 'local_trials' in prompt and '0..7' in prompt and 'overrides' in prompt
    assert (compact.delegation_help(7) in prompt)==(version=='portfolio-v14')
    expected=evidence()['task_contract']
    if version=='portfolio-v14':
        expected['allowlist']['ABC_AREA']={'enum':['0','1']}
    assert parse(sent[0])['task_contract']==expected
