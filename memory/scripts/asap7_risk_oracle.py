"""Read-only development audit of two-edit order ceilings vs executable continuations.

Run in a fresh process from experiments/runtime. Only consume hash-pinned inputs,
never run tools, submit requests or grant an extra action. Output into a new check.
"""
import argparse
import ast
import csv
import hashlib
import importlib.util
import json
import math
import sys
from collections import Counter
from pathlib import Path
from statistics import mean
from types import SimpleNamespace

BASE = Path(__file__).resolve().parents[3]
REVIEW = BASE / 'checks/asap7-review-20261228'
PINS = {
    'controls.py': '2164c3e28f6028b91f158815f0409ef35e2dda4807889feaaea75907ee57b507',
    'controls.csv': 'ad3f60463a4063a7ab52f7dbc5d22ebb80a3dfc6a7b48e5f7850a9f4df19847c',
    'local.csv': '8aa47a9d8896749d39963777c69a86737edfd9579ac20dd8385c3667014914f9',
}
COST = ('edits', 'openroad_invocations', 'wall_s', 'cpu_s', 'model_requests', 'tokens', 'orfs_flows')


def require(ok, message):
    if not ok:
        raise ValueError(message)


def load():
    for name, fingerprint in PINS.items():
        require(hashlib.sha256((REVIEW/name).read_bytes()).hexdigest() == fingerprint,
                'changed input: ' + name)
    spec = importlib.util.spec_from_file_location('_physical_controls', REVIEW/'controls.py')
    controls = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(controls)
    # Controls pins the snapshot and the hashes of its scripts before import.
    cases = controls.collect()
    import asap7_feedback_dev as host
    for module in (host, host.planner, host.engineering, host.paths, host.scratch):
        require(Path(module.__file__).resolve().is_relative_to(controls.OLD/'code'), 'mixed runtime')
    reg = host.registration()
    require(reg['max_edits'] == host.LIMIT == 3 and reg['available_online'] == 0,
            'unexpected frozen grants')
    book = host.acquire()
    study = host.read(controls.OLD/'engineering.json')
    require(book == host.read(controls.OLD/'experience.json')
            and study == host.engineering_index(host.read(host.INVENTORY)['projects']),
            'history mismatch')
    return SimpleNamespace(c=controls, h=host, p=host.planner, e=host.engineering,
                           cases=cases, reg=reg, book=book, study=study)


def same_key(row):
    return row['group'], row['id'], int(row['period'])


def is_restart(branches):
    """Branch labels denote observed physical edges. Verify the parent hashes separately."""
    return ([Path(b).parts[-2:] for b in branches] == [('ST','first'), ('TS','first')]
            and Path(branches[0]).parents[1] == Path(branches[1]).parents[1])


def order_ceiling(st, ts):
    """Tie-break in favour of ST. No oracle label on censored pairs."""
    if st is None or ts is None:
        return None, None
    return ('TS', ts) if ts < st else ('ST', st)


def admit(reply, action):
    rows = [x for x in reply['ranking'] if x['action'] == action]
    require(len(rows) == 1, 'missing or duplicate candidate')
    x = rows[0]
    why = []
    if not x['exact']:
        why.append('no_exact')
    if len(x['support']) < 2:
        why.append('insufficient_sources')
    why.extend(x[k] for k in ('omit_reason', 'local_omit_reason') if x.get(k))
    if not x['sufficient'] and not why:
        why.append('not_sufficient')
    selected = reply['route'] == 'local' and reply['action'] == action
    require(not (selected and why), 'inconsistent local grant')
    return dict(eligible=not why, selected=selected, decision=reply['route'],
                reasons=why, support=x['support'], score=x['score'],
                related_failures=x['related_failures'])


def area_cost(row):
    """Charge the observed prefix only once, including any sunk rejected work."""
    return dict(row['cost'], edits=int(row['action'] is not None))


def price(rows):
    return {k: sum(area_cost(x)[k] for x in rows) for k in COST}


def ledger(receipts, expected):
    observed = price(receipts)
    require(all(math.isclose(observed[k], float(expected[k]), rel_tol=1e-10)
                for k in COST), 'receipt cost mismatch')
    return observed


def under_budget(reference, candidate):
    # Exact, ex-post feasibility, not an estimation of scheduler wall time.
    return {k: candidate[k] <= reference[k] + 1e-9
            for k in ('edits', 'openroad_invocations', 'wall_s')}


