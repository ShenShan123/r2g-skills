"""Blind prefix, actual branches and feedback publication without a model or process."""
from pathlib import Path
from types import SimpleNamespace
import sys

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from tests.test_feedback_planner import fact,state,p,A,B,SCOPE
from asap7_feedback_stream import Stream,sha,save,read


def batch(tmp_path):
    names = ['n1','n2']
    register = dict(stream_order=names,tasks={n:dict(design='group'+n) for n in names},
                    scope=SCOPE,write_back=False,formal_launch_allowed=False,carry_prior=False,
                    paper_data=False,strict='UNKNOWN')
    base=tmp_path/'initial'
    base.mkdir()
    root=dict(state('initial'),out=str(base),odb=str(base/'trial.odb'))
    save(base/'result.json',root)
    pool=[fact('d1',setup=0),fact('d2',setup=2)]
    host=SimpleNamespace(ROOT=tmp_path,ARMS=['R2G','RECIPE','TEHM'],REG=tmp_path/'protocol.json',
        INVENTORY=tmp_path/'inventory.json', MENU=[A,B],LIMIT=3,acquire=lambda:pool,
        scene=lambda n:SimpleNamespace(name=n,binding='fixed'),verify_start=lambda n,ctx:root,
        verify_head=lambda ctx,row:None)
    save(host.REG,register)
    save(host.INVENTORY,dict(projects={n:n for n in names}))
    save(tmp_path/'experience.json',pool)
    stream=Stream(host,register)
    prefix=stream.seed()
    for arm in host.ARMS:
        d=tmp_path/'episodes'/('n1-'+arm)
        d.mkdir(parents=True)
        events=[]
        current=root
        if arm=='TEHM':
            for i,(act,s) in enumerate([(A,5),(B,9),(A,0)],1):
                path=d/f'edit-{i}'
                path.mkdir()
                attempt=dict(state(str(i),setup=s,parent=current,action=act),name='n1',
                             out=str(path),odb=str(path/'trial.odb'))
                save(path/'result.json',attempt)
                old=Path(current['out'])/'result.json'
                save(path/'inputs.json',dict(source_odb=current['odb'],
                    files={str(old):sha(old),current['odb']:current['odb_sha256']}))
                fb=p.make_fact('groupn1',SCOPE,root,current,attempt,sha(path/'result.json'))
                chosen=attempt if fb['measurement']['keep'] else current
                e=dict(i=i,carried=False,receipt=str(path.relative_to(tmp_path)),
                       action=act,cost=attempt['cost'],from_odb=current['odb_sha256'],
                       before=p.read_state(current),attempt=p.read_state(attempt),feedback=fb,
                       outcome=fb['measurement']['outcome'],active_odb=chosen['odb_sha256'],
                       verified_retained=True,active=p.read_state(chosen),rolled_back=chosen is current)
                save(d/f'feedback-{i}.json',e)
                events.append(e)
                current=chosen
        save(d/'result.json',dict(arm=arm,task='n1',registration=sha(host.REG),context='fixed',
                prefix=prefix,strict='UNKNOWN',write_back=False,formal_launch_allowed=False,paper_data=False,
                events=events,attempts=len(events),status='STAGE_CLEAR' if events else 'RESIDUAL',
                final=p.read_state(current),final_odb=current['odb_sha256']))
    return stream,prefix


def test_stream_seals_negative_and_retains_progress(tmp_path):
    stream,prefix=batch(tmp_path)
    assert len(stream.view('n1',prefix))==2
    with pytest.raises(FileNotFoundError):stream.view('n2',prefix)
    newer=stream.publish('n1',prefix)
    pool=stream.view('n2',newer)
    assert len(pool)==5 and [x['measurement']['outcome'] for x in pool[-3:]]==['partial','regression','clear']
    assert pool[-1]['parent']==pool[-2]['parent']==pool[-3]['output']
    assert len(stream.book.snapshot(newer,exclude='groupn1'))==2
    with pytest.raises(ValueError):stream.view('n1',newer)
    with pytest.raises(ValueError):stream.view('n2',prefix)
    with (tmp_path/'episodes/n1-RECIPE/result.json').open('a') as f:f.write(' ')
    with pytest.raises(ValueError):stream.view('n2',newer)


@pytest.mark.parametrize('case',['interrupted','another','omitted','alias','parent','relabeled'])
def test_invalid_transition_cannot_enter_stream(tmp_path,case):
    stream,prefix=batch(tmp_path)
    folder=tmp_path/'episodes/n1-TEHM'
    path=folder/'result.json'
    episode=read(path)
    if case=='interrupted':episode['status']='TECHNICAL'
    if case=='another':episode['prefix']='wrong'
    if case=='omitted':episode['events'].pop(1)
    if case=='alias':episode['events'][1]['receipt']=episode['events'][0]['receipt']
    if case=='parent':
        with (folder/'edit-1/result.json').open('a') as f:f.write(' ')
    if case=='relabeled':
        episode['events'][1]['feedback']['measurement']['keep']=True
    path.unlink()
    save(path,episode)
    with pytest.raises(ValueError):stream.publish('n1',prefix)
    assert stream.book.latest()==prefix
