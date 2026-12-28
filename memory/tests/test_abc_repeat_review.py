"""Bound ABC repeat review and optional recorded-menu replay without EDA or model calls."""
import json
import os
from pathlib import Path
import sys
import pytest

scripts = Path(__file__).resolve().parents[1]/'scripts'
sys.path.insert(0, str(scripts))
import abc_repeat_review as repeat
from continuity import digest, load
from engineer_executor import ABC, restart
from engineering_pack import PACK, args
from test_native_regression import card, option


def test_repeat_filters_only_matching_delegated_edit(monkeypatch):
    m = card()
    m.base.repair_context = dict(proof=dict(run='current'))
    edit = {ABC:'4500'}
    match = option('target', edit)
    other = option('other', {'SETUP_SLACK_MARGIN':'0.2'}, 'floorplan')
    choices = [(match, dict(score=1.)), (other, dict(score=.02))]
    assert m.compare([], choices, False) == match
    monkeypatch.setattr(repeat, 'review', lambda *a: dict(current='current',edit=edit))
    assert m.compare([], choices, True) == other
    assert m.compare([], choices, False) == other
    assert m.compare([], choices[:1], False) is None
    assert m.compare([], [(match, dict(score=1.)), (other, dict(score=0.))], False) is None
    for changed in (option('different', {ABC:'4000'}),option('joint', {**edit,'ABC_AREA':'0'})):
        assert m.compare([], [(changed,dict(score=1.))], False) == changed
    assert m.engineering_delegation.used == 0
    m.engineering_delegation.goal = None
    assert m.compare([], choices, False) == match


@pytest.mark.parametrize('policy,goal,parent', [
    ('portfolio-v13','setup_progress','current'),
    (None,'setup_progress','current'),
    ('portfolio-v14','area_recovery','current'),
    ('portfolio-v14','drv_recovery','current'),
    ('portfolio-v14','setup_progress','stale'),
    ('portfolio-v14',None,None),
])
def test_review_isolated_to_bound_v14_setup(monkeypatch, policy, goal, parent):
    m = card()
    m.portfolio_policy = policy
    m.engineering_delegation.goal = goal
    m.engineering_delegation.parent = parent
    m.base.repair_context = dict(proof=dict(run='current'))
    monkeypatch.setattr(repeat,'review',lambda *a: pytest.fail('outside v14 setup review'))
    target = option('target',{ABC:'4500'})
    result = m.compare([], [(target,dict(score=1.))], True)
    if not goal or (goal == 'setup_progress' and parent == 'current'):
        assert result == target
    else:
        assert result is None
    assert 'engineering_abc_repeat_review' not in dict(m.events)


