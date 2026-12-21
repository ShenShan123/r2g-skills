"""Diagnostics and conditional re-proposals for measured, rejected layouts.

Only one episode owns a trial. This module never changes a project or a store.
"""
import json
import math
import re
from hashlib import sha256
from pathlib import Path
from bound_signoff import read_transition
from repair_context import path_evidence
import t2a_envelope as envelope

STAGES = ('2_1_floorplan','3_3_place_gp','3_5_place_dp','4_1_cts','5_1_grt','6_report')
INVALID = (KeyError, ValueError, TypeError, AttributeError, OSError, OverflowError, IndexError)


def measure(project, result):
    """Require an owned full flow. Never use inherited metrics from resumed stages."""
    try:
        obs = result['attempt_observation']
        v = result['verdict']
        proof = result['attempt_evidence']
        run = Path(project)/'backend'/obs['run']
        if (obs['status']!='MEASURED_SIGNOFF' or obs['run']!=v['judged_run']
                or proof['run']!=run.name or run.name!=obs['run'] or not run.name.startswith('RUN_')
                or run.resolve().parent!=(Path(project)/'backend').resolve() or run.is_symlink()
                or result['rerun_from'] not in ('synth','floorplan') or result['flow_rc']!=0
                or not any(i['metric']=='stdcell' for i in obs['area_violations'])):
            return None
        hashes = {}
        def get(rel):
            file = run/rel
            if file.resolve()!=file:
                raise ValueError('indirect input')
            raw = file.read_bytes()
            hashes[rel] = sha256(raw).hexdigest()
            return raw.decode()
        for name in ('r2g_action.json','effective-config.json'):
            get(name)
            if hashes[name]!=proof['hashes'][name]:
                return None
        rows = list(map(json.loads,get('stage_log.jsonl').splitlines()))
        for stage in ('floorplan','place','cts','route','finish'):
            done, = [x for x in rows if x['stage']==stage]
            if done['status']!=0:
                return None
        area = v['envelope']['area']['metrics']['stdcell']
        if area['ref_stage']!='initial_2_1_floorplan' or not (area['ref']>0 and area['cap']>=0):
            return None
        limit = area['ref']*(1+area['cap'])
        series = {}
        for file in STAGES:
            pairs = json.loads(get('logs/'+file+'.json'),object_pairs_hook=list)
            k,value = next_pair(pairs,'__design__instance__area__stdcell')
            name = k.split('__')[0]
            _,slack = next_pair(pairs,'__timing__setup__ws')
            if not (0<value<1e30 and abs(slack)<1e30) or name in series:
                return None
            series[name] = {'area':value,'setup_ns':slack}
        if (series['finish']['area']!=area['final'] or area['final']<=limit
                or abs(series['finish']['setup_ns']-obs['setup_wns'])>1e-5):
            return None
        first = next(k for k,v in series.items() if v['area']>limit)
        gp = get('logs/3_3_place_gp.log')
        changes = re.findall(r'\[INFO GPL-1013\] Total timing-driven delta area: ([-+0-9.]+) ',gp)
        growth = None
        if len(changes)==1 and re.search(r'global_placement .*?-timing_driven\b',gp):
            growth = float(changes[0])
            if not math.isfinite(growth):
                return None
        rpt = get('reports_orfs/6_finish.rpt')
        parsed = path_evidence(rpt)
        reported = re.findall(r'^wns max\s+(-?[\d.]+)\s*$',rpt,re.M)
        arcs = (parsed['sum_arcs'] if parsed and len(reported)==1 and
                abs(float(reported[0])-obs['setup_wns'])<=.005001 else None)
        # This estimate uses the rejected trial only. Never project it across netlists.
        taps=[v for k,v in pairs if k=='finish__design__instance__area__class:tap_cell']
        extras={}
        if len(taps)==1 and type(taps[0]) in (int,float) and 0<=taps[0]<=area['final']:
            extras={'tap_um2':taps[0],'after_tap_um2':round(limit-series['floorplan']['area']-taps[0],4)}
        return dict(**extras,first_excess=first,series=series,trial_sum_arcs=arcs,
                    gp_timing_growth_um2=growth,hashes=hashes,limit=limit)
    except INVALID:
        return None


