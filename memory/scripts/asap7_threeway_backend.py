"""ASAP7 engineering DEV backend. No access to the provider or a live implementation."""
from pathlib import Path
import hashlib, json, re, time, subprocess, math, resource
from asap7_slew_trial import KNOB, follow_up, propose, assess_verified
from asap7_slew_loads import tcl_suffix,verify
from asap7_threeway import patch
from asap7_sta_audit import check, save, read, sha, tcl, parse
from asap7_pressure_paths import saved_case
from asap7_slew_probe import queries, parse_pins, prioritize
from asap7_slew_diagnosis import diagnose
import csv
from collections import Counter

code=Path(__file__).resolve().parents[2]
root=code.parent
base=code.parents[2] if root.parent.name=='runs' else root
here=base/'checks/tehm-value-20261227'
old=base/'checks/engineer-judgment-20261226'
audit=base/'checks/asap7-p0-20261226'
native=base/'checks/asap7-threeway-20261227/native'
screen=base/'runs/asap7-u80-corners-20261226-r1/screen'
p=read(screen/'plan.json')
flow=base/'runs/asap7-u80-qual-20261226-r1/orfs/flow'
platform=flow/'platforms/asap7'
designs=sorted(p['jobs'])
def inputs(name):
    j=p['jobs'][name]
    run=Path(j['odb']).parent.parent
    return {'odb':run/'results/5_1_grt.odb','manifest':run.parents[1]/'manifest.json',
        'sdc':screen/name/'orfs20-SS/constraint.sdc','suppressions':Path(j['suppressions']),
        'setrc':platform/'setRC.tcl','rcx':platform/'rcx_patterns.rules',
        'grtlog':run/'logs/5_1_grt.log','platform':platform/'config.mk',
        'binary':Path(p['binary']),'screenplan':screen/'plan.json','scene':screen/name/'orfs20-SS/receipt.json',
        **{f'lib_{c}_{i}':Path(x) for c in ['SS','FF'] for i,x in enumerate(p['libraries'][c])}}
def identify(name):
    paths=inputs(name)
    meta={str(path):sha(path) for path in paths.values()}
    for path in paths.values():
        if str(path) in p['pins']:
            check(p['pins'][str(path)]==meta[str(path)],'changed screen input')
    ss=saved_case(screen,p,name,'orfs20','SS',5000)
    ff=saved_case(screen,p,name,'orfs20','FF',5000)
    check(ss['hashes']['constraint.sdc']==ff['hashes']['constraint.sdc'],'SDC differs across corners')
    check('5_1_grt' in paths['grtlog'].read_text() and 'repair_design -verbose' in paths['grtlog'].read_text(),'missing routing evidence')
    return meta

def group_probes():
    # Rederive driver/sink evidence, without reading any trial outcome.
    with (audit/'slew_pins.csv').open() as f:
        limits = {(r['design'],r['pin']):float(r['limit_ps']) for r in csv.DictReader(f)}
    for item in diagnose(screen,audit):
        n=item['design']
        out=old/'pins-r2'/n
        report=read(out/'receipt.json')
        check(item['status']=='LOCALIZED' and report['evidence']==item['evidence'],'Stale evidence')
        for suf, key in [('log','log'),('tcl','script')]:
            check(sha(out/('probe.'+suf))==report[key+'_sha256'],'bad probe')
        ids,query=queries(item['nets'])
        check(tcl(p['jobs'][n],p['libraries']['SS'])+query==(out/'probe.tcl').read_text(),'changed command')
        ref=saved_case(screen,p,n,'orfs20','SS',5000)
        vals=parse_pins((out/'probe.log').read_text(),ids,ref['measurement'],
                        (screen/n/'orfs20-SS/sta.log').read_text())
        pins=[prioritize(net,vals,limits[n,net['worst_pin']]) for net in item['nets']]
        check(pins==report['nets'] and Counter(i['priority'] for i in pins)==report['counts'],'pin mismatch')
    check(set(designs)=={x.name for x in (old/'pins-r2').iterdir() if x.is_dir()},'probe population')

def counts(text,tag):
    line,=re.findall(r'^DRV '+tag+r' ((?:\d+ ){4}\d+)$',text,re.M)
    n=list(map(int,line.split()))
    part=text.split('CHECKING '+tag+'\n')[-1].split('\nDRV '+tag)[0]
    def one(pat):
        m,=re.findall(pat,part,re.M)
        return float(m)
    row=dict(zip(['slew','cap','setup','hold','instances'],n))
    row.update(setup_ps=one(r'^worst slack max ([-.0-9]+)'),hold_ps=one(r'^worst slack min ([-.0-9]+)'),
               rounded_area_um2=one(r'^Design area ([.0-9]+) um\^2'))
    check(all(math.isfinite(v) and abs(v)<1e20 for v in row.values()),'Invalid value')
    return row

