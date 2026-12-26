"""Read-only, post-route ASAP7 timing screen. Never starts repair or grants signoff."""
import argparse
import concurrent.futures
from decimal import Decimal
import gzip
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import time

PROFILES = ('legacy','orfs20','early0')
CORNERS = {'FF': ('0.77','0'), 'SS': ('0.63','100')}


def check(ok, msg):
    if not ok:
        raise ValueError(msg)


def read(p):
    return json.loads(p.read_bytes())


def save(p, obj):
    with p.open('x') as f:
        json.dump(obj, f, indent=2, allow_nan=False)
        f.write('\n')


def sha(p):
    with p.open('rb') as f:
        h = hashlib.sha256()
        for piece in iter(lambda: f.read(1024*1024), b''):
            h.update(piece)
        return h.hexdigest()


def pressure(t_ps, reg_setup_ps):
    """Scale a reference reg-to-reg delay, not an arm result. One stress and one control."""
    check(isinstance(reg_setup_ps,(int,float)) and math.isfinite(reg_setup_ps)
          and abs(reg_setup_ps)<1e9 and t_ps>reg_setup_ps and t_ps>0, 'Invalid reference')
    d = Decimal(str(t_ps))-Decimal(str(reg_setup_ps))
    a,b = math.floor(d*Decimal('0.95')), math.ceil(d*Decimal('1.05'))
    check(0<a<b, 'Empty pressure interval')
    return a,b


def isolated(easy_ff,easy_ss,hard_ss,hard_ff):
    """Only call it isolated setup pressure if both corners have clean controls."""
    for i,x in enumerate((easy_ff,easy_ss,hard_ss,hard_ff)):
        if x['hold_ps']<0 or x['hold_count'] or x['slew'] or x['cap']:
            return False
        if i==2:
            if x['setup_ps']>=0 or x['setup_count']<=0:
                return False
        elif x['setup_ps']<0 or x['setup_count']:
            return False
    return True


def overlay(source,top,port,period,profile):
    check(all(re.fullmatch(r'[A-Za-z_]\w*',v) for v in (top,port)), 'Bad clock or design')
    expected = [f'current_design {top}',
                'create_clock -name core_clk -period 5000.0000 [get_ports {'+port+'}]',
                'set_clock_uncertainty 0.0000 core_clk',
                'set_propagated_clock [get_clocks {core_clk}]']
    check([l for l in source.splitlines() if l.strip() and not l.startswith('#')]==expected,
          'Unexpected source constraint or clock')
    check(type(period) is int and 0<period<=10**8 and profile in PROFILES,'Invalid scenario')
    if profile=='legacy':
        check(period==5000,'Legacy control must reproduce 5 ns')
        return source
    # Match the frozen ORFS examples. This is a benchmark assumption only.
    delay = format(Decimal(period)*Decimal('0.2'),'f')
    out=[expected[0],expected[1].replace('5000.0000',str(period)),expected[2]]
    for cmd,objs in [('set_input_delay','[all_inputs -no_clocks]'),('set_output_delay','[all_outputs]')]:
        if profile=='orfs20':
            out.append(f'{cmd} {delay} -clock core_clk {objs}')
        else:
            out.append(f'{cmd} -max {delay} -clock core_clk {objs}')
            out.append(f'{cmd} -min 0 -clock core_clk {objs}')
    return '\n'.join(out+[expected[3]])+'\n'


def scalar(text,pat):
    vals=re.findall(pat,text,re.M)
    check(len(vals)==1,'Expected one '+pat)
    x=float(vals[0])
    check(math.isfinite(x) and abs(x)<1e20,'Unmeasured '+pat)
    return x


