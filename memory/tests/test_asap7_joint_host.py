"""The actual DEV host must retain the old layout through a scratch edit."""
from pathlib import Path
from types import SimpleNamespace
import sys
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from tests.test_feedback_compensation import row, SLEW, SETUP
import asap7_feedback_dev as host
from asap7_feedback_stream import measured_facts

p=host.planner


def experience():
    pool=[]
    for g in ('a','b'):
        root=row(g,slew=20,w=100,t=1000,n=20)
        one=dict(row(g+'1',root,SLEW,w=90,t=900,n=20),cost={'wall_s':1.})
        two=dict(row(g+'2',one,SETUP),cost={'wall_s':1.})
        pool+= [p.make_fact(g,'dev',root,root,one,g+'-a'),
                p.make_fact(g,'dev',root,one,two,g+'-b')]
    return pool


@pytest.mark.parametrize('recover,arm',[(True,'TEHM'),(False,'TEHM'),(False,'RECIPE')])
def test_isolated_trial_is_bound_billed_and_checked(monkeypatch,tmp_path,recover,arm):
    root=tmp_path/'initial'
    root.mkdir()
    base=dict(row('base',slew=20,w=100,t=1000,n=20),out=str(root),odb=str(root/'trial.odb'))
    host.save(root/'result.json',base)
    book=tmp_path/'experience.json'
    host.save(book,experience())
    reg=dict(scope='dev',joint_planning=True,available_online=0,carry_prior=False,
             write_back=False,formal_launch_allowed=False,inputs={book.name:host.sha(book)})
    monkeypatch.setattr(host,'ROOT',tmp_path)
    monkeypatch.setattr(host,'verify_start',lambda n,ctx:base)
    monkeypatch.setattr(host,'verify_head',lambda ctx,head:None)
    monkeypatch.setattr(host,'headroom',lambda ctx,head:.10)
    monkeypatch.setattr(host.paths,'observe',lambda *args:dict(status='UNKNOWN'))
    parents=[]
    def measure(ctx,d,action,parent,inspect_paths):
        assert inspect_paths
        parents.append(parent)
        assert action==[SLEW,SETUP][len(parents)-1]
        d.mkdir()
        before=Path(parent['out'])/'result.json'
        host.save(d/'inputs.json',dict(source_odb=parent['odb'],files={
            str(before):host.sha(before), parent['odb']:parent['odb_sha256']}))
        metrics=(dict(w=101,t=999,n=20) if len(parents)==1
                 else {} if recover else dict(w=100.5,t=950,n=18))
        result=dict(row(d.name,parent,action,area=100+len(parents),**metrics),
                    out=str(d),odb=str(d/'trial.odb'),name=ctx.name,cost=dict(wall_s=2.))
        host.save(d/'result.json',result)
        return result
    monkeypatch.setattr(host.eda,'step',measure)
    events=[]
    ctx=SimpleNamespace(name='target',binding=base['binding'])
    result=host.evaluate(tmp_path,ctx,'target',arm,reg,events)
    assert result['calls']==0 and result['attempts']==len(parents)==(2 if arm=='TEHM' else 1)
    assert events[0]['rolled_back'] and events[0]['active_odb']==base['odb_sha256']
    if arm=='TEHM':
        assert events[1]['settlement']['keep'] is recover
        assert parents[1]['odb_sha256']==events[0]['attempt']['layout']
        assert events[1]['feedback']['branch_only']
    assert result['final_odb']==(p.digest('edit-2') if recover else base['odb_sha256'])
    facts=measured_facts(host,ctx,base,tmp_path,dict(result,events=events),'target','dev')
    assert len(facts)==len(parents) and sum(f['wall_s'] for f in facts)==2*len(parents)