def investigate(env, key, case, row, restart):
    """Use the correct ODB/SDC and compare the S gate with and without preceding rejection."""
    group, name, period = key
    c, h, e, p = env.c, env.h, env.e, env.p
    origin = case['owner']['design']
    base = c.TRIAL/c.GROUPS[group]/name
    folder = base/'0' if group == 'midpoint' else base
    root = e._row(base/'root')
    require(root['period_ps'] == period and root['odb_sha256'] == case['odb'], 'wrong root')
    meta = h.read(BASE/'checks'/(e.OLD if name.startswith('X') else e.STUDY)/'inventory'/name/'audit.json')
    ctx = SimpleNamespace(profile=h.E.designs[0], floorplan_log=Path(meta['floorplan_log']),
                          binding=root['binding'])
    require(h.sha(ctx.floorplan_log) == meta['floorplan_sha256'], 'floorplan drift')
    view = e.view(env.study, case['owner'], root['odb_sha256'])

    def choose(parent, facts):
        state = p.read_state(parent)
        def authorized(a, s):
            return (s == state and a in h.MENU and ctx.binding == parent['binding']
                    and env.reg['formal_launch_allowed'] is False and env.reg['write_back'] is False)
        return p.decide(state, h.MENU, env.book, facts, group=origin, scope=env.reg['scope'],
                        arm='TEHM', authorize=authorized, headroom=h.headroom(ctx, parent),
                        online_left=0, local_left=h.LIMIT-len(facts), targets=h.targets,
                        compensation=facts[-1]['measurement']['compensation'] if facts else [],
                        observation=h.paths.observe(parent['out'], parent), engineering=view)

    def observed(parent, letter, step):
        path = folder/step
        trial = e._trial(parent, e.OPS[letter], path)
        require(trial['status']=='MEASURED' and
                trial['artifacts']['constraint.sdc'] == root['artifacts']['constraint.sdc'],
                'missing or altered same-parent measurement')
        return trial, p.make_fact(origin, env.reg['scope'], root, parent, trial, h.sha(path/'result.json'))

    first = choose(root, [])
    s, t = e.OPS['S'], e.OPS['T']
    require(admit(first, s)['selected'], 'first action drift')
    t_gate = admit(first, t)
    timing, ft = observed(root, 'T', 'TS/first')
    require(ft['measurement']['keep'] and p.read_state(timing)['deficits'], 'no retained T prefix')
    direct = admit(choose(timing, [ft]), s)
    follow, ff = observed(timing, 'S', 'TS/second')
    ts = case['paths']['TS']
    ts_cost = ledger([root, timing, follow], ts)
    severity = ff['measurement']['current']['severity']
    require(math.isclose(severity, ts['severity']), 'unexpected retained TS layout')
    entry = dict(group=group,id=name,period=period,origin=case['cluster'],restart=restart,
                 T_root=t_gate, S_after_T=direct, T_parent_odb=timing['parent_sha256'],
                 S_after_T_parent_odb=follow['parent_sha256'], T_only=ft['measurement']['current']['severity'],
                 TS=severity, second_S_outcome=ff['measurement']['outcome'],
                 TS_cost=ts_cost, T_cost=price([root,timing]), additional_S_cost=price([follow]))
    if restart:
        trial, fs = observed(root, 'S', 'ST/first')
        require(not fs['measurement']['keep'] and row['status']=='two_step_limit'
                and ast.literal_eval(row['parents']) == [case['odb'],case['odb']]
                and row['retained'] == timing['odb_sha256']
                and math.isclose(entry['T_only'],float(row['severity'])), 'not a restored T prefix')
        recovery = h.recovery(ctx, root, root, trial, [fs], env.book, origin, env.reg)
        require(not recovery['eligible'] and admit(choose(root,[fs]),t)['selected'],
                'expected a fresh T on the restored root')
        third = admit(choose(timing, [fs,ft]), s)
        entry.update(S_after_restart=third, first_S_outcome=fs['measurement']['outcome'],
                     recovery=recovery['reason'], rejected_cost=price([trial]),
                     prefix_cost=ledger([root,trial,timing],dict(row,edits=row['steps'])),
                     diagnostic_cost=price([root,trial,timing,follow]))
        entry['direct_TS_fits_prefix_budget']=under_budget(entry['prefix_cost'],ts_cost)
        entry['diagnostic_fits_prefix_budget']=under_budget(entry['prefix_cost'],entry['diagnostic_cost'])
    return entry