def parse(text,profile):
    check(profile in PROFILES and text.strip().endswith('STA_AUDIT_DONE') and
          not re.search(r'^\[(?:WARNING|ERROR) |^Error:',text,re.M),'Incomplete or ambiguous timing run')
    check(re.search(r'^ time 1ps\s*$',text,re.M),'Unexpected time unit')
    timing={}
    for sense,edge in [('setup','max'),('hold','min')]:
        timing[sense+'_ps']=scalar(text,rf'^worst slack {edge} (\S+)$')
        timing[sense+'_tns_ps']=scalar(text,rf'^tns {edge} (\S+)$')
    for key in ['inputs','outputs','slew','cap','setup_count','hold_count','async_pins']:
        timing[key]=int(scalar(text,rf'^QA {key} (\d+)$'))
    timing['unannotated']=int(scalar(text,r'^Found (\d+) unannotated drivers\.'))
    timing['partial']=int(scalar(text,r'^Found (\d+) partially unannotated drivers\.'))
    check(not timing['partial'],'Partial SPEF annotation')
    warnings=re.findall(r'^Warning: (.+)$',text,re.M)
    if profile!='legacy':
        check(not warnings, 'Constraints incomplete: '+str(warnings[:4]))
    timing['coverage_warnings']=warnings
    for group in ['rr','ir','ro','io']:
        parts=re.findall('^BEGIN '+group+r'\n(.*?)^END '+group+'$',text,re.M|re.S)
        check(len(parts)==1,'Missing path report: '+group)
        block=parts[0].strip()
        if block.endswith('No paths found.') and group!='rr':
            timing[group+'_ps']=None
        else:
            # With asynchronous reset, OpenSTA also prints a recovery group.
            values = [float(x) for x in re.findall(r'^.+[ \t]+([-+]?\d+\.\d+)$',block,re.M)]
            check(values and all(math.isfinite(v) and abs(v)<1e20 for v in values), 'Invalid '+group)
            timing[group+'_ps']=min(values)
    return timing


def tcl(job,libs):
    paths=[*libs,job['odb'],job['spef'],job['suppressions']]
    check(all(re.fullmatch(r'[/A-Za-z_0-9.+-]+',s) for s in paths),'Bad path')
    head=['source {'+job['suppressions']+'}']+['read_liberty {'+p+'}' for p in libs]
    head+=['read_db {'+job['odb']+'}','read_sdc constraint.sdc','read_spef {'+job['spef']+'}']
    return '\n'.join(head)+r"""
report_units
check_setup -verbose
report_parasitic_annotation -report_unannotated
report_worst_slack -max -digits 6
report_worst_slack -min -digits 6
report_tns -max -digits 6
report_tns -min -digits 6
set inps [all_inputs -no_clocks]
set outs [all_outputs]
set regs [all_registers -clock_pins]
set dpins [all_registers -data_pins]
puts "QA inputs [llength $inps]"
puts "QA outputs [llength $outs]"
puts "QA async_pins [llength [all_registers -async_pins]]"
puts "QA slew [sta::max_slew_violation_count]"
puts "QA cap [sta::max_capacitance_violation_count]"
puts "QA setup_count [sta::endpoint_violation_count max]"
puts "QA hold_count [sta::endpoint_violation_count min]"
foreach {key src dst} [list rr $regs $dpins ir $inps $dpins ro $regs $outs io $inps $outs] {
    puts "BEGIN $key"
    report_checks -from $src -to $dst -path_delay max -format summary -digits 5
    puts "END $key"
}
report_checks -path_delay max -format full_clock_expanded -digits 5
report_checks -path_delay min -format full_clock_expanded -digits 5
report_check_types -max_slew -max_capacitance -violators -format end -digits 5
if {[llength [all_registers -async_pins]] > 0} {
    report_check_types -recovery -removal -digits 5
}
puts STA_AUDIT_DONE
"""


def library_files(pdk,corner,hashes):
    paths=[]
    for rel,h in hashes.items():
        if f'_RVT_{corner}_nldm_' not in rel or not rel.startswith('lib/NLDM/'):
            continue
        path=pdk/rel
        check(path.is_file() and sha(path)==h and 'FAKE' not in path.name,'Library identity mismatch')
        with (gzip.open if path.suffix=='.gz' else open)(path,'rt') as src:
            header=src.read(150000)
        v,c=CORNERS[corner]
        for key,expected in [('nom_voltage',v),('nom_temperature',c),('time_unit','1ps')]:
            a=re.search(r'^\s*'+key+r'\s*:\s*"?([^";\s]+)',header,re.M)
            check(a and (a[1]==expected if key=='time_unit' else Decimal(a[1])==Decimal(expected)),
                  'Mismatched Liberty '+key)
        paths.append(str(path))
    check(len(set(paths))==5 and len({sha(Path(p)) for p in paths})==5,'Library count')
    return paths


