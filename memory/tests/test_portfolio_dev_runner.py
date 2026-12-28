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


def test_partial_unknown_cost_retains_known_components(tmp_path, monkeypatch):
    monkeypatch.setattr(runner,'ROOT',tmp_path)
    (tmp_path/'ledgers').mkdir()
    project=tmp_path/'cell'
    ledger=project/'reports/resource_ledger.jsonl'
    ledger.parent.mkdir(parents=True)
    usages=[(123,None),(-10,3),(True,4),(5,False)]
    ledger.write_text(''.join(json.dumps(dict(type='llm_request',role='repair',request_bytes=80,
        model_reported='deepseek-flash',usage_reported=dict(prompt_tokens=a,completion_tokens=b)))+'\n'
        for a,b in usages))
    row=dict(status='TECHNICAL_STOP')
    runner.settle(row,project)
    assert row['status']=='ACCOUNTING_FAILURE'
    assert row['costs']['known_tokens']==135
    assert row['costs']['unknown_requests']==4
    assert row['token_usage']['total_tokens']=='UNKNOWN'


def test_exit_with_truncated_ledger_does_not_break_dispatch(tmp_path,monkeypatch):
    monkeypatch.setattr(runner,'ROOT',tmp_path)
    (tmp_path/'ledgers').mkdir()
    dst=tmp_path/'episodes/cell/reports/resource_ledger.jsonl'
    dst.parent.mkdir(parents=True)
    dst.write_text('{"type":')
    row=runner.worker_exit({'name':'cell'},-9)
    assert row['status']=='ACCOUNTING_FAILURE' and row['underlying_status']=='TECHNICAL_WORKER_EXIT'
    assert row['ended'] and row['exit_code']==-9 and row['repair_residual']['status']=='UNKNOWN'
    assert row['ledger_sha256']==runner.digest(dst)


def test_dev_rejects_cohort_before_network_or_worker(tmp_path,monkeypatch):
    monkeypatch.setattr(runner,'ROOT',tmp_path)
    (tmp_path/'receipts').mkdir()
    reg=dict(cohort='sky130hd-soft-stdcell-area-paired-v1',
             jobs=[dict(id='C00924',name='C00924--NB',label='NB')])
    monkeypatch.setattr(runner,'registration',lambda *a:reg)
    monkeypatch.setattr(runner.socket,'create_connection',lambda *a,**kw: pytest.fail('network'))
    with pytest.raises(ValueError,match='scope'):
        runner.dispatch()
    (tmp_path/'dispatch.started').touch()
    with pytest.raises(ValueError,match='scope'):
        runner.worker(0)
    assert not list((tmp_path/'receipts').iterdir())


def test_single_dev_task_and_repeated_task_gate():
    job=dict(id='C00924',name='C00924--SHORT_CARD',label='SHORT_CARD')
    runner.dev_scope(dict(jobs=[job]))
    with pytest.raises(ValueError):
        runner.dev_scope(dict(jobs=[job,job]))
    with pytest.raises(ValueError):
        runner.dev_scope(dict(jobs=[dict(job,name='C00924--NB')]))


@pytest.mark.parametrize('suffix', [b'{"type":', b'\xff\xfe', b'null'])
def test_truncated_ledger_retains_verified_prefix_costs(tmp_path,monkeypatch,suffix):
    monkeypatch.setattr(runner,'ROOT',tmp_path)
    (tmp_path/'ledgers').mkdir()
    src=tmp_path/'episodes/cell/reports/resource_ledger.jsonl'
    src.parent.mkdir(parents=True)
    events=[
        dict(type='tool_call'), dict(type='budget_charge',resource='flows',amount=1),
        dict(type='checker_run'), dict(type='engineering_trial_charge'),
        dict(type='budget_hold',hold_id='h',needs=dict(llm_requests=1)),
        dict(type='budget_settle',hold_id='h',actual=dict(llm_requests=1,tokens_in=93,tokens_out=7)),
        dict(type='llm_request',role='auxiliary',hold_id='h',model_reported='deepseek-flash',
             request_bytes=493,usage_reported=dict(prompt_tokens=93,completion_tokens=7))]
    src.write_bytes(b''.join(json.dumps(v).encode()+b'\n' for v in events)+suffix)
    row=runner.worker_exit({'name':'cell'},-9)
    assert row['status']=='ACCOUNTING_FAILURE' and row['underlying_status']=='TECHNICAL_WORKER_EXIT'
    assert Path(row['ledger']).read_bytes()==src.read_bytes()
    assert row['accounting']['passed'] is False and row['ledger_error_line']==8
    assert row['token_usage']['total_tokens']=='UNKNOWN' and not row['token_usage']['measurement_complete']
    assert row['costs']['known_tokens']==100 and row['token_usage']['llm_requests']==1
    assert row['engineer_charges']==1 and row['costs']['known_flows']==1
    assert row['costs']['known_tool_calls']==2 and row['costs']['requests'] is None


def test_worker_with_pending_online_hold_cannot_report_complete_zero(tmp_path,monkeypatch):
    monkeypatch.setattr(runner,'ROOT',tmp_path)
    (tmp_path/'ledgers').mkdir()
    src=tmp_path/'episodes/cell/reports/resource_ledger.jsonl'
    src.parent.mkdir(parents=True)
    src.write_text(json.dumps(dict(type='budget_hold',hold_id='h',needs=dict(llm_requests=1)))+'\n')
    row=runner.worker_exit({'name':'cell'},-9)
    assert row['status']=='ACCOUNTING_FAILURE'
    assert row['costs']['requests'] is None and row['costs']['pending_request_holds']==1
    assert row['token_usage']['total_tokens']=='UNKNOWN'


def test_worker_cannot_start_while_paused(tmp_path,monkeypatch):
    monkeypatch.setattr(runner,'ROOT',tmp_path)
    (tmp_path/'dispatch.started').touch()
    (tmp_path/'pause.request').touch()
    monkeypatch.setattr(runner,'registration',lambda *args: pytest.fail('worker started while paused'))
    with pytest.raises(ValueError,match='paused'):
        runner.worker(0)
    with pytest.raises(ValueError,match='paused'):
        runner.dispatch()
