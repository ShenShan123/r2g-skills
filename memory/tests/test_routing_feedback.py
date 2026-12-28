import copy
import hashlib
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
from routing_feedback import KNOB, route_guidance
from engineer_executor import VERSION


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def episode(samples=((None, 110685, 178), (.1, 124466, 15)), minimum=0., core_locked=False):
    initial = {'CORE_UTILIZATION': '80'}
    manifest = dict(platform='sky130hd', engineer_executor=VERSION, routing_policy='explicit-hook-v1',
                    initial_config=initial, initial_config_sha256=sha('export CORE_UTILIZATION = 80\n'),
                    immutable=dict(knobs=['CORE_UTILIZATION'] if core_locked else [],
                                   files={'constraints/constraint.sdc': 'sha256:'+sha('sdc')}),
                    allowlist={KNOB: dict(type='number', min=minimum, max=.7),
                               'CORE_UTILIZATION':dict(type='number', min=5, max=90)})
    live = dict(status='KNOWN_INCOMPLETE', full_clean=True, run_dir='/episode/backend/RUN_live',
                manifest_sha256=sha(json.dumps(manifest, sort_keys=True, indent=2)+'\n'),
                config_sha256=manifest['initial_config_sha256'], sdc_sha256=sha('sdc'),
                error_code='DPL-0036', failed_stage='cts')
    current = dict(status='MEASURED_NATIVE_FAILURE', run='RUN_live', stage='cts', error='DPL-0036',
                   utilization_pct='80', cts_legalization='after_timing_repair')
    records = []
    for i, (reserve, capacity, overflow) in enumerate(samples, 1):
        delta = dict(CORE_UTILIZATION='70')
        if reserve is not None:
            delta[KNOB] = str(reserve)
        cfg = ''.join(f'export {k} = {v}\n' for k, v in delta.items())
        run = f'RUN_{i}'
        proof = dict(live, full_clean=False, run_dir='/episode/backend/'+run, config_sha256=sha(cfg),
                     failed_stage='route', error_code='GRT-0116', flow_log_sha256=sha(run),
                     effective_config_sha256=sha('effective'+run))
        obs = dict(status='MEASURED_NATIVE_FAILURE', stage='route', run=run, error='GRT-0116',
                   utilization_pct='70', routing_pass='global',
                   routing_hook_sourced='fastroute.tcl' if reserve is None else 'r2g_fastroute.tcl',
                   routing_capacity_reduction=.2 if reserve is None else reserve,
                   routing_congestion=dict(capacity=capacity, total_overflow=overflow))
        receipt = dict(proof=copy.deepcopy(proof), accounting=dict(passed=True),
                       flow_outcome=dict(rc=2, run_dir=proof['run_dir'], timeout=False, budget_stop=False))
        x = dict(sequence=i, status='FAILED_NATIVE', flow_launched=True, flow_rc=2,
                 attempt_observation=obs, rolled_back=True, effective_delta=delta, rerun_from='floorplan',
                 journal_ref=dict(action_id=f'agent:episode#{i}'),
                 verdict=dict(judged_run=run, accepted=False, final_layout=False,
                              final_config=cfg, native_failure_receipt=receipt),
                 attempt_evidence=dict(proof=proof, action_owner_sha256=sha('owner'+run),
                                       effective_config_sha256=proof['effective_config_sha256']))
        records.append(dict(sequence=i, status=x['status'], execution=x))
    transition = dict(native_trial_verified=True, rolled_back=True, current_state_after_recovery=copy.deepcopy(current),
                      attempt_result_before_rollback=copy.deepcopy(records[-1]['execution']['attempt_observation']))
    return records, dict(_routing_proof=live, current_physical_failure=current,
                         last_execution_transition=transition), manifest


@pytest.mark.parametrize('samples', [
    ((None, 110685, 178), (.1, 124466, 15)),
    ((None, 218238, 13875), (.1, 245327, 4594)),
])
def test_rolled_back_global_trials_inform_the_next_request(samples):
    inputs = episode(samples)
    original = copy.deepcopy(inputs)
    result = route_guidance(*inputs)
    assert inputs == original
    note = result['guidance']
    assert note['trend'] == 'lower_reduction_helped' and 'below 0.1' in note['advice']
    assert note['observed_reduction_overflow'] == [[.2, samples[0][2]], [.1, samples[1][2]]]
    assert note['utilization_pct'] == '70' and note['routing_pass'] == 'global'
    assert 'RUN_' not in json.dumps(note)
    assert [p['run'] for p in result['ledger']['points']] == ['RUN_1', 'RUN_2']
    assert not result['ledger']['write_back'] and not result['ledger']['automatic_execution']


