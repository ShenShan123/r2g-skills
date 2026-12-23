"""Parameterize upstream techniques against current measured inputs. No learning or promotion."""
import json,math,re
from pathlib import Path
from hashlib import sha256
from engineer_executor import VERSION
from engineer_trials import remaining_edits, booth_shapes, CANONICAL
from t2a_envelope import check_config,effective_config

PACK=json.loads(Path(__file__).with_name('engineering_pack.json').read_bytes())
NEAR_RATIO=.90  # display rule only, independent of admissibility
def number(x):
    return type(x) in (int,float) and math.isfinite(x) and abs(x)<1e30

def area_view(metrics):
    view={}
    for k in ['stdcell','core','die']:
        m=metrics.get(k) or {}
        ref,active,cap=[m.get(i) for i in ('ref','final','cap')]
        view[k]='UNKNOWN'
        soft=m.get('soft_rel_increase')
        if (cap is None and number(soft) and soft>=0 and m.get('ref_stage')=='initial_2_1_floorplan'
                and all(map(number,[ref,active])) and min(active,ref)>0):
            view[k]=dict(initial_um2=round(ref,2),active_um2=round(active,2),cap_um2=None,
                soft_target_um2=round(ref*(1+soft),2),used_growth_pct=round(100*(active/ref-1),2))
            continue
        if (m.get('ref_stage')!='initial_2_1_floorplan' or not all(map(number,[ref,active,cap]))
                or min(active,ref)<=0 or cap<0):continue
        limit=ref*(1+cap)
        view[k]=dict(initial_um2=round(ref,2),active_um2=round(active,2),cap_um2=round(limit,2),
            used_growth_pct=round(100*(active/ref-1),2),left_um2=round(limit-active,2),
            allowed_extra_pct_of_current=round(100*(limit/active-1),2))
    return view

def family(edit):
    # Preserve the primary mechanism even with retained placement safeguards.
    if 'R2G_USE_BOOTH' in edit:
        return 'multiplier'
    if 'ABC_CLOCK_PERIOD_IN_PS' in edit and 'ADDER_MAP_FILE' in edit:
        return 'abc'
    # Related parameter settings do not warrant two slots.
    for k,mechanism in [('GPL_KEEP_OVERFLOW','placement_resize'),('GPL_TIMING_DRIVEN','placement_resize'),
            ('SWAP_ARITH_OPERATORS','arithmetic_swap'),('R2G_FA_MODE','extract'),('R2G_USE_BOOTH','multiplier'),
            ('ADDER_MAP_FILE','adder_map'),('ABC_CLOCK_PERIOD_IN_PS','abc'),('ABC_AREA','abc'),
            ('ENABLE_PLACE_REPAIR_TIMING','early_repair'),('SETUP_SLACK_MARGIN','cts'),('R2G_PIN_AVOID','pin_spacing')]:
        if k in edit:return mechanism
    return None

def args(o):
    return (o.get('proposed_operation') or {}).get('arguments') or {}

def near_pair(rows):
    result=[]
    for o,score in rows:
        a=args(o)
        if not number(score) or not 0<score<=1 or not a.get('set') or a.get('unset') or o.get('authority')!='optional_reference':
            continue
        f=family(a['set'])
        if not result:
            result=[o]
            top=score
            first=f
        elif first and f and f!=first and score>=top*NEAR_RATIO:
            return result+[o]
    return result

def short_list(rows):
    """Compare like scores only. A second mechanism remains advisory."""
    lanes = {}
    for option, score, source in rows:
        lanes.setdefault(source, []).append((option, score))
    for lane in lanes.values():
        lane.sort(key=lambda row: (-row[1], len(args(row[0])['set']), row[0]['id']))
    evidence = near_pair(lanes.get('history', []))
    trials = lanes.get('trial', [])
    if not evidence:
        return near_pair(trials)
    first = family(args(evidence[0])['set'])
    if first:
        other = near_pair([(o, s) for o, s in trials
                           if family(args(o)['set']) not in (None, first)])
        if other:
            return [evidence[0], other[0]]
    return evidence


