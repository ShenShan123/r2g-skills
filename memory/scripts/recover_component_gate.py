"""Recover a missing strict-gate invocation on immutable component DEV evidence.

Usage: python3 -B recover_component_gate.py ORIGINAL_COMPONENT_ROOT NEW_OUTPUT
Only the gate and acceptance report programs run, against private report copies.
No flow, model, repair, knowledge write or alteration of the original evaluation.
"""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import resource
import shutil
import subprocess
import sys
import time

from engineer_component_dev import (CODE, SKILL, audit_run, envelope, ledger_cost,
                                   read, read_transition, require, runtime, save)

GATE = CODE / 'r2g-skills/def-graph/scripts/flow/signoff_gate.py'
ACCEPT = SKILL / 'scripts/reports/acceptance_check.py'


def sha(path):
    value = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            value.update(block)
    return value.hexdigest()


def verify(path, expected):
    require(sha(path) == expected, f'Hash mismatch: {path}')


def call(script, arguments, destination, calls):
    cmd = [sys.executable, '-B', str(script), *map(str, arguments)]
    stamp = time.time()
    item = dict(tool=script.name, cmd=cmd, started=stamp)
    calls.append(item)
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    try:
        with (destination / (script.stem + '.log')).open('xb') as stream:
            proc = subprocess.run(cmd, stdout=stream, stderr=subprocess.STDOUT, timeout=300)
        item['exit_status'] = proc.returncode
        return proc.returncode
    finally:
        after = resource.getrusage(resource.RUSAGE_CHILDREN)
        item.update(wall_s=time.time() - stamp,
                    cpu_s=after.ru_utime+after.ru_stime-before.ru_utime-before.ru_stime)


