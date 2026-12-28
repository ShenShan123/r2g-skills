"""No model, EDA or external write. Optionally replay a supplied archive receipt."""
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
import native_regression as regression
from portfolio_card import PortfolioCard, GoalDelegation


def option(name, edit, stage='synth'):
    return dict(id=name, run_tag='current', authority='optional_reference',
                _rank=dict(support=1., historical_gain=.8, coverage=1., area_risk=0.),
                proposed_operation=dict(arguments=dict(set=edit, unset=[], rerun_from=stage)))


def card():
    m=PortfolioCard.__new__(PortfolioCard)
    m.base=SimpleNamespace(project=None,repair_context={})
    m.engineering_delegation=b=GoalDelegation(m)
    b.goal='setup_progress'
    b.parent='current'
    m.events=[]
    m.event=lambda k,v: m.events.append((k,v))
    m.reference_attempted=set()
    m.recent_trials=[{},{}]
    return m


def test_review_narrows_only_delegation_and_preserves_rebind(monkeypatch):
    m=card()
    edit={'ADDER_MAP_FILE':''}
    prior=dict(current='current',edit=edit,sequence=2,signal={'stage':'route'})
    remap=option('uncoupled',edit)
    cts=option('cts',{'SETUP_SLACK_MARGIN':'0.2'},'floorplan')
    trials=[(cts,{'score':.01})]
    assert m.compare([remap],trials,False)==remap  # unknown has no weight
    monkeypatch.setattr(regression,'review',lambda *a:prior)
    assert m.compare([remap],trials,True)==cts
    assert m.compare([remap],trials,False)==cts
    assert dict(m.events)['engineering_scope_check']['needs_agent_review']==['uncoupled']
    assert m.compare([remap],[],False) is None
    assert m.compare([remap],[(cts,{'score':0})],False) is None
    assert m.engineering_delegation.used==0
    m.engineering_delegation.goal=None
    assert m.compare([remap],trials,True)==remap
    assert not m.reference_attempted


def test_review_requires_the_same_actual_edit_and_run():
    old=dict(current='current',edit={'ABC_AREA':'0'})
    action=option('speed',old['edit'])
    assert regression.matches(action,old)
    assert not regression.matches(action,None)
    assert not regression.matches(dict(action,run_tag='other'),old)
    assert not regression.matches(option('speed',{'ABC_AREA':'1'}),old)
    assert not regression.matches(option('joint',{'ABC_AREA':'0','CORE_UTILIZATION':'60'}),old)
    assert not regression.matches(option('wrong_restart',old['edit'],'place'),old)
    action['proposed_operation']['arguments']['unset']=['TNS_END_PERCENT']
    assert not regression.matches(action,old)


def test_model_still_has_the_option_without_an_automatic_retry_plan(monkeypatch):
    from dynamic_card import DynamicCard
    m=card()
    m.last={}
    m.base.repair_context=dict(setup=True,deficit_ns=1.,
        facts=dict(fa_pre_mapped=True,fa_sum_ns=2.,fa_sum_arcs=2))
    edit={'ADDER_MAP_FILE':''}
    def prompt(self,observation,gateway):
        self.route_review=dict(current='current',edit=edit,sequence=2,signal={'total_overflow':15})
        self.offers={'choice':dict(card=option('remap',edit))}
    monkeypatch.setattr(DynamicCard,'agent_context',prompt)
    obs={}
    m.agent_context(obs,None)
    assert 'choice' in m.offers and 'repair_plan' not in obs
    assert obs['local_routing_feedback']['edit']==edit
    assert m.engineering_delegation.goal is None