def placement_budget(phases):
    """Same-netlist area opportunity, recomputed from a verified rejected run.

    The gap already includes downstream growth. Use growth as a relative
    uncertainty discount only; subtracting it from the gap again double counts.
    These proxies cannot establish success, or an area floor for new synthesis.
    """
    try:
        series=phases['series']
        steps=('floorplan','globalplace','detailedplace','cts','globalroute','finish')
        areas=[series[k]['area'] for k in steps]
        limit=phases['limit']
        taps=phases['tap_um2']
        resize=phases['gp_timing_growth_um2']
        if (not all(type(x) in (float,int) and math.isfinite(x) and 0<x<1e30
                    for x in [*areas,limit,resize])
                or type(taps) not in (float,int) or not 0<=taps<=areas[-1]
                or areas[-1]<=limit):
            return None
        base=areas[0]+taps
        excess=areas[-1]-limit
        gross=min(resize,max(0.,areas[1]-base))
        downstream=sum(max(0.,b-a) for a,b in zip(areas[1:],areas[2:]))
        retention=gross/(gross+downstream) if gross else 0.
        proxy=gross*retention
        return dict(excess=excess,base_headroom=limit-base,gross=gross,
                    downstream_growth=downstream,usable_proxy=proxy,
                    coverage=min(1.,proxy/excess))
    except INVALID:
        return None


def next_pair(pairs, suffix):
    item, = [pair for pair in pairs if pair[0].endswith(suffix)]
    return item


def compact(phases):
    first = phases['first_excess']
    data = phases['series'][first]
    info = {'first_excess':first,'at_first_excess_stdcell_over_limit_pct':round(100*(data['area']/phases['limit']-1),2),
            'setup_ns_at_stage':round(data['setup_ns'],4)}
    if 'after_tap_um2' in phases:
        info['trial_floorplan_plus_taps_headroom_um2']=round(phases['after_tap_um2'],2)
        if phases['after_tap_um2']<0:
            info['area_note']='Floorplan plus taps exceeded cap even before counting resizing. Lower utilization may need more taps.'
    if phases['trial_sum_arcs'] is not None:
        info['finish_worst_path_SUM_arcs'] = phases['trial_sum_arcs']
    return info


def remap_parent(parent, changes, proof):
    if parent['id']=='sky130hd_adder_mapping':
        return changes=={'ADDER_MAP_FILE':''}
    if parent['id']!='remap_defer_resize':
        return False
    b=parent.get('_binding',{})
    expected={'ADDER_MAP_FILE':'','GPL_KEEP_OVERFLOW':'0.0'}
    if changes.get('R2G_PIN_AVOID')=='1':
        expected['R2G_PIN_AVOID']='1'
        if not all(b.get('proof',{}).get(k) for k in ('results/6_final.def','drc/6_drc.lyrdb')):
            return False
    return (changes==expected and b.get('current')==proof['config_sha256']
            and bool(b.get('pressure') and b.get('placement_log'))
            and b.get('proof',{}).get('effective-config.json')==proof['hashes']['effective-config.json'])


def structure_seed(project,manifest,current,options,trial,*,snapshot=None):
    """Recover a measured remap tradeoff, without granting any placement edit."""
    return _assess(project,manifest,current,options,trial,snapshot=snapshot,structure=True)


def compensation(project,manifest,current,options,trial,*,snapshot=None):
    return _assess(project,manifest,current,options,trial,snapshot=snapshot,structure=False)