def audit(project, snapshot, job, original, record):
    """Require the one known packaging failure and independently bind every leg."""
    require(original['status']=='UNVERIFIED' and original['flow_rc']==0 and original['ppa_rc']==0
            and original['terminal']['final_layout'] and original['terminal']['verification_stop']==1
            and all(original[k]==v for k,v in job.items()), 'Not the registered interrupted cell')
    require(not (project/'reports/signoff_gate.json').exists() and
            not (project/'reports/t2a-workspace-unsafe.json').exists(), 'Not a missing gate')
    transcript = (project/'eval_arm.log').read_text(errors='replace')
    failures = [x for x in transcript.splitlines() if x.startswith('[strict-signoff]') and 'failed' in x]
    require(failures == ['[strict-signoff] strict-gate failed (rc=2)'] and
            "can't open file '/signoff_gate.py'" in transcript, 'Unexpected checker failure')
    run, = (project/'backend').glob('RUN_*')
    manifest = read(project/'manifest.json')
    require(not manifest.get('area_reference_policy'), 'Expected frozen explicit area references')
    tag = run.name
    src = project/'reports'
    pointer = read(project/'backend/.r2g_signoff_run')
    require(pointer['run_tag']==tag and pointer['run_dir']==str(run) and
            original['terminal']['judged_run']==tag, 'Wrong run owner')
    layout = run/'final/6_final.def'
    if not layout.is_file():
        layout = run/'results/6_final.def'
    verify(layout, pointer['def_sha256'])
    verify(run/'results/6_final.gds', pointer['gds_sha256'])
    ledger = src/'resource_ledger.jsonl'
    verify(ledger, original['ledger_sha256'])
    events = list(map(json.loads, ledger.read_text().splitlines()))
    accounting = runtime.accounting_check(events, [run])
    require(accounting['passed'] and accounting['flows']==1 and accounting['zero_online_requests']
            and accounting==original['accounting'] and ledger_cost(ledger)==original['costs'],
            'Ledger mismatch')
    require(sorted((e['checker'],e['exit_status']) for e in events if e['type']=='checker_run')
            == [('drc',0),('lvs',0),('rcx',0)], 'Missing successful checker execution')
    strict = read(src/'strict_signoff.json')
    require(strict['run_tag']==tag and strict['status']=='fail'
            and strict['checks']['signoff_gate']=={'status':'missing'},'Original strict receipt mismatch')
    for leg in ('drc','lvs','rcx','route'):
        require(strict['checks'][leg]==read(src/(leg+'.json')), 'Checker mismatch: '+leg)
    require(audit_run(project,job)==original['execution'], 'Execution mismatch')
    env = {'R2G_TASK_MANIFEST':str(project/'manifest.json')}
    checks = envelope.envelope(manifest,project,run,env)
    require(checks['status'] in ('PASS','FAIL') and checks['config']['ok'] and
            not checks['area']['unverified'] and all(original['terminal']['envelope'][k]==v
            for k,v in checks.items()), 'Envelope mismatch')
    copy = ['backend/.r2g_signoff_run','constraints/config.mk','constraints/constraint.sdc',
            'lvs/netgen_lvs_result.json','manifest.json']
    copy.extend('reports/'+key+'.json' for key in ('drc','lvs','rcx','route','ppa','timing_check'))
    for rel in ('metadata.json','reports/signoff_manifest.json'):
        if (project/rel).exists():
            copy.append(rel)
    files = [project/k for k in copy]+[layout,run/'results/6_final.gds',src/'strict_signoff.json',
        src/'acceptance.json',ledger,project/'eval_arm.log',run/'effective-config.json',run/'r2g_action.json',
        run/'stage_log.jsonl',run/'stage_artifact_manifest.jsonl',run/'logs/6_report.json',run/'executor.jsonl']
    record['input_sha256'] = {str(p):sha(p) for p in files}
    for rel in copy:
        target = snapshot/rel
        target.parent.mkdir(exist_ok=True,parents=True)
        shutil.copyfile(project/rel,target)
        verify(target,record['input_sha256'][str(project/rel)])
    calls = record['postprocessing']['calls']
    rc = call(GATE,[snapshot,'--run-dir',run,'--def',layout,'--mode','strict'],snapshot,calls)
    gate_file = snapshot/'reports/signoff_gate.json'
    gate = read(gate_file)
    require(gate['mode']=='strict' and rc==(0 if gate['status']=='pass' else 3)
            and gate['status'] in ('pass','pass_with_caveats','dirty'), 'Gate unavailable')
    require(call(ACCEPT,[snapshot,'--expected-clock-period',manifest['expected_clock_period_ns']],
                 snapshot,calls)==0, 'Acceptance invocation failed')
    acc_file = snapshot/'reports/acceptance.json'
    acc = read(acc_file)
    before = read(src/'acceptance.json')
    require(set(before['unknown'])=={'A1_flow_complete','A5_antenna','A11_provenance'} and
            all(acc['checks'][k]==v for k,v in before['checks'].items() if k not in before['unknown']),
            'Non-gate evidence changed')
    terminal = dict(judged_run=tag,final_layout=True,envelope=checks,
        acceptance=dict(accepted=acc['accepted'],failed=acc['failed'],unknown=acc['unknown'],
                        checks={k:v['result'] for k,v in acc['checks'].items()}),
        accepted=rc==0 and acc['accepted'] and checks['status']=='PASS')
    obs, proof = read_transition(project,terminal,snapshot=snapshot,action_id=job['name'],verify_drc=True)
    require(obs['status']=='MEASURED_SIGNOFF',str(obs))
    require(gate['status']=='pass' or obs['failed_checks'], 'Gate rejection unexplained by acceptance')
    for path, expected in record['input_sha256'].items():
        verify(Path(path),expected)
    record.update(terminal=terminal,observation=obs,proof=proof,area=checks['area']['metrics'],
                  gate=dict(status=gate['status'],blockers=gate['blockers'],caveats=gate['caveats'],
                            sha256=sha(gate_file)),acceptance_sha256=sha(acc_file),
                  status='ACCEPTED' if terminal['accepted'] else 'NOT_ACCEPTED')