def compare(env):
    records = env.c.csvread(REVIEW/'local.csv')
    local = {same_key(row):row for row in records if row['arm']=='TEHM'}
    controls = {(same_key(r),r['model']):r for r in env.c.csvread(REVIEW/'controls.csv')}
    require(len(local)==sum(r['arm']=='TEHM' for r in records)==42 and
            local.keys()==env.cases.keys(), 'unpaired inputs')
    table, audits = [], []
    for key, case in env.cases.items():
        row = local[key]
        arms = case['paths']
        for k, x in arms.items():
            official = controls[key,k]
            require(official['proof']==x['proof'] and
                    official['severity']==('' if x['severity'] is None else str(x['severity'])),
                    'control endpoints changed')
        order, best = order_ceiling(arms['ST']['severity'],arms['TS']['severity'])
        current = float(row['severity']) if row['severity'] else None
        require((best is None)==(current is None), 'different censoring')
        gap = current-best if best is not None else None
        restart = is_restart(ast.literal_eval(row['branches']))
        entry = dict(group=key[0], id=key[1], period=key[2], origin=case['cluster'],
                     ST=arms['ST']['severity'], TS=arms['TS']['severity'], oracle=best,
                     selected=order, local=current, status=row['status'], gap=gap, restart=restart)
        if restart or (gap is not None and gap>0 and order=='TS'):
            event = investigate(env,key,case,row,restart)
            audits.append(event)
            entry['direct_T_eligible'] = event['T_root']['eligible']
            entry['direct_T_data'] = event['T_only']
            entry['can_continue_direct_T'] = event['S_after_T']['selected']
        if restart:
            entry['can_continue_restart'] = event['S_after_restart']['selected']
        table.append(entry)
    return table, audits


def summary(table):
    known = [r for r in table if r['gap'] is not None]
    denom = sum(r['gap'] for r in known)
    overlap = sum(r['gap'] for r in known if r['restart'])
    return dict(starts=len(table), measured=len(known), designs=len(set(r['id'] for r in table)),
                modes={k:dict(clear=sum(x[k]==0 for x in known),severity=mean(x[k] for x in known))
                       for k in ('ST','TS','local','oracle')},
                gap=denom, restart_gap=overlap, share=overlap/denom if denom>0 else None)


def costs(audits):
    rows = [r for r in audits if r['restart']]
    require(rows and all(x['T_root']['eligible'] for x in rows),'T alone not a local alternative')
    def policy(name, picked, value):
        return dict(name=name,starts=len(rows), severity=mean(value(x) for x in rows),
                    **{k:sum(picked(x)[k] for x in rows) for k in COST})
    def gated(row):
        return row['S_after_restart']['selected']
    return [
        policy('restart',lambda x:x['prefix_cost'],lambda x:x['T_only']),
        policy('restart_third_grant',lambda x:x['diagnostic_cost'] if gated(x) else x['prefix_cost'],
               lambda x:x['TS'] if gated(x) else x['T_only']),
        policy('perfect_skip_T_only',lambda x:x['T_cost'],lambda x:x['T_only']),
        policy('physical_TS',lambda x:x['TS_cost'],lambda x:x['TS']),
        policy('restart_diagnostic_S',lambda x:x['diagnostic_cost'],lambda x:x['TS']),
    ]


def export_csv(path, rows):
    with path.open('w',newline='') as f:
        out=csv.DictWriter(f,fieldnames=list(dict.fromkeys(k for r in rows for k in r)))
        out.writeheader()
        out.writerows(rows)


def run(output):
    env = load()
    table, audits = compare(env)
    report = {k:summary([r for r in table if r['group'] in groups])
              for k,groups in [('all',('P90','P95','midpoint')),('planned',('P90','P95')),
                               ('boundary',('midpoint',))]}
    report.update(strict='UNKNOWN',offline=True,write_back=False,paper_data=False,pins=PINS,
                  snapshot=env.reg['snapshot'],restarts=costs(audits))
    output.mkdir(parents=True,exist_ok=False)
    export_csv(output/'states.csv',table)
    export_csv(output/'budget.csv',report['restarts'])
    for key, obj in [('summary',report),('decisions',audits)]:
        (output/(key+'.json')).write_text(json.dumps(obj,indent=2,allow_nan=False)+'\n')
    print(json.dumps(report['all'],indent=2))
    for x in audits:
        print(x['group'],x['id'],x['S_after_T']['selected'],x.get('S_after_restart',{}).get('selected'),
              x['T_only'],x['TS'])


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output',type=Path,help='new directory for the offline audit')
    run(parser.parse_args().output)
