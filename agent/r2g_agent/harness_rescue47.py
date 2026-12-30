"""R47 research-only setup recovery. Keep all ordinary R37 decisions intact."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from . import (harness_closure37 as tail, harness_diagnosis33 as diag,
               harness_forge as forge, harness_physical as ph, harness_policy35 as policy,
               harness_probe36 as probe, harness_reuse33 as cache, harness_revision42 as revision,
               harness_timing36 as timing, harness_variants38 as arcs, rsi_evidence as ev)

PREFIX = 'path_v47_'
ACTIONS = tuple(PREFIX + s for s in ('full','tip','arc','pair'))
FULL, TIP, ARC, PAIR = ACTIONS
RULE = dict(schema='r2g-recovery-47.1', platform='asap7', corner='RVT-FF', stage='4_cts',
            cap=2, actions=ACTIONS, minimum_gain=timing.FLOOR, promotion=False)
VERSION = ev.digest(RULE)


def programs(parent, report):
    """No free-form Tcl. Generate a local cell ECO only on a verified, compatible path."""
    m = parent['metrics']
    ev.metrics(m)
    ev.check(not m['drc_violations'] and m['lvs']=='clean' and m['time_unit']=='ps'
             and m['setup_tns']<0 and m['hold_tns']==0, 'not a clean setup-only parent')
    available = {FULL:forge.tcl(forge.build([['setup',1,100]])),
                 TIP:forge.tcl(forge.build([['setup',1,1]]))}
    ev.check(ph._sha(report)==parent['path_report'], 'unbound critical path')
    text = report.decode(errors='replace')
    diagnosis = diag.diagnose(text)
    ev.check(diagnosis==parent['diagnosis'], 'changed path diagnosis')
    evidence = diagnosis['evidence']
    if (evidence['invalid'] or not evidence['logic_depth'] or m['hold_wns']<=0 or
            not -80<=m['setup_wns']<0 or m['setup_violating_endpoints']>64):
        return available
    paths, invalid = diag._paths(text.replace('\r\n','\n'))
    path = paths['max']
    if invalid or not path or not path['violated'] or abs(path['slack']-m['setup_wns'])>.011:
        return available
    try:
        pins=arcs._arcs(path)
    except StopIteration:
        return available
    if not pins:
        return available
    pos,hot=pins[0]
    second=next((p for i,p in pins[1:] if p.owner!=hot.owner and abs(i-pos)>2),None)
    # Reuse the RVT drive compatibility map and cell guards. Broad resizer
    # changes are deliberately absent, allowing this hypothesis to be tested alone.
    for label,group in [(ARC,[hot]),(PAIR,[hot,second])]:
        if group[-1] is None:
            continue
        available[label]=('puts "R2G_ECO_BEGIN"\nestimate_parasitics -placement\n'
                          +''.join(arcs._swap(pin) for pin in group)
                          +'detailed_placement\ncheck_placement -verbose\n'
                           'estimate_parasitics -placement\nputs "R2G_ECO_END"\n')
    return available


def options(project,parent):
    ev.check(re.fullmatch(r'RUN_[a-zA-Z0-9_-]+',parent['run']), 'invalid signed run')
    source=Path(project)/'backend'/parent['run']/'reports_orfs/6_finish.rpt'
    return programs(parent,ph._read(source,parent['path_report']))


def prefix(parent, ordinary, *, family, macro_count, refinement, remaining, reserve, installed=None):
    """Only expose facts observed before allocating any extra work."""
    ev.check(isinstance(family,str) and family.strip() and family==family.casefold().strip(),
             'canonical family required')
    if type(macro_count) is not int or macro_count!=0:
        return 'unsupported_macros'
    if refinement or ordinary['plan'].get('selection') is not None:
        return 'keep_ordinary'
    if not ev.number(remaining) or not ev.number(reserve) or reserve<=0 or remaining<reserve+10:
        return 'insufficient_budget'
    if 'light' not in ordinary.get('trials',{}):
        return 'incomplete_panel'
    if (not revision.request_extra(ordinary,incumbent=installed)
            or 'evolution' in ordinary or 'cross42' in ordinary):
        return 'no_safe_extension'
    m=parent['metrics']
    seen=ordinary['trials']
    if not (set(timing.programs(m))-{'sizing'})<=seen.keys():
        return 'incomplete_panel'
    base=seen['light']['before']
    if any(t['before']!=base or t['source']!=cache.digest(ordinary['manifest']) or type(t['rc']) is not int or
           not ev.number(t['seconds']) or t['seconds']<=0 for t in seen.values()):
        return 'inconsistent_observations'
    response='tradeoff' if any(t['after']['setup_tns']>base['setup_tns'] for t in seen.values()) else 'no_gain'
    return dict(family=family, condition=response, version=VERSION, receipt=ev.digest(ordinary),
                parent=ev.digest(parent), sources=sorted(set(parent['rtl'].values())))


def prepare(project, parent, ordinary, **kw):
    scope=prefix(parent,ordinary,installed=timing.incumbent(project),**kw)
    if isinstance(scope,str):
        return scope,{}
    timing.recheck(project,parent,ordinary)
    if tail.select(project,parent,ordinary,{}):
        return 'keep_residual',{}
    seen={x['program'] for x in ordinary['trials'].values()}
    proposals={}
    for key,script in options(project,parent).items():
        if timing.digest(script) in seen:
            continue
        try:
            policy.require_timing_edit('PRE_GLOBAL_ROUTE_TCL','rsi36.tcl',hook=script)
        except ValueError:
            continue
        proposals[key]=script
        seen.add(timing.digest(script))
    if not proposals:
        return 'no_authorized_action',{}
    return dict(scope,options={k:timing.digest(t) for k,t in proposals.items()}),proposals


def program_text(kit, libs, command):
    return '\n'.join(['cd [file dirname [file normalize [info script]]]',*libs,
                       'read_db db/4_cts.odb','read_sdc db/4_cts.sdc',
                       'source '+str(kit/'setRC.tcl'),'estimate_parasitics -placement',
                       'puts "BEFORE"',*probe.QUERY,command,'puts "AFTER"',*probe.QUERY,
                       'puts "FINISH"','exit',''])


def measure(project,parent,ordinary,name,scratch,execute,*,cutoff):
    """The host owns cancellation, process-tree limits, budget and child accounting."""
    from . import harness_pipeline33 as n
    n.site()
    n.check_environment()
    run=Path(project)/'backend'/parent['run']
    probe.verify_corner(project,run)
    kit,exe,libs=probe.toolchain()
    script=options(project,parent)[name]
    policy.require_timing_edit('PRE_GLOBAL_ROUTE_TCL','rsi36.tcl',hook=script)
    manifest=ordinary['manifest']
    identity=cache.digest(manifest)
    context=manifest['context']
    ev.check(context['tools']==dict(openroad=ph.TOOLS['binary'],kit=timing.digest(probe.KIT))
             and context['options']==dict(platform='asap7',run=parent['run'])
             and context['sources']==parent['rtl'] and context['stage']=='4_cts'
             and context['top']==json.loads((Path(project)/'metadata.json').read_bytes())['top']
             and context['sdc']==parent['applied'],'different physical environment')
    ev.check(cache.restore(run/'results',scratch/'db',context,manifest,expected=identity)['hit'],
             'changed CTS state')
    program=scratch/'probe.tcl'
    with program.open('x') as handle:
        handle.write(program_text(kit,libs,script))
    timeout=min(120.,cutoff-time.time())
    ev.check(timeout>1,'no probe allowance')
    rc,log,seconds=execute([str(exe),'-threads','2','-no_init','-no_splash',str(program)],timeout)
    ev.check(ev.number(seconds) and seconds>0 and seconds<=timeout+.1 and rc==0
             and 0<len(log)<8*1024**2,'incomplete optional probe')
    row=dict(source=identity,program=timing.digest(script),rc=rc,seconds=seconds,
             **timing.measure(log.decode(errors='replace')))
    ev.check(row['before']==ordinary['trials']['light']['before'],'inconsistent reference')
    return row


def rankable(parent,ordinary,proposals,trials):
    ev.check(trials and set(trials)<=proposals.keys(),'out-of-scope trials')
    for key,t in trials.items():
        ev.check(t['before']==ordinary['trials']['light']['before'] and
                 t['source']==cache.digest(ordinary['manifest']) and type(t['rc']) is int and t['rc']==0
                 and ev.number(t['seconds']) and 0<t['seconds']<=121 and t['program']==timing.digest(proposals[key]),
                 'unbound extra action')
    return timing.choose(parent['metrics'],trials,targets=proposals)


def authorize(project,parent,record,refinement):
    """Reproduce the actual decision from permitted programs immediately before routing."""
    receipt=record['rescue47']
    ordinary=record['cts_trials']
    state,available=prepare(project,parent,ordinary,macro_count=receipt['macro_count'],
                            family=receipt['family'],refinement=None,remaining=490,reserve=270)
    if receipt.get('mode')=='complement':
        state,available=complement(state,available)
    ev.check(isinstance(state,dict) and state==receipt['ticket']['prefix'] and
             record['original']==record['physical']==parent
             and record.get('promotion_authorized') is False, 'no room for an extra repair')
    ticket=receipt['ticket']
    buy=ticket['proposal']['buy']
    ev.check(ev.digest({k:v for k,v in ticket.items() if k!='ticket'})==ticket['ticket']
             and len(buy)==len(set(buy))<=RULE['cap'] and set(buy)==set(receipt['trials'])
             and not ticket['proposal']['production_authorized']
             and rankable(parent,ordinary,available,receipt['trials'])['selection']==refinement,
             'unpaid or ineligible repair')


def complement(state,available):
    if not isinstance(state,dict):
        return state,{}
    actions={k:available[k] for k in (FULL,TIP) if k in available}
    if len(actions)!=2:
        return 'missing_complement',{}
    return dict(state,options={k:timing.digest(t) for k,t in actions.items()}),actions


ROUTE_STAGES = ['5_1_grt', '5_2_route', '5_3_fillcell', '6_1_fill', '6_report']


def verify_stages(log):
    stages=re.findall(r'^Running .*?, stage (\S+)',log,re.M)
    ev.check(stages==ROUTE_STAGES, 'unexpected build before route or incomplete route')
    return stages
