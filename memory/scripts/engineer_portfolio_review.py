"""Receipt-only paired report for a frozen portfolio rerun. No tool or provider imports."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import time


def read(path):
    return json.loads(path.read_bytes())


def card_review(events):
    """Proposal, choice and measured execution are different events."""
    choices=[{k:e.get(k) for k in ('sequence','slot','skill','binding','choice')}
             for e in events if e.get('type')=='engineering_card_choice']
    transitions=[{k:e.get(k) for k in ('sequence','consent','prior','parent','goal')}
                 for e in events if e.get('type')=='engineering_goal_transition']
    return dict(choices=choices, transitions=transitions)


def collect(path, control):
    if not path.is_file() or not path.stat().st_size:
        return dict(status='WAITING', comparable=False)
    r=read(path)
    if r['status']=='RUNNING':
        return dict(status='RUNNING', comparable=False)
    checks=[]
    costs=r.get('costs') or {}
    final=r.get('final') or {}
    qual=r.get('qualification_observation') or {}
    if not (r.get('pair_ready') and r.get('fresh_area')==control['area']
            and {k:v for k,v in qual.items() if k!='run_tag'}==control['signoff']):
        checks.append('pair')
    ledger=Path(r.get('ledger') or '.')
    raw=ledger.read_bytes() if ledger.is_file() else b''
    if not raw or sha256(raw).hexdigest()!=r.get('ledger_sha256') or not (r.get('accounting') or {}).get('passed'):
        checks.append('ledger')
    events=[json.loads(s) for s in raw.splitlines() if s]
    routes=Counter(e['route'] for e in events if e.get('type')=='dynamic_route')
    usage=r.get('token_usage') or {}
    if (not usage.get('measurement_complete') or costs.get('unknown_requests')!=0
            or usage.get('llm_requests')!=costs.get('requests')
            or costs.get('known_tokens')!=usage.get('total_tokens')
            or type(costs.get('known_tokens')) is not int or type(costs.get('requests')) is not int
            or any(type(costs.get(k)) is not int for k in ('flows','tool_calls'))
            or sum(e.get('type')=='llm_request' for e in events)!=costs.get('requests')):
        checks.append('usage')
    status=r['status']
    if status not in ('ACCEPTED','NOT_ACCEPTED') or final.get('accepted') is not (status=='ACCEPTED'):
        checks.append('status')
    wns=None
    p=Path(r['project'])/'reports/ppa.json'
    if p.is_file() and final.get('judged_run'):
        ppa=read(p)
        if ppa.get('run_tag')==final['judged_run']:
            wns=ppa.get('summary',{}).get('timing',{}).get('setup_wns')
    if type(wns) not in (int,float) or not abs(wns)<1e30:
        checks.append('wns')
        wns=None
    steps=[]
    for d in (r.get('agent_run') or {}).get('decisions',[]):
        x=d.get('execution') or {}
        obs=x.get('attempt_observation') or {}
        steps.append(dict(step=d.get('sequence'),edit=x.get('effective_delta'),status=x.get('status'),
                          flow=x.get('flow_launched'),rolled_back=x.get('rolled_back'),
                          trial_wns=obs.get('setup_wns'),failures=obs.get('failed_checks'),
                          violations=obs.get('area_violations')))
    return dict(status=status,comparable=not checks,issues=checks,wns=wns,
                minutes=round(r['wall_s']/60,1) if r.get('wall_s') else None,
                routes=dict(routes),steps=steps,card_review=card_review(events),reason=r.get('reason'),**costs)


def render(target, previous, baseline):
    state=read(target/'state.json')
    reg=read(target/'registration.json')
    rows={}
    md=['# SKY130HD 配对复测','',f"开发实验 · 5 ns · {reg['portfolio_policy']} · {state['phase']}",
        '', '每个设计每版一次，负载可能不同。新版只在终态后列出用量，包含失败和恢复。UNKNOWN 单列，不参与净节省比较。',
        '', '|设计|版本|严格终态|最终 WNS (ns)|请求|已知 tokens|UNKNOWN 请求|Flows|工具调用|分钟|配对与核账|',
        '|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|']
    notes=[]
    for job in reg['jobs']:
        name=job['id']
        control=read(target/'controls'/(name+'.json'))
        group=rows[name]={}
        for label,folder,arm in [('R2G',baseline,'CONTROL'),('旧 TEHM',previous,'SHORT_CARD'),
                                 ('新 TEHM',target,'SHORT_CARD')]:
            r=group[label]=collect(folder/'receipts'/f'{name}--{arm}.json',control)
            fields=[name,label,r['status']]+[r.get(k) for k in (
                'wns','requests','known_tokens','unknown_requests','flows','tool_calls','minutes')]
            fields.append('通过' if r['comparable'] else ', '.join(r.get('issues',[])) or '待核')
            md.append('|'+'|'.join('—' if x is None else str(x) for x in fields)+'|')
        now=group['新 TEHM']
        if now['comparable']:
            for label in ('R2G','旧 TEHM'):
                old=group[label]
                if not old['comparable']:
                    continue
                delta=[f"{text} {now[k]-old[k]:+,}" for k,text in [('requests','请求'),('known_tokens','tokens'),('flows','flows'),('tool_calls','工具调用')]]
                notes.append(f"- {name} 相比 {label}，"+'，'.join(delta)+'。')
        if now.get('routes'):
            notes.append(f"- {name} 的选择记录为 "+'、'.join(f'{k} {v} 次' for k,v in now['routes'].items())+'。')
        review=now.get('card_review',{})
        cards=review.get('choices',[])
        if cards:
            for skill in sorted({x['skill'] for x in cards}):
                counts=Counter(x['choice'] for x in cards if x['skill']==skill)
                notes.append(f"- {name} 的 {skill} 在 {sum(counts.values())} 条模型决策中出现，"
                             +'、'.join(f'{k} {v} 次' for k,v in sorted(counts.items()))
                             +'。动作相同不证明模型依赖了该经验。')
        for tr in review.get('transitions',[]):
            notes.append(f"- {name} 在第 {tr['sequence']} 步依据 {tr['consent']} 转向 {tr['goal']}。实际执行和验收另计。")
    md+=['','## 新版减对照','']+(notes or ['待新版完成签核及核账后计算。'])
    folder=target/'review'
    folder.mkdir(exist_ok=True)
    for name,text in [('paired_effect.md','\n'.join(md)+'\n'),('paired_effect.json',json.dumps(rows,indent=2)+'\n')]:
        tmp=folder/(name+'.partial')
        tmp.write_text(text)
        tmp.replace(folder/name)
    return state['phase']


if __name__=='__main__':
    cli=argparse.ArgumentParser(description=__doc__)
    for name in ('target','previous','baseline'):
        cli.add_argument(name,type=Path)
    cli.add_argument('--watch',action='store_true')
    args=cli.parse_args()
    while render(args.target,args.previous,args.baseline)=='RUNNING' and args.watch:
        time.sleep(600)
