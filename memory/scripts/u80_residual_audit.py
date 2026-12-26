"""Read-only U80 paired audit. Run with python3 -B .../u80_residual_audit.py RUN.

Only matched terminal pairs contribute to comparisons. The original residual
requires an initial failed signoff. Physical stops and signed slack are separate
diagnostics, never substitutes for that fraction. Null means unavailable.
"""
import argparse
from collections import Counter
import json
from pathlib import Path

import engineer_portfolio_cohort as cohort
from engineer_component_dev import digest, read, require
from experiment_paths import relocated
import repair_residual
from t2_agent_verdict import terminal_status
from t2_attempt_feedback import native_congestion, native_failure_matches

ARMS = ('NB', 'TEHM')
ENDED = ('ACCEPTED', 'NOT_ACCEPTED')
COSTS = ('known_tokens', 'flows', 'requests')


def terminal(project, row, events):
    """Cross-check the judged run, not the last trial or the latest directory."""
    v = row['final']
    tag = v['judged_run']
    require(tag.startswith('RUN_') and Path(tag).name == tag and
            terminal_status(v) == row['status'], 'inconsistent_terminal')
    flow, = [e for e in events if e.get('type') == 'flow_run' and e.get('run_tag') == tag]
    run = project/'backend'/tag
    require(relocated(flow['run_dir']) == run and not flow.get('timeout')
            and not flow.get('budget_stop'), 'unbound_flow')
    rollback = flow['component'] in ('recovery', 'rollback_recovery') or bool(
        v.get('restored_after_identical_synthesis'))
    out = dict(run=tag, component=flow['component'], restored=rollback)
    if not v['final_layout']:
        receipt = v['native_failure_receipt']
        proof = receipt['proof']
        stage, code = proof['failed_stage'], proof['error_code']
        require(receipt['flow_outcome'] == flow and relocated(proof['run_dir']) == run
                and digest(run/'stage_log.jsonl') == proof['stage_log_sha256']
                and digest(run/'flow.log') == proof['flow_log_sha256'], 'unbound_native_failure')
        log = (run/'flow.log').read_text(errors='replace')
        stages = [json.loads(s) for s in (run/'stage_log.jsonl').read_bytes().splitlines() if s.strip()]
        require(stages and stages[-1]['stage'] == stage and stages[-1]['status'] == 2
                and all(s['status'] == 0 for s in stages[:-1])
                and not any(s.get('timeout') or s.get('budget_stop') for s in stages)
                and native_failure_matches(stage, code, log), 'inconsistent_native_failure')
        congestion = native_congestion(log, code) or {}
        return dict(out, status='MEASURED_NATIVE_FAILURE', stage=stage, error=code,
                    total_overflow=congestion.get('total_overflow'))

    obs, proof = row['final_observation'], row['final_proof']
    reports = project/'reports'
    require(flow['rc'] == 0 and obs['status'] == 'MEASURED_SIGNOFF'
            and proof['run'] == obs['run'] == tag and
            all(digest(reports/name) == proof['hashes'][name]
                for name in ('ppa.json', 'acceptance.json', 'strict_signoff.json')), 'unbound_signoff')
    ppa = read(reports/'ppa.json')
    timing = ppa['summary']['timing']
    acceptance = read(reports/'acceptance.json')
    failed = sorted(k for k, c in acceptance['checks'].items() if c['result'] == 'fail')
    count = obs['setup_violations']
    require(ppa['run_tag'] == read(reports/'strict_signoff.json')['run_tag'] == tag
            and relocated(ppa['run_dir']) == run and not acceptance['unknown']
            and acceptance['accepted'] is v['acceptance']['accepted'] is (not failed)
            and sorted(acceptance['failed']) == failed
            and v['envelope']['status'] in ('PASS', 'FAIL')
            and v['accepted'] is (not failed and v['envelope']['status'] == 'PASS')
            and {k: c['result'] for k, c in acceptance['checks'].items()} == v['acceptance']['checks']
            and failed == sorted(obs['failed_checks']) == sorted(v['acceptance']['failed'])
            and repair_residual.valid_ns(obs['setup_wns'])
            and obs['setup_wns'] == timing['setup_wns']
            and repair_residual.valid_ns(count) and count >= 0 and float(count).is_integer()
            and count == timing['setup_violation_count'], 'inconsistent_signoff')
    if row['status'] == 'ACCEPTED':
        require(not rollback, 'invalid_pass')
    return dict(out, status='MEASURED_SIGNOFF', setup_wns_ns=obs['setup_wns'],
                setup_deficit_ns=max(0., -obs['setup_wns']), setup_violations=obs['setup_violations'],
                failed_checks=failed, area_violations=obs['area_violations'])


