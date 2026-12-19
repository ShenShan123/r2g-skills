"""Read-only menu audit. The measured interventions never enter the selector."""
import argparse
import os
from pathlib import Path
import time
from types import SimpleNamespace

from engineer_component_dev import read, save, digest, require, measured, ROOT, CODE, read_transition
from engineer_options import candidates
from engineer_trials import trials
from engineering_pack import args, bound_trials
from portfolio_card import PortfolioCard, VERSION
from repair_context import capture
from trial_selection import rank


def menu(project, terminal, history):
    """Replay only the ranking layer on a fresh base, with no prior attempts."""
    ctx = capture(project, terminal)
    require(ctx['proof'].get('run')==terminal['judged_run'], 'No bound base')
    manifest = read(project/'manifest.json')
    events = {}
    state = SimpleNamespace(base=SimpleNamespace(project=project,repair_context=ctx),
                            manifest=manifest,last=terminal,reference_attempted=set(),
                            engineering_delegation=SimpleNamespace(goal=None),
                            event=lambda kind, data:events.update({kind:data}))
    history_options = list(candidates(project,manifest,terminal,history=history))
    options = list(trials(project,manifest,ctx,[],set(),adaptive=True))
    options.extend(bound_trials(state,[]))
    PortfolioCard.compare(state,history_options,rank(options,ctx),True)
    return dict(version=VERSION, scope='fresh_base_reference_ranking_only',run=terminal['judged_run'],
                ranking=events['engineering_menu'],offers=[
                    dict(id=o['id'],set=args(o)['set'],stage=args(o)['rerun_from']) for o in state.menu])


def effect(base, trial):
    if not (measured(base) and measured(trial)):
        return None
    b, t = base['observation'], trial['observation']
    delta = {k:round(t[k]-b[k],6) for k in ('setup_wns','setup_tns','setup_violations')}
    delta['stdcell'] = round(trial['area']['stdcell']['final']-base['area']['stdcell']['final'],3)
    delta['new_failures'] = sorted(set(t['failed_checks'])-set(b['failed_checks']))
    delta['area_rejected'] = bool(t['area_violations'])
    delta['drc'] = t.get('drc_counts',{})
    delta['accepted'] = trial['status']=='ACCEPTED'
    return delta


def interaction(rows):
    main = ['map_target','map','target']
    if not all(rows.get(k) for k in main):
        return None
    return {k:round(rows['map_target'][k]-rows['map'][k]-rows['target'][k],6)
            for k in ('setup_wns','setup_tns','stdcell')}


def review(root, history):
    reg = read(root/'registration.json')
    require(digest(root/'registration.json')==(root/'registration.sha256').read_text().strip(),'Registration drift')
    frozen = read(root/'snapshot.json')
    require(digest(root/'snapshot.json')==reg['pins']['snapshot.json'],'Snapshot drift')
    for name, sha in frozen['files'].items():
        if name.startswith('memory/scripts/'):
            require(digest(CODE/name)==sha,'Different selection code: '+name)
    os.environ.update(FLOW_HOME=str(root/'orfs/flow'),ORFS_ROOT=str(root/'orfs'))
    lines = ['# 工程师候选排序核验', '',
             '仅回放新对照起点的候选排序，使用原工程师证据。无模型、无自动执行授权、无跨组写回。'
             '动作按参数集匹配，统一从综合开始计量，不比较增量重跑耗时。每组只运行一次。','']
    result = {}
    for design in sorted(set(j['design'] for j in reg['jobs'])):
        jobs = [j for j in reg['jobs'] if j['design']==design]
        paths = [root/'receipts'/(j['name']+'.json') for j in jobs]
        if not all(p.is_file() and p.stat().st_size and 'ended' in read(p) for p in paths):
            continue
        rows = {j['label']:read(p) for j,p in zip(jobs,paths)}
        for j in jobs:
            r = rows[j['label']]
            require(r['name']==j['name'] and r['edit']==j['edit'],'Job drift')
            if not measured(r):
                continue
            p = root/'episodes'/r['name']
            obs, proof = read_transition(p,r['terminal'],action_id=r['name'],verify_drc=True)
            require(obs==r['observation'] and proof==r['proof'] and r['accounting']['passed'] and
                    r['ledger_sha256']==digest(p/'reports/resource_ledger.jsonl'),'Result drift '+r['name'])
        base = rows['base']
        lines += ['## '+design,'']
        if not measured(base):
            lines += ['对照未取得完整测量，无法配对。','']
            result[design] = {'status':'UNVERIFIED_BASE'}
            continue
        replay = menu(root/'episodes'/base['name'],base['terminal'],history)
        deltas = {k:effect(base,r) for k,r in rows.items() if k!='base'}
        offered = {k:next((i+1 for i,a in enumerate(replay['offers']) if a['set']==rows[k]['edit']),None)
                   for k in deltas}
        pair = interaction(deltas)
        result[design] = dict(replay=replay,delta=deltas,position=offered,interaction=pair)
        lines += ['排序展示顺序为 '+(' → '.join(o['id'] for o in replay['offers']) or '无')+'。','',
                  '|配置|展示位置|ΔWNS ns|ΔTNS ns|Δ单元面积 µm²|面积越界|DRC 数|新增失败项|严格通过|',
                  '|---|---|---|---|---|---|---|---|---|']
        for label,d in deltas.items():
            if d is None:
                lines.append(f'|{label}|—|未验证|—|—|—|—|—|—|')
                continue
            values = [label,offered[label] or '未展示',d['setup_wns'],d['setup_tns'],d['stdcell'],
                      d['area_rejected'],sum(d['drc'].values()),','.join(d['new_failures']) or '无',d['accepted']]
            lines.append('|'+'|'.join(map(str,values))+'|')
        if pair:
            lines += ['',f"映射与目标组合的 WNS 改善量减去两个单项改善量之和为 {pair['setup_wns']:+.6f} ns。"]
        lines += ['','未展示的组合可能不属于候选集。展示顺序不能证明模型会采纳，局部改善也不能替代完整验收。','']
    save(ROOT/'comparison.json',result)
    (ROOT/'comparison.tmp').write_text('\n'.join(lines)+'\n')
    (ROOT/'comparison.tmp').replace(ROOT/'comparison.md')
    return len(result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('experiment',type=Path)
    parser.add_argument('previous_registration',type=Path)
    parser.add_argument('--wait',action='store_true')
    cli = parser.parse_args()
    root = cli.experiment.resolve()
    history = read(cli.previous_registration)['evidence']
    save(ROOT/'source.json',dict(registration=digest(cli.previous_registration),evidence=history,
                                measured_registration=digest(root/'registration.json')))
    last = -1
    while True:
        state = read(root/'state.json')
        if state['finished']!=last:
            count = review(root,history)
            last = state['finished']
            print(last,'finished,',count,'designs reviewed',flush=True)
        if not cli.wait or state['phase'].startswith('COMPLETE'):
            break
        time.sleep(60)


if __name__=='__main__':
    main()
