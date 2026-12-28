"""Bind each optional compensation to its own rejected run.

A gain on a discarded layout is never current progress. Only a measured
recovery with the same physical inputs may reuse its exact edit.
"""
import json
import math
import re
from hashlib import sha256
from pathlib import Path

from bound_signoff import read_transition
from effective_actions import active
from engineering_pack import PACK, number
from trial_phases import INVALID, joint_binding, measure, placement_budget
from area_response import placement_opportunity, response, placement_response
from t2a_envelope import effective_config, check_config


def timing_scope(phases, percent):
    """Interpolate the remaining CTS/route budget, not a prediction of savings."""
    if phases['first_excess'] not in ('cts','globalroute'):
        return
    dp=phases['series']['detailedplace']['area']
    end=phases['series']['finish']['area']
    limit=phases['limit']
    if (all(map(number,[dp,end,limit,percent])) and 0<dp<limit<end
            and 1<percent<=100):
        return max(1,math.floor(percent*(limit-dp)/(end-dp)))


def route_margin(choices, old):
    # ORFS limit slack and percentage guardbands are not interchangeable.
    # Trial the smallest stronger declared setting; never assert efficacy.
    return min((int(x) for x in choices if int(x)>old),default=None)


def goal_for(x):
    obs=x.get('attempt_observation') or {}
    diff=(x.get('step_assessment') or {}).get('delta') or {}
    failed=set(obs.get('failed_checks') or [])
    limits={m.get('metric') for m in obs.get('area_violations') or []}
    if not (x.get('rolled_back') is True and x.get('flow_launched') is True
            and x.get('flow_rc')==0 and obs.get('run')
            and obs.get('status')=='MEASURED_SIGNOFF'
            and obs['run']==(x.get('verdict') or {}).get('judged_run')
            and (x.get('verdict') or {}).get('accepted') is False
            and (x.get('journal_ref') or {}).get('action_id')
            and (x.get('attempt_evidence') or {}).get('run')==obs['run']
            and all(number(diff.get(k)) and diff[k]>0 for k in ('setup_wns','setup_tns'))
            and number(diff.get('setup_violations')) and diff['setup_violations']<=0
            and obs.get('hold_check')=='pass'):
        return
    if not limits and failed-{'A6_setup'}=={'A8_drv_limits'}:
        return 'drv_recovery'
    if (limits=={'stdcell'} and not failed-{'A6_setup','A2_drc_full_deck'}
            and x.get('trial_phases')):
        return 'area_recovery'


def _single(text, pattern):
    value,=re.findall(pattern,text,re.M)
    return value


