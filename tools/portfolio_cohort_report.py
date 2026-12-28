"""Read-only receipts to paired results. Output goes into the new cohort's review."""
from pathlib import Path
from statistics import mean
import csv
import hashlib
import json
import sys
import time


def read(p):
    return json.loads(p.read_bytes())


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def report(q, audit):
    if sha(q/'registration.json')!=(q/'registration.sha256').read_text().strip():
        raise ValueError('registration drift')
    reg=read(q/'registration.json')
    cache=read(audit/'receipts-cache.json')
    out=q/'review'
    out.mkdir(exist_ok=True)
    rows=[]
    for job in reg['jobs']:
        i=job['id']
        control=q/'controls'/(i+'.json')
        if sha(control)!=job['pins'][str(control)]:
            raise ValueError('control drift')
        dest=q/'receipts'/(job['name']+'.json')
        ep=read(dest) if dest.is_file() and dest.stat().st_size else {}
        done=bool(ep.get('ended'))
        m=ep.get('repair_residual') or {}
        paired=done and ep.get('pair_ready') and m.get('status')=='MEASURED'
        for method,d in read(control)['controls'].items():
            h,old=cache[d['receipt']]
            if h!=d['sha256']:
                raise ValueError('archive drift')
            rows.append(dict(id=i,arm=method,paired=bool(paired),status=d['status'],
                residual=float(d['residual']),setup=float(d['setup_residual']) if d['setup_residual'] else None,
                before=float(d['initial_setup_wns_ns']),after=float(d['final_setup_wns_ns']),
                new=d['new'],wall_s=old['ended']-old['started'],**old['costs']))
        if paired and (ep['status'] not in ('ACCEPTED','NOT_ACCEPTED') or
                       sha(Path(ep['ledger']))!=ep['ledger_sha256'] or
                       m['initial_wns_ns']!=rows[-1]['before']):
            raise ValueError('invalid terminal '+i)
        rows.append(dict(id=i,arm='NEW',paired=bool(paired),status=ep.get('status','QUEUED'),
            residual=m.get('fraction'),setup=m.get('setup_deficit_fraction'),before=m.get('initial_wns_ns'),
            after=m.get('final_wns_ns'),new='|'.join(m.get('new',[])),wall_s=ep.get('wall_s'),
            engineer_actions=ep.get('engineer_charges'),reason=ep.get('reason'),
            **(ep.get('costs') or {})))
    tmp=out/'cells.tmp'
    with tmp.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(dict.fromkeys(k for r in rows for k in r)))
        w.writeheader()
        w.writerows(rows)
    tmp.replace(out/'cells.csv')
    new=[r for r in rows if r['arm']=='NEW']
    ended=[r for r in new if r['status'] not in ('RUNNING','QUEUED')]
    matched=[r for r in new if r['paired']]
    lines=['# SKY130HD · 新版 TEHM 配对验证','',
           f'登记 {len(new)} 题，已结束 {len(ended)} 题，可配对 {len(matched)} 题。仅比较新旧均有完整终验且初始状态一致的设计。','',
           '| 方法 | 通过 | 平均残余 | setup 缺口残余 | 请求 | 已知在线 tokens | 未知用量请求 | flows | 工具调用 | 平均分钟 |',
           '|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    for arm,name in [('NB','R2G'),('RECIPE','RECIPE'),('TM0','原 TEHM'),('NEW','新版 TEHM')]:
        rr=[r for r in rows if r['arm']==arm and r['paired']]
        if not rr:continue
        setup=[x['setup'] for x in rr if x['setup'] is not None]
        vals=[name,str(sum(x['status']=='ACCEPTED' for x in rr))+'/'+str(len(rr)),
              f"{mean(x['residual'] for x in rr):.2%}",f"{mean(setup):.2%}（{len(setup)} 题）" if setup else '—',
              *[str(sum(x[k] for x in rr)) for k in ['requests','known_tokens','unknown_requests','flows','tool_calls']],
              f"{mean(x['wall_s'] for x in rr)/60:.1f}"]
        lines.append('| '+' | '.join(vals)+' |')
    lines+=['','## 全部已结束的新运行（含中断）','']
    for k in ['requests','known_tokens','unknown_requests','flows','tool_calls','engineer_actions']:
        known=[r[k] for r in ended if r.get(k) is not None]
        lines.append(f'- {k} 合计 {sum(known)}，缺记录 {len(ended)-len(known)} 题。')
    lines+=['','## 暂不可配对','']+[r['id']+' '+r['status']+'  ' for r in ended if not r['paired']]
    lines+=['','新版采用独立三来源冻结库和扩展执行器，属于系统级开发复测。初始六题接续时按原始 flow 凭证登记工具调用，初始包装进程 CPU 和单次耗时未知。墙钟包含接续等待。旧 R2G 首轮资格和修复分段记录，分段用时不宜直接比较。']
    tmp=out/'paired.tmp'
    tmp.write_text('\n'.join(lines)+'\n')
    tmp.replace(out/'paired.md')


if __name__=='__main__':
    q,a=map(Path,sys.argv[1:3])
    while True:
        state=read(q/'state.json')
        report(q,a)
        if '--follow' not in sys.argv or state['phase']!='RUNNING' or time.time()-state['updated']>600:break
        time.sleep(90)