def init(name,corner,odb):
    paths=inputs(name)
    body=['source {'+str(paths['suppressions'])+'}']+['read_liberty {'+x+'}' for x in p['libraries'][corner]]
    body+=['read_db {'+str(odb)+'}', 'read_sdc constraint.sdc','source {'+str(paths['setrc'])+'}', 'report_units']
    return '\n'.join(body)+'\n'
metrics=r"""
proc measure_live {phase} {
  puts "CHECKING $phase"
  report_worst_slack -max -digits 6
  report_worst_slack -min -digits 6
  report_design_area
  puts "DRV $phase [sta::max_slew_violation_count] [sta::max_capacitance_violation_count] [sta::endpoint_violation_count max] [sta::endpoint_violation_count min] [llength [get_cells *]]"
}
"""
def bound(name):
    src=here/'state-ss'/name
    i=inputs(name)
    run=i['odb'].parents[1]
    job=p['jobs'][name]
    man=read(i['manifest'])
    meta=identify(name)
    check(meta==read(src/'inputs.json'),'probe input changed')
    check(run.name==job['run_tag'] and job['top']==man['initial_config']['DESIGN_NAME'],'wrong project')
    probe=read(old/'pins-r2'/name/'receipt.json')
    pre=read(src/'state.receipt.json')
    check(pre['name']==name and pre['rc']==0 and pre['inputs_verified'] and
          pre['log_sha256']==sha(src/'state.log') and pre['script_sha256']==sha(src/'state.tcl') and
          sha(src/'constraint.sdc')==sha(i['sdc']),'stale state')
    text=(src/'state.log').read_text()
    check('QUAL_DONE' in text and re.findall(r'^ time (\S+)',text,re.M)==['1ps'],'bad timing scene')
    before=counts(text,'baseline')
    check((src/'state.tcl').read_text()==init(name,'SS',i['odb'])+metrics+'''
estimate_parasitics -global_routing
measure_live baseline
report_check_types -max_slew -max_capacitance -violators -format end -digits 5
puts QUAL_DONE
''','wrong view or database')
    project=i['manifest'].parent
    files=man['immutable']['files']
    check(all((project/k).resolve().is_relative_to(project) and 'sha256:'+sha(project/k)==v
              for k,v in files.items()),'changed task files')
    config=project/'constraints/config.mk'
    check(sha(config)==man['initial_config_sha256'],'changed initial config')
    ef=read(run/'effective-config.json')
    check(ef['manifest_sha256']==sha(i['manifest']) and ef['status']=='PASS' and ef['errors']==[]
          and ef['run_dir']==str(run) and ef['effective'][KNOB]=={'origin':'undefined','value':''}
          and ef['effective']['CORNER']['value']=='BC','wrong corner or margin settings')
    extra=[run/'effective-config.json',run/'logs/2_1_floorplan.log',platform/'fastroute.tcl',
           old/'pins-r2'/name/'receipt.json',src/'state.receipt.json']
    meta.update({str(f):sha(f) for f in extra})
    key=hashlib.sha256(json.dumps(meta,sort_keys=True).encode()).hexdigest()
    binding=dict(input_sha256=key,plan_sha256=sha(screen/'plan.json'),
                 sdc_sha256=sha(i['sdc']),run_tag=run.name)
    native_row=read(native/(name+'.json'))
    check(native_row['project']==name and native_row['start']['start_sha256']==sha(i['odb'])
          and native_row['manifest_sha256']==sha(i['manifest']),'wrong native input')
    folds=native_row['recipe']
    check(folds and all(sha(base/'runs'/x['book'])==x['sha256'] for x in folds),'unverified library')
    check(all(x['ss_adapter_action'] is None and not x['explicit_drv_matches'] for x in folds),
          'new native match requires an executing RECIPE adapter')
    pre=here/'post/control'/name
    reference=read(here/'coverage/summary.json')['cases'][name]['control']
    check(reference['routing']==read(pre/'routing.json') and
          all(sha(pre/k)==v for k,v in reference['routing']['sha'].items()),'changed starting route')
    for corner in ['SS','FF']:
        check(parse((pre/(corner+'.log')).read_text(),'orfs20')==reference['metrics'][corner],
              'changed STA')
    check(sha(pre/'constraint.sdc')==sha(i['sdc']) and
          reference['metrics']['SS']['slew']==native_row['timing']['drv']['max_slew_violations'],
          'native state mismatch')
    for x in [config,*[project/k for k in files],native/(name+'.json'), here/'coverage/summary.json',src/'state.log',src/'state.tcl',
              *[base/'runs'/x['book'] for x in folds]]:
        meta[str(x)]=sha(x)
    return dict(inputs=meta,manifest=man,probe=probe,binding=binding,baseline=before,
                public=native_row,reference=reference)