def diagnose(project,x,manifest):
    """Own and fingerprint all stage evidence, including actual tool arguments."""
    goal=goal_for(x)
    if not goal:
        return
    p=Path(project)
    snap=p/'reports/t2a-rollback'/f"turn-{int(x['sequence'])}"
    reject=snap/'rejected'
    before,original=read_transition(p,None,snapshot=snap,verify_drc=True)
    if (before.get('status')!='MEASURED_SIGNOFF' or before['failed_checks']!=['A6_setup']
            or before['area_violations'] or before['hold_check']!='pass'
            or ('pre_config_sha256' in x and x['pre_config_sha256']!=original['config_sha256'])):
        return
    post,g=read_transition(p,x['verdict'],snapshot=reject,
                          action_id=x['journal_ref']['action_id'],verify_drc=True)
    receipt=x['attempt_evidence']
    if (post['run']==before['run'] or post['setup_wns']<=before['setup_wns']
            or post['setup_tns']<=before['setup_tns'] or post['setup_violations']>before['setup_violations']
            or post!=x['attempt_observation'] or g['config_sha256']!=receipt['config_sha256']
            or any(g['hashes'].get(k)!=v for k,v in receipt['hashes'].items()
                   if k!='strict_signoff.json')):
        return
    run=p/'backend'/post['run']
    hashes={}
    def read(name):
        path=run/name
        if not path.resolve().is_relative_to(run):
            raise ValueError('external trial input')
        raw=path.read_bytes()
        hashes[name]=sha256(raw).hexdigest()
        return raw.decode(errors='replace')
    effective=json.loads(read('effective-config.json'))['effective']
    edit=x['applied'].get('set') or x['applied'].get('config_edits') or {}
    if (hashes['effective-config.json']!=g['hashes']['effective-config.json']
            or not edit or x['applied'].get('unset') or edit!=x['effective_delta']
            or x['rerun_from'] not in ('synth','floorplan','place','cts','route')
            or not set(edit)<=set(manifest['allowlist'])
            or any(effective[k]['value']!=str(v) or effective[k]['origin'] not in
                   ('file','command line') for k,v in edit.items())):
        return
    route=read('logs/5_1_grt.log')
    change={}
    area=None
    if goal=='drv_recovery':
        detail=json.loads((reject/'reports/acceptance.json').read_bytes())['checks']['A8_drv_limits']['detail']
        early=json.loads(read('logs/5_1_grt.json'))
        finish=json.loads(read('logs/6_report.json'))
        report=read('reports_orfs/6_finish.rpt')
        cmd=_single(route,r'^repair_design .+$')
        counts={}
        if finish.get('finish__timing__drv__max_fanout')!=0:
            return
        for key in ('slew','cap'):
            suffix='__timing__drv__max_'+key
            count=detail['max_'+key+'_violations']
            if (not number(count) or early['globalroute'+suffix]!=0 or finish['finish'+suffix]!=count
                    or int(_single(report,r'^max '+key+r' violation count (\d+)\s*$'))!=count):
                return
            if count==0:
                continue
            if count<0 or not finish['finish'+suffix+'_limit']<0:
                return
            counts[key]=int(count)
            k='R2G_ROUTE_'+key.upper()+'_MARGIN'
            old=effective[k]['value'] or '0'
            seen=re.findall(r' -'+key+r'_margin +(\S+)',cmd)
            if not ((not seen and float(old)==0) or
                    (len(seen)==1 and float(seen[0])==float(old))):
                return
            new=route_margin(manifest['allowlist'][k]['values'],float(old))
            if new is None:
                return
            change[k]=str(new)
        if not counts:
            return
        facts=dict(stage='finish',grt_clean=True,violations=counts)
    else:
        phases=measure(p,x)
        if not phases or phases!=x['trial_phases']:
            return
        first=phases['first_excess']
        if first=='globalplace' and phases.get('gp_timing_growth_um2',0)>0 and phases.get('after_tap_um2',0)>0:
            if effective['GPL_KEEP_OVERFLOW']['value'] in ('0','0.0'):
                return
            change['GPL_KEEP_OVERFLOW']='0.0'
        else:
            old=float(effective['TNS_END_PERCENT']['value'])
            scope=timing_scope(phases,old)
            if first not in ('cts','globalroute') or effective['ENABLE_PLACE_REPAIR_TIMING']['value']=='1':
                return
            for log in (read('logs/4_1_cts.log'),route):
                line=_single(log,r'^repair_timing .+$')
                if float(_single(line,r' -repair_tns +(\S+)'))!=old:
                    return
            if scope:
                change['TNS_END_PERCENT']=str(scope)
            # A first crossing at CTS does not prove that CTS generated
            # most of the growth. Recheck upstream resize retention too.
            budget=placement_budget(phases)
            opportunity=placement_opportunity(budget,effective['GPL_TIMING_DRIVEN']['value'],
                                               effective['GPL_KEEP_OVERFLOW']['value'])
            if opportunity:
                cmd=_single(read('logs/3_3_place_gp.log'),r'^global_placement .+$').split()
                if '-timing_driven' not in cmd or '-keep_resize_below_overflow' in cmd:
                    opportunity=0.
            # Record failed deferred trials even if no further edit can be made.
            gp=_single(read('logs/3_3_place_gp.log'),r'^global_placement .+$').split()
            keep=effective['GPL_KEEP_OVERFLOW']['value']
            mode=None
            flag='-keep_resize_below_overflow'
            if '-timing_driven' in gp:
                if keep in ('',None) and flag not in gp:
                    mode='default'
                elif (keep in ('0','0.0') and gp.count(flag)==1 and
                      float(gp[gp.index(flag)+1])==0):
                    mode='defer'
            if not (change or opportunity or mode=='defer'):
                return
            area=dict(scope=old,keep=mode,placement_coverage=opportunity,budget=budget)
            # Missing physical identity must not supply a response trend.
            for file in ('results/1_2_yosys.v','results/2_1_floorplan.odb','results/3_5_place_dp.odb'):
                path=run/file
                if path.is_file() and path.resolve()==path and path.stat().st_size:
                    with path.open('rb') as stream:
                        h=sha256()
                        for chunk in iter(lambda:stream.read(1<<20),b''):
                            h.update(chunk)
                        hashes[file]=h.hexdigest()
        end=phases['series']['finish']['area']
        facts=dict(stage=first,excess_um2=round(end-phases['limit'],2),
                   excess_fraction=(end-phases['limit'])/end)
    return dict(goal=goal,changes=change,original=edit,stage=x['rerun_from'],facts=facts,
                proof=g['hashes'],files=hashes,trial_run=post['run'],pre=original,area=area)