def episode(root, job):
    name = job['name']
    path = root/'receipts'/(name+'.json')
    out = dict(status='PENDING', strict_pass=None, residual=repair_residual.unknown('no_terminal'),
               terminal={'status': 'UNKNOWN'}, costs=None)
    try:
        if not path.exists() or not path.stat().st_size:
            return out
        row = read(path)
        if not row.get('ended'):
            return dict(out, status='RUNNING' if row.get('status') == 'RUNNING' else 'UNFINISHED')
        # The runner's validator is scoped to its export via a module constant.
        previous = cohort.ROOT
        try:
            cohort.ROOT = root
            row = cohort.checked_receipt(job, row)
        finally:
            cohort.ROOT = previous
        if row['status'] not in ENDED:
            return dict(out, status=row['status'], reason=row.get('reason') or row.get('accounting_error'),
                        recorded_costs=row.get('costs'))
        require(row['pair_ready'] is True, 'unqualified_terminal')
        events = [json.loads(s) for s in (root/'ledgers'/(name+'.jsonl')).read_bytes().splitlines()]
        final = terminal(root/'episodes'/name, row, events)
        residual = repair_residual.measure(row, final.get('setup_wns_ns'))
        if residual != row.get('repair_residual'):
            residual = repair_residual.unknown('receipt_residual_mismatch')
        return dict(status=row['status'], strict_pass=row['status'] == 'ACCEPTED',
                    terminal=final, residual=residual, costs={k: row['costs'][k] for k in COSTS},
                    **{k: row.get(k) for k in ('starting_signature', 'starting_inputs', 'fresh_area')})
    except (OSError, ValueError, AttributeError, KeyError, TypeError) as exc:
        return dict(out, status='TECHNICAL_RECEIPT_ERROR', reason=str(exc))


def compare(reg, rows):
    designs = {}
    paired = []
    for design in cohort.paired_ids(reg):
        arms = {a: rows[design+'--'+a] for a in ARMS}
        ready = all(x['status'] in ENDED for x in arms.values())
        match = ready and cohort._same_start(reg, arms['NB'], arms['TEHM'])
        designs[design] = dict(arms, matched=match, exclusion=None if match else
                               ('different_or_unbound_start' if ready else 'missing_verified_terminal'))
        if match:
            paired.append(arms)
            designs[design]['TEHM_minus_NB'] = {
                k: arms['TEHM']['costs'][k]-arms['NB']['costs'][k] for k in COSTS}
    fractions = [p for p in paired if all(p[a]['residual']['status'] == 'MEASURED' for a in ARMS)]
    totals = {}
    for arm in ARMS:
        costs = {k: sum(p[arm]['costs'][k] for p in paired) if paired else None for k in COSTS}
        totals[arm] = dict(costs, strict_passes=sum(p[arm]['strict_pass'] for p in paired) if paired else None,
            mean_residual=(sum(p[arm]['residual']['fraction'] for p in fractions)/len(fractions)
                           if fractions else None))
    delta = {k: totals['TEHM'][k]-totals['NB'][k] if paired else None for k in (*COSTS, 'strict_passes')}
    return dict(designs=designs, matched_n=len(paired), residual_pairs=len(fractions),
                paired_totals=totals, paired_TEHM_minus_NB=delta,
                all_terminals={a: Counter(d[a]['terminal']['status'] for d in designs.values()) for a in ARMS},
                all_statuses={a: Counter(d[a]['status'] for d in designs.values()) for a in ARMS})


def audit(root):
    root = Path(root).resolve()
    sha = digest(root/'registration.json')
    require(sha == (root/'registration.sha256').read_text().strip(), 'Changed registration')
    reg = read(root/'registration.json')
    cohort.cohort_scope(reg)
    require(reg['cohort'] == cohort.AREA_PAIR and reg['initial_core_utilization_pct'] == 80
            and reg['residual_metric'] == repair_residual.VERSION
            and reg.get('pairing_policy') in (None, 'effective-inputs-and-floorplan-v1')
            and reg.get('receipt_policy') in (None, cohort.RECEIPTS), 'Unsupported U80 registration')
    rows = {j['name']: episode(root, j) for j in reg['jobs']}
    return dict(run=str(root), registration_sha256=sha, pairing_policy=reg.get('pairing_policy'),
                **compare(reg, rows))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run', type=Path)
    print(json.dumps(audit(parser.parse_args().run), indent=2, allow_nan=False))
