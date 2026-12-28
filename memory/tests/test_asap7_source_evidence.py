"""Integrity boundaries for advisory order probes and the execution donor pool."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import asap7_engineering as bank


def project(source='/work/tree/work/_downloads/RepoA/rtl/module.v'):
    return dict(top='top',design='candidate',source_rtl={'some.v':'abc'},origin=[source])


def test_last_work_segment_and_cross_pool_ownership():
    target=bank.identity(project())
    assert target['groups']==['repoa']
    owner=dict(top='other',design='other',groups=['https://github.com/Org/RepoA.git'],rtl=['different'])
    assert not bank.independent(target,owner)
    owner['groups']=['https://github.com/Org/RepoB']
    assert bank.independent(target,owner)
    owner['rtl']=['abc']
    assert not bank.independent(target,owner)
    assert bank.identity(project('/work/repo/work/rtl.v')) is None


def test_cross_pool_overlap_is_not_an_extra_vote():
    owner=bank.identity(project())
    donor=dict(top='donor',design='d',groups=['different'],rtl=['shared'])
    other=dict(top='other',design='other',groups=['clean'],rtl=['ok'])
    rows=[dict(owner=x,proof=str(i)) for i,x in enumerate(
         [owner,dict(owner,rtl=['shared']),dict(owner,groups=['different']),other])]
    kept,excluded=bank._separate(rows,{'d':donor})
    assert kept==[rows[0],rows[3]]
    assert [x['proof'] for x in excluded]==['1','2']
    assert all(x['donors']==['d'] for x in excluded)


def test_independent_donor_urls_must_have_distinct_physical_inputs():
    ids={
        'd':dict(top='t1',design_id='d',verified_ip_key='https://github.com/org/RepoA#t1',
                 core_rtl_sha256={'a.v':'a'},source_odb_sha256='first'),
        'g':dict(top='t2',design_id='g',verified_ip_key='https://github.com/org/RepoB#t2',
                 core_rtl_sha256={'b.v':'b'},source_odb_sha256='second'),
    }
    tasks={n:dict(group=r['verified_ip_key'].split('#')[0],odb_hash=r['source_odb_sha256']) for n,r in ids.items()}
    assert bank._donors(ids,tasks)['g']['groups']==['repob']
    ids['g']['core_rtl_sha256']={'renamed.v':'a'}
    with pytest.raises(ValueError):
        bank._donors(ids,tasks)
    with pytest.raises(ValueError):
        bank._donors(ids,{'d':tasks['d']})


@pytest.mark.parametrize('reason',['chain','cost','duplicate','proof'])
def test_interrupted_probe_binds_prefix_and_keeps_unknown(tmp_path,monkeypatch,reason):
    archive=tmp_path
    home=archive/'M'/ 'TS'
    root={'status':'MEASURED'}
    ledger={}
    for name,status,seconds in [('first','MEASURED',3.),('second','UNKNOWN',5.)]:
        folder=home/name
        folder.mkdir(parents=True)
        (folder/'result.json').write_text(status)
        ledger[str(folder.relative_to(archive))]=dict(status=status,wall_s=str(seconds))
    record=dict(group='P95',TS='UNKNOWN',TS_proof='',TS_reason='test')
    def trial(parent,action,folder):
        if folder.name=='second':
            assert parent['seconds']==3.
        return dict(status=(folder/'result.json').read_text(),
                    cost=dict(wall_s=3. if folder.name=='first' else 5.),
                    seconds=3. if folder.name=='first' else 5.)
    monkeypatch.setattr(bank,'_trial',trial)
    bound={}
    data=bank._interrupted(archive,home,root,'TS',record,ledger,bound)
    assert data['outcome']=='UNKNOWN' and data['steps']==2 and data['seconds']==8.
    assert data['gain'] is data['peak'] is None and len(bound)==2
    if reason=='cost':
        ledger['M/TS/second']['wall_s']='0.0'
    if reason=='chain':
        (home/'first/result.json').write_text('UNKNOWN')
    if reason=='duplicate':
        ledger['p90/unstarted95/M/TS/first']=dict(status='UNKNOWN',wall_s='3.0')
    if reason=='proof':
        record['TS_proof']='invalid'
    with pytest.raises(ValueError):
        bank._interrupted(archive,home,root,'TS',record,ledger,{})
