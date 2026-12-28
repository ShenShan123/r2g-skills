"""Exercise the evidence path without applying an edit or inferring defaults."""
import json
from hashlib import sha256
from pathlib import Path
import sys

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from agent_prestate import capture, historical_proof
from test_t2_tehm_three_way import example
import t2_tehm_execution_policy as policy


def write(file, data):
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(data))


def project(path, name, unit):
    entry = unit['raw_row']
    tag='RUN_'+name
    entry.update(action_id=name+'#trial',pre_run_tag=tag,config_before={})
    (path/'constraints').mkdir(parents=True)
    (path/'constraints/config.mk').write_bytes(b'# old')
    (path/'manifest.json').write_bytes(b'{}')
    folder=path/'backend'/tag
    write(path/'backend/.r2g_signoff_run',dict(run_dir=str(folder),run_tag=tag))
    receipt=folder/'effective-config.json'
    write(receipt,dict(status='PASS',errors=[],run_dir=str(folder),
         project_config_sha256=sha256(b'# old').hexdigest(),
         manifest_sha256=sha256(b'{}').hexdigest(),
         effective=dict(CORE_UTILIZATION=dict(value='20',origin='file'))))
    return receipt,entry,dict(judged_run=tag,final_layout=True)


def test_durable_before_values_do_not_bypass_independent_support(tmp_path, monkeypatch):
    choose, args=example()
    proofs={}
    for unit in args['units']:
        path=tmp_path/unit['unit_id']
        file,entry,verdict=project(path,unit['unit_id'],unit)
        ref=capture(path,entry,verdict)
        assert ref['status']=='CAPTURED' and capture(path,entry,verdict)==ref
        entry['pre_execution_receipt']=ref
        file.unlink()
        proofs[unit['unit_id']]=historical_proof(unit,path/'reports/pre-execution')
    reg={'historical_units':{}}
    monkeypatch.setattr(policy,'precondition_registry',lambda:reg)
    assert choose(**args)['candidate'] is None
    for n, (key, val) in enumerate(proofs.items(), 1):
        reg['historical_units'][key]=val
        assert bool(choose(**args)['candidate'])==(n==2)
    args['units'][0]['raw_row']['rolled_back']=True
    assert choose(**args)['candidate'] is None


@pytest.mark.parametrize('case',['stale','config','manifest','technical','pointer','missing','unbound'])
def test_unknown(tmp_path,case):
    file,entry,verdict=project(tmp_path,'pre',{'raw_row':{}})
    if case=='stale': verdict['judged_run']='old'
    if case=='config': (tmp_path/'constraints/config.mk').write_bytes(b'changed')
    if case=='manifest': (tmp_path/'manifest.json').write_bytes(b'changed')
    if case=='technical': verdict['technical_signoff']=True
    if case=='pointer': (tmp_path/'backend/.r2g_signoff_run').unlink()
    if case=='missing': file.unlink()
    if case=='unbound': entry['pre_run_tag']='different'
    assert capture(tmp_path,entry,verdict)['status']=='UNKNOWN'
    assert not (tmp_path/'reports/pre-execution').exists()


def test_preserve_fully_measured_pre_failure_without_trusting_an_exit_code(tmp_path):
    from t2a_runtime import ACCEPTANCE_CHECKS
    _, entry, v = project(tmp_path,'pre',{'raw_row':{}})
    checks = dict.fromkeys(ACCEPTANCE_CHECKS,'pass')
    checks['A6_setup']='fail'
    v.update(signoff_rc=1, verification_stop=1, accepted=False, acceptance=dict(
        accepted=False, checks=checks, unknown=[], failed=['A6_setup']))
    assert capture(tmp_path,entry,v)['status']=='CAPTURED'
    for extra in [dict(verification_stop=75),dict(signoff_rc=None),dict(acceptance={}),
                  dict(acceptance=dict(v['acceptance'],unknown=['A2_drc_full_deck'])),
                  dict(acceptance=dict(v['acceptance'],failed=['A5_antenna']))]:
        assert capture(tmp_path,entry,dict(v,**extra))['status']=='UNKNOWN'


def test_archive_mismatch(tmp_path):
    unit={'raw_row':{}}
    file,entry,verdict=project(tmp_path,'pre',unit)
    folder=tmp_path/'reports/pre-execution'
    assert historical_proof(unit,folder) is None
    ref=entry['pre_execution_receipt']=capture(tmp_path,entry,verdict)
    entry['action_id']='wrong'
    with pytest.raises(ValueError):
        historical_proof(unit,folder)
    entry['action_id']=ref['action_id']
    (folder/(ref['sha256']+'.json')).write_text('{}')
    with pytest.raises(ValueError):
        historical_proof(unit,folder)
    with pytest.raises(ValueError):
        capture(tmp_path,entry,verdict)
