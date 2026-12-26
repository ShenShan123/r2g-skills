"""Flexible reference retrieval and scoped withdrawal; no paid calls or EDA."""
import copy
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path[:0] = [str(Path(__file__).parents[1] / 'scripts'), str(Path(__file__).parents[1])]
from test_t2_tehm_three_way import example
from test_repair_turns import ep


def case():
    _, a = example()
    a['manifest'] = {'allowlist': {'CORE_UTILIZATION': {'type': 'number', 'min': 5, 'max': 90}},
                     'immutable': {'knobs': []}}
    a['blocked'] = set()
    return a


def select(a):
    from t2_tehm_flexible_policy import references
    return references(**{k: v for k, v in a.items() if k != 'used'})


def test_no_executable_candidate_still_retrieves_bound_experience():
    a = case(); a['plan']['strategies'] = []
    a['cfg']['CORE_UTILIZATION'] = '27'
    a['situation']['util_band'] = 'different-band'
    cards = select(a)
    assert len(cards) == 1
    assert cards[0]['current_values'] == {'CORE_UTILIZATION': '27'}
    assert cards[0]['examples'][0]['after'] == {'CORE_UTILIZATION': '17'}
    assert cards[0]['execution_authority'] is False
    assert cards[0]['examples'][0]['context_differences']['util_band']
    assert 'formula' in cards[0]['parameter_guidance']


@pytest.mark.parametrize('defect', ['platform', 'signature', 'own_family', 'unknown_binding',
    'no_source', 'unknown_failure', 'immutable', 'not_allowed', 'unknown_only'])
def test_reference_retrieval_does_not_invent_or_launder_evidence(defect):
    a = case()
    if defect == 'platform': a['situation']['platform'] = 'another-platform'
    if defect == 'signature': a['plan']['tehm_v2']['state']['signature'] = 'drc:other'
    if defect == 'own_family': a['exclude_families'] = {'independent-a', 'independent-b'}
    if defect == 'unknown_binding':
        for u in a['units']: u['shared_label']['binding']['pre'] = 'UNKNOWN'
    if defect == 'no_source':
        for u in a['units']: u['source_eligible'] = False
    if defect == 'unknown_failure': a['plan']['tehm_v2']['state']['signature'] = None
    if defect == 'immutable': a['manifest']['immutable']['knobs'] = ['CORE_UTILIZATION']
    if defect == 'not_allowed': a['manifest']['allowlist'] = {}
    if defect == 'unknown_only':
        for u in a['units']: u['shared_label']['outcome_class'] = 'cleared_unconfirmed'
        for e in a['index']['entries']: e['outcome'] = 'cleared_unconfirmed'
    assert select(a) == []


def test_no_design_or_error_code_specific_prescription():
    a = case()
    for u in a['units']:
        u['unit_id'] = 'renamed-' + u['unit_id']
        u['raw_row']['config_delta'] = {'CORE_UTILIZATION': '23'}
        u['shared_label']['edits'] = {'CORE_UTILIZATION': '23'}
    for e in a['index']['entries']:
        e.update(unit_id='renamed-' + e['unit_id'], after=23, direction='up')
    c = select(a)[0]
    assert c['examples'][0]['after'] == {'CORE_UTILIZATION': '23'}
    assert c['directions'] == {'CORE_UTILIZATION': 'up'}


def test_whole_action_and_negative_history_stay_together():
    a = case()
    bad = copy.deepcopy(a['units'][0]); bad['unit_id'] = 'bad'
    bad['shared_label'].update(admitted=False, outcome_class='harm', rolled_back={'status':'KNOWN','value':True})
    bad['raw_row']['rolled_back'] = True
    a['units'].append(bad)
    a['index']['entries'].append({**a['index']['entries'][0], 'unit_id':'bad', 'outcome':'harm'})
    card = select(a)[0]
    assert card['outcomes']['harm'] == 1 and card['outcomes']['admitted_positive'] == 2
    assert card['source_units_count'] == 3
    assert card['current_task_success'] == 'UNKNOWN'