@pytest.mark.skipif(not os.getenv('TEHM_ROUTE_REPLAY'),reason='optional local archived receipt')
def test_archived_route_review(monkeypatch):
    """Replay the turn-4 decision using only its pre-edit snapshot and turns 2-3."""
    from continuity import digest, load
    from engineer_options import candidates, reference_option
    from engineering_pack import args, bound_trials
    from repair_context import capture
    from trial_selection import rank
    import t2_tehm_effective_state as effective

    path=Path(os.environ['TEHM_ROUTE_REPLAY']).resolve()
    root=path.parents[1]
    receipt=load(path)
    project=Path(receipt['project'])
    assert project==root/'episodes'/path.stem
    assert receipt['accounting']['passed'] and digest(Path(receipt['ledger']))==receipt['ledger_sha256']
    assert digest(root/'registration.json')==(root/'registration.sha256').read_text().strip()
    reg=load(root/'registration.json')
    monkeypatch.setenv('FLOW_HOME',str(root/'orfs/flow'))
    monkeypatch.setattr(effective,'REGISTRY',Path(reg['history'])/'effective-defaults.json')
    snap=project/'reports/t2a-rollback/turn-4'
    x,y=[row['execution'] for row in receipt['agent_run']['decisions'][1:3]]
    check=regression.review
    def replay(p, pair):
        return check(p,pair,snapshot=snap)
    proof=replay(project,[x,y])
    assert proof['signal']['total_overflow']>0
    assert proof['trial']==x['attempt_observation']['run'] and proof['current']==y['attempt_observation']['run']
    assert proof['synth_sha256']!=proof['trial_synth_sha256']
    with monkeypatch.context() as patch:
        old_read=Path.read_bytes
        current=project/'backend'/proof['current']/'effective-config.json'
        def drift(path):
            data=old_read(path)
            if path!=current:
                return data
            return json.dumps(dict(json.loads(data),executed_config_sha256='0'*64)).encode()
        patch.setattr(Path,'read_bytes',drift)
        assert replay(project,[x,y]) is None
    with monkeypatch.context() as patch:
        patch.setattr(regression,'restoration_identity',lambda *a,**kw:dict(status='MISMATCH'))
        assert replay(project,[x,y]) is None
    with monkeypatch.context() as patch:
        patch.setattr(regression,'_synth',lambda run:'unrelated' if run.name==proof['current'] else proof['trial_synth_sha256'])
        assert replay(project,[x,y]) is None
    for change in (dict(rolled_back=False),dict(flow_rc=0),dict(pre_config_sha256='wrong'),
                   dict(attempt_evidence={}),dict(journal_ref=dict(x['journal_ref'],row_sha256='stale')),
                   dict(effective_delta={'ABC_AREA':'0'}),dict(attempt_observation={'status':'UNKNOWN'})):
        assert replay(project,[dict(x,**change),y]) is None
    for change in (dict(effective_delta={'ROUTING_LAYER_ADJUSTMENT':'0'}),dict(rolled_back=True),
                   dict(partial_continuation={}),dict(attempt_observation={'status':'UNKNOWN'})):
        assert replay(project,[x,dict(y,**change)]) is None
    assert check(project,[x,y]) is None  # live run belongs to a later recovery
    m=card()
    m.manifest=load(project/'manifest.json')
    m.adder_evidence=reg['evidence']
    m.last=v=y['verdict']
    m.base.project=project
    m.base.repair_context=ctx=capture(project,v,snapshot=snap)
    m.engineering_delegation.parent=v['judged_run']
    offered=[reference_option(o,m.manifest) for o in candidates(project,m.manifest,v,
             snapshot=snap,history=m.adder_evidence)]
    trials=rank([reference_option(o,m.manifest) for o in bound_trials(m,[])],ctx)
    assert args(m.compare(offered,trials,False))['set']==x['effective_delta']
    m.recent_trials=[x,y]
    monkeypatch.setattr(regression,'review',replay)
    selected=m.compare(offered,trials,True)
    assert selected['id']=='cts_residual_margin'
    assert m.compare(offered,trials,False)==selected
    assert dict(m.events)['engineering_native_regression_review']['signal']==proof['signal']
    m.engineering_delegation.goal=None
    assert args(m.compare(offered,trials,False))['set']==x['effective_delta']
    print('replayed',proof['signal'],x['effective_delta'],'->',selected['id'],args(selected)['set'])
