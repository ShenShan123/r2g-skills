import copy
import importlib.util
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from tehm.experience_pool import Pool, identity, sha, stable
from pathlib import Path

spec=importlib.util.spec_from_file_location('experience_sync_tests',Path(__file__).parents[1]/'scripts/tehm_experience_pool_sync.py')
SYNC=importlib.util.module_from_spec(spec);spec.loader.exec_module(SYNC)


def unit(i='1', *, design='A', platform='nangate45', admitted=False):
    return {'unit_id': 'u:' + i, 'identity': {'design': design, 'platform': platform,
            'session': 'session', 'check': 'orfs_stage', 'iter': 1, 'ts': i},
            'raw_row': {'strategy': 'observed', 'config_delta': {'CORE_UTILIZATION': '14'}},
            'shared_label': {'admitted': admitted, 'outcome_class': 'admitted_positive' if admitted else None,
                             'rolled_back': {'status': 'UNKNOWN', 'value': None}}}


def ingest(pool, path, units, *, name='batch', role='DEV', metadata=None):
    path.write_text(''.join(stable(u)+'\n' for u in units))
    return pool.ingest(name=name, role=role, units=units,
                       inputs={str(path): sha(path.read_bytes())}, metadata=metadata)


def test_reimport_and_copy_do_not_double_count(tmp_path):
    p = Pool(tmp_path/'pool'); us = [unit(admitted=True)]
    assert ingest(p, tmp_path/'a.jsonl', us)['new_experiences'] == 1
    assert ingest(p, tmp_path/'a.jsonl', us)['status'] == 'ALREADY_PRESENT'
    assert ingest(p, tmp_path/'b.jsonl', us, name='copy')['new_experiences'] == 0
    assert p.summary()['experiences'] == p.summary()['variants'] == p.summary()['recorded_admitted_labels'] == 1


def test_alias_ids_of_one_physical_attempt_count_once(tmp_path):
    a = unit(); b = copy.deepcopy(a); b['unit_id'] = 'devhist:other'
    p = Pool(tmp_path/'pool'); ingest(p, tmp_path/'a', [a,b])
    assert p.summary()['experiences'] == 1
    assert p.summary()['variants'] == 2


def test_repeats_and_designs_do_not_merge_by_action_similarity(tmp_path):
    p=Pool(tmp_path/'pool'); ingest(p,tmp_path/'a',[unit('1'),unit('2'),unit('3',design='B')])
    assert p.summary()['experiences']==3


def test_missing_identity_does_not_merge_distinct_ids():
    a=unit('1');b=unit('2');a['identity']['ts']=b['identity']['ts']=None
    assert identity(a)[0]!=identity(b)[0]


@pytest.mark.parametrize('field', ['raw_row','shared_label'])
def test_conflicting_copies_retained_but_not_exported(tmp_path, field):
    a=unit();b=copy.deepcopy(a)
    if field=='raw_row':b[field]['config_delta']['CORE_UTILIZATION']='17'
    else:b[field]['admitted']=True
    p=Pool(tmp_path/'pool');ingest(p,tmp_path/'a',[a]);ingest(p,tmp_path/'b',[b],name='newer')
    assert p.summary()['experiences']==1 and p.summary()['conflicting_experiences']==1
    assert p.summary()['variants']==2
    assert p.export(tmp_path/'out')['drop_counts']=={'conflicting_raw_or_label':1}


def test_bad_identity_collision_rolls_back_entire_batch(tmp_path):
    p=Pool(tmp_path/'pool');ingest(p,tmp_path/'a',[unit()])
    changed=unit();changed['identity']['design']='different'
    with pytest.raises(ValueError,match='conflicting physical identities'):
        ingest(p,tmp_path/'b',[unit('2'),changed],name='invalid')
    assert p.summary()['experiences']==1 and p.summary()['sources']==1
    assert p.verify()['passed']


def test_changed_input_refused(tmp_path):
    p=Pool(tmp_path/'pool');f=tmp_path/'input';f.write_text('actual')
    with pytest.raises(ValueError,match='input changed'):
        p.ingest(name='bad',role='DEV',units=[unit()],inputs={str(f):sha(b'old')})
    assert p.summary()['experiences']==0


