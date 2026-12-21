"""Offline contract checks. No provider, model credential, or EDA flow."""
import json
from pathlib import Path
import sys

import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import engineer_portfolio_dev as runner


def test_qualification_ignores_run_name_only():
    row=dict(id='D',fresh_area={'stdcell':50},initial_sum_arcs=2,
             initial_executor=[{'stage':'synth','ps':5000,'abc_script':'abc_area.script'}],
             qualification_observation={'run_tag':'A','timing_ns':{'setup_wns':-1}})
    first=json.loads(json.dumps(runner.signature(row)))
    row['qualification_observation']['run_tag']='B'
    assert runner.signature(row)==first
    row['qualification_observation']['timing_ns']['setup_wns']=-1.001
    assert runner.signature(row)!=first


def test_signoff_missing_gate_stops_before_dispatch(tmp_path):
    with pytest.raises(ValueError,match='signoff_gate.py'):
        runner.gate_check(tmp_path)


def test_signoff_missing_dependency_stops_before_dispatch(tmp_path):
    gate=tmp_path/'r2g-skills/def-graph/scripts/flow/signoff_gate.py'
    gate.parent.mkdir(parents=True)
    gate.touch()
    with pytest.raises(ValueError,match='run_strict_signoff.sh'):
        runner.gate_check(tmp_path)


def test_checkout_strict_gate_loads():
    runner.gate_check(runner.CODE)


def test_unknown_and_failed_attempts_are_still_charged(tmp_path,monkeypatch):
    monkeypatch.setattr(runner,'ROOT',tmp_path)
    p=tmp_path/'design'
    ledger=p/'reports/resource_ledger.jsonl'
    ledger.parent.mkdir(parents=True)
    (tmp_path/'ledgers').mkdir()
    events=[{'type':'llm_request','role':'repair','model_reported':'deepseek-flash','request_bytes':100,
             'usage_reported':{'prompt_tokens':80,'completion_tokens':20}},
            {'type':'llm_request','role':'repair','model_reported':None,'usage_reported':None},
            {'type':'engineering_trial_charge'}]
    ledger.write_text(''.join(json.dumps(e)+'\n' for e in events))
    row={'status':'TECHNICAL_STOP'}
    runner.settle(row,p)
    assert row['status']=='ACCOUNTING_FAILURE'
    assert row['underlying_status']=='TECHNICAL_STOP'
    assert row['costs']['requests']==2 and row['costs']['known_tokens']==100
    assert row['token_usage']['total_tokens']=='UNKNOWN'
    assert row['engineer_charges']==1
    assert runner.digest(ledger)==row['ledger_sha256']


def test_machine_limits_are_per_episode_not_shared():
    assert runner.episode_budget()['caps']==dict(llm_requests=3,repair_attempts=3)
    assert runner.PHASE_BUDGET['caps']=={}
    assert runner.LIMIT==10


def test_wrong_policy_is_not_an_invitation_to_relax_limits(tmp_path):
    reg=dict(jobs=[{'id':d,'label':'SHORT_CARD'} for d in ['C00382','C00924']],platform='sky130hd',
             clock_ns=5,model='deepseek-flash',write_back=False,paper_data=False,implicit_retries=0,
             max_requests_per_episode=4,max_engineer_trials=10)
    path=tmp_path/'registration.json'
    runner.save(path,reg)
    (tmp_path/'freeze.sha256').write_text(runner.digest(path))
    with pytest.raises(ValueError,match='contract'):
        runner.check_baseline(tmp_path)
    reg['max_requests_per_episode']=3
    runner.save(path,reg)
    with pytest.raises(ValueError,match='hash mismatch'):
        runner.check_baseline(tmp_path)


def test_unregistered_component_input_does_not_reach_worker(tmp_path,monkeypatch):
    monkeypatch.setattr(runner.os, "environ", {})
    monkeypatch.setenv(runner.EVIDENCE,'stale')
    monkeypatch.setattr(runner,'settings',lambda *a:{})
    env=runner.online_settings(tmp_path,dict(name='case',cpus=[1]),dict(component_evidence=None))
    assert runner.EVIDENCE not in env and runner.EVIDENCE not in runner.os.environ


def test_wrong_component_hash_refused(tmp_path,monkeypatch):
    monkeypatch.setattr(runner.os, 'environ', {})
    monkeypatch.setattr(runner,'INPUTS',tmp_path)
    runner.save(tmp_path/'component-evidence.json',{'drift':True})
    with pytest.raises(ValueError,match='Evidence drift'):
        runner.online_settings(tmp_path,dict(name='case',cpus=[1]),dict(component_evidence='wrong'))


def test_pilot_keeps_registered_cpu_assignment():
    jobs=[dict(id='a'),dict(id='b')]
    assert runner.choose_jobs(jobs,64,None)==[(jobs[0],list(range(64,72))),(jobs[1],list(range(72,80)))]
    assert runner.choose_jobs(jobs,64,'b')==[(jobs[1],list(range(72,80)))]
    with pytest.raises(ValueError):
        runner.choose_jobs(jobs,64,'unknown')
    with pytest.raises(ValueError):
        runner.choose_jobs(jobs*2,64,'a')
