"""Plan from current, measured evidence. Plans never grant tool authority."""
from engineering_pack import args, family, number


def priority_context(ctx):
    facts = ctx.get('facts', {})
    gap = ctx.get('deficit_ns')
    sums = facts.get('fa_sum_ns')
    if not (ctx.get('setup') and number(gap) and gap > 0 and number(sums) and sums > 0
            and facts.get('fa_pre_mapped') and facts.get('fa_sum_arcs', 0) >= 2):
        return {}
    return dict(gap_ns=round(gap, 5), sum_delay_ns=sums,
                residual_if_sum_delay_removed_ns=round(max(0, gap-sums), 5))


def weigh(option, score, ctx):
    """Within-lane soft adjustment, preserving zero and all evidence exclusions."""
    physical = ctx.get('pin_conflict')
    path = priority_context(ctx)
    edit = args(option).get('set', {})
    if score <= 0 or not (physical or path):
        return score, None
    reasons = {}
    if physical and 'CORE_UTILIZATION' in edit and 'R2G_PIN_AVOID' not in edit:
        reasons['no_pin_target'] = .5
    if path:
        exposure = min(1., path['sum_delay_ns']/ctx['deficit_ns'])
        binding=option.get('_binding',{})
        budget=(binding.get('tradeoff') or {}).get('placement_budget') or {}
        if edit.get('ADDER_MAP_FILE') == '':
            cover=budget.get('coverage')
            if (ctx.get('product_hint') and number(cover) and 0<=cover<=1 and
                    number(budget.get('excess')) and budget['excess']>0):
                # A timing gain does not cancel the measured area liability.
                # Coverage is a proxy, never a guarantee about a new mapping.
                reasons['remap_exposure']=1+exposure*cover
                reasons['parent_area_pressure']=1/(2-cover)
            else:
                reasons['remap_exposure'] = 1 + exposure
        elif binding.get('product_hint') and binding['product_hint']==ctx.get('product_hint'):
            reasons['product_endpoints']=1+min(1.,path['gap_ns']/path['sum_delay_ns'])
        elif family(edit) in ('early_repair', 'cts', 'abc'):
            reasons['unchanged_sum_mapping'] = 1/(1+exposure)
    if not reasons:
        return score, None
    adjusted = score
    for weight in reasons.values():
        adjusted *= weight
    # A bounded odds adjustment preserves ordering among high-support candidates.
    if adjusted > score:
        adjusted = adjusted/(1-score+adjusted)
    return adjusted, dict(before=score, factors=reasons)


def order(ctx, selected, rows, goal):
    """Preserve the history lane. Bring a supported structural step forward
    before polishing a netlist which would be discarded by that same step.
    """
    # Don't let SUM-path promotion resurrect a discarded parent's mapping
    # ahead of its correction. Keep a higher-scoring trial if one exists.
    supported=[(o,s) for o,s,_ in rows if s>0 and o.get('_binding',{}).get('residual')]
    if not goal:
        supported=[(o,s) for o,s in supported if not o['_binding']['residual'].get('review_only')]
    if supported:
        correction,score=max(supported,key=lambda pair:pair[1])
        best=max((s for o,s,lane in rows if lane=='trial' and o in selected),default=0.)
        if score>=best:
            return [correction]+[o for o in selected if o is not correction][:1]
        return [selected[0],correction] if correction not in selected else selected
    if goal or not selected:
        return selected
    # An alternative synthesis may target the same arithmetic cone
    # without retaining a parent mapping already rejected for area.
    hint=ctx.get('product_hint')
    structural=[(o,s) for o,s,lane in rows if lane=='trial' and s>0 and hint
                and o.get('_binding',{}).get('product_hint')==hint]
    if structural and not ctx.get('pin_conflict'):
        probe,score=max(structural,key=lambda x:x[1])
        rest=[o for o in selected if o is not probe]
        best=max((v for o,v,lane in rows if o in rest and lane=='trial'),default=0.)
        if not rest or (score>=best and all(lane=='trial' for o,_,lane in rows if o in rest)):
            return [probe]+rest[:1]
        from engineering_pack import NEAR_RATIO
        if probe in selected or score>=best*NEAR_RATIO:
            return [rest[0],probe]
        return selected
    path = priority_context(ctx)
    if path:
        first = next((o for o in selected if args(o)['set'].get('ADDER_MAP_FILE')==''), None)
        if first:
            selected = [first] + [o for o in selected if o is not first]
    if ctx.get('pin_conflict'):
        pin = next((o for o,s,_ in rows if s>0 and o['id']=='pin_spacing'), None)
        if pin and pin not in selected:
            selected = ([selected[0],pin] if path else [pin,selected[0]])
    return selected