def test_unknown_and_original_labels_are_not_promoted(tmp_path):
    p=Pool(tmp_path/'pool');u=unit();ingest(p,tmp_path/'a',[u])
    out=tmp_path/'export';p.export(out)
    assert json.loads((out/'shared_units.jsonl').read_text())==u
    assert p.summary()['recorded_admitted_labels']==0
    assert p.summary()['automatic_execution_authority'] is False


def test_source_exclusion_is_exact_not_author_wide(tmp_path):
    p=Pool(tmp_path/'pool')
    us=[unit('1',design='own'),unit('2',design='other'),unit('3',design='unknown')]
    md={'u:1':{'source_group':'author/project-A','ip_family':'IP-A'},
        'u:2':{'source_group':'author/project-B','ip_family':'IP-B'}}
    ingest(p,tmp_path/'a',us,metadata=md)
    target={'design':'target','source_group':'author/project-A','ip_family':'IP-A'}
    r=p.export(tmp_path/'out',target=target)
    assert r['units']==1
    assert json.loads((tmp_path/'out/shared_units.jsonl').read_text())['unit_id']=='u:2'
    assert r['drop_counts']=={'target_or_verified_source_lineage':1,'unknown_or_conflicting_source_identity':1}


def test_platform_role_and_rtl_overlap_filters(tmp_path):
    p=Pool(tmp_path/'pool')
    ingest(p,tmp_path/'a',[unit('1',platform='sky130hd')],metadata={'u:1':{'source_group':'G1','ip_family':'F1'}})
    ingest(p,tmp_path/'b',[unit('2')],name='test',role='TEST')
    ingest(p,tmp_path/'c',[unit('3')],name='overlap',metadata={'u:3':{'source_group':'G3','ip_family':'F3','rtl_hashes':['rtl']}})
    r=p.export(tmp_path/'out',platform='nangate45',exclude_roles=['TEST'],
               target={'design':'target','source_group':'G','ip_family':'F','rtl_hashes':['rtl']})
    assert r['units']==0
    assert r['drop_counts']=={'different_platform':1,'excluded_source_role':1,'target_rtl_overlap':1}


def test_incomplete_target_refused(tmp_path):
    with pytest.raises(ValueError,match='target design'):
        Pool(tmp_path/'pool').export(tmp_path/'out',target={'design':'A'})


def test_parallel_duplicate_writers_remain_idempotent(tmp_path):
    p=Pool(tmp_path/'pool');f=tmp_path/'a';us=[unit(str(i)) for i in range(12)]
    f.write_text(''.join(stable(u)+'\n' for u in us))
    def write(_):return p.ingest(name='parallel',role='DEV',units=us,inputs={str(f):sha(f.read_bytes())})
    with ThreadPoolExecutor(max_workers=4) as ex:results=list(ex.map(write,range(4)))
    assert sum(r['new_experiences'] for r in results)==12
    assert p.summary()['sources']==1 and p.verify()['passed']


def test_immutable_snapshot_and_current_head(tmp_path):
    p=Pool(tmp_path/'pool');ingest(p,tmp_path/'a',[unit()]);a=p.snapshot();b=p.snapshot()
    assert a==b
    ingest(p,tmp_path/'b',[unit('2')],name='second');new=p.snapshot()
    assert new['path']!=a['path'] and a['experiences']==1 and new['experiences']==2
    assert json.loads((tmp_path/'pool/HEAD.json').read_text())==new
    assert len((__import__('pathlib').Path(a['path'])/'experiences.jsonl').read_text().splitlines())==1


def test_archive_survives_loss_of_original_input(tmp_path):
    p=Pool(tmp_path/'pool');f=tmp_path/'a';ingest(p,f,[unit()]);f.unlink()
    assert p.verify()['passed']


@pytest.mark.parametrize('damage', ['drop_event','drop_link','swap_links','replace_unit_id'])
@pytest.mark.parametrize('action',['verify','export','snapshot'])
def test_orphaned_evidence_cannot_lose_its_source_exclusion(tmp_path,damage,action):
    pool=Pool(tmp_path/'pool')
    for i in ('1','2'):
        ingest(pool,tmp_path/i,[unit(i)],name='source'+i,role='TEST' if i=='1' else 'DEV')
    with pool.connect() as c:
        if damage=='drop_event':
            c.execute('DELETE FROM events WHERE seq=2')
        elif damage=='drop_link':
            c.execute('DELETE FROM occurrences WHERE rowid=1')
        elif damage=='swap_links':
            ids=[r[0] for r in c.execute('SELECT variant_id FROM occurrences ORDER BY rowid')]
            c.execute('UPDATE occurrences SET variant_id=CASE rowid WHEN 1 THEN ? ELSE ? END',ids[::-1])
        else:
            c.execute("UPDATE variants SET unit_id='other'")
    with pytest.raises(ValueError):
        if action=='export':
            pool.export(tmp_path/'out',exclude_roles=['TEST'])
        else:
            getattr(pool,action)()
    assert not (tmp_path/'out').exists() and not (pool.root/'HEAD.json').exists()