@pytest.mark.skipif(not os.getenv('TEHM_ABC_REPLAY'),reason='optional archive receipt')
def test_recorded_abc_repeat(monkeypatch):
    """Replay ranking from the original pre-charge menu. No signoff or efficacy inference."""
    path = Path(os.environ['TEHM_ABC_REPLAY']).resolve()
    root = path.parents[1]
    receipt = load(path)
    project = root/'episodes'/path.stem
    ledger = root/'ledgers'/(path.stem+'.jsonl')
    assert receipt['accounting']['passed'] and digest(ledger) == receipt['ledger_sha256']
    assert digest(root/'registration.json') == (root/'registration.sha256').read_text().strip()
    rows = list(map(json.loads, ledger.read_text().splitlines()))
    before = rows[:next(i for i,r in enumerate(rows) if r['type']=='engineering_trial_charge' and r['sequence']==5)]
    def latest(kind):
        return next(r for r in reversed(before) if r['type']==kind)
    x, y = [r['execution'] for r in before if (r.get('execution') or {}).get('sequence') in (3,4)]
    proof = latest('shared_repair_context')['binding']
    review = repeat.review(project, [x,y], proof)
    assert review and review['edit'] == x['effective_delta']
    assert repeat.review(project, [x,y], dict(proof,run='stale')) is None
    assert repeat.review(project, [x,y], dict(proof,inherited_synth={})) is None
    assert repeat.review(project, [x,y], dict(proof,inherited_synth=dict(proof['inherited_synth'],
                         artifact_sha256='0'*64))) is None
    for k in ('resume_sha256','parent_receipt_sha256'):
        assert repeat.review(project, [x,y], dict(proof,inherited_synth=dict(proof['inherited_synth'],
                             **{k:'0'*64}))) is None
    for changes in (dict(applied=dict(x['applied'], unset=['ABC_AREA'])),
                    dict(applied=dict(x['applied'], set={**x['effective_delta'],'ABC_AREA':'0'})),
                    dict(journal_ref=dict(x['journal_ref'],row_sha256='stale')),dict(rolled_back=False),
                    dict(attempt_evidence={}), dict(attempt_observation={'status':'UNKNOWN'})):
        assert repeat.review(project, [dict(x,**changes),y], proof) is None
    with monkeypatch.context() as patch:
        trial_odb = project/'backend'/review['trial']/'results/1_synth.odb'
        exists = Path.exists
        patch.setattr(Path,'exists',lambda path: path == trial_odb or exists(path))
        patch.setattr(repeat,'digest',lambda path: '0'*64 if path == trial_odb else digest(path))
        assert repeat.review(project,[x,y],proof) is None
    m = card()
    m.base.project = project
    m.base.repair_context = dict(proof=proof,facts=latest('shared_repair_context')['facts'],
                                 setup=True,deficit_ns=-y['attempt_observation']['setup_wns'])
    m.recent_trials = [x,y]
    bound = latest('engineering_goal_bound')
    b = m.engineering_delegation
    b.goal, b.parent, b.pending, b.used = [bound[k] for k in ('goal','parent','pending','used')]
    assert b.parent == proof['run'] and b.goal=='setup_progress' and b.pending > 0
    menu = latest('engineering_menu')
    sample, = {r['continuation_cost']['sample_run'] for r in menu['candidates']}
    times = (project/'backend'/sample/'stage_log.jsonl').read_text().splitlines()
    m.cost_sample = (sample, {r['stage']:r['elapsed_s'] for r in map(json.loads,times)})
    catalog = {r['id']:r['action'] for r in load(scripts/'skill-catalog.json')['skills'] if 'action' in r}
    trials, history = [], []
    for candidate in menu['candidates']:
        name = candidate['skill']
        if name in catalog:
            edit = {k:str(v) for k,v in catalog[name]['config_edits'].items()}
            stage = catalog[name]['rerun_from']
        else:
            spec = PACK['actions'][name]
            edit, stage = spec['set'], spec['stage']
        item = dict(option(name,edit,restart(stage,{'set':edit})),run_tag=b.parent,_rank={})
        if candidate['score_source']=='history':
            assert candidate['score']==0
            history.append(item)
        else:
            trials.append((item,dict(score=candidate['continuation_cost']['score_before_cost'])))
    with monkeypatch.context() as patch:
        patch.setattr(repeat,'review',lambda *a:None)
        original = m.compare(history,trials,True)
        assert menu['offered']==[original['id']]==['abc_internal_target']
        assert [r['score'] for r in dict(m.events)['engineering_menu']['candidates']]==[
            r['score'] for r in menu['candidates']]
    selected = m.compare(history,trials,True)
    assert selected['id']=='cts_residual_margin' and args(selected)['rerun_from']=='floorplan'
    assert m.compare(history,trials,False) == selected
    assert (b.used,b.pending)==(bound['used'],bound['pending'])
    b.goal = None
    assert m.compare(history,trials,False) == original
    print(json.dumps(dict(before=original['id'],after=selected['id'],arguments=args(selected),
        menu_event=menu['event_seq'],proof=review,ledger_sha256=digest(ledger),
        calls=0,flows=0,strict_result='UNKNOWN',residual='UNKNOWN'),sort_keys=True))