def test_blocked_family_can_yield_another_reference_not_repeat_it():
    a = case(); original = select(a)[0]
    a['blocked'].add(original['family_id'])
    assert select(a) == []
    for u in a['units']:
        u['raw_row']['config_delta'] = {'CORE_UTILIZATION': '23'}
        u['shared_label']['edits'] = {'CORE_UTILIZATION': '23'}
    for e in a['index']['entries']: e.update(after=23, direction='up')
    assert select(a)[0]['family_id'] != original['family_id']


def test_copies_do_not_inflate_reference_evidence():
    a = case(); a['units'] += copy.deepcopy(a['units'])
    assert select(a)[0]['outcomes']['admitted_positive'] == 2


def test_index_does_not_override_the_raw_action_direction():
    a=case()
    for e in a['index']['entries']:e['direction']='up'
    assert select(a)==[]


def multi_knob_reference():
    a = case()
    a['units'] = a['units'][:1]
    u = a['units'][0]
    u['episode_status'] = 'NOT_ACCEPTED'  # Still useful as a step-level reference.
    u['raw_row']['config_before']['PLACE_DENSITY'] = '0.60'
    u['raw_row']['config_delta']['PLACE_DENSITY'] = '0.55'
    u['shared_label']['edits']['PLACE_DENSITY'] = '0.55'
    a['manifest']['allowlist']['PLACE_DENSITY'] = {'type': 'number', 'min': 0.1, 'max': 1}
    first = a['index']['entries'][0]
    a['index']['entries'] = [first, dict(first, knob='PLACE_DENSITY', before=0.6, after=0.55)]
    return a


def test_valid_multi_knob_step_remains_a_reference_only():
    card, = select(multi_knob_reference())
    assert card['execution_authority'] is False
    assert card['examples'][0]['after'] == {'CORE_UTILIZATION': '17', 'PLACE_DENSITY': '0.55'}


@pytest.mark.parametrize('defect', [
    'missing', 'duplicate', 'duplicate_in_place', 'other_signature', 'excluded_family',
    'same_run', 'empty_pre', 'nonstring_post', 'ambiguous_eligibility', 'label_missing_knob',
])
def test_reference_cannot_reassemble_an_incomplete_or_inconsistent_observation(defect):
    a = multi_knob_reference()
    entries = a['index']['entries']
    unit = a['units'][0]
    raw = unit['raw_row']
    if defect == 'missing': entries.pop()
    if defect == 'duplicate': entries.append(entries[0].copy())
    if defect == 'duplicate_in_place': entries[1] = entries[0].copy()
    if defect == 'other_signature': entries[1]['signature'] = 'drc:other'
    if defect == 'excluded_family': entries[1]['ip_family'] = 'target'
    if defect == 'same_run': raw['post_run_tag'] = raw['pre_run_tag']
    if defect == 'empty_pre': raw['pre_run_tag'] = '    '
    if defect == 'nonstring_post': raw['post_run_tag'] = 2
    if defect == 'ambiguous_eligibility': unit['source_eligible'] = 'False'
    if defect == 'label_missing_knob': unit['shared_label']['edits'].pop('PLACE_DENSITY')
    assert select(a) == []


def test_noop_unknown_and_failed_history_are_not_relabelled_positive():
    a=case()
    for u in a['units']:
        u['shared_label']['admitted']=False
    assert select(a)==[]


def test_unknown_outcome_is_explicit_beside_verified_evidence():
    a=case()
    a['units'][1]['shared_label'].update(admitted=False,outcome_class='cleared_unconfirmed')
    a['index']['entries'][1]['outcome']='cleared_unconfirmed'
    card=select(a)[0]
    assert card['outcomes']=={'admitted_positive':1,'cleared_unconfirmed':1}
    assert len(card['positive_source_groups'])==1


def test_selector_does_not_auto_execute_new_numeric_value():
    from t2_tehm_flexible_policy import choose
    a = case(); a['cfg']['CORE_UTILIZATION'] = '27'
    a['plan']['strategies'][0]['source'] = 'tehm_rule'
    r = choose(**{k:v for k,v in a.items() if k != 'manifest'})
    assert r['candidate'] is None
    assert r['reason'] == 'no_verified_local_binding'