def test_duplicate_payload_within_batch_cannot_lose_occurrence_count(tmp_path):
    pool=Pool(tmp_path/'pool')
    with pytest.raises(ValueError,match='duplicate'):
        ingest(pool,tmp_path/'in',[unit(),unit()])
    assert pool.verify()['experiences']==0


def test_tampering_is_detected(tmp_path):
    p=Pool(tmp_path/'pool');ingest(p,tmp_path/'a',[unit()])
    with p.connect() as c:c.execute("UPDATE variants SET payload_json='{}'")
    with pytest.raises(ValueError):p.verify()


def test_export_never_overwrites_existing_output(tmp_path):
    p=Pool(tmp_path/'pool');out=tmp_path/'out';p.export(out)
    with pytest.raises(ValueError,match='never overwrite'):p.export(out)


def test_real_dev_manifest_without_export_hash_uses_bound_verifier(tmp_path):
    source=tmp_path/'source.jsonl';source.write_text(stable(unit())+'\n')
    annotation=tmp_path/'ann.jsonl';annotation.write_text('{}\n')
    manifest=tmp_path/'manifest.json'
    manifest.write_text(stable({'schema':'ann-v2-devhist-candidate-v1','units':1,'inputs':{}}))
    report=tmp_path/'verify.json'
    report.write_text(stable({'gate':'PASS','critical':0,'records':1,'inputs':{
        'annotation_sha256':sha(annotation.read_bytes()),'source_export_sha256':sha(source.read_bytes())}}))
    SYNC.verifier_receipt(report,annotation,source)
    SYNC.source_manifest(manifest,source)
    source.write_text(stable(unit('changed'))+'\n')
    with pytest.raises(ValueError,match='not bound'):SYNC.verifier_receipt(report,annotation,source)


def test_unknown_manifest_schema_does_not_silently_lose_hash_binding(tmp_path):
    source=tmp_path/'source';source.write_text('{}\n')
    manifest=tmp_path/'manifest';manifest.write_text(stable({'schema':'unknown','units':1}))
    with pytest.raises(ValueError,match='no recognized hash'):SYNC.source_manifest(manifest,source)


def test_old_positive_with_removed_admission_is_preserved_but_held(tmp_path):
    p=Pool(tmp_path/'pool');u=unit();u['shared_label']['outcome_class']='admitted_positive'
    u['shared_label']['override']={'admitted':False,'reason':'area envelope FAIL'}
    ingest(p,tmp_path/'a',[u])
    assert p.summary()['experiences']==1
    assert p.summary()['annotation_hold_experiences']==1
    assert p.summary()['recorded_admitted_labels']==0
    r=p.export(tmp_path/'out')
    assert r['units']==0 and r['drop_counts']=={'inconsistent_admission_and_outcome':1}
    with p.connect() as c:
        assert list(p.records(c))[0]['variants'][0]['unit']==u


@pytest.mark.parametrize('query', [
    "UPDATE occurrences SET metadata_json='{}'",
    "UPDATE sources SET role='TRAIN'",
    "UPDATE experiences SET identity_json='{}'",
])
def test_lineage_role_or_identity_tampering_detected(tmp_path,query):
    p=Pool(tmp_path/'pool');ingest(p,tmp_path/'a',[unit()],metadata={'u:1':{'source_group':'original'}})
    with p.connect() as c:c.execute(query)
    with pytest.raises(ValueError):p.verify()


def test_connection_closed_after_context_for_long_running_writers(tmp_path):
    p=Pool(tmp_path/'pool')
    with p.connect() as c:assert c.execute('select 1').fetchone()[0]==1
    with pytest.raises(sqlite3.ProgrammingError):c.execute('select 1')