def plan(ctx, options, remaining, *, adaptive=False):
    """Only name actual offers after byte filtering and live token binding."""
    if not options:
        return
    option = options[0]
    path = priority_context(ctx)
    conflict = ctx.get('pin_conflict')
    bind = option.get('_binding', {})
    trade = bind.get('tradeoff') or {}
    edit = args(option)['set']
    logic=ctx.get('facts',{}).get('logic_ns')
    residual=bind.get('residual')
    gap=ctx.get('deficit_ns')
    remaining_logic=(adaptive and ctx.get('setup') and number(gap) and gap>0
                     and number(logic) and logic>0)
    if not (path or conflict or trade or remaining_logic or residual):
        return
    out = dict(suggest=option['id'], optional=True)
    if path:
        out['sum_path_proxy_only'] = path
    if conflict:
        out['spacing'] = conflict
    if residual:
        out['why']='Rejected gain only. Retry from verified recovery with targeted compensation.'
        # Full actuation receipts and slope estimates stay in the ledger.
        # A proxy for area recovery must not look like an observed result.
        out['rejected_trial']={k:v for k,v in residual.items() if k in
            ('goal','stage','gain_ns','violations','excess_um2','lever','review_only')}
        if residual.get('review_only') and residual.get('lever')=='placement':
            out['why']='Placement savings reversed downstream with worse final timing. Reconsider the mapping.'
        elif residual.get('lever')=='placement':
            out['why']='Address earlier placement growth. Later stages may consume the savings.'
        elif residual.get('review_only'):
            out['why']='Measured endpoint response looks insufficient. Choose another lever or explicitly override.'
    elif bind.get('product_hint'):
        out['why']='Pre-opt product matches both path endpoints. Test recoding without discarding the platform adder map.'
    elif remaining_logic and not path and not conflict and not trade:
        out['why']=f'Residual setup gap {gap:.3f} ns. Re-evaluate logic ({logic:.3f} ns) on the current path.'
    elif trade:
        out['why'] = 'Rolled-back timing gain. Rebuild with cell-area compensation from restored inputs.'
    elif path and edit.get('ADDER_MAP_FILE') == '':
        out['why'] = 'Test the SUM mapping before fine tuning. Check cell growth at floorplan and placement.'
        if 'GPL_KEEP_OVERFLOW' in edit:
            out['why'] += ' Defer resize retention under measured placement pressure.'
    elif 'R2G_PIN_AVOID' in edit:
        out['why'] = 'Target the measured pin gap. Lower utilization alone does not ensure clearance.'
    else:
        out['why'] = 'Remaining bound alternative. Compare the expected scope to the residual gap.'
    if 'R2G_PIN_AVOID' in edit:
        out['verify'] = 'Recompute pin exclusions after floorplan. Recheck full DRC and timing.'
    if ctx.get('setup'):
        if path and path['residual_if_sum_delay_removed_ns'] > 0:
            out['if_retained'] = 'SUM alone is insufficient on this path. Recheck other logic before sizing.'
        elif path and edit.get('ADDER_MAP_FILE') != '':
            out['if_retained'] = 'Check the new path. If mapped SUM still dominates, reassess structural options.'
        else:
            out['if_retained'] = 'Recheck the new worst path before targeting residual logic or wire delay.'
        if path and edit.get('ADDER_MAP_FILE') == '' and not trade:
            out['if_area_rejected'] = 'Restore. Only compensate a measured timing gain. Check all three areas.'
        if adaptive and remaining>=2 and option['id']!='pin_spacing':
            out['if_drv_rejected']='Restore. Check extracted slew/cap vs GRT before trying guardbands.'
            out['optional_arguments']=dict(local_goal='setup_then_compensate',local_trials=min(3,remaining-1))
        elif remaining >= 3 and not trade and path and option['id'] != 'pin_spacing':
            out['optional_arguments'] = dict(local_goal='setup_then_area',local_trials=2)
    return out


def coverage(option, ctx, history):
    """Ledger only. A parent measurement never supplies a joint efficacy claim."""
    from engineering_pack import donor_summary
    edit = args(option)['set']
    gap = ctx.get('deficit_ns')
    info = dict(expected_gain_ns='UNKNOWN', extra_cell_area_um2='UNKNOWN')
    if edit.get('R2G_PIN_AVOID') and ctx.get('pin_conflict'):
        info['pin_pairs_targeted'] = ctx['pin_conflict']['pairs']
    if not (number(gap) and gap>0):
        return info
    info['gap_ns'] = gap
    binding = option.get('_binding', {})
    trade = binding.get('tradeoff') or {}
    if number(trade.get('wns_gain')):
        info.update(rejected_parent_gain_ns=trade['wns_gain'],
                    parent_excess_um2=trade.get('stdcell_excess','UNKNOWN'))
    if edit.get('ADDER_MAP_FILE') == '':
        info.update(priority_context(ctx))
        data = donor_summary(history)
        if data:
            info['remap_alone_donor_gain_range_ns'] = data['wns_gain_ns']
            info['remap_alone_donor_area_rejections'] = data['area_rejects']
            info['residual_at_best_donor_gain_ns'] = round(max(0, gap-data['wns_gain_ns'][1]),5)
    if binding.get('pressure'):
        info['active_pressure'] = binding['pressure']
    return info


def continuation_cost(option,ctx,score):
    """Compare within a score lane. No conversion of time to tokens or probability."""
    from engineer_executor import restart
    order=('synth','floorplan','place','cts','route','finish')
    seconds=ctx.get('stage_seconds') or {}
    action=args(option)
    start=restart(action.get('rerun_from'),action)
    if start not in order or not all(number(seconds.get(k)) and seconds[k]>=0 for k in order):
        return score,None
    full=sum(seconds[k] for k in order)
    if not full:
        return score,None
    work=sum(seconds[k] for k in order[order.index(start):])
    residual=option.get('_binding',{}).get('residual') or {}
    exposure=1.-min(1.,max(0.,score))
    if residual.get('review_only'):
        exposure=1.
    # Use observed stage time as the marginal cost proxy. A rollback
    # additionally requires a full reflow. Neither term includes signoff.
    weight=1/(1+exposure*work/full)
    return score*weight,dict(stage=start,score_before_cost=score,work_s_proxy=work,
                             rollback_extra_s_proxy=full,weight=weight,
                             review_only=bool(residual.get('review_only')))
