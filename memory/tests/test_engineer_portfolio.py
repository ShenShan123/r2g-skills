"""Offline portfolio checks. All state and authorization are local to a test."""
import json
from hashlib import sha256
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import effective_actions as actions
from engineer_delegation import unpack
from engineer_executor import audit, restart
from engineering_pack import area_view, near_pair, PACK
from portfolio_card import eligible_for_goal, parse_goal, PortfolioCard
from t2_agent_runtime import decode
from t2_agent_dispatch import IntegrityStop


def test_pack():
    assert len(PACK['actions'])>=4
    for e in list(PACK['actions'].values())+list(PACK['research'].values()):
        assert e['sources'] and all(PACK['sources'][x].startswith('https://') for x in e['sources'])
        assert e['risk'] and e['when'] and not e.get('automatic_execution')
    assert all('set' not in e for e in PACK['research'].values())


def test_area():
    m={'stdcell':dict(ref=100.,final=125.,cap=.55,ref_stage='initial_2_1_floorplan')}
    a=area_view(m)['stdcell']
    assert a['used_growth_pct']==25.0 and a['left_um2']==30.0
    assert a['allowed_extra_pct_of_current']==24.0
    assert a['cap_um2']==155.0
    assert area_view({})['stdcell']=='UNKNOWN'
    for val in [0,None,True,float('inf'),-5]:
        m['stdcell']['ref']=val
        assert area_view(m)['stdcell']=='UNKNOWN'


def test_tns_restart():
    assert restart('cts',{'set':{'TNS_END_PERCENT':'5'}},{'ENABLE_PLACE_REPAIR_TIMING':'1'})=='place'
    assert restart('route',{'set':{'TNS_END_PERCENT':'5'}},{})=='cts'
    assert restart('synth',{'set':{'TNS_END_PERCENT':'5'}},{'ENABLE_PLACE_REPAIR_TIMING':'1'})=='synth'


def test_pair():
    def o(name,k,v='1'):
        return dict(id=name,authority='optional_reference',proposed_operation={'arguments':dict(set={k:v},rerun_from='synth')})
    a=o('one','ADDER_MAP_FILE','')
    b=o('other','ABC_CLOCK_PERIOD_IN_PS','4500')
    c=o('same','ADDER_MAP_FILE','')
    assert near_pair([(a,.8),(c,.795),(b,.79)])==[a,b]
    assert near_pair([(a,.7),(b,.4)])==[a]
    assert near_pair([(a,.3),(b,0)])==[a]
    assert near_pair([(a,0)])==[]


@pytest.mark.parametrize('goal,count,ok',[('area_recovery',2,True),('setup_progress',1,True),('foo',2,False),
    ('setup_progress',True,False),('area_recovery',0,False),('area_recovery',11,False)])
def test_decoder(goal,count,ok):
    content=json.dumps({'operation':'tool','arguments':{'tool_id':'abc','local_trials':count,'local_goal':goal}})
    bare,g=parse_goal(content)
    payload,n=unpack(bare)
    decision,error=decode(payload,reference=True)
    assert (not error)==ok
    if ok:assert n==count and g==goal and decision['arguments']=={'tool_id':'abc'}


def test_tool_audit(tmp_path):
    log=tmp_path/'4_1_cts.log'
    cfg={'TNS_END_PERCENT':'5','SETUP_SLACK_MARGIN':'0.2'}
    cmd='R2G_CTS_INPUT 3_5_place_dp '+'a'*64+'\nrepair_timing -repair_tns 5 -setup_margin 0.2 -verbose\n'
    log.write_text(cmd)
    assert audit('cts',cfg,tmp_path,None)['TNS_END_PERCENT']=='5'
    for flag in ['-repair_tns 100','-repair_tns 5 -repair_tns 5','']:
        log.write_text(cmd.replace('-repair_tns 5',flag))
        with pytest.raises(ValueError):audit('cts',cfg,tmp_path,None)


def test_equivalence_requires_the_current_overlay(tmp_path, monkeypatch):
    scripts = tmp_path / 'flow/scripts'
    scripts.mkdir(parents=True)
    source = scripts / 'synth.tcl'
    source.write_text('fixture')
    monkeypatch.setattr(actions, 'PINS', {source.name: actions.sha(source)})
    env = {'ORFS_ROOT': str(tmp_path), 'FLOW_HOME': str(scripts.parent)}
    book = actions.ExecutionBook(tmp_path, env)
    cfg = dict(SWAP_ARITH_OPERATORS='1', OPENROAD_HIERARCHICAL='1',
               ADDER_MAP_FILE='', ABC_AREA='0')
    token = actions.execution_key('state', 'synth', cfg, book.scripts)
    assert token and token == actions.execution_key(
        'state', 'synth', dict(cfg, ABC_AREA='1'), book.scripts)
    assert actions.execution_key('different', 'synth', cfg, book.scripts) != token
    assert not actions.execution_key('state', 'place', cfg, book.scripts)
    assert not actions.execution_key('state', 'synth', cfg)
    assert not actions.script_directory(dict(env, FLOW_HOME=str(tmp_path)))
    source.write_text('changed')
    assert not actions.execution_key('state', 'synth', cfg, book.scripts)


