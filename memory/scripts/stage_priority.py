"""Within-run area and setup exposure. No cross-design inference or authorization."""
import json
import math
from hashlib import sha256

from trial_phases import STAGES, INVALID, next_pair


def measured(run, observed, verdict, *, allow_suffix=False):
    """Accept only complete, owned, ordered stages whose final values match signoff."""
    try:
        if observed['status']!='MEASURED_SIGNOFF' or observed['run']!=run.name or verdict['judged_run']!=run.name:
            return
        hashes={}
        def read(name):
            path=run/name
            if path.resolve()!=path:
                raise ValueError('indirect stage')
            data=path.read_bytes()
            hashes[name]=sha256(data).hexdigest()
            return data
        stages=list(map(json.loads,read('stage_log.jsonl').splitlines()))
        order=['synth','floorplan','place','cts','route','finish']
        fresh=[s['stage'] for s in stages]
        if (not fresh or fresh!=(order[-len(fresh):] if allow_suffix else order)
                or any(s['status']!=0 for s in stages)):
            return
        area=verdict['envelope']['area']['metrics']['stdcell']
        target=area['cap'] if area['cap'] is not None else area.get('soft_rel_increase')
        if area['ref_stage']!='initial_2_1_floorplan' or not (area['ref']>0 and target>=0):
            return
        stages=list(STAGES)
        # Incremental reports may contain inherited rows. Never compare them.
        start={'synth':0,'floorplan':0,'place':1,'cts':3,'route':4,'finish':5}[fresh[0]]
        stages=stages[start:]
        if 'cts' in fresh:
            cts,=[x for x in map(json.loads,read('executor.jsonl').splitlines()) if x['stage']=='cts']
            if cts['cts_input']=='3_6_place_repair_timing':
                if 'place' in fresh:
                    stages.insert(stages.index('4_1_cts'),cts['cts_input'])
            elif cts['cts_input']!='3_5_place_dp':
                return
        rows={}
        for stage in stages:
            pairs=json.loads(read('logs/'+stage+'.json'),object_pairs_hook=list)
            k,a=next_pair(pairs,'__design__instance__area__stdcell')
            t,w=next_pair(pairs,'__timing__setup__ws')
            if (k.split('__')[0]!=t.split('__')[0] or
                    not all(type(x) in (int,float) and abs(x)<1e30 for x in (a,w)) or a<=0):
                return
            rows[stage]=(a,w)
        if a!=area['final'] or not abs(w-observed['setup_wns'])<=1e-5:
            return
        limit=area['ref']*(1+target)
        if not math.isfinite(limit) or limit<=0:
            return
        return dict(run=run.name,limit=limit,rows=rows,hashes=hashes)
    except INVALID:
        return


def discount(option, context, score):
    """Bounded soft penalty. Deltas locate pressure, they do not prove causality."""
    from engineering_pack import family, args
    binding=option.get('_binding',{})
    # A compensation offer has its own measured rejected parent, not live geometry.
    parent=binding.get('trial_run')
    profile=(binding.get('tradeoff',{}).get('stage_profile') if parent
             else context.get('stage_profile'))
    if not profile or score<=0 or profile['run']!=(parent or context['proof']['run']):
        return score,None
    rows=profile['rows']
    mechanism=family(args(option)['set'])
    windows={'early_repair':('3_5_place_dp','3_6_place_repair_timing'),
             'placement_resize':('2_1_floorplan','3_3_place_gp'),
             'cts':('3_6_place_repair_timing' if '3_6_place_repair_timing' in rows else '3_5_place_dp','4_1_cts')}
    area,wns=rows['6_report']
    limit=profile['limit']
    gap=max(0.,-wns)
    if mechanism in windows:
        start,end=windows[mechanism]
        # Before a first pre-CTS repair there is no measurement of that step.
        if end not in rows:
            return score,None
        a0,w0=rows[start]
        a1,w1=rows[end]
        growth=max(0.,a1-a0)
        margin=max(0.,limit-area)
        exposure=growth/(growth+margin) if growth else 0.
        gain=max(0.,w1-w0)
        erosion=max(0.,w1-wns)
        if mechanism=='placement_resize':
            # Deferring resize risks losing the observed timing gain, but
            # pressure makes it more appealing when the area cap is tight.
            risk=(gain/(gain+gap) if gain else 0.)*(1.-exposure)
        else:
            lost=min(1.,erosion/gain) if gain else 1.
            risk=exposure*lost
    elif mechanism in ('adder_map','abc','arithmetic_swap','extract','multiplier'):
        start,end='2_1_floorplan','6_report'
        a0,w0=rows[start]
        a1,w1=rows[end]
        growth=max(0.,area-a0)
        margin=max(0.,limit-area)
        exposure=growth/(growth+margin) if growth else 0.
        # Downweight pure delay tuning if the slack loss came later or the
        # prior mapping already consumed the area allowance. A different
        # structure retains its opportunity to save area.
        late=min(1.,max(0.,w0-wns)/gap) if gap else 0.
        risk=max(late,exposure) if mechanism=='abc' else late*(1.-exposure)
    else:
        return score,None
    return score/(1.+risk),dict(run=profile['run'],window=[start,end],area_delta_um2=a1-a0,
            setup_delta_ns=w1-w0,final_margin_um2=limit-area,soft_risk=risk,prior_score=score)


def contrast(project,previous,prior_verdict,attempted,verdict):
    """Across runs, use only freshly executed stages with matching signoff units."""
    try:
        a,b=[measured(project/'backend'/obs['run'],obs,v,allow_suffix=True)
             for obs,v in ((previous,prior_verdict),(attempted,verdict))]
        if (not a or not b or a['run']==b['run'] or a['limit']!=b['limit']):
            return dict(status='UNKNOWN')
        deltas={k:dict(stdcell_um2=round(v[0]-a['rows'][k][0],3),
                       setup_ns=round(v[1]-a['rows'][k][1],6))
                for k,v in b['rows'].items() if k in a['rows']}
        final=deltas['6_report']
        return dict(status='MEASURED',prior=a['run'],trial=b['run'],deltas=deltas,
                    stdcell_limit_um2=a['limit'],final_headroom_um2=round(a['limit']-b['rows']['6_report'][0],3),
                    area_savings_lost=final['stdcell_um2']>=0 and any(x['stdcell_um2']<0 for x in deltas.values()),
                    setup_gain_lost=final['setup_ns']<=0 and any(x['setup_ns']>0 for x in deltas.values()),
                    evidence=[a['hashes'],b['hashes']])
    except INVALID:
        return dict(status='UNKNOWN')