def summarize(out, records, elapsed):
    counts = Counter(r['status'] for r in records)
    calls = [c for r in records for c in r['postprocessing']['calls']]
    costs = {k:sum(r.get('costs',{}).get(k,0) for r in records)
             for k in ('flows','tool_calls','known_tokens','requests','unknown_requests')}
    save(out/'summary.json',dict(status_counts=counts,original_costs=costs,
         original_cost_records=sum('costs' in r for r in records),
         original_worker_s=sum(r.get('wall_s',0) for r in records),
         postprocessing=dict(flows=0,llm_requests=0,tokens=0,wall_s=elapsed,
             calls=len(calls),child_cpu_s=sum(c['cpu_s'] for c in calls))))
    lines = ['# SKY130HD component gate recovery','',
             'Original receipts remain UNVERIFIED. Only the missing strict gate and acceptance were replayed.',
             'The two postprocessing calls per recovered case are separate from original tool counts.',
             'Deltas use the same-design fresh base. Positive WNS deltas indicate improvement.','',
             '|Case|Recovered|WNS ns|Δ WNS ns|TNS ns|Setup count|DRC|Cell µm²|Cell cap µm²|Excess µm²|Flows|Tools|Tokens|Minutes|Audit s|',
             '|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|']
    bases = {r['design']:r['observation'] for r in records if r['label']=='base' and 'observation' in r}
    for r in records:
        obs = r.get('observation')
        values = ['—']*8
        if obs:
            a = r['area']['stdcell']
            cap = a['ref']*(1+a['cap'])
            base = bases.get(r['design'])
            values = [obs['setup_wns'],round(obs['setup_wns']-base['setup_wns'],6) if base else '—',
                      obs['setup_tns'],obs['setup_violations'],sum(obs.get('drc_counts',{}).values()),
                      a['final'],round(cap,2),round(max(0,a['final']-cap),2)]
        c = r.get('costs',{})
        fields = [r['name'],r['status'],*values,c.get('flows','—'),c.get('tool_calls','—'),
                  c.get('known_tokens','—'),round(r['wall_s']/60,2) if 'wall_s' in r else '—',
                  round(r['postprocessing']['wall_s'],3)]
        lines.append('|'+'|'.join(map(str,fields))+'|')
    (out/'results.md').write_text('\n'.join(lines)+'\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('original',type=Path)
    parser.add_argument('output',type=Path)
    cli = parser.parse_args()
    original, out = cli.original.resolve(), cli.output.resolve()
    require(not out.is_relative_to(original), 'Output must be outside the original experiment')
    start = time.monotonic()
    reg = original/'registration.json'
    verify(reg,(original/'registration.sha256').read_text().strip())
    info = read(reg)
    require(not info['paper_data'] and not info['learning'], 'Expected component DEV registration')
    for k,v in info['pins'].items():
        verify(original/k,v)
    scripts = [GATE,ACCEPT,SKILL/'scripts/flow/stage_artifacts.py',SKILL/'scripts/flow/effective_stages.py',
               Path(__file__),*(CODE/'memory/scripts'/k for k in ('bound_signoff.py','engineer_component_dev.py',
               't2a_runtime.py','t2a_envelope.py','t2_nb_followup.py'))]
    names = [j['name'] for j in info['jobs']]
    require(len(names)==len(set(names)) and all(Path(n).name==n and n not in ('.','..','') for n in names),
            'Invalid job names')
    out.mkdir(parents=True,exist_ok=False)
    (out/'receipts').mkdir()
    save(out/'source.json',dict(original=str(original),registration_sha256=sha(reg),revision=info['revision'],
                                verification_code={str(p):sha(p) for p in scripts}))
    records = []
    for job in info['jobs']:
        name = job['name']
        t0 = time.monotonic()
        snapshot = out/'snapshots'/name
        receipt = original/'receipts'/(name+'.json')
        row = dict(job,status='UNVERIFIED',snapshot=str(snapshot),original_receipt=str(receipt),
                   postprocessing=dict(calls=[],flows=0,requests=0,tokens=0))
        try:
            r = read(receipt)
            row.update(original_sha256=sha(receipt),original_status=r['status'],costs=r['costs'],
                       accounting=r['accounting'],wall_s=r['wall_s'],ledger_sha256=r['ledger_sha256'])
            audit(original/'episodes'/name,snapshot,job,r,row)
        except Exception as exc:
            row.update(status='UNVERIFIED',reason=f'{type(exc).__name__}: {exc}')
        row['postprocessing']['wall_s'] = time.monotonic()-t0
        save(out/'receipts'/receipt.name,row)
        records.append(row)
        print(name,row['status'],row.get('reason',''),flush=True)
    summarize(out,records,time.monotonic()-start)
    if any(r['status']=='UNVERIFIED' for r in records):
        raise SystemExit(2)


if __name__=='__main__':
    main()