def joint_binding(project, pre_dir, live, proof, post, post_proof, *, residual_goal=None):
    """Independently bind the archived failing state, rejected edit and restoration."""
    from continuity import recovery_id
    from t2a_runtime import _charged_recovery
    active=Path(project)/'backend'/live['run']
    owner=json.loads((active/'r2g_action.json').read_bytes())
    action=owner['action_id']
    turn=action.rsplit(':',1)[-1]
    if (not turn.startswith('turn-') or not turn[5:].isdigit()
            or action!=recovery_id(Path(project),turn) or owner['run_tag']!=live['run']
            or not _charged_recovery(Path(project),active,0)):
        return
    prior=Path(project)/'reports/t2a-rollback'/turn
    if (prior.resolve()!=prior or pre_dir.resolve()!=pre_dir or
            any(sha256((p/'constraints/config.mk').read_bytes()).hexdigest()!=proof['config_sha256']
                for p in (prior,pre_dir))):
        return
    matches=[f for f in active.parent.glob('RUN_*/r2g_action.json')
             if json.loads(f.read_bytes()).get('action_id')==action]
    if matches!=[active/'r2g_action.json']:
        return
    pre,origin=read_transition(project,None,snapshot=pre_dir,verify_drc=True)
    expected={'A8_drv_limits'} if residual_goal=='drv_recovery' else set()
    if residual_goal is not None and (residual_goal not in ('drv_recovery','area_recovery')
            or pre.get('failed_checks')!=['A6_setup']):
        return
    if (pre.get('status')!='MEASURED_SIGNOFF' or pre['run']==post['run']
            or pre!={**live,'run':pre['run']} or origin['config_sha256']!=proof['config_sha256']
            or len({x['hashes']['drc_deck'] for x in (origin,proof,post_proof)})!=1
            or post['setup_violations']>pre['setup_violations']
            or post['hold_check']!='pass' or live['hold_check']!='pass'
            or (set(post['failed_checks'])-set(pre['failed_checks']))!=expected):
        return
    prior=pre.get('drc_counts') or {}
    counts=post.get('drc_counts') or {}
    if (not prior and residual_goal is None) or any(n>prior.get(k,0) for k,n in counts.items()):
        return
    return {'pre_run':pre['run'],'recovery_action':action,'drc_before':prior,'drc_after':counts,
            'deck':proof['hashes']['drc_deck'],
            'reports':[x['hashes']['drc.json'] for x in (origin,post_proof,proof)]}


