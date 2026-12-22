"""Receipt-only paired report for a frozen portfolio rerun. No tool or provider imports."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import time

import repair_residual


def read(path):
    return json.loads(path.read_bytes())


def card_review(events):
    """Proposal, choice and measured execution are different events."""
    choices=[{k:e.get(k) for k in ('sequence','slot','skill','binding','choice')}
             for e in events if e.get('type')=='engineering_card_choice']
    transitions=[{k:e.get(k) for k in ('sequence','consent','prior','parent','goal')}
                 for e in events if e.get('type')=='engineering_goal_transition']
    return dict(choices=choices, transitions=transitions)


def trial_result(x):
    """Signed cell area against the original envelope of the graded trial."""
    import math
    obs=x.get('attempt_observation') or {}
    verdict=x.get('verdict') or {}
    result=dict(disposition='未核验',area_delta=None)
    if (x.get('flow_launched') is not True or x.get('flow_rc')!=0
            or obs.get('status')!='MEASURED_SIGNOFF' or not obs.get('run')
            or obs['run']!=verdict.get('judged_run')):
        return result
    if x.get('rolled_back') is True:
        result['disposition']='回滚'
    elif x.get('rolled_back') is False and x.get('status')=='RETAINED':
        result['disposition']='保留'
    area=(verdict.get('envelope') or {}).get('area') or {}
    m=(area.get('metrics') or {}).get('stdcell') or {}
    ref,cap,final=(m.get(k) for k in ('ref','cap','final'))
    if (m.get('ref_stage')=='initial_2_1_floorplan'
            and all(type(v) in (float,int) and math.isfinite(v) for v in (ref,cap,final))
            and min(ref,final)>0 and cap>=0):
        result['area_delta']=round(final-ref*(1+cap),2)
    return result


def collect(path, control):
    if not path.is_file() or not path.stat().st_size:
        return dict(status='WAITING', comparable=False,repair_residual=repair_residual.unknown('waiting'))
    r=read(path)
    if r['status']=='RUNNING':
        return dict(status='RUNNING', comparable=False,repair_residual=repair_residual.unknown('pending_signoff'))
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
    from experience_audit import summarize
    summary=summarize(events,r)
    if summary!=r.get('experience_omission') or (summary and not summary['complete']):
        checks.append('omission')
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
    residual=repair_residual.measure(r,wns)
    if 'repair_residual' in r and residual!=r['repair_residual']:
        checks.append('residual')
        residual=repair_residual.unknown('receipt_mismatch')
    if 'pair' in checks or 'status' in checks or 'ledger' in checks:
        residual=repair_residual.unknown('unverified_comparison')
    steps=[]
    for d in (r.get('agent_run') or {}).get('decisions',[]):
        x=d.get('execution') or {}
        obs=x.get('attempt_observation') or {}
        steps.append(dict(step=d.get('sequence'),edit=x.get('effective_delta'),status=x.get('status'),
                          goal=d.get('local_goal'),delegated_by=d.get('delegated_by'),skill=d.get('skill'),
                          flow=x.get('flow_launched'),rolled_back=x.get('rolled_back'),
                          trial_wns=obs.get('setup_wns'),failures=obs.get('failed_checks'),
                          violations=obs.get('area_violations'),**trial_result(x)))
    return dict(status=status,comparable=not checks,issues=checks,wns=wns,repair_residual=residual,
                minutes=round(r['wall_s']/60,1) if r.get('wall_s') else None,
                plans=[dict(run=e['run'],plan=e['plan']) for e in events if e.get('type')=='engineering_repair_plan'],
                grants=[{k:e.get(k) for k in ('origin','requested','authorized','pending','reason','type')}
                        for e in events if e.get('type') in ('engineering_delegation','engineering_delegation_ended')],
                routes=dict(routes),steps=steps,experience_omission=summary,card_review=card_review(events),reason=r.get('reason'),**costs)



def residual_table(rows):
    md=['','## 修复残余','',
        '残余率按终验仍失败的初始检查项数除以初始失败检查项数计算。每项检查只计一次。新增失败及面积超限另列。即使残余率为零，仍以严格终验判定成功。',
        'Setup 缺口残余按最终负 WNS 的绝对值除以初始负 WNS 的绝对值计算。时序达标记为 0%，大于 100% 表示恶化。仅用终验状态，不计已回滚动作。','',
        '|设计|版本|初始故障残余率 ↓|仍未通过|新增失败|Setup 缺口残余 ↓|',
        '|---|---|---:|---|---|---:|']
    for name,group in rows.items():
        for label,r in group.items():
            m=r.get('repair_residual') or {}
            if m.get('status')!='MEASURED':
                state='待终验' if r['status'] in ('RUNNING','WAITING') else 'UNKNOWN'
                md.append(f'|{name}|{label}|{state}|—|—|—|')
                continue
            remaining='、'.join(m['remaining']) or '无'
            new='、'.join(m['new']) or '无'
            rate=f"{len(m['remaining'])}/{len(m['initial'])}（{m['fraction']:.1%}）"
            deficit=m['setup_deficit_fraction']
            wns=f'{deficit:.1%}' if deficit is not None else '不适用'
            md.append(f'|{name}|{label}|{rate}|{remaining}|{new}|{wns}|')
    return md


def omission_table(rows):
    audits=[(name,group['新 TEHM'].get('experience_omission')) for name,group in rows.items()]
    if not any(a for _,a in audits):
        return []
    md=['','## 经验遗漏检查','',
        '每轮按经验身份去重，参数化工程师候选按绑定动作细分。跨轮累计机会次数。纯文本参考命中另记，不与动作重复相加。',
        '直接执行资格与待授权建议分列。展示需消费凭证，自写相同编辑单列。只有明确调用并启动 flow 才计执行。',
        '改善要求签核实测且保留进展。终验仅计同一运行通过严格验收的末步。中断行只列已观测数量，缺失记录不补零。',
        '', '|设计|轮次|检索|直接合格|待授权|过滤|展示|模型未选|主动拒绝|自行同改|执行|改善|终验通过|过滤原因|',
        '|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|']
    for name,audit in audits:
        if not audit or audit.get('counts') is None:
            md.append(f'|{name}|缺记录|'+'—|'*12)
            continue
        for turn in [*audit['rounds'],audit]:
            label=str(turn.get('sequence','合计'))
            if turn.get('interrupted') or turn.get('complete') is False:
                label+='（不完整）'
            values=[name,label]+[str(turn['counts'][k]) for k in (
                'retrieved','local_eligible','reference_candidates','filtered','shown',
                'not_selected','declined','matching_edit_only','executed','improved','final_accepted')]
            values.append('、'.join(f'{k} × {v}' for k,v in sorted(turn['filters'].items())) or '—')
            md.append('|'+'|'.join(values)+'|')
    md+=['','同故障历史只用于诊断覆盖。仍需核验参数、独立来源及当前风险才能直接执行。',
         '', '|设计|轮次|故障|同类历史|已准入|完整任务见证|纯参考命中|直接检查|工程师检查|路由说明|',
         '|---|---|---|---:|---:|---:|---:|---|---|---|']
    for name,audit in audits:
        for t in (audit or {}).get('rounds',[]):
            h=t.get('history') or {}
            fields=[name,str(t['sequence'])]+[str(h.get(key,'—')) for key in
                ('signature','matching_units','admitted','whole_task_witnesses')]
            channels=t['channels']
            refs=t['counts']['reference_hits']
            fields+=[str(refs) if refs or channels['reference']=='checked' else '—',
                     channels['native'],channels['engineer'],'、'.join(t['notes']) or '—']
            md.append('|'+'|'.join(fields)+'|')
    return md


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
    md+=residual_table(rows)
    md+=['','## 新版减对照','']+(notes or ['待新版完成签核及核账后计算。'])
    md+=['','## 修复顺序建议','']
    for name,group in rows.items():
        for i,entry in enumerate(group['新 TEHM'].get('plans',[]),1):
            p=entry['plan']
            md.append(f"- {name} 建议 {i} · {p['suggest']} · {p['why']} {p.get('if_retained','')} {p.get('if_area_rejected','')}")
    md+=['','## 后续试验与回滚','']
    for name,group in rows.items():
        result=group['新 TEHM']
        for grant in result.get('grants',[]):
            if grant.get('reason'):
                md.append(f"- {name} 第 {grant['origin']} 步的后续试验停止，原因为 {grant['reason']}。")
            elif grant.get('requested'):
                md.append(f"- {name} 第 {grant['origin']} 步请求授权 {grant['requested']} 次，实际获准 {grant['authorized']} 次。")
        for step in result.get('steps',[]):
            if step.get('delegated_by') is None:
                continue
            md.append(f"- {name} 第 {step['step']} 步跟进第 {step['delegated_by']} 步，"
                      f"目标 {step['goal']}，动作 {step['skill']}，启动 flow {step['flow']}，"
                      f"试验 WNS {step['trial_wns']} ns，回滚 {step['rolled_back']}。")
    md+=['','## 逐步签核对照','',
         '标准单元面积差为试验面积减原始上限，正值表示超限。回滚行仅反映试验结果，最终状态见主表。',
         '', '|设计|版本|步|实际改动|试验 WNS (ns)|面积差 (µm²)|处理|',
         '|---|---|---:|---|---:|---:|---|']
    for name,group in rows.items():
        for label in ('旧 TEHM','新 TEHM'):
            for step in group[label].get('steps',[]):
                changes=', '.join(f'{k}={v!r}' for k,v in sorted((step['edit'] or {}).items()))
                fields=[name,label,step['step'],changes or '—',step['trial_wns'],
                        step['area_delta'],step['disposition']]
                md.append('|'+'|'.join('—' if v is None else str(v).replace('|','&#124;') for v in fields)+'|')
    md+=omission_table(rows)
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
