"""One reversible post-GRT experiment when only hold blocked a clean repair."""
from __future__ import annotations
import hashlib
import math
import re
from pathlib import Path
import time

from . import (harness_audit52 as audit, harness_gap52 as gap,
               harness_policy35 as policy, harness_portfolio52 as p,
               harness_timing36 as timing, rsi_evidence as ev)
from .rsi_evidence import check

# This is an experimental child only. The tool may borrow slack *inside*
# this trial; the external original setup/hold limits remain binding.
HOOK = 'r52_hold.tcl'
TEXT = '''puts "R2G_ECO_BEGIN"
estimate_parasitics -global_routing
report_worst_slack -min
repair_timing -hold -hold_margin 0 -allow_setup_violations -max_iterations 1 -max_buffer_percent 2 -verbose
global_route -start_incremental
detailed_placement
check_placement -verbose
global_route -end_incremental
estimate_parasitics -global_routing
report_worst_slack -min
write_guides $::env(RESULTS_DIR)/route.guide
puts "R2G_ECO_END"
'''


def eligible(original, candidate):
    m=original['metrics']
    a=candidate['metrics']
    lost=set(p.compare(original,original,candidate)['risks'])
    return bool(m['drc_violations'] and not a['drc_violations'] and a['hold_tns']<0
                and lost and lost<={'hold_tns','hold_wns','hold_violating_endpoints'}
                and a['setup_tns']>m['setup_tns']
                and "POST_GLOBAL_ROUTE_TCL" not in p.targets(m)['edits'])


def residual_budget(original, physical, pair):
    """One small hold-only rescue after abstention, inside both arms' caps."""
    audit.sealed(pair)
    audit.physical(original,physical)
    candidate=physical["checkpoint"]
    check(eligible(original,candidate)
          and set(p.compare(original,original,candidate)["risks"])=={"hold_violating_endpoints"}
          and 0 < candidate["metrics"]["hold_violating_endpoints"] <= 4,
          "not an isolated, low-fanout hold regression")
    check(pair["verified"] and pair["physical"]==physical["proof"] and len(pair["arms"])==2
          and ev.number(pair["wall"]) and pair["wall"]>0
          and {a["side"] for a in pair["arms"]}=={"ON","OFF"}
          and all(a["valid"] and not a["trial"] and a["plan"]["reason"]=="no_safe_estimate"
                  and a["plan"]["selected"] is None for a in pair["arms"]),
          "only after a matched abstention")
    # Charge even the other arm's trial overhead. No elapsed repair is free.
    left=5400-physical["wall"]-pair["wall"]
    check(60<=left<5400, "no remaining budget")
    return left


def extract_bias(log, previous):
    """Derive a bounded internal repair margin from a measured, inert hold pass."""
    check(log.count(b'R2G_ECO_BEGIN')==log.count(b'R2G_ECO_END')==1,
          'ambiguous intervention')
    block=log.split(b'R2G_ECO_BEGIN')[1].split(b'R2G_ECO_END')[0]
    values=re.findall(rb'(?m)^worst slack min (-?[0-9]+[.][0-9]+)$',block)
    check(len(values)==2 and values[0]==values[1] and
          block.count(b'[INFO RSZ-0033] No hold violations found.')==1 and
          b'Inserted ' not in block, 'expected a no-op hold pass')
    grt=float(values[0])
    routed=previous['screen']['observed']['hold_wns']
    check(0<=grt<3 and -3<=routed<0 and grt-routed<=3, 'outside small-bias range')
    return dict(grt_log=hashlib.sha256(log).hexdigest(), grt_ps=grt,
                final_ps=routed, margin_ps=math.ceil(grt-routed),run=previous['screen']['run'])


def compensate(original,physical,previous,bias):
    audit.sealed(previous)
    audit.costs(previous['calls'],previous['cpu'],previous['wall'])
    check(previous['mode']=='hold2' and previous['kind']=='hold_only'
          and previous['physical']==physical['proof'] and previous['parent']==ev.digest(original)
          and previous['screened'] and previous['restored'] and not previous['verified']
          and not previous['accepted'] and not previous['error'] and previous['hook']==timing.digest(TEXT)
          and previous['risks']==previous['screen']['risks']==['hold_violating_endpoints']
          and previous['screen']['observed']==physical['screen']['observed']
          and [(x['command'],x['rc']) for x in previous['calls']]==[('run_orfs.sh',0)],
          'requires a paid no-op hold intervention')
    check(bias['run']==previous['screen']['run'] and ev.HEX.fullmatch(bias['grt_log'])
          and bias['final_ps']==previous['screen']['observed']['hold_wns']
          and ev.number(bias['grt_ps']) and 0<=bias['grt_ps']<3 and -3<=bias['final_ps']<0
          and type(bias['margin_ps']) is int and
          1<=bias['margin_ps']==math.ceil(bias['grt_ps']-bias['final_ps'])<=3,
          'bad bias evidence')
    return TEXT.replace('-hold_margin 0 ',f"-hold_margin {bias['margin_ps']} ")


