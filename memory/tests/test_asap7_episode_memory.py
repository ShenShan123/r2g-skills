import sys
from pathlib import Path
from dataclasses import replace
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from tests.test_asap7_slew_trial import sample, coverage
import asap7_episode_memory as policy
from asap7_threeway import CAP, KNOB

scope='d'*64
a=policy.Effect('src-a',scope,'1'*64,'2'*64,'SS',20,0,'clear',1,.01,.1,2)
b=replace(a,group='src-b',state='3'*64,proof='4'*64)


def plan(evidence, session=(), **options):
    man,probe,live,args=sample()
    man['allowlist'][CAP]=dict(type='enum',values=['20','40'])
    pub=dict(set={KNOB:'20', CAP:'20'},unset=[],applicable_check='timing',rerun_from='route')
    ctx=dict(manifest=man,probe=probe,baseline=live,reference=coverage(8,10),
             public=dict(public=[pub],public_plan=dict(task_policy_gate_ok=True)),binding=args['binding'])
    return policy.plan(ctx,group='target',scope=scope,effects=evidence,session=session,
                       area_headroom=options.pop('area_headroom',.03),**options)


@pytest.mark.parametrize('other',[a,replace(b,group=a.group),replace(b,group='target'),
    replace(b,scope='a'*64),replace(b,state='a'*64),replace(b,corner='FF'),
    replace(b,cap=20),replace(b,result='no_progress',gain=0)])
def test_no_support_by_replay_different_edit_or_identity(other):
    assert plan([a,other])['step']=='agent_or_new_diagnosis'


def test_switch_only_for_reproducible_outcome_and_current_evidence():
    earlier=replace(a,group='target',state='a'*64,result='no_progress',corner='FF',gain=0)
    r=plan([a,a,b],[earlier])
    assert r['suggest']=={'slew':20,'cap':0} and r['changed_view']
    assert not r['automatic_execution'] and not r['write_back']
    assert plan([a,b],[replace(earlier,corner='SS')])['step']=='agent_or_new_diagnosis'
    assert plan([a,b],current='stale')['step']=='reprobe_before_reuse'
    assert plan([a,b],area_headroom=.005)['step']=='agent_or_new_diagnosis'
    with pytest.raises(ValueError):
        plan([a,replace(a,group='duplicate')])


def test_benefit_can_outweigh_edit_size_and_update_on_new_risk():
    e1,e2=replace(a,gain=.5,result='partial'), replace(b,gain=.4,result='partial')
    e3,e4=replace(a,proof='5'*64,slew=40),replace(b,proof='6'*64,slew=40)
    assert plan([e1,e2,e3,e4])['suggest']['slew']==40
    assert plan([e1,e2,e3,replace(e4,area_growth=.15)])['suggest']['slew']==20


@pytest.mark.parametrize('count,step',[(0,'stop_slew_only'),(2,'keep_and_reprobe'),(10,'restore_and_replan')])
def test_phase_contract(count,step):
    r,t=coverage(10,4),coverage(count,6)
    kw=dict(same_inputs=True,area_ok=True,routed_grt='a'*64)
    assert policy.transition(r,t,**kw)==step
    e=policy.measured_effect('one',scope,'a'*64,'b'*64,dict(slew=20,cap=0),r,t,**kw)
    assert e.gain==pytest.approx(1-count/10) and not e.evidence()['admitted_positive']
    t['metrics']['SS']['unannotated']+=1
    assert policy.transition(r,t,**kw)=='hold_for_evidence'
    assert policy.measured_effect('one',scope,'a'*64,'b'*64,dict(slew=20,cap=0),r,t,**kw) is None