def tool(out,ctx,label,body,timeout=750):
    paths=inputs(ctx['manifest']['task'])
    script=out/(label+'.tcl')
    log=out/(label+'.log')
    reg=ctx['inputs']
    def intact():
        return sha(out/'constraint.sdc')==reg[str(paths['sdc'])] and all(
            sha(Path(f))==h for f,h in reg.items())
    check(intact(),'changed tool or input')
    with script.open('x') as f:f.write(body)
    cmd=[str(paths['binary']),'-no_init','-no_splash','-threads','6','-exit',script.name]
    r=dict(command=cmd,script_sha256=sha(script),model_requests=0,tokens=0,orfs_flows=0,
           openroad_invocations=1,paper_data=False,write_back=False,formal_launch_allowed=False)
    start=time.monotonic()
    cpu=resource.getrusage(resource.RUSAGE_CHILDREN)
    try:
        with log.open('x') as f:
            r['rc']=subprocess.run(cmd,cwd=out,timeout=timeout,stdout=f,stderr=subprocess.STDOUT).returncode
        r['inputs_verified']=intact() and sha(script)==r['script_sha256']
        check(r['rc']==0 and r['inputs_verified'],'failed process or changed input')
        return log.read_text()
    finally:
        u=resource.getrusage(resource.RUSAGE_CHILDREN)
        r.update(wall_s=time.monotonic()-start,log_sha256=sha(log),cpu_s=u.ru_utime+u.ru_stime-cpu.ru_utime-cpu.ru_stime)
        save(out/(label+'.receipt.json'),r)

def area_ok(ctx,value):
    log=inputs(ctx['manifest']['task'])['odb'].parents[1]/'logs/2_1_floorplan.log'
    a,=re.findall(r'^Design area (\d+) um\^2',log.read_text(),re.M)
    return value+.5 <= (float(a)-.5)*(1+ctx['manifest']['area']['stdcell']['soft_rel_increase'])

def grt(ctx,action,out):
    name=ctx['manifest']['task']
    i=inputs(name)
    out.mkdir()
    (out/'constraint.sdc').write_bytes(i['sdc'].read_bytes())
    body=init(name,'SS',i['odb'])+metrics+patch(ctx['manifest'],action,
                 platform_config=i['platform'].read_text(),fastroute=(platform/'fastroute.tcl').read_text())
    raw=tool(out,ctx,'trial',body)
    check('TRIAL_DONE' in raw and counts(raw,'before')==ctx['baseline'],'wrong checkpoint')
    after=counts(raw,'after')
    ok=area_ok(ctx,after['rounded_area_um2'])
    follow=follow_up(ctx['baseline'],after,placement_and_incremental_route=True,area_in_scope=ok)
    r=dict(action=action,after=after,area_ok=ok,follow=follow,sha256=sha(out/'trial.odb'),
           warnings=sorted(set(re.findall(r'^\[WARNING ([^\]]+)\]',raw,re.M))))
    save(out/'grt.json',r)
    return r

def finish(ctx,out):
    name=ctx['manifest']['task']
    db=out/'trial.odb'
    paths=inputs(name)
    check(sha(db)==read(out/'grt.json')['sha256'],'edited layout')
    start=sha(db)
    text=init(name,'FF',db)+'''
if {![grt::have_routes]} {error "Missing routing guides"}
check_placement -verbose
detailed_route -output_drc errors.rpt -output_maze maze.log -droute_end_iter 64 -verbose 1 -drc_report_iter_step 5
puts "DRT_ERRORS [detailed_route_num_drvs]"
write_db routed.odb
define_process_corner -ext_model_index 0 X
extract_parasitics -ext_model_file {'''+str(paths['rcx'])+'''}
write_spef routed.spef
report_design_area
puts DETAIL_DONE
'''
    pre=here/'post/control'/name
    check((pre/'route.tcl').read_text().replace(str(paths['odb']),str(db))==text,'different route procedure')
    raw=tool(out,ctx,'route',text,2400)
    check(sha(db)==start and 'DETAIL_DONE' in raw,'route did not finish')
    violations,=re.findall('^DRT_ERRORS ([0-9]+)$',raw,re.M)
    area,=re.findall(r'^Design area ([.0-9]+) um\^2',raw,re.M)
    files={k:sha(out/k) for k in ['routed.spef','routed.odb']}
    routing=dict(sha=files,router_errors=int(violations),rounded_area_um2=float(area))
    save(out/'routing.json',routing)
    job=dict(p['jobs'][name],odb=str(out/'routed.odb'),spef=str(out/'routed.spef'))
    stats,logs={},{}
    for c in ('SS','FF'):
        logs[c]=tool(out,ctx,c,tcl(job,p['libraries'][c]))
        stats[c]=parse(logs[c],'orfs20')
    suffix=tcl_suffix(logs['SS'],logs['FF'])
    coverage=tool(out,ctx,'loads',tcl(job,p['libraries']['SS'])+'\n'+suffix)
    loads=verify(logs['SS'],logs['FF'],coverage,out/'routed.spef')
    check(all(sha(out/k)==v for k,v in files.items()),'layout changed')
    trial=dict(routing=routing,metrics=stats,**loads)
    result=assess_verified(ctx['reference'],trial,controls_matched=area_ok(ctx,float(area)))
    save(out/'measured.json',dict(assessment=result,observation=trial,strict='UNKNOWN'))
    return result,trial