def test_different_routing_pass_is_not_a_decrease_in_the_same_metric():
    records, obs, manifest = episode(((None, 218238, 13875), (.1, 245327, 4594), (0., 287723, 18)))
    x = records[-1]['execution']
    x['attempt_observation'].update(error='GRT-0232', routing_pass='incremental')
    x['attempt_evidence']['proof']['error_code'] = 'GRT-0232'
    x['verdict']['native_failure_receipt']['proof']['error_code'] = 'GRT-0232'
    obs['last_execution_transition']['attempt_result_before_rollback'] = x['attempt_observation']
    assert route_guidance(records, obs, manifest) is None


@pytest.mark.parametrize('last', [(.15, 115934, 525), (.1, 124466, 15), (.05, 101000, 10), (.05, 130000, 15)])
def test_reversal_duplicate_capacity_conflict_or_tie_is_unknown(last):
    inputs = episode(((None, 110685, 178), (.1, 124466, 15), last))
    note = route_guidance(*inputs)['guidance']
    assert note['trend'] == 'UNKNOWN' and 'below' not in note['advice']


def test_no_further_reduction_at_the_bound():
    note = route_guidance(*episode(minimum=.1))['guidance']
    assert 'Minimum reserve already failed' in note['advice']


@pytest.mark.parametrize('damage', [
    'recovered', 'stale', 'native', 'owner', 'timeout', 'sdc', 'manifest', 'config', 'effective',
    'delta', 'reserve', 'hook', 'pass', 'overflow', 'retained', 'catalogue', 'duplicate', 'accounting',
    'foreign', 'unknown_stop', 'unequal_density',
    'different_placer', 'place_density',
])
def test_requires_verified_comparable_attempts(damage):
    rows, obs, manifest = episode()
    x = rows[0]['execution']
    trial = x['attempt_observation']
    receipt = x['verdict']['native_failure_receipt']
    if damage == 'recovered': obs['_routing_proof']['config_sha256'] = sha('another state')
    if damage == 'stale': obs['last_execution_transition']['current_state_after_recovery']['run'] = 'other'
    if damage == 'native': obs['last_execution_transition']['native_trial_verified'] = False
    if damage == 'owner': del x['attempt_evidence']['action_owner_sha256']
    if damage == 'timeout': receipt['flow_outcome']['timeout'] = True
    if damage == 'sdc': obs['_routing_proof']['sdc_sha256'] = sha('another sdc')
    if damage == 'manifest': manifest['initial_config']['ABC_AREA'] = '1'
    if damage == 'config': x['verdict']['final_config'] += 'export ABC_AREA = 1\n'
    if damage == 'effective': x['attempt_evidence']['effective_config_sha256'] = sha('changed')
    if damage == 'delta': x['effective_delta']['CORE_UTILIZATION'] = '65'
    if damage == 'reserve': trial['routing_capacity_reduction'] = .3
    if damage == 'hook': trial['routing_hook_sourced'] = 'r2g_fastroute.tcl'
    if damage == 'pass': trial['routing_pass'] = 'incremental'
    if damage == 'overflow': trial['routing_congestion']['total_overflow'] = True
    if damage == 'retained': x['rolled_back'] = False
    if damage == 'catalogue': rows[0] = dict(sequence=1, status='CATALOGUE_RETURNED')
    if damage == 'duplicate': x['journal_ref']['action_id'] = 'agent:episode#2'
    if damage == 'foreign': x['journal_ref']['action_id'] = 'agent:other#1'
    if damage == 'unknown_stop': del receipt['flow_outcome']['timeout']
    if damage == 'unequal_density': trial['last_density_adjustment'] = {'requested':.6,'uniform_lower_bound':.74}
    if damage == 'different_placer': trial['routability_driven'] = False
    if damage == 'place_density': trial['place_density'] = '0.65'
    if damage == 'accounting': receipt['accounting']['passed'] = False
    assert route_guidance(rows, obs, manifest) is None


def test_cannot_restore_a_trial_setting_outside_the_contract():
    assert route_guidance(*episode(core_locked=True)) is None