def revision(original, previous):
    """Reduce intervention only after a verified overshoot, never edit SDC."""
    audit.sealed(previous)
    audit.costs(previous['calls'],previous['cpu'],previous['wall'])
    m=original['metrics']
    check(previous['mode']=='hold0' and previous['kind']=='hold_only' and
          previous['parent']==ev.digest(original) and previous['hook']==timing.digest(TEXT)
          and previous['screened'] and previous['restored'] and not previous['verified']
          and not previous['error'] and not previous['accepted'] and 0<previous['wall']<=5400
          and [(x['command'],x['rc']) for x in previous['calls']]==[('run_orfs.sh',0)]
          and m['hold_wns']<=-2 and m['hold_tns']<0, 'not an audited first intervention')
    obs=previous['screen']['observed']
    risks=sorted(set(p.joint.timing_risks(m,obs)))
    check(risks==previous['screen']['risks']==previous['risks'] and risks
          and all(k.startswith('setup_') for k in risks)
          and obs['hold_tns']>.5*m['hold_tns'] and obs['hold_wns']>.5*m['hold_wns'],
          'not a setup loss after substantial hold improvement')
    margin=max(-50, -int(-m['hold_wns']/2.))
    return TEXT.replace('-hold_margin 0 ',f'-hold_margin {margin} ')


def run(pipe,jid,top,origin,pr,original,deadline,row,*,previous=None):
    p.native.site()
    p.native.check_environment()
    audit.physical(original,pr)
    path=Path(pr['path'])
    parent=pr['checkpoint']
    check(eligible(original,parent),'not a hold-only rejection')
    proof=p.branch._signed(path,parent,125)
    base=(origin/'constraints/config.mk').read_text().replace(str(origin),str(path))
    cfg=p.materialize(base,original['metrics'])
    check(pr['config']==cfg==(path/'constraints/config.mk').read_text()
          and 'POST_GLOBAL_ROUTE_TCL' not in cfg, 'not a clean insertion point')
    text=TEXT
    if previous is not None:
        check(previous['physical']==pr['proof'] and previous['end']<row['begin']
              and previous['tag']==row['tag'], 'wrong parent or chronology')
        if row['mode']=='hold3':
            run=previous['screen']['run']
            check(re.fullmatch(r'RUN_[A-Za-z0-9_-]+',run), 'wrong run')
            log,=(path/'.rsi33').glob('*/'+run+'/logs/5_1_grt.log')
            check(log.resolve()==log and log.stat().st_size<=2*2**20, 'bad calibrated report')
            row['calibration']=extract_bias(log.read_bytes(),previous)
            text=compensate(original,pr,previous,row['calibration'])
        else:
            text=revision(original,previous)
        row['previous']=previous['proof']
    policy.require_timing_edit('POST_GLOBAL_ROUTE_TCL',HOOK,hook=text)
    row.update(physical=pr['proof'],hook=timing.digest(text),restored=False,kind='hold_only',
               accepted=False,gain=0.)
    with p.native.reversible(path):
        before=set((path/'backend').glob('RUN_*'))
        env=gap.anchor(path,parent,top)
        row.update(cts=env['RSI50_ODB'],cts_sdc=env['RSI50_SDC'])
        script=path/'constraints'/HOOK
        check(not script.is_symlink() and script.resolve()==script,'bad hook')
        with script.open('x') as f:f.write(text)
        row['config']=cfg+f"\nexport POST_GLOBAL_ROUTE_TCL = {script}\n"
        (path/'constraints/config.mk').write_text(row['config'])
        p.native.isolate_signoff(path)
        p.invoke(pipe,jid,top,path,deadline,'repair',env)
        folder,=set((path/'backend').glob('RUN_*'))-before
        timing.verify_route(path,folder,parent,HOOK,text)
        check((path/'constraints/config.mk').read_text()==row['config'],'changed configuration')
        screen=p.native._screen_timing(folder,original,original)
        row['screen']=screen
        if screen['risks']:
            row.update(screened=True,risks=screen['risks'])
        else:
            p.invoke(pipe,jid,top,path,deadline,'signoff')
            snap=p.native.observe(path)
            signed=p.branch._signed(path,snap,125)
            check(snap['sta']==screen['sta'] and snap['run']==folder.name
                  and signed['edges_ps']==proof['edges_ps'] and
                  all(snap['metrics'][k]==v for k,v in screen['observed'].items()),'STA mismatch')
            checksta=p.crosscheck(pipe,jid,top,path,snap,deadline)
            audit.signed(snap,signed,checksta)
            verdict=p.compare(original,original,snap)
            row.update(screened=False,checkpoint=snap,signed=signed,decision=verdict,
                       candidate_audit=checksta)
    check(p.native.observe(path)==parent and p.native.observe(origin)==original
          and (path/'constraints/config.mk').read_text()==cfg and not script.exists()
          and time.monotonic()<=deadline,'failed custody or expired')
    row['restored']=True
    if not row['screened']:
        row.update(verified=True,**row['decision'])