def prepare(source,review,interfaces):
    reg=read(source/'registration.json')
    check(sha(source/'registration.json')==(source/'registration.sha256').read_text().strip()
          and reg['scope']=='ASAP7_U80_QUALIFICATION_ONLY','Expected U80 qualification file')
    pdk=source/'orfs/flow/platforms/asap7'
    libs={c:library_files(pdk,c,read(review)['asset_sha256']) for c in CORNERS}
    exe=Path(reg['tools'])/'tehm-toolchain/openroad-matched/bin/openroad'
    jobs={}
    inputs=[source/'registration.json',interfaces,review,exe,Path(__file__).resolve()]
    for name,j in reg['jobs'].items():
        meta=read(interfaces)['designs'][name]
        check(meta['netlist_top']==j['inputs']['top'] and meta['clock_port']==j['inputs']['port'],'Interface mismatch')
        check(j['pins'][str(exe)]==sha(exe) and {x['path']:x['sha256'] for x in j['libraries']}==
              {p:sha(Path(p)) for p in libs['FF']},'Tool/library drift')
        p=source/'episodes'/name
        ledger=p/'reports/resource_ledger.jsonl'
        evs=[json.loads(line) for line in ledger.read_text().splitlines()]
        e,=[x for x in evs if x['type']=='flow_run']
        d=p/'backend'/e['run_tag']
        check(e['component']=='initial' and e['rc']==0 and d.samefile(e['run_dir']),'Run identity')
        artifact=d/'stage_artifact_manifest.jsonl'
        a,=[x for x in map(json.loads,artifact.read_text().splitlines()) if x['artifact']=='6_final.odb']
        odb=d/'final/6_final.odb'
        check(a['run_tag']==d.name and a['design']==meta['netlist_top'] and a['flow_variant']==name
              and a['sha256']==sha(odb) and a['status']==0,'DB mismatch')
        spef=d/'results/6_final.spef'
        with spef.open() as f:
            header=f.read(2048)
        check('*DESIGN "'+meta['netlist_top']+'"' in header and '*T_UNIT 1 NS' in header,'SPEF identity')
        sdc=d/'results/6_final.sdc'
        baseline=d/'logs/6_report.json'
        metrics=read(baseline)
        supp=pdk/'liberty_suppressions.tcl'
        inputs.extend([sdc,baseline,artifact,odb,spef,supp])
        jobs[name]=dict(odb=str(odb),spef=str(spef),suppressions=str(supp),sdc=str(sdc),
                        top=meta['netlist_top'],port=meta['clock_port'],reset=meta['reset_port'],
                        async_assert=meta['asynchronous_assert'],run_tag=d.name,
                        inputs=meta['nonclock_input_bits'],outputs=meta['output_bits'],
                        legacy={k:metrics['finish__timing__'+k+'__ws'] for k in ['setup','hold']})
    for example in ('gcd','ibex','aes'):
        path=source/'orfs/flow/designs/asap7'/example/'constraint.sdc'
        check('set clk_io_pct 0.2' in path.read_text(),'Benchmark IO assumption changed')
        inputs.append(path)
    return dict(schema='asap7-postroute-screen-1',source=str(source),jobs=jobs,
                libraries=libs,binary=str(exe),pins={str(p):sha(p) for p in inputs+[Path(f) for paths in libs.values() for f in paths]},
                # No unqualified physical/IO result may schedule either arm.
                formal_launch_allowed=False,io_contract='BENCHMARK_ONLY',paper_data=False,
                pressure='floor(0.95 * D), ceil(1.05 * D), D = 5000 ps - SS ORFS20 reg-to-reg slack',
                scenarios=['legacy 5ns','orfs20 5ns','early0 5ns','orfs20 stress','orfs20 control'],
                online_requests=0,write_back=False)