def _verified(m,x,record):
    p=Path(m.base.project)
    if not record or diagnose(p,x,m.manifest)!=record:
        return
    snap=p/'reports/t2a-rollback'/f"turn-{int(x['sequence'])}"
    obs=x['attempt_observation']
    live,proof=read_transition(p,m.last,verify_drc=True)
    if (live.get('status')!='MEASURED_SIGNOFF' or live['failed_checks']!=['A6_setup']
            or live['area_violations'] or m.last['envelope']['status']!='PASS'
            or live['setup_wns']>=0 or obs['setup_wns']<=live['setup_wns']
            or obs['setup_tns']<=live['setup_tns'] or record['pre']['config_sha256']!=proof['config_sha256']):
        return
    joint=joint_binding(p,snap,live,proof,obs,dict(hashes=record['proof']),residual_goal=record['goal'])
    if not joint:
        return
    state=active(p,p,proof)
    if not state or state!=active(p,snap,record['pre']):
        return
    config=effective_config((p/'constraints/config.mk').read_text())
    rejected=effective_config((snap/'rejected/constraints/config.mk').read_text())
    if rejected!={**config,**record['original']}:
        return
    return live,proof,joint,state,config,rejected


def _point(x,record,verified):
    if not record.get('area'):
        return
    _,_,_,state,_,cfg=verified
    ph=x['trial_phases']
    return dict(state=state,controls={k:v for k,v in cfg.items() if k!='TNS_END_PERCENT'},
                step=x['sequence'],scope=record['area']['scope'],run=record['trial_run'],
                netlist=record['files'].get('results/1_2_yosys.v'),
                common={k:v for k,v in cfg.items() if k not in ('TNS_END_PERCENT','GPL_KEEP_OVERFLOW')},
                keep=record['area'].get('keep'),floorplan=record['files'].get('results/2_1_floorplan.odb'),
                stages={k:[v['area'],v['setup_ns']] for k,v in ph['series'].items()},
                wns=x['attempt_observation']['setup_wns'],tns=x['attempt_observation']['setup_tns'],
                placement=record['files'].get('results/3_5_place_dp.odb'),
                limit=ph['limit'],excess=ph['series']['finish']['area']-ph['limit'])