def _assess(project, manifest, current, options, trial, *, snapshot,structure):
    """Re-bind the original edit, then test if a placement alternative is applicable."""
    from t2_attempt_feedback import rollback_feedback
    try:
        if not trial or not trial.get('trial_phases') or trial.get('rolled_back') is not True:
            return None
        feedback = rollback_feedback(trial)
        if feedback.get('reuse')!='repropose_with_compensation_only':
            return None
        limits=set(feedback['area_cut_pct_of_trial'])
        if 'stdcell' not in limits or not limits<={'stdcell','core','die'}:
            return None
        phases=trial['trial_phases']
        if phases!=measure(project,trial):
            return None
        if not structure and (limits!={'stdcell'} or phases['first_excess']!='globalplace'
                or not (phases['gp_timing_growth_um2']>0)):
            return None
        root = Path(snapshot or project)
        cfg = (root/'constraints/config.mk').read_bytes()
        if sha256(cfg).hexdigest()!=trial['pre_config_sha256']:
            return None
        live,proof = read_transition(project,current,snapshot=snapshot)
        joint=set(live.get('failed_checks',[]))=={'A6_setup','A2_drc_full_deck'}
        if (live['status']!='MEASURED_SIGNOFF' or (not joint and live['failed_checks']!=['A6_setup'])
                or live['area_violations'] or live['setup_wns']>=0 or current['envelope']['status']!='PASS'):
            return None
        # Re-open the failed action and its own rejected reports. A history
        # label or a positive WNS delta alone cannot authorize a proposal.
        rejected = Path(project)/'reports/t2a-rollback'/f"turn-{int(trial['sequence'])}"/'rejected'
        post,post_proof = read_transition(project,trial['verdict'],snapshot=rejected,
                                 action_id=trial['journal_ref']['action_id'],verify_drc=joint)
        if (post!=trial['attempt_observation'] or post['run']==live['run']
                or set(post['failed_checks'])-set(live['failed_checks'])
                or post['setup_violations']>live['setup_violations']
                or post['setup_wns']<=live['setup_wns'] or post['setup_tns']<=live['setup_tns']):
            return None
        extra={'tradeoff':{'placement_budget':placement_budget(phases),
                'wns_gain':post['setup_wns']-live['setup_wns'],
                'stdcell_excess':phases['series']['finish']['area']-phases['limit'],
                'resize_growth':phases.get('gp_timing_growth_um2'),
                'cut_fraction':feedback['area_cut_pct_of_trial']['stdcell']/100}}
        from stage_priority import measured
        profile=measured(Path(project)/'backend'/post['run'],post,trial['verdict'])
        if profile:
            extra['tradeoff']['stage_profile']=profile
        from adaptive_repair import growth_profile
        extra['tradeoff']['growth']=growth_profile(phases)
        if joint:
            sdcs=[(d/'constraints/constraint.sdc').read_bytes() for d in (root,rejected.parent,rejected)]
            if not sdcs[0] or len(set(sdcs))!=1:
                return None
            bound=joint_binding(project,rejected.parent,live,proof,post,post_proof)
            if not bound:
                return None
            extra['joint']=bound
        applied = trial['applied']
        changes = applied.get('set') or applied.get('config_edits')
        if not changes or applied.get('unset') or 'GPL_TIMING_DRIVEN' in changes:
            return None
        matches = [o for o in options if o['run_tag']==live['run']
                   and o.get('proposed_operation',{}).get('arguments',{}).get('set')==changes
                   and o['proposed_operation']['arguments']['rerun_from']==trial['rerun_from']]
        if len(matches)!=1:
            return None
        parent = matches[0]
        if joint:
            if {a['metric'] for a in post['area_violations']}!=limits:
                return None
            before=envelope.effective_config(cfg.decode())
            if envelope.effective_config((rejected/'constraints/config.mk').read_text())!={**before,**changes}:
                return None
        if structure:
            # Geometry may change when synthesis changes. Never map these limits
            # to a resize-only proposal; the full envelope is checked again.
            if (not manifest.get('engineer_executor') or not remap_parent(parent, changes, proof)
                    or trial['rerun_from']!='synth'
                    or {a['metric'] for a in post['area_violations']}!=limits):
                return None
            rejected_cfg=envelope.effective_config((rejected/'constraints/config.mk').read_text())
            if rejected_cfg!={**envelope.effective_config(cfg.decode()),**changes}:
                return None
            actual=json.loads((Path(project)/'backend'/post['run']/'effective-config.json').read_bytes())
            if any(actual['effective'][k]['value']!=val for k,val in changes.items()):
                return None
            if parent['id']=='remap_defer_resize':
                extra['preserve']={k:v for k,v in changes.items() if k!='ADDER_MAP_FILE'}
                extra['parent_proof']=parent['_binding']
            return {'kind':'remap_tradeoff','run_tag':live['run'],'limits':sorted(limits),
                    '_binding':{'trial_run':post['run'],'proof':phases['hashes'],
                        'current':proof['config_sha256'],'limits':sorted(limits),**extra}}
        for state in [live,post]:
            path = Path(project)/'backend'/state['run']/'effective-config.json'
            values = json.loads(path.read_bytes())['effective']
            active = values['GPL_TIMING_DRIVEN']
            if active['origin'] not in ('file','command line') or str(active['value'])!='1':
                return None
        if any(str(values[k]['value'])!=str(v) for k,v in changes.items()):
            return None
        combined = {**changes, 'GPL_TIMING_DRIVEN':'0'}
        before = envelope.effective_config(cfg.decode())
        if (not set(combined)<=set(manifest['allowlist']) or
                not envelope.check_config(manifest,{**before,**combined},project=project)['ok']):
            return None
        gain = min(1.,(post['setup_wns']-live['setup_wns'])/-live['setup_wns'])
        cut = feedback['area_cut_pct_of_trial']['stdcell']/100
        # Compare the observed GP growth with the reduction needed. It is
        # a signal of relevance only, not removable area or a prediction.
        budget=extra['tradeoff']['placement_budget']
        relevance = budget['coverage'] if budget else 0.
        return {'id':parent['id']+'_gp_alternative', 'source_ids':parent['source_ids'],
                'authority':'optional_reference','run_tag':live['run'],
                'current_match':'Prior timing gain was rolled back. Stdcell first exceeded its cap during timing-driven placement.',
                'risk':'Test the combined edit from the restored state. Less resizing may worsen timing. Recheck all limits.',
                'verified_success_on_target':False,
                '_binding':{'trial_run':post['run'],'proof':phases['hashes'],'current':proof['config_sha256'],**extra},
                '_rank':{'coverage':relevance,'support':0.,'local_gain':gain,'area_risk':cut},
                'proposed_operation':{'operation':'repair','arguments':{'set':combined,'unset':[],
                    'rerun_from':trial['rerun_from'],'rationale':'Re-test the timing edit with a different global placement policy.'}}}
    except INVALID:
        return None
