"""Task-local evidence for advisory decisions. No tool or model authority."""
import math

UTIL = 'CORE_UTILIZATION'


def executed_move(result):
    """Identity follows the effective file edit and actual restart, never the prompt."""
    if not result.get('flow_launched'):
        return None
    a = result.get('applied') or {}
    stage = result.get('rerun_from') or a.get('rerun_from')
    delta = result.get('effective_delta')
    if delta is None:
        delta = dict(a.get('set') or a.get('config_edits') or {})
        delta.update({k:'<unset>' for k in a.get('unset') or []})
    if not stage or not delta:
        return None
    from engineer_options import key
    return key(stage,delta)


def measured(x):
    return type(x) in (int,float) and math.isfinite(x) and abs(x)<1e30


def timing_view(x, current=None):
    a = x.get('attempt_observation') or {}
    before = x.get('pre_setup_wns_ns')
    after = a.get('setup_wns')
    if a.get('status')!='MEASURED_SIGNOFF' or not measured(before) or not measured(after):
        return None
    direction = 'improved' if after>before else 'worse' if after<before else 'unchanged'
    result = dict(before=before,trial=after,direction=direction)
    if current is not None:
        val = current.get('setup_wns')
        valid = current.get('status')=='MEASURED_SIGNOFF' and measured(val)
        result['after_recovery' if x.get('rolled_back') else 'active'] = val if valid else 'UNKNOWN'
    return result


def anchor(ctx, verdict, x):
    """Bound, measured, failed layout. Never reuse a rejected design as current."""
    cfg=(ctx.get('proof') or {}).get('config_sha256')
    obs=x.get('attempt_observation') or {}
    v=x.get('verdict') or {}
    area=(v.get('envelope') or {}).get('area') or {}
    now=((verdict.get('envelope') or {}).get('area') or {}).get('metrics') or {}
    metrics=area.get('metrics') or {}
    if (not cfg or cfg!=x.get('pre_config_sha256') or not x.get('flow_launched')
            or x.get('rolled_back') is not True or x.get('flow_rc')!=0
            or obs.get('status')!='MEASURED_SIGNOFF' or not obs.get('run')
            or obs['run']!=v.get('judged_run') or obs['run']!=(x.get('attempt_evidence') or {}).get('run')
            or v.get('technical_signoff') or area.get('unverified') or not x.get('trial_phases')):
        return
    for metric in ('stdcell','core'):
        row=metrics.get(metric,{})
        if any(not measured(row.get(k)) or row[k]!=now.get(metric,{}).get(k) for k in ('ref','cap')):
            return
        if not measured(row.get('final')) or min(row['final'],row['ref'])<=0 or row['cap']<0:
            return
    s=metrics['stdcell']
    excess=s['final']-s['ref']*(1+s['cap'])
    if excess>0 and any(a['metric']=='stdcell' for a in obs.get('area_violations',[])):
        return metrics['core'],round(excess,3)


def mixed_risk(ctx, verdict, edits, trials):
    """Only extrapolate geometry from a measured identical non-utilization edit."""
    if UTIL not in edits or len(edits)<2:
        return
    target=edits[UTIL]
    other={k:str(v) for k,v in edits.items() if k!=UTIL}
    risk=dict(basis='mixed_edit',stdcell_cap_increase_um2=0,estimated_core_over_cap='UNKNOWN',
              stdcell_gap_um2='UNKNOWN',automatic_rejection=False)
    try:
        if isinstance(target,bool):return risk
        target=float(target)
        if not 0<target<=100:return risk
    except (TypeError,ValueError):return risk
    for x in reversed(trials):
        a=x.get('applied') or {}
        prior=x.get('effective_delta',a.get('set') or a.get('config_edits') or {})
        if a.get('unset') or other!={k:str(v) for k,v in prior.items() if k!=UTIL}:continue
        data=anchor(ctx,verdict,x)
        if data is None:continue
        core,gap=data
        try:
            u=float(prior.get(UTIL,ctx.get('utilization')))
            if not 0<u<=100:continue
        except (TypeError,ValueError):continue
        estimate=core['final']*u/target
        if not measured(estimate):continue
        relative_gap=gap/(x['verdict']['envelope']['area']['metrics']['stdcell']['final'])
        over=max(0.,estimate/(core['ref']*(1+core['cap']))-1)
        risk.update(basis='same_mapping_trial_proxy',prior_trial=x.get('sequence'),
                    soft_penalty=round(relative_gap+min(1.,over),5),
                    estimated_core_um2=round(estimate,2),stdcell_gap_um2=gap,
                    estimated_core_over_cap=estimate>core['ref']*(1+core['cap']))
        break
    return risk