def donor_summary(history):
    """Never label a joint action with a single-component success count."""
    if not isinstance(history,dict):
        return
    counts=[history.get(k) for k in ('independent_donor_designs','strict_pass','area_limit_rejection')]
    n,ok,reject=counts
    if (not all(type(x) is int and x>=0 for x in counts) or n<2 or ok+reject>n):
        return
    gain=history.get('setup_wns_gain_ns_range')
    growth=history.get('stdcell_growth_pct_vs_initial_floorplan_range')
    if not all(isinstance(r,list) and len(r)==2 and all(map(number,r)) and r[0]<=r[1]
               for r in (gain,growth)):
        return
    return dict(designs=n,strict_pass=ok,area_rejects=reject,wns_gain_ns=gain,
                growth_pct_vs_initial=growth)


def forecast(option, history, deficit_ns=None):
    # Do not treat a donor range as a target prediction, or add two relative growth ratios.
    out={'expected_extra_um2':'UNKNOWN'}
    if option['id']=='remap_booth':
        out['joint_outcome']='UNKNOWN'
    if option['id']=='remap_defer_resize':
        observed=option['_binding']['pressure']
        out.update(current_gpl_delta_um2=observed['gpl_delta_um2'],
                   joint_outcome='UNKNOWN')
        donors=donor_summary(history)
        if donors:
            out['remap_alone_other_designs']=donors
    if option['id']=='sky130hd_adder_mapping':
        ranges=history.get('stdcell_growth_pct_vs_initial_floorplan_range')
        gains=history.get('setup_wns_gain_ns_range')
        if all(isinstance(v,list) and len(v)==2 and all(map(number,v)) and v[0]<=v[1] for v in (ranges,gains)):
            out.update(donor_growth_pct_from_initial=ranges,donor_gain_ns=gains,
                       donor_pass=history.get('strict_pass'),donor_total=history.get('independent_donor_designs'),
                       donor_area_rejects=history.get('area_limit_rejection'))
            if number(deficit_ns) and deficit_ns > 0:
                out['donor_best_as_pct_of_gap'] = round(100 * gains[1] / deficit_ns, 1)
                out['scope'] = 'donor edit alone, not a prediction for combined edits'
    t=option.get('_binding',{}).get('tradeoff',{})
    if t and number(t.get('stdcell_excess')):
        out['rejected_parent_excess_um2']=round(t['stdcell_excess'],1)
        out['rejected_parent_gain_ns']=round(t['wns_gain'],4)
        if family(args(option)['set'])=='placement_resize':
            g=t.get('growth',{})
            if number(g.get('placement_proxy_um2')):
                out['resize_proxy_um2']=round(g['placement_proxy_um2'],1)
                out['downstream_growth_um2']=g.get('downstream_um2','UNKNOWN')
    return out

def booth_parent(f,trade,live,path,proof):
    """Keep the measured timing lever, vary the product implementation only."""
    if (not number(trade.get('stdcell_excess')) or trade['stdcell_excess']<=0
            or not f.get('fa_pre_mapped') or f.get('fa_sum_arcs',0)<2
            or not f.get('booth_shapes_preopt') or not live('ADDER_MAP_FILE')
            or live('R2G_USE_BOOTH') or live('SWAP_ARITH_OPERATORS')):
        return False
    source=path/CANONICAL
    if not source.is_file() or not source.resolve().is_relative_to(path.resolve()):
        return False
    raw=source.read_bytes()
    return (sha256(raw).hexdigest()==proof['hashes'].get(CANONICAL)
            and booth_shapes(raw.decode(errors='replace'))==f['booth_shapes_preopt'])


