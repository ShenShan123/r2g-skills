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
    assert restart('cts',{'set':{'TNS_END_PERCENT':'5'}},{'ENABLE_PLACE_REPAIR_TIMING':'1'})=='floorplan'
    assert restart('route',{'set':{'TNS_END_PERCENT':'5'}},{})=='floorplan'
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


@pytest.mark.parametrize('policy', [None, 'portfolio-v13', 'invalid'])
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
    monkeypatch.setattr(portfolio_card, 'PortfolioCard', lambda *args: 'portfolio-v13')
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


def test_dual_menu_rebind_and_reject_tamper(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from t2_tehm_agent_memory import digest
    m = PortfolioCard.__new__(PortfolioCard)
    m.base = SimpleNamespace(project=tmp_path)
    m.event = lambda *args: None
    m.adder_evidence = {}
    m.last = {'judged_run':'run'}
    m.manifest = {'platform':'sky130hd'}
    (tmp_path/'constraints').mkdir()
    config = tmp_path/'constraints/config.mk'
    config.write_text('initial')
    calls = []
    proof = {'run':'run', 'hashes':{'sta':'a'}}
    def capture(project, last):
        calls.append(last['judged_run'])
        return {'proof':proof.copy()}
    monkeypatch.setattr('repair_context.capture', capture)
    m.menu = []
    for name, key in [('a', 'ADDER_MAP_FILE'), ('b', 'ABC_CLOCK_PERIOD_IN_PS')]:
        args = dict(rerun_from='synth', set={key: '' if name == 'a' else '4500'}, unset=[])
        m.menu.append(dict(id=name, run_tag='run', current_match='setup', risk='area',
                           proposed_operation=dict(arguments=args)))
    obs = {'available_repair_actions': []}
    payload = m.present_menu(obs)
    assert calls==['run']
    for offer in m.offers.values():
        assert offer['token']==digest(['run','initial',m.manifest,offer['card'],proof])
    m.next_option = lambda: None
    assert m.rebound_option()==m.offer['card']
    assert len(calls)==2
    proof['hashes']={'sta':'changed'}
    assert m.rebound_option() is None
    proof['hashes']={'sta':'a'}
    config.write_text('changed')
    assert m.rebound_option() is None
    config.write_text('initial')
    assert m.rebound_option()==m.offer['card']
    assert len(calls)==5
    m.menu[0]['run_tag']='stale'
    with pytest.raises(IntegrityStop,match='live signoff run'):
        m.rebound_option()
    m.menu[0]['run_tag']='run'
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


def test_parallel_signals_survive_drc_and_area_verdicts():
    from bound_signoff import assess
    before = dict(status='MEASURED_SIGNOFF', failed_checks=['A2_drc_full_deck', 'A6_setup'],
                  drc_counts={'spacing': 12}, setup_wns=-3, setup_violations=600, setup_tns=-55)
    after = dict(before, failed_checks=['A6_setup'], drc_counts={}, area_violations=[],
                 setup_wns=-5, setup_tns=-60, setup_violations=700)
    result = assess(before, after)
    assert result['drc_delta'] == {'spacing': -12}
    assert result['setup_effect'] == 'setup_worse'
    assert result['delta']['setup_wns'] == -2
    assert result['effect'] != 'checks_cleared'
    rejected = assess(before, dict(after, area_violations=[{'metric': 'stdcell'}]))
    assert rejected['effect'] == 'area_rejected'
    assert rejected['setup_effect'] == 'setup_worse'
    assert rejected['drc_delta'] == {'spacing': -12}
    unknown = assess(before, dict(after, setup_wns=1e39))
    assert unknown['setup_effect'] == 'unknown' and 'delta' not in unknown


def test_cross_stage_composite_billed_once_without_promoting_template():
    from types import SimpleNamespace
    from engineer_delegation import Delegation
    from engineer_options import key
    from short_card import ShortCard
    events = []
    template = {'ENABLE_PLACE_REPAIR_TIMING': '1', 'TNS_END_PERCENT': '5'}
    edits = dict(template, ABC_AREA='0')
    offer = dict(tool_id='option', identity=key('place', template),
                 card=dict(id='early', proposed_operation=dict(arguments=dict(
                     rerun_from='place', set=template))))
    m = ShortCard.__new__(ShortCard)
    m.base = SimpleNamespace(repair_context={})
    m.advisory = None
    m.native_reference = False
    m.offer = offer
    m.bypasses = {}
    m.reference_attempted = set()
    m.event = lambda kind, data: events.append((kind, data))
    d = Delegation(m)
    row = dict(sequence=1, decision=dict(operation='repair', arguments=dict(
        rerun_from='synth', set=edits)), execution=dict(status='REGRESSION', rolled_back=True,
        effective_delta=edits, rerun_from='synth', flow_launched=True))
    d.observe_online(row, 0, offer)
    m.observe_decision(row)
    assert d.used == 1 and d.pending == 0
    assert m.reference_attempted == {key('synth', edits)}
    assert not m.bypasses
    info = dict(events)['engineering_action_identity']
    assert info['relation'] == 'composite' and info['causal_use'] == 'UNKNOWN'
    assert 'engineering_skill_execution' not in dict(events)
    row['execution']['effective_delta'] = {'ABC_AREA': '0'}
    d.observe_online(row, 0, offer)
    assert d.used == 1
    row['execution'].update(effective_delta=edits, flow_launched=False)
    d.observe_online(row, 0, offer)
    assert d.used == 1


def test_two_score_sources_are_not_a_single_confidence_scale():
    from engineering_pack import short_list
    def entry(name, key):
        return dict(id=name, authority='optional_reference', proposed_operation=dict(
            arguments=dict(rerun_from='synth', set={key: '1'})))
    proven = entry('mapped', 'ADDER_MAP_FILE')
    trial = entry('place', 'ENABLE_PLACE_REPAIR_TIMING')
    other = entry('timing', 'SETUP_SLACK_MARGIN')
    groups = [(proven, .2, 'history'), (trial, .5, 'trial'), (other, .499, 'trial')]
    assert short_list(groups) == [proven, trial]
    assert short_list(groups[1:]) == [trial, other]
    assert short_list([(proven, .2, 'history'), (trial, 0., 'trial')]) == [proven]
    assert short_list([(proven, .2, 'history'), (proven, .5, 'trial')]) == [proven]
    assert short_list([(trial, .5, 'trial'), (other, .1, 'trial')]) == [trial]


@pytest.mark.parametrize('target,expected', [(5000, '4500'), (4500, '4000'), (4000, None)])
def test_bound_mapping_ladder_after_progress(tmp_path, monkeypatch, target, expected):
    from types import SimpleNamespace
    import engineering_pack as pack
    from engineer_executor import VERSION, ABC
    run = tmp_path / 'backend/current'
    (run / 'logs').mkdir(parents=True)
    (tmp_path / 'constraints').mkdir()
    config = tmp_path / 'constraints/config.mk'
    config.write_text(f'export {ABC} = {target}\n')
    values = {'ABC_AREA': dict(value='1', origin='file'),
              ABC: dict(value=str(target), origin='command line')}
    effective = run / 'effective-config.json'
    effective.write_text(json.dumps(dict(status='PASS', errors=[], effective=values)))
    cts = run / 'logs/4_1_cts.log'
    cts.write_text('repair_timing -repair_tns 5\n')
    proof = dict(run=run.name, config_sha256=actions.sha(config),
                 hashes={'logs/4_1_cts.log': actions.sha(cts), effective.name: actions.sha(effective)})
    facts = dict(logic_ns=6, fa_sum_ns=4, mapped_with='abc_area.script', abc_target_ps=target)
    context = dict(proof=proof, setup=True, path={'family': 'adder'}, facts=facts)
    manifest = dict(engineer_executor=VERSION, platform='sky130hd',
                    allowlist={ABC: dict(values=['4000', '4500', '5000'])})
    m = SimpleNamespace(manifest=manifest, last=dict(judged_run=run.name, envelope=dict(status='PASS')),
                        base=SimpleNamespace(project=tmp_path, repair_context=context))
    monkeypatch.setattr(pack, 'check_config', lambda *args, **kw: dict(ok=True))
    def targets():
        return [pack.args(o)['set'][ABC] for o in pack.bound_trials(m, [])]
    assert targets() == ([expected] if expected else [])
    facts['abc_inherited'] = 'UNKNOWN'
    assert targets() == []
    facts['abc_inherited'] = True
    effective.write_text('{}')
    assert targets() == []


def test_donor_range_is_not_a_forecast():
    from engineering_pack import forecast
    history = dict(stdcell_growth_pct_vs_initial_floorplan_range=[10, 20],
                   setup_wns_gain_ns_range=[0.2, 0.6])
    card = dict(id='sky130hd_adder_mapping')
    view = forecast(card, history, 2)
    assert view['donor_best_as_pct_of_gap'] == 30
    assert view['expected_extra_um2'] == 'UNKNOWN'
    assert 'donor_best_as_pct_of_gap' not in forecast(card, history, 0)