def _card(m,x,record,verified,changes,trend=None,placement_trend=None):
    live,proof,joint,state,config,_=verified
    obs=x['attempt_observation']
    p=Path(m.base.project)
    drv=record['goal']=='drv_recovery'
    # Every proposal keeps the measured parent, not an approximation.
    if not changes or any(k in config and config[k]==v for k,v in changes.items()):
        return
    edit={**record['original'],**changes}
    if (not set(edit)<=set(m.manifest['allowlist'])
            or not check_config(m.manifest,{**config,**edit},env=m.base.env,project=p)['ok']):
        return
    data=dict(record['facts'])
    placement=bool(record['area'] and 'GPL_KEEP_OVERFLOW' in changes)
    why=(f"Rolled back: setup WNS {live['setup_wns']:.3f} to {obs['setup_wns']:.3f} ns. ")
    if drv:
        why+=f"GRT clean, final DRV {data['violations']}. Retry with route guardbands."
        risk='Extra resizing may cost area or timing. Verify extracted DRV, hold and setup.'
    else:
        why+=f"Cell area first exceeded at {data['stage']}, final excess {data['excess_um2']} um2. "
        if trend and not placement:
            data['response']=trend
            why+=f"Endpoint scope {trend['prior_pct']:g}% to {trend['trial_pct']:g}% changed cell area by {-trend['saved_um2']:+g} um2. "
        if placement:
            budget=record['area']['budget']
            data.update(lever='placement',coverage=record['area']['placement_coverage'],
                        gpl_growth_um2=round(budget['gross'],2),
                        downstream_growth_um2=round(budget['downstream_growth'],2))
            if placement_trend:
                d=placement_trend
                data.update(response=d,coverage=d['coverage'],review_only=d['review_only'])
                why+=(f"Related GPL test at {d['scope']:g}% endpoints: placement area delta "
                      f"{d['deltas']['globalplace']['area_um2']:+g}, final {-d['saved_um2']:+g} um2, "
                      f"final setup delta {d['deltas']['finish']['setup_ns']:+.3f} ns. Reassess.")
            else:
                why+=f"GPL added up to {data['gpl_growth_um2']} um2. Defer resize retention."
            risk='Later stages can add area back. Verify timing, DRV and all areas.'
        else:
            if record['area']:
                data['lever']='endpoints'
                if trend:
                    data.update(coverage=trend['coverage'],review_only=trend['review_only'])
            why+='Limit resize scope.'
            risk='Fewer endpoints may not reduce resizing. Verify timing, DRV and all areas.'
    residual=dict(goal=record['goal'],gain_ns=obs['setup_wns']-live['setup_wns'],**data)
    binding=dict(current=proof['config_sha256'],trial_run=obs['run'],proof=record['proof'],
                 state=state,files=record['files'],restoration=joint,residual=residual)
    name='compensate_drv' if drv else 'compensate_area'
    return dict(id='defer_placement_resize' if placement else name,
                source_ids=['gpl','place','rsz'] if placement else ['rsz'],
                risk=risk,current_match=why,authority='optional_reference',test_only=True,
                verified_success_on_target=False,pack=PACK['version'],_binding=binding,run_tag=live['run'],
                proposed_operation=dict(operation='repair',arguments=dict(
                    set=edit,unset=[],rerun_from=record['stage'],rationale=why)))


def options(m):
    # Bind both measurements to the current recovered state. This list is
    # reconstructed again before application, including the comparison.
    verified=[]
    for x,record in getattr(m,'rejections',[]):
        try:
            state=_verified(m,x,record)
            if state:
                verified.append((x,record,state,_point(x,record,state)))
        except INVALID:
            continue
    points=[point for *_,point in verified if point]
    for x,record,state,point in reversed(verified):
        trend=response(point,points) if point else None
        gp=placement_response(point,points) if point else None
        alternatives=[record['changes']]
        if point and record['area']['placement_coverage']>0:
            alternatives.append({'GPL_KEEP_OVERFLOW':'0.0'})
        for changes in alternatives:
            try:
                card=_card(m,x,record,state,changes,trend,gp)
                if card:
                    yield card
            except INVALID:
                continue