def test_parent_scoped_compensation():
    trade = {'wns_gain': 0.2, 'stdcell_excess': 15.0}
    binding = dict(trial_run='parent', proof={'config': 'digest'}, current='state', tradeoff=trade)
    proposal = {'arguments': {'set': {'GPL_KEEP_OVERFLOW': '0.0'}}}
    card = dict(_binding=binding, proposed_operation=proposal, run_tag='live')
    assert eligible_for_goal(card, 'area_recovery', 'parent')
    assert not eligible_for_goal(card, 'area_recovery', 'foreign')
    assert not eligible_for_goal(card, 'setup_progress', 'live')
    trade['wns_gain'] = 0.0
    assert not eligible_for_goal(card, 'area_recovery', 'parent')


@pytest.mark.parametrize('policy', [None, 'portfolio-v4', 'invalid'])
def test_bind_policy_before_writing_snapshot(tmp_path, monkeypatch, policy):
    import engineer_binding
    import engineer_executor
    import t2_agent_memories
    import t2_tehm_effective_state
    import t2a_runtime
    import tehm.snapshot
    import short_card
    import portfolio_card

    writes = []
    monkeypatch.setattr(tehm.snapshot, 'bind_snapshot', lambda a, b: writes.append(b))
    monkeypatch.setattr(t2a_runtime, 'event', lambda *args: None)
    monkeypatch.setattr(t2_agent_memories, 'make_memory', lambda *args: object())
    monkeypatch.setattr(t2_tehm_effective_state, 'REGISTRY', None)
    monkeypatch.setattr(short_card, 'ShortCard', lambda *args: 'legacy')
    monkeypatch.setattr(portfolio_card, 'PortfolioCard', lambda *args: 'portfolio-v4')
    manifest = tmp_path / 'manifest.json'
    manifest.write_text(json.dumps(dict(platform='sky130hd', expected_clock_period_ns=5,
                                        engineer_executor=engineer_executor.VERSION)))
    registration = dict(tehm_consumer_policy=t2_agent_memories.TM0_FLEXIBLE_POLICY)
    (tmp_path / 'registration.json').write_text(json.dumps(registration))
    env = dict(R2G_TASK_MANIFEST=str(manifest), R2G_ENGINEER_EXECUTOR=engineer_executor.VERSION,
               R2G_RUN_BOUND_SIGNOFF='1', R2G_INCREMENTAL_SIGNOFF='1')
    if policy == 'invalid':
        with pytest.raises(IntegrityStop):
            engineer_binding.bind_memory(None, tmp_path, env, tmp_path, {}, portfolio_policy=policy)
        assert not writes
    else:
        result = engineer_binding.bind_memory(None, tmp_path, env, tmp_path, {}, portfolio_policy=policy)
        assert result == (policy or 'legacy')
        assert writes == [tmp_path / '.tehm-store']


def test_dual_menu_rebind_and_reject_tamper(tmp_path):
    from types import SimpleNamespace
    from t2_tehm_agent_memory import digest
    m = PortfolioCard.__new__(PortfolioCard)
    m.base = SimpleNamespace(project=tmp_path)
    m.event = lambda *args: None
    m.adder_evidence = {}
    m.binding = digest
    m.presentation_key = lambda x: x
    m.menu = []
    for name, key in [('a', 'ADDER_MAP_FILE'), ('b', 'ABC_CLOCK_PERIOD_IN_PS')]:
        args = dict(rerun_from='synth', set={key: '' if name == 'a' else '4500'}, unset=[])
        m.menu.append(dict(id=name, current_match='setup', risk='area',
                           proposed_operation=dict(arguments=args)))
    obs = {'available_repair_actions': []}
    payload = m.present_menu(obs)
    m.request_receipt = {'context_sha256': sha256(payload).hexdigest()}
    selected = obs['available_repair_actions'][1]['tool_id']
    assert m.focus(dict(operation='tool', arguments=dict(tool_id=selected)))['card']['id'] == 'b'
    prefix = tmp_path / 'decision'
    def serialize():
        return [{'role': 'user', 'content': 'Current evidence:\n' + json.dumps(obs)}]
    (tmp_path / 'decision.try0.request.json').write_text(json.dumps({'messages': serialize()}))
    m.consume(serialize(), prefix)
    obs['available_repair_actions'][1]['set'] = {}
    with pytest.raises(IntegrityStop):
        m.consume(serialize(), prefix)