def test_selector_can_find_eligible_memory_after_public_candidate():
    from t2_tehm_flexible_policy import choose
    a = case(); a['plan']['strategies'][0]['source'] = 'tehm_rule'
    a['plan']['strategies'].insert(0, {'id':'public','source':'catalogue'})
    r = choose(**{k:v for k,v in a.items() if k != 'manifest'})
    assert r['choice'] == 'local_experience'
    assert r['candidate']['id'] == 'arbitrary-tool'
    a['plan']['tehm_v2']['decisions'][0]['deferred'] = True
    assert choose(**{k:v for k,v in a.items() if k != 'manifest'})['candidate'] is None


def memory(tmp_path, monkeypatch, a):
    import t2_agent_memories as M
    from t2_tehm_flexible_memory import FlexibleMemory
    m = object.__new__(FlexibleMemory)
    m.arm='TM0'; m.execution_policy=M.TM0_FLEXIBLE_POLICY; m.used=[]
    m.experience_disabled=False; m.guidance_active=False; m.fallback_reason=None
    m.native_failures=0; m.local_selection=None; m.receipt=None; m.helpers=0
    m.blocked_families=set(); m.active_references=[]; m.active_knowledge=[]
    m.H=None; m.project=tmp_path; m.root=tmp_path; m.env={}
    (tmp_path/'constraints').mkdir(exist_ok=True)
    (tmp_path/'constraints/config.mk').write_text('export CORE_UTILIZATION = 27\n')
    (tmp_path/'manifest.json').write_text(json.dumps(a['manifest']))
    (tmp_path/'registration.json').write_text(json.dumps({'tehm_consumer_policy':M.TM0_FLEXIBLE_POLICY}))
    m.env['R2G_TASK_MANIFEST']=str(tmp_path/'manifest.json')
    def route(*args):
        m.route_state={'knowledge_route':'NO_SKILL','no_skill_reason':'NO_MATCH'}
        return '',[]
    m.route_knowledge=route
    m.diagnose=lambda: a['plan']
    m.evidence=lambda: (a['units'],a['index'],a['exclude_families'],{'index_sha256':'test-only'})
    monkeypatch.setattr(M.T,'event',lambda *args:None)
    return m


def test_short_reference_survives_binding_failure_then_withdraws_locally(tmp_path,monkeypatch):
    a=case(); a['plan']['strategies']=[]; m=memory(tmp_path,monkeypatch,a)
    text,ids=m.adaptive_context('query',a['situation'])
    assert ids and '27' in text and '17' in text
    m.observe_decision({'sequence':1,'status':'FAILED', 'execution':{'rolled_back':True}})
    assert not m.experience_disabled
    assert m.adaptive_context('query',a['situation'])==('',[])
    assert m.blocked_families


def test_risk_veto_still_blocks_reference_channel(tmp_path,monkeypatch):
    a=case(); m=memory(tmp_path,monkeypatch,a)
    def route(*args):
        m.route_state={'knowledge_route':'NO_SKILL','no_skill_reason':'RISK'}
        return '',[]
    m.route_knowledge=route
    assert m.adaptive_context('query',a['situation'])==('',[])


def test_local_failure_does_not_disable_other_experience_and_local_cap_is_three(tmp_path,monkeypatch):
    a=case(); m=memory(tmp_path,monkeypatch,a)
    card=select(a)[0]; m.local_selection={'family_id':card['family_id']}
    m.native_outcome({'id':'tried'}, {'rolled_back':True,'status':'FAILED','flow_launched':True})
    assert not m.experience_disabled and card['family_id'] in m.blocked_families
    m.used=['a','b','c']
    m.gated_native_action=lambda:pytest.fail('local allowance exhausted')
    assert m.native_action() is None


