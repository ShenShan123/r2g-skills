"""Replay actual scratch ancestry separately from the retained trajectory."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from tests.test_feedback_compensation import row, SLEW, SETUP
from asap7_feedback_stream import measured_facts, save, read, sha
from feedback_compensation import assess, settle
from feedback_planner import make_fact, read_state


def trajectory(tmp_path, *, recover=True, extra=False, limit=3):
    host = SimpleNamespace(ROOT=tmp_path, LIMIT=limit, MENU=[SLEW,SETUP],
                           verify_head=lambda ctx,r: None, headroom=lambda ctx,r:.10)
    ctx = SimpleNamespace(name='design')
    folder = tmp_path/'episode'
    folder.mkdir()
    events = []

    def db(path,parent=None,action=None,**metrics):
        path.mkdir()
        result = dict(row(str(path),parent,action,**metrics), name=ctx.name,cost=dict(wall_s=1.),
                      out=str(path),odb=str(path/'trial.odb'))
        save(path/'result.json',result)
        if parent:
            source = Path(parent['out'])/'result.json'
            save(path/'inputs.json',dict(source_odb=parent['odb'],
                files={str(source):sha(source),parent['odb']:parent['odb_sha256']}))
        return result

    root = db(tmp_path/'initial',slew=20,w=100,t=1000,n=20)

    def edit(parent,action,**metrics):
        i = len(events)+1
        path = folder/f'edit-{i}'
        trial = db(path,parent,action,**metrics)
        fact = make_fact('group','scope',root,parent,trial,sha(path/'result.json'))
        active = trial if fact['measurement']['keep'] else parent
        events.append(dict(i=i,action=action,decision=dict(route='local',action=action),
                           carried=False,receipt=str(path.relative_to(tmp_path)),
                           cost=trial['cost'],from_odb=parent['odb_sha256'],before=read_state(parent),
                           attempt=read_state(trial),feedback=fact,outcome=fact['measurement']['outcome'],
                           active_odb=active['odb_sha256'],verified_retained=True,
                           active=read_state(active),rolled_back=not fact['measurement']['keep']))
        return trial

    first = edit(root,SLEW,w=101,t=999,n=20,area=101)
    offer = assess(root,root,first,remaining=limit-1,headroom=.10,candidates=host.MENU)
    events[0]['offer'] = offer
    last = edit(first,SETUP,area=103,**({} if recover else dict(w=100.5,t=950,n=18)))
    outcome = settle(root,root,first,last,offer)
    assert outcome['keep'] is recover and events[1]['feedback']['measurement']['keep']
    active = last if recover else root
    follow = events[1]
    follow['decision']['isolation'] = offer.copy()
    follow['feedback']['branch_only'] = True
    follow.update(settlement=outcome,rolled_back=not recover,active_odb=active['odb_sha256'],
                  active=read_state(active))
    if extra:
        active = edit(active,SETUP)
    episode = dict(events=events,attempts=len(events),final=read_state(active),
                   status='STAGE_CLEAR' if active is not root else 'RESIDUAL',
                   final_odb=active['odb_sha256'])

    def replay():
        # Mutate both event copies in adversarial tests. Agreement between
        # the two JSON files alone cannot validate any decision.
        issued = [e for e in events if 'receipt' in e]
        for i,event in enumerate(issued,1):
            (folder/f'feedback-{i}.json').write_text(json.dumps(event))
        return measured_facts(host,ctx,root,folder,episode,'group','scope')
    return replay,host,episode


@pytest.mark.parametrize('recover,extra',[(True,False),(False,False),(False,True)])
def test_branch_parent_and_live_parent_are_distinct(tmp_path,recover,extra):
    replay,_,episode = trajectory(tmp_path,recover=recover,extra=extra)
    rows = replay()
    assert len(rows) == episode['attempts']
    assert rows[0]['measurement']['outcome']=='regression'
    assert rows[1]['parent']==rows[0]['output'] and rows[1]['branch_only'] is True
    assert rows[1]['measurement']['keep']
    assert episode['events'][1]['rolled_back'] is (not recover)
    if extra:
        assert rows[2]['parent']==rows[0]['parent'] and 'branch_only' not in rows[2]


@pytest.mark.parametrize('bad', ['missing','gap','duplicate','route','action','offer','room','remaining',
                                 'marker','settlement','retained','fake_parent','source','budget','count',
                                 'no_offer','declined','reused','physical_outcome'])
def test_reject_unpaired_or_relabelled_compensation(tmp_path,bad):
    replay,host,episode = trajectory(tmp_path,recover=False,extra=bad=='reused',limit=4)
    events = episode['events']
    first,follow = events[:2]
    if bad=='missing': events.pop()
    if bad=='gap': events.insert(1,dict(i=2,outcome='invalid_decision'))
    if bad=='duplicate': follow['offer']=first['offer']
    if bad=='route': follow['decision']['route']='assisted'
    if bad=='action': follow['decision']['action']=dict(SETUP,margin=200)
    if bad=='offer': follow['decision']['isolation']['binding']='wrong'
    if bad=='room': host.headroom=lambda ctx,r:.20
    if bad=='remaining': host.LIMIT=3
    if bad=='marker': follow['feedback'].pop('branch_only')
    if bad=='settlement': follow['settlement']['keep']=True
    if bad=='retained': follow['active_odb']=follow['feedback']['output_odb']
    if bad=='fake_parent': follow['from_odb']=first['from_odb']
    if bad=='source':
        path=tmp_path/follow['receipt']/'inputs.json'
        src=read(path)
        src['source_odb']=str(tmp_path/'initial/trial.odb')
        path.write_text(json.dumps(src))
    if bad=='budget': host.LIMIT=1
    if bad=='count': episode['attempts']=1
    if bad=='no_offer': first.pop('offer')
    if bad=='declined': first['offer']=dict(eligible=False)
    if bad=='reused': events[2]['offer']=first['offer']
    if bad=='physical_outcome': follow['outcome']='regression'
    with pytest.raises(ValueError):
        replay()


def test_declined_offer_preserves_ordinary_rollback(tmp_path):
    replay,_,episode=trajectory(tmp_path,recover=False)
    episode['events'].pop()
    episode['events'][0]['offer']=dict(eligible=False,reason='no_remaining_step',action=None)
    episode['attempts']=1
    (tmp_path/'episode/edit-2').rename(tmp_path/'not-executed')
    assert len(replay())==1