def measure(work,plan,name,kind,corner,period):
    job=plan['jobs'][name]
    profile=kind if kind in PROFILES else 'orfs20'
    out=work/name/(kind+'-'+corner)
    out.mkdir(parents=True)
    constraint=out/'constraint.sdc'
    constraint.write_text(overlay(Path(job['sdc']).read_text(),job['top'],job['port'],period,profile))
    script=out/'measure.tcl'
    script.write_text(tcl(job,plan['libraries'][corner]))
    log=out/'sta.log'
    start=time.monotonic()
    error=None
    rc=None
    row=dict(design=name,case=kind,corner=corner,profile=profile,period_ps=period,
             model_requests=0,tokens=0,openroad_invocations=1,orfs_flows=0,formal_launch_allowed=False)
    try:
        with log.open('x') as f:
            rc=subprocess.run([plan['binary'],'-no_init','-no_splash','-threads','2','-exit',script.name],
                              stdout=f,stderr=subprocess.STDOUT,cwd=out,timeout=600).returncode
        check(rc==0,'OpenROAD failed')
        stats=parse(log.read_text(),profile)
        check(all(stats[k]==job[k] for k in ('inputs','outputs')), 'Port count mismatch')
        if corner=='FF' and profile=='legacy':
            for k,ref in job['legacy'].items():
                check(abs(stats[k+'_ps']-ref)<0.01,'Original FF timing did not reproduce')
        row.update(measurement=stats,status='MEASURED')
    except Exception as exc:
        error=str(exc)
        row.update(status='UNVERIFIED',reason=error)
    finally:
        row.update(rc=rc,seconds=round(time.monotonic()-start,4),
                   hashes={p.name:sha(p) for p in [script,constraint,log] if p.exists()})
        save(out/'receipt.json',row)
        print(name,kind,corner,period,row['status'],error or '',flush=True)
    return row


def dispatch(plan,work,workers):
    work.mkdir(parents=True,exist_ok=False)
    save(work/'plan.json',plan)
    rows=[]
    def wave(tasks):
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            pending=[pool.submit(measure,work,plan,*x) for x in tasks]
            rows.extend(f.result() for f in pending)
    wave([(n,k,c,5000) for k in PROFILES for n in plan['jobs'] for c in CORNERS])
    selection={}
    tasks=[]
    for n in plan['jobs']:
        subset=[r for r in rows if r['design']==n]
        if all(r['status']=='MEASURED' for r in subset):
            ref,=[r for r in subset if r['case']=='orfs20' and r['corner']=='SS']
            stress,control=pressure(5000,ref['measurement']['rr_ps'])
            selection[n]=dict(stress_ps=stress,control_ps=control,formal_launch_allowed=False)
            tasks.extend((n,k,c,t) for k,t in [('stress',stress),('control',control)] for c in CORNERS)
        else:
            selection[n]=dict(reason='Incomplete reference',formal_launch_allowed=False)
    save(work/'pressure.json',selection)
    wave(tasks)
    result={}
    for n in plan['jobs']:
        subset={(r['case'],r['corner']):r['measurement'] for r in rows
                if r['design']==n and r['status']=='MEASURED'}
        complete=len(subset)==10
        result[n]=dict(complete=complete,formal_launch_allowed=False,
            isolated_setup=isolated(subset['control','FF'],subset['control','SS'],
                    subset['stress','SS'],subset['stress','FF']) if complete else None,
            slow_corner_drv=bool(subset['orfs20','SS']['slew'] or subset['orfs20','SS']['cap'])
                            if complete else None)
    intact=all(sha(Path(p))==h for p,h in plan['pins'].items())
    save(work/'result.json',dict(rows=rows,screen=result if intact else None,input_hashes_verified=intact,
        verified_measurements=sum(r['status']=='MEASURED' for r in rows),openroad_invocations=len(rows),
        seconds=sum(r['seconds'] for r in rows),model_requests=0,tokens=0,orfs_flows=0,
        paper_data=False,formal_launch_allowed=False))
    check(intact and all(v['complete'] for v in result.values()),'Incomplete audit, inspect receipts')


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    for key in ('source','review','interfaces','out'):
        p.add_argument(key,type=Path)
    p.add_argument('--workers',type=int,choices=range(1,7),default=3)
    args=p.parse_args()
    plan=prepare(args.source.absolute(),args.review.absolute(),args.interfaces.absolute())
    dispatch(plan,args.out.absolute(),args.workers)