def test_agent_adapts_history_to_new_value_and_then_falls_back_with_same_three_calls(tmp_path,monkeypatch):
    from test_t2_agent_runtime import fake_runtime
    import t2_agent_runtime as R
    decision=json.dumps({'operation':'repair','arguments':{'set':{'CORE_UTILIZATION':'22'},'rerun_from':'floorplan'}})
    h,env,calls,events=fake_runtime(tmp_path,monkeypatch,[decision])
    a=case(); a['plan']['strategies']=[]; m=memory(tmp_path,monkeypatch,a)
    m.H=h; m.native_action=lambda:None
    m.agent_context=lambda *args:m.adaptive_context('query',a['situation'])[0]
    m.consume=lambda *args:None
    proposals=[]
    def execute(*args,**kw):
        assert not kw.get('native_apply')
        proposals.append(json.loads(args[4]))
        return {'status':'FAILED','rolled_back':True,'verdict':{'accepted':False}}
    monkeypatch.setattr(R,'execute_candidate',execute)
    out=R.run(h,tmp_path,'TM0',env,'unused',{'accepted':False},lambda p:None,m)
    assert len(calls)==3 and len(proposals)==3
    assert all(p['set']=={'CORE_UTILIZATION':'22'} for p in proposals)
    assert 'Selected historical memory' in calls[0][-1]['content']
    assert all('Selected historical memory' not in c[-1]['content'] for c in calls[1:])
    assert out['stop_reason']=='online_allowance_spent'


def test_flexible_context_reaches_serialized_request_and_same_three_call_ledger(ep,monkeypatch):
    import os
    from test_repair_turns import H, OK, _Resp, _spent
    from test_t2a_runtime import manifest
    import t2a_runtime as T
    import t2_agent_runtime as R
    import t2_agent_dispatch as D
    import t2_agent_memories as M
    p,calls,_=ep; env=manifest(p)
    (p/'backend').mkdir(); (p/'shared').mkdir()
    (p/'shared/manifest.json').write_text(json.dumps({'units_sha256':'fixture-only'}))
    Path(os.environ['R2G_BUDGET_FILE']).write_text(json.dumps(D.episode_budget()))
    a=case(); a['plan']['strategies']=[]; m=memory(p,monkeypatch,a)
    # memory() only stubs events for the pure tests; restore the actual ledger writer.
    # The module object is shared; restore its original event function.
    monkeypatch.setattr(M.T,'event',ORIGINAL_EVENT)
    m.H=H; m.inner=SimpleNamespace(last_receipt={'decision':{'decision':'NO_SKILL'}})
    m.current_situation=lambda:a['situation']; m.native_action=lambda:None
    monkeypatch.setattr(T,'recover_execution',lambda *args:None)
    monkeypatch.setattr(H,'observation',lambda p:{'drc':18})
    monkeypatch.setattr(R,'PublicTools',lambda *args:SimpleNamespace(discover=lambda:[],offered={}))
    monkeypatch.setattr(R,'execute_candidate',lambda *args,**kw:{'status':'FAILED','rolled_back':True})
    def transport(request,timeout=0):
        body=json.loads(request.data); calls.append(body)
        content=json.dumps({'operation':'repair','arguments':{'set':{'CORE_UTILIZATION':'22'},'rerun_from':'floorplan'}})
        return _Resp(json.dumps({**OK,'choices':[{'message':{'content':content}}]}).encode())
    monkeypatch.setattr(H.urllib.request,'urlopen',transport)
    result=R.run(H,p,'TM0',env,'unused',{'accepted':False},lambda p:None,m)
    assert len(calls)==3 and _spent(p,'llm_requests')==3
    assert _spent(p,'tokens_in')==150 and _spent(p,'tokens_out')==60
    events=[json.loads(line) for line in (p/'reports/resource_ledger.jsonl').read_text().splitlines()]
    contexts=[e for e in events if e['type']=='memory_agent_context']
    assert [e['mode'] for e in contexts]==['experience_assisted','no_experience','no_experience']
    consumed=[e for e in events if e['type']=='memory_consumption']
    assert len(consumed)==3 and all(e['serialized_request_present'] for e in consumed)
    assert 'not a parameter formula' in calls[0]['messages'][-1]['content']
    assert all('Selected historical memory' not in c['messages'][-1]['content'] for c in calls[1:])


import t2a_runtime as _T
ORIGINAL_EVENT = _T.event
