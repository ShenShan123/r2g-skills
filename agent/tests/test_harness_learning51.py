"""No EDA execution. Counterexamples, causal isolation, screening and package binding."""
from contextlib import closing
import json
import pytest

from r2g_agent import (harness_learning51 as learn, harness_branch50 as branch,
    harness_runtime50 as runtime,harness_cycle50 as cycle,harness_release50 as release,
    harness_forge as forge, harness_timing36 as timing,rsi_evidence as ev)
from test_harness_branch50 import setup
from test_harness_cycle50 import start, task, outcome, metrics


def parent(i=1):
    return dict(metrics=metrics(i), diagnosis={'mechanism':'logic_depth'})


def example(i=3, **overrides):
    data=dict(arm='ON',family=str(i),wave=0,version=learn.VERSION,
              shape=learn.shape(parent(i)),layout=metrics(i)['gds'],knobs=[1,50],
              won=False,gain=0.,risks=['setup_wns'],estimate=.01,worst_estimate=.01,cost=.6,evidence=ev.digest(i))
    return learn._signed(dict(data,**overrides))


def estimates(spec, gain=.01):
    base=dict(setup_tns=-200.,setup_wns=-40.,hold_tns=0.,hold_wns=2.)
    return {k:dict(before=base,after=dict(base,setup_tns=-200.*(1-gain)),source='db',
                   rc=0,program=timing.digest(forge.tcl(p))) for k,p in spec['programs'].items()}


@pytest.mark.parametrize('edit',[dict(family='current'),dict(wave=1),dict(wave=2),
    dict(arm='OFF'),dict(version='unknown'),dict(layout=metrics(1)['gds'])])
def test_no_feedback_from_unrelated_or_future_record(edit):
    with pytest.raises(ValueError):
        learn.context('current',1,parent(),[example(**edit)])


def test_no_double_vote_or_edited_prior():
    for rows in ([example(),example()], [dict(example(),won=True)]):
        with pytest.raises(ValueError):learn.context('x',1,parent(),rows)


@pytest.mark.parametrize('reason,mods',[
    ('protect_worst',{}),('reduce_footprint',{'risks':['hold_tns']}),
    ('reduce_footprint',{'risks':['drc']}),('expand_coverage',{'risks':['no_gain']}),
    ('transfer_verified',{'won':True,'risks':[]})])
def test_counterproposal_uses_one_local_hypothesis(reason,mods):
    ctx=learn.context('x',1,parent(),[example(**mods)])
    spec=learn.propose(ctx)
    assert spec['reason']==reason
    assert len(spec['programs'])==len({forge.tcl(p) for p in spec['programs'].values()})==3
    assert {'m1_p1','m1_p50'}<=set(spec['programs'])


def test_signed_win_or_strong_probe_prevents_weak_miss_stop():
    cases=[([],False),([example()],False),([example(),example(5)],True),
           ([example(),example(5,won=True,risks=[])],False)]
    for records,stop in cases:
        ctx=learn.context('current',1,parent(),records)
        spec=learn.propose(ctx)
        weak=learn.choose(ctx,spec,{'m1_p50':estimates(spec)['m1_p50']})
        assert (weak['reason']=='repeated_weak_misses')==stop
        assert learn.choose(ctx,spec,estimates(spec,.15))['selected']


@pytest.mark.parametrize('field,value',[('hold_tns',-.1),('setup_wns',-41.),('hold_wns',-.1)])
def test_large_estimated_tns_gain_cannot_override_other_losses(field,value):
    ctx=learn.context('x',0,parent(),[])
    spec=learn.propose(ctx)
    rows=estimates(spec,.7)
    for r in rows.values():r['after'][field]=value
    assert learn.choose(ctx,spec,rows)['selected'] is None


@pytest.mark.parametrize('field', ['program','source','before'])
def test_forbid_mixed_probe_evidence(field):
    ctx=learn.context('x',0,parent(),[])
    spec=learn.propose(ctx)
    probes=estimates(spec)
    row=probes['m1_p1']
    row[field]=dict(row[field],setup_wns=-41) if field=='before' else 'wrong'
    with pytest.raises(ValueError):learn.choose(ctx,spec,probes)