def bound_trials(m, combos):
    ctx=m.base.repair_context or {}
    man=m.manifest
    run=(ctx.get('proof') or {}).get('run')
    timing=bool(ctx.get('setup') and ctx.get('path'))
    if (not run or not (timing or ctx.get('pin_conflict')) or run!=m.last.get('judged_run')
            or man.get('engineer_executor')!=VERSION or man.get('platform')!=PACK['platform']
            or (m.last.get('envelope') or {}).get('status')!='PASS'):return
    project=m.base.project
    proof=ctx['proof']
    path=project/'backend'/run
    if not (path/'logs/4_1_cts.log').is_file():return
    raw=(project/'constraints/config.mk').read_bytes()
    effective=(path/'effective-config.json').read_bytes()
    if (sha256(raw).hexdigest()!=proof.get('config_sha256')
            or sha256(effective).hexdigest()!=proof['hashes'].get('effective-config.json')):return
    data=json.loads(effective)
    if data['status']!='PASS' or data['errors']:return
    values=data['effective']
    cfg=effective_config(raw.decode())
    def live(k):
        x=values.get(k,{})
        return x.get('value') if x.get('origin') in ('file','command line') else None
    f=ctx['facts']
    init={'run':run,'proof':proof['hashes'],'current':proof['config_sha256']}
    def make(name,binding):
        item=PACK['actions'][name]
        edit=item['set'].copy()
        if binding.get('preserve'):
            # Only the structural compensation branch may inherit a tested combination.
            if name!='remap_booth' or edit.get('ADDER_MAP_FILE')!='':
                return
            edit.update(binding['preserve'])
        abc='ABC_CLOCK_PERIOD_IN_PS'
        if edit.get(abc)=='next_lower':
            current=f.get('abc_target_ps')
            if (not number(current) or f.get('mapped_with')!='abc_area.script' or
                    live('ABC_AREA')!='1' or str(current)!=live(abc) or f.get('abc_inherited')=='UNKNOWN'):return
            vals=[int(v) for v in man['allowlist'].get(abc,{}).get('values',[]) if str(v).isdigit() and 0<int(v)<current]
            if not vals:return
            edit[abc]=str(max(vals))
        required=edit
        edit=remaining_edits(required,cfg,live)
        if edit and edit!=required:
            binding=dict(binding,required_settings=required,effective_config=proof['hashes']['effective-config.json'])
        if (not edit or not set(required)<=set(man['allowlist'])
                or not check_config(man,{**cfg,**edit},project=project)['ok']):return
        yield dict(id=name,source_ids=item['sources'],risk=item['risk'],current_match=item['when'],
            authority='optional_reference',verified_success_on_target=False,test_only=True,
            run_tag=run,_binding=binding,pack=PACK['version'],proposed_operation=dict(operation='repair',
            arguments=dict(set=edit,unset=[],rerun_from=item['stage'],rationale=item['when'])))
    if ctx.get('pin_conflict') and not live('R2G_PIN_AVOID'):
        yield from make('pin_spacing',dict(init,pin_conflict=ctx['pin_conflict']))
    if not timing:
        return
    log=(path/'logs/4_1_cts.log').read_bytes()
    if sha256(log).hexdigest()!=proof['hashes'].get('logs/4_1_cts.log'):return
    commands=re.findall(r'^repair_timing .+$',log.decode(errors='replace'),re.M)
    broad=bool(commands) and live('TNS_END_PERCENT')=='100' and all(
        re.findall(r'-repair_tns\s+(\S+)',s)==['100'] for s in commands)
    dp=f.get('dp_wns_ns')
    residual=f.get('cts_setup_residual') and f.get('cts_margin_ns')=='0' and live('SETUP_SLACK_MARGIN')=='0'
    logic=f.get('logic_ns',0)>f.get('fa_sum_ns',0)
    if residual and ctx['path'].get('clock_tree_in_path'):
        yield from make('cts_residual_margin',init)
    if broad and number(dp) and dp<0 and f.get('early_timing_to_cts') is False:
        yield from make('focus_place_endpoints',init)
    # Retained progress is still eligible for the next lower allowed target.
    # Binding uses the actual ABC script, not an inferred period from STA.
    if logic and not combos:
        yield from make('area_map_delay_step',init)
    for parent,_ in combos:
        b=parent['_binding']
        t=b.get('tradeoff') or {}
        if not b.get('trial_run') or not number(t.get('wns_gain')) or t['wns_gain']<=0:continue
        if logic:yield from make('remap_delay_target',b)
        if parent.get('run_tag')==run and booth_parent(f,t,live,path,proof):
            yield from make('remap_booth',dict(b,operand_source=proof['hashes'][CANONICAL]))
        budget=t.get('placement_budget') or {}
        if (broad and parent.get('kind')!='remap_tradeoff' and budget.get('coverage')==1
                and (t.get('growth') or {}).get('stage')=='placement'
                and live('GPL_TIMING_DRIVEN')=='1' and live('GPL_KEEP_OVERFLOW') in ('',None)):
            yield from make('remap_focus_resize',b)
