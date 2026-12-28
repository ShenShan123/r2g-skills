"""Retained outcomes and raw isolated measurements intentionally disagree."""
from copy import deepcopy

import pytest

from test_feedback_planner import choose, fact, SCOPE, p
from test_feedback_compensation import row, SLEW, SETUP, OPTIONS, gate
from test_asap7_feedback_stream_compensation import trajectory
import feedback_sequences as seq


def pair(group, *, worst=97):
    root=row(group,slew=20,w=100,t=1000,n=20)
    mid=row(group+'-mid',root,SLEW,w=90,t=1010,n=20)
    post=row(group+'-post',mid,SETUP,w=worst,t=900,n=18)
    for entry in (mid,post):
        entry['cost']=dict(wall_s=1)
    first=p.make_fact(group,SCOPE,root,root,mid,p.digest(mid))
    last=p.make_fact(group,SCOPE,root,mid,post,p.digest(post))
    last['branch_only']=True
    offer=gate.assess(root,root,mid,**OPTIONS)
    settled=gate.settle(root,root,mid,post,offer)
    return root,mid,post,first,last,settled


def test_retained_compensation_does_not_become_an_initial_state_or_count_as_failure():
    _,_,post,first,last,result=pair('target')
    assert not first['measurement']['keep'] and not last['measurement']['keep'] and result['keep']
    # Public replay format includes the confirmed compound status separately.
    past=[first,dict(last,compensated=True)]
    pool=[fact(g,SETUP,setup=0) for g in ('a','b')]
    state=p.read_state(post)
    assert not list(seq.matches(state,pool,past))
    for arm in ('TEHM','RECIPE'):
        decision=choose(pool,actions=[SETUP],state=state,past=past,arm=arm)
        assert decision['route']!='local'
        item=decision['ranking'][0]
        assert item['related_failures']==0 and not item['exact']
        assert item['prior_partial_without_repeat_evidence']


@pytest.mark.parametrize('recover',[True,False])
def test_stream_rebuild_records_settlement_without_relabelling_edge(tmp_path,recover):
    replay,_,episode=trajectory(tmp_path,recover=recover)
    before=deepcopy(episode)
    first,last=replay()
    assert episode==before
    assert last['measurement']==episode['events'][1]['feedback']['measurement']
    assert last['compensated'] is recover and seq.branch_linked(first,last)
    assert not seq.linked(first,last)
    assert seq.retained(last) is recover


def test_recovery_only_uses_verified_paired_evidence_on_the_matching_edge():
    root,mid,_,first,_,_=pair('target')
    donors=[]
    for g in 'ab':
        _,_,_,s,t,settled=pair(g)
        donors.extend([s,seq.settlement_view(s,t,settled)])
    opts=dict(state=p.read_state(root),isolated=mid,actions=[SETUP],past=[first],group='target',
              scope=SCOPE,headroom=.10,authorize=lambda a,s: True)
    assert p.recovery_menu(pool=donors,**opts)==[SETUP]
    assert not p.recovery_menu(pool=donors[:2],**opts)
    assert not p.recovery_menu(pool=donors,**dict(opts,authorize=lambda a,s: False))
    for field,value in [('parent_odb','elsewhere'),('proof','rebound'),('compensated',False),
                        ('settlement_pair','bad'),('scope','elsewhere')]:
        corrupt=donors[:-1]+[dict(donors[-1],**{field:value})]
        assert not p.recovery_menu(pool=corrupt,**opts)
    _,_,_,s,t,settled=pair('c',worst=101)
    assert not settled['keep']
    rejected=donors[:2]+[s,seq.settlement_view(s,t,settled)]
    assert not p.recovery_menu(pool=rejected,**opts)


def test_new_electrical_fault_after_clear_produces_warning_not_permission():
    root=row('target',slew=2)
    other=row('other',slew=2)
    child=row('trial',other,SLEW)
    child['metrics']['SS']['cap']=1
    child['cost']=dict(wall_s=1)
    f=p.make_fact('a',SCOPE,other,other,child,p.digest(child))
    assert f['measurement']['new']==['SS.cap'] and not f['measurement']['worsened']
    state=p.read_state(root)
    response=choose([f],state=state,actions=[SLEW])
    assert response['route']=='assisted'
    assert response['hint']==dict(protect=['SS.cap'],historical_tradeoff=['SS.slew'])
    assert choose([f],arm='RECIPE',state=state,actions=[SLEW])['route']=='solve'


def test_host_keeps_settled_context_across_invalid_reply_without_index(monkeypatch,tmp_path):
    """Real host loop, mocked tool output and provider. The third local edit never launches."""
    from types import SimpleNamespace
    import asap7_feedback_dev as host

    root,mid,post,_,_,_=pair('target')
    root['out']=str(tmp_path)
    ctx=SimpleNamespace(name='target',binding=root['binding'])
    pool=[]
    for group in ('a','b'):
        base=row(group,slew=20,w=100,t=1000,n=20)
        kept=row(group+'1',base,SLEW,w=90,t=900,n=20)
        clear=row(group+'2',kept,SETUP)
        for parent,child in ((base,kept),(kept,clear)):
            child['cost']=dict(wall_s=1)
            pool.append(p.make_fact(group,SCOPE,base,parent,child,p.digest(child)))
        # An unrelated entry-only action must not authorize the third step.
        pool.append(fact('other'+group,SETUP,setup=0))
    host.save(tmp_path/'experience.json',pool)
    reg=dict(inputs={'experience.json':host.sha(tmp_path/'experience.json')},
             scope=SCOPE,available_online=3,joint_planning=True,carry_prior=False,
             formal_launch_allowed=False,write_back=False)
    class Fake:
        calls=0
        def remaining(self):return 3-self.calls
        def call(self,*a,**kw):
            self.calls+=1
            return ('invalid' if self.calls==1 else '{"stop":true}'),dict(repair_turn_id=self.calls)

    steps=iter((mid,post))
    def step(ctx,path,*,parent,action,**kw):
        path.mkdir()
        trial=dict(next(steps),out=str(path))
        assert parent['odb_sha256']==trial['parent_sha256'] and trial['action']==action
        host.save(path/'result.json',trial)
        return trial
    monkeypatch.setattr(host,'ROOT',tmp_path)
    monkeypatch.setattr(host,'verify_start',lambda *a:root)
    monkeypatch.setattr(host,'verify_head',lambda *a:None)
    monkeypatch.setattr(host,'headroom',lambda *a:.10)
    monkeypatch.setattr(host,'gateway',lambda *a:Fake())
    monkeypatch.setattr(host.paths,'observe',lambda *a:None)
    monkeypatch.setattr(host.eda,'step',step)
    events=[]
    result=host.evaluate(tmp_path,ctx,'target','TEHM',reg,events)
    assert result['calls']==result['attempts']==2 and result['final_odb']==post['odb_sha256']
    follow=events[1]
    assert follow['settlement']['keep'] and not follow['feedback']['measurement']['keep']
    assert 'compensated' not in follow['feedback']
    assert events[2]['outcome']=='invalid_decision'
    for ev in events[2:]:
        assert ev['decision']['route']!='local'
        item=next(x for x in ev['decision']['ranking'] if x['action']==SETUP)
        assert item['related_failures']==0 and not item['exact']