@pytest.mark.parametrize('defect,screened,accepted',[(None,False,True),('drc',False,False),
    ('hold',True,False),('power',True,False),('setup',True,False)])
def test_screen_only_rejects_and_recovery_restores(setup,defect,screened,accepted):
    pipe,path,old=setup
    pipe.defect=defect
    ctx=learn.context('f',0,old,[])
    spec=learn.propose(ctx)
    plan=learn.choose(ctx,spec,estimates(spec))
    prog=spec['programs'][plan['selected']]
    r=branch.run(pipe,'job','design',path,old,prog,limit_s=60,period_ps=125,screen=True)
    assert r['accepted']==accepted and r['verified']!=screened
    assert len(pipe.calls)==(1 if screened else 2)
    assert branch.native.observe(path)==old and r['kept'] is False
    arm=dict(name='ON',result=r,plan=plan,program=prog,proposal=spec,cpu=21)
    label=learn.feedback('f',0,old,100.,arm)
    assert label['won']==accepted and label['evidence']==r['proof']
    assert learn.feedback('f',0,old,100.,dict(arm,error='timeout')) is None
    with pytest.raises(ValueError):learn.feedback('f',0,old,100.,dict(arm,name='OFF'))
    with pytest.raises(ValueError):learn.feedback('f',0,old,100.,dict(arm,result=dict(r,proof='bad')))


def test_changed_proposer_is_in_a_separate_runtime_scope(monkeypatch,tmp_path):
    monkeypatch.setenv('R2G_RSI_MODE','observe')
    monkeypatch.setenv('R2G_RSI_HOME',str(tmp_path))
    monkeypatch.setenv('R2G_RSI_PROPOSER','classic')
    old=runtime.Runtime()
    monkeypatch.setenv('R2G_RSI_PROPOSER','family51')
    new=runtime.Runtime()
    assert old.policy!=new.policy and not old.targeted and new.targeted
    assert runtime.scope_id(125,targeted=True)!=runtime.scope_id(125)
    monkeypatch.setenv('R2G_RSI_PROPOSER','other')
    with pytest.raises(ValueError):runtime.Runtime()


@pytest.mark.parametrize('index,unchanged',[(3,'critical.tcl'),(4,'candidate.tcl')])
def test_targeted_rollback_preserves_unrelated_script_and_revalidates(tmp_path,index,unchanged):
    c=cycle.Cycle(tmp_path,scope=ev.digest('paid'),budget_s=3000,targeted=True)
    task(c,1)
    previous=task(c,2)['trial']
    t,a=start(c,index)
    failed=dict(metrics(index),gds=ev.digest('other-gds'),report=ev.digest('other-report'),
                setup_wns=-25.)
    conflict=dict(hook=t['hook'],program=a['program'],metrics=failed)
    result=c.end(t,outcome(t,index,accepted=False,kept=False,gain=0.,reason='setup_wns',conflict=conflict))
    assert result['result']=='rejected'
    current=task(c,7)['trial']
    with closing(c.connect()) as db:
        old=c.load(db,previous)
        card=c.load(db,current)
    assert release.verify(card)==card and card['proposer']=='family51'
    assert card['files'][unchanged]==old['files'][unchanged]
    assert card['files'][t['hook']]!=old['files'][t['hook']]
    assert c.snapshot()['wins']==[]
    assert json.loads(card['files']['recipe.json'])['revisions'][0]['cause']=='protect_worst'
    with pytest.raises(ValueError):release.verify(dict(card,proposer='classic'))


@pytest.mark.parametrize('changes',[{'knobs':[1,1]},{'cost':.01},{'worst_estimate':.09}])
def test_weak_misses_need_two_expensive_and_comparable_failures(changes):
    ctx=learn.context('x',1,parent(),[example(),example(5,**changes)])
    bank=learn.propose(ctx)
    trial={'m1_p50':estimates(bank)['m1_p50']}
    assert learn.choose(ctx,bank,trial)['selected']=='m1_p50'