def area_hint(ctx,verdict,trials):
    """One warning for the latest applicable area rejection, before generation."""
    for x in reversed(trials):
        data=anchor(ctx,verdict,x)
        if not data:continue
        core,gap=data
        a=x.get('applied') or {}
        edit=x.get('effective_delta',a.get('set') or a.get('config_edits') or {})
        if a.get('unset') or not set(edit)-{UTIL}:continue
        try:
            u=float(edit.get(UTIL,ctx.get('utilization')))
            if not 0<u<=100:continue
        except (TypeError,ValueError):continue
        floor=core['final']*u/(core['ref']*(1+core['cap']))
        return dict(trial=x.get('sequence'),stdcell_excess_um2=gap,
                    approximate_min_core_util_pct_same_mapping=round(floor,2),
                    warning='Changing utilization alone cannot raise the stdcell cap. Identify cell savings or change mapping. New netlist invalidates geometry estimate.')


def growth_profile(phases):
    """Area attribution only. Positive increments are not guaranteed recoverable."""
    order=('floorplan','globalplace','detailedplace','cts','globalroute','finish')
    try:
        series=phases['series']
        areas=[series[s]['area'] for s in order]
        limit=phases['limit']
        tap=phases['tap_um2']
        if not all(measured(v) and v>0 for v in areas+[limit]) or not measured(tap) or tap<0:
            return None
        if areas[-1]<=limit or phases['first_excess']!=next(s for s,v in zip(order,areas) if v>limit):
            return None
        from trial_phases import placement_budget
        budget=placement_budget(phases)
        gap=areas[-1]-limit
        base=areas[0]+tap
        gp=budget['usable_proxy'] if budget else None
        downstream=sum(max(0,b-a) for a,b in zip(areas[1:],areas[2:]))
        if base>limit:
            cause='mapping_and_taps'
        elif gp is not None and gp>=gap:
            cause='placement'
        elif downstream>0:
            cause='downstream_growth'
        else:
            cause='uncertain'
        return dict(stage=cause,first_excess=phases['first_excess'],gap_um2=round(gap,2),
                    downstream_um2=round(downstream,2),base_headroom_um2=round(limit-base,2),
                    placement_proxy_um2=round(gp,2) if gp is not None else None)
    except (KeyError,TypeError,ValueError,StopIteration):
        return None


def explore(options, context, shown):
    """At most one grounded lead. No callable tool, capability token or inherited grant."""
    proof=(context or {}).get('proof',{})
    if not proof.get('run') or not proof.get('config_sha256') or not context.get('setup'):
        return None
    from engineer_options import key
    choices=[]
    for o in options:
        args=(o.get('proposed_operation') or {}).get('arguments') or {}
        binding=o.get('_binding',{})
        trade=binding.get('tradeoff',{})
        profile=trade.get('growth')
        if (o['id'] in shown or o.get('authority')!='optional_reference' or not o.get('source_ids')
                or o.get('run_tag')!=proof['run'] or binding.get('current')!=proof['config_sha256']
                or not binding.get('trial_run') or not binding.get('proof') or not profile
                or not args.get('set') or args.get('unset')
                or not measured(trade.get('wns_gain')) or trade['wns_gain']<=0):
            continue
        edit=args['set']
        if edit.get('R2G_FA_MODE')=='full' and context.get('facts',{}).get('mapped_half_adders',0)>0:
            why='Mapped half adders are present. Full-only extraction changes mapping. Criticality and savings unknown.'
            weight=1 if profile['stage']=='mapping_and_taps' else .5
        elif 'GPL_TIMING_DRIVEN' in edit or 'GPL_KEEP_OVERFLOW' in edit:
            cover=(trade.get('placement_budget') or {}).get('coverage')
            if not measured(cover) or not 0<cover<1 or profile['base_headroom_um2']<=0:
                continue
            why=f'Placement proxy covers only {100*cover:.0f}% of the cell gap. Assess additional savings or ignore.'
            weight=cover
        else:
            continue
        choices.append((weight,o['id'],dict(id=o['id'],authority='advice_only',
            automatic_execution=False,verified_success_on_target=False,source_ids=o['source_ids'],
            guidance=why,proposed_knobs=edit,restart=args['rerun_from'],risk=o['risk'],
            exposure_key=key(args['rerun_from'],edit),
            measured_parent=dict(wns_gain_ns=round(trade['wns_gain'],4),
                                 stdcell_excess_um2=profile['gap_um2'],growth=profile['stage']))))
    return max(choices,key=lambda item:item[:2])[2] if choices else None