@pytest.mark.parametrize('scenario', ['improving','reversal','minimum','one_sample','stale_log'])
def test_bound_card_and_serialized_request(scenario,monkeypatch):
    from types import SimpleNamespace
    from compact_engineer_request import messages
    from portfolio_card import PortfolioCard
    samples = [(None,110685,178), (.1,124466,15)]
    if scenario == 'reversal':
        samples.append((.15,115934,525))
    elif scenario == 'one_sample':
        samples.pop()
    rows, obs, manifest = episode(samples, minimum=.1 if scenario=='minimum' else 0.)
    log = {}
    monkeypatch.setattr('routing_feedback._reproduces',lambda row:scenario!='stale_log')
    m = PortfolioCard.__new__(PortfolioCard)
    m.last = dict(final_layout=False,partial_execution=obs.pop('_routing_proof'))
    m.manifest = manifest
    m.event = log.__setitem__
    m.base = SimpleNamespace(procedure_route_blocked=lambda:False)
    m.no_memory = lambda:False
    original = m.physical_advice(obs)
    m._route_trials = tuple(rows)
    obs['available_repair_actions'] = [{'fallback':'r2g'}]
    note = m.physical_advice(obs)
    wire = messages('sky130hd',obs,[],'',bound_routing=True)[-1]['content']
    decoded = json.loads(wire.split('\n',1)[1])
    assert decoded['engineering_physical_reference']=={k:v for k,v in note.items() if k!='source_ids'}
    assert decoded['available_repair_actions']==[{'fallback':'r2g'}]
    assert 'sha256' not in wire and 'agent:episode' not in wire
    if scenario in ('one_sample','stale_log'):
        assert note==original and 'engineering_route_evidence' not in log
        assert ('engineering_route_evidence_unavailable' in log)==(scenario=='stale_log')
        return
    event = log['engineering_route_evidence']
    assert not event['automatic_execution'] and not event['write_back']
    assert event['pursue_lower_reserve'] == (scenario=='improving')
    assert any(o['key']==KNOB for o in note['options']) == (scenario=='improving')
    assert 'rolled back' in note['guidance'].lower() and 'DPL-0036' in note['guidance']
    assert '178' in note['guidance'] and '15' in note['guidance']
    assert ('below 0.1' in note['guidance']) == (scenario=='improving')
    assert 'fraction' in note['guidance'] and '124466' in note['guidance']
    assert 'capacity' in note['guidance']
    assert m.physical_advice({}) is None


def test_runtime_only_passes_the_completed_prefix_to_the_optional_advisor(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from test_t2_agent_runtime import fake_runtime
    from portfolio_card import PortfolioCard, VERSION
    import t2_agent_runtime as runtime
    rows,obs,manifest = episode()
    turns = [json.dumps(dict(operation='repair',arguments=dict(
        set=row['execution']['effective_delta'],rerun_from='floorplan'))) for row in rows]
    turns.append(json.dumps(dict(operation='stop',arguments=dict(reason='test'))))
    host,env,sent,_ = fake_runtime(tmp_path,monkeypatch,turns)
    Path(env['R2G_TASK_MANIFEST']).write_text(json.dumps(manifest,sort_keys=True,indent=2)+'\n')
    env['R2G_INCREMENTAL_SIGNOFF']='1'
    live=obs['_routing_proof']
    initial=dict(accepted=False,final_layout=False,partial_execution=live)
    m=PortfolioCard.__new__(PortfolioCard)
    m.manifest=manifest
    m.last=initial
    m.base=SimpleNamespace(procedure_route_blocked=lambda:False)
    m.no_memory=lambda:False
    m.event=lambda *a:None
    sizes=[]
    def advise(observation,gateway,*,records):
        sizes.append(len(records))
        m._route_trials=records
        m.physical_advice(observation)
        return ''
    def feedback(project,env,records,last):
        return (obs['last_execution_transition'] if len(records)==2 else None), {}
    monkeypatch.setattr(runtime.F,'feedback',feedback)
    monkeypatch.setattr(runtime.F,'read_bound_failure',lambda *a:(obs['current_physical_failure'],{}))
    monkeypatch.setattr(runtime,'_check_native_state',lambda *a:None)
    monkeypatch.setattr('routing_feedback._reproduces',lambda row:True)
    monkeypatch.setattr(runtime,'execute_candidate',lambda *a,**kw:rows[a[6]-1]['execution'])
    memory=SimpleNamespace(agent_context=advise,route_history_enabled=True,portfolio_policy=VERSION)
    res=runtime.run(host,tmp_path,'TM0',env,'unused',initial,None,memory)
    assert sizes==[0,1,2] and res['stop_reason']=='agent_stop'
    assert len(sent)==3 and 'below 0.1' in sent[-1][-1]['content']
    assert all('below 0.1' not in msgs[-1]['content'] for msgs in sent[:-1])