@pytest.mark.parametrize('p',[1,2,3,4,10,50,100])
def test_minimum_coverage_never_expands_after_physical_loss(p):
    ctx=learn.context('x',1,parent(),[example(knobs=[1,p],risks=['drc'])])
    bank=learn.propose(ctx)
    assert bank['programs'][bank['proposal_key']]['steps'][0][2]<=p


@pytest.mark.parametrize('cause',['identical_layout','infrastructure','wrong_hook'])
def test_unsupported_loss_cannot_poison_next_settlement(tmp_path,cause):
    c=cycle.Cycle(tmp_path,scope=ev.digest(cause),budget_s=3000,targeted=True)
    task(c,1)
    task(c,2)
    t,a=start(c,3)
    old=dict(metrics(3),report=ev.digest('new-report'))
    if cause=='wrong_hook':old.update(setup_wns=-23.,gds=ev.digest('new-gds'))
    conflict=None if cause=='infrastructure' else dict(hook='critical.tcl' if cause=='wrong_hook'
             else t['hook'],program=a['program'],metrics=old)
    c.end(t,outcome(t,3,accepted=False,kept=False,gain=0.,reason=cause,conflict=conflict))
    assert task(c,7)['result']=='deferred'
    state=c.snapshot()
    assert not state['pending'] and not state['trial'] and state['spent']==50
    assert all('conflict' not in row for row in state['observations'])


def test_invalid_proposal_cannot_roll_back_accounting(tmp_path,monkeypatch):
    c=cycle.Cycle(tmp_path,scope=ev.digest('bad-proposal'),budget_s=3000,targeted=True)
    task(c,1)
    def broken(*args,**kwargs):
        raise ValueError('bad evidence')
    monkeypatch.setattr(cycle,'release_plan',broken)
    assert task(c,2)['result']=='proposal_invalid'
    state=c.snapshot()
    assert len(state['receipts'])==2 and not state['pending'] and not state['trial']


@pytest.mark.parametrize("n",[1,2,4])
def test_local_tns_and_wns_take_precedence_over_unrelated_failures(n):
    records=[example(i+3,knobs=[1,1],cost=.5,estimate=.08) for i in range(n)]
    ctx=learn.context('current',1,parent(),records)
    bank=learn.propose(ctx)
    assert bank['proposal_key']=='m2_p2'
    trials=estimates(bank)
    trials['m1_p1']['after'].update(setup_tns=-197.19743,setup_wns=-39.921628)
    trials['m2_p2']['after'].update(setup_tns=-197.20195,setup_wns=-39.964997)
    plan=learn.choose(ctx,bank,trials)
    assert plan['selected']=='m1_p1'
    assert plan['dominated_by']['m2_p2']==['m1_p1']
    assert (plan['scores']['m1_p1']['correction']<0)==(n>1)
    assert learn.choose(ctx,bank,dict(reversed(list(trials.items()))))==plan


@pytest.mark.parametrize('won',[True,False])
def test_single_precedent_explores_without_overriding_estimate(won):
    ctx=learn.context('current',1,parent(),[example(knobs=[1,1],won=won)])
    bank=learn.propose(ctx)
    trials=estimates(bank)
    trials['m1_p1']['after'].update(setup_tns=-190.)
    trials['m1_p50']['after'].update(setup_wns=-38.)
    plan=learn.choose(ctx,bank,trials)
    assert plan['scores']['m1_p1']['correction']==0.
    assert not plan['dominated_by']['m1_p1'] and not plan['dominated_by']['m1_p50']
    assert plan['selected']=='m1_p1'


def test_no_prior_version_votes_after_ranking_change():
    with pytest.raises(ValueError):
        learn.context('current',1,parent(),[example(version="asap7-rvt-ff-125ps-setup-51.2")])
