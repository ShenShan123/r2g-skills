"""Order optional experiments by local evidence. No model calls or execution authority."""
from math import isfinite
from engineer_options import priority
from t2_tehm_agent_memory import digest


def _number(value):
    return value if type(value) in (int,float) and isfinite(value) and value>0 else 0.


def factors(option, context):
    """Heuristic opportunity and risk proxies. No prediction of achieved slack."""
    edit=option['proposed_operation']['arguments']['set']
    binding=option.get('_binding',{})
    trade=binding.get('tradeoff',{})
    facts=context.get('facts',{})
    logic=_number(facts.get('logic_ns'))
    sums=min(_number(facts.get('fa_sum_ns')),logic)
    gap=_number(context.get('deficit_ns'))
    direct=_number(trade.get('wns_gain'))
    budget=trade.get('placement_budget')
    risk=_number(trade.get('cut_fraction'))
    share=sums/logic if logic else 0.
    mapped=edit.get('ADDER_MAP_FILE')==''
    # A different synthesis may remove a structural source of area excess.
    # The rejected mapping gives sensitivity evidence only for its own change.
    residual=binding.get('residual')
    if residual:
        # Measured timing leverage, discounted for exposure to late regression.
        # Never impute the new combination's effect from its rejected parent.
        fit=min(1.,_number(residual.get('gain_ns'))/gap) if gap else 0.
        pressure=sum(residual.get('violations',{}).values())
        risk=pressure/(1+pressure) if pressure else min(1.,_number(residual.get('excess_fraction')))
        # Soft rank only. A stalled extrapolation is still an agent option.
        coverage=residual.get('coverage',1.)
        relevance=(1.+min(1.,_number(coverage)))/2
        kind=residual['goal']
    elif (option.get('id')=='booth_mul' and edit=={'R2G_USE_BOOTH':'1'}
            and binding.get('product_hint') and binding['product_hint']==context.get('product_hint')
            and binding['product_hint'] in facts.get('booth_shapes_preopt',[])):
        fit=min(1.,logic/gap) if gap else 0.
        relevance=logic/(logic+gap) if logic else 0.
        kind='product_path_hypothesis'
    elif edit.get('R2G_FA_MODE')=='full':
        # A count of mapped half adders cannot establish critical-path benefit.
        return dict(target='unproven_structure',fit=0.,relevance=0.,risk=risk,score=0.,changes=len(edit))
    elif (option.get('id')=='pin_spacing' and edit=={'R2G_PIN_AVOID':'1'}
            and binding.get('pin_conflict') and binding['pin_conflict']==context.get('pin_conflict')):
        fit=relevance=1.
        kind='pin_spacing'
    elif option.get('id')=='remap_defer_resize':
        # This coupled hypothesis requires observed pressure and adder delay.
        fit=min(1.,sums/gap) if gap else 0.
        relevance=min(1.,_number(binding.get('pressure',{}).get('dominance')))
        kind='coupled_probe'
    elif ('GPL_KEEP_OVERFLOW' in edit or 'GPL_TIMING_DRIVEN' in edit) and not binding.get('preserve'):
        fit=_number((budget or {}).get('coverage'))
        if fit>1:
            fit=0.
        relevance=min(1.,direct/gap) if gap else min(1.,_number(option.get('_rank',{}).get('local_gain')))
        joint=binding.get('joint',{})
        # Breaking timing-driven placement adds risk when routing also needs
        # to be preserved. Defer resize retention while keeping timing weights.
        if joint and edit.get('GPL_TIMING_DRIVEN')=='0':
            risk=max(risk,share)
        kind='resize'
    elif (option.get('id')=='remap_booth' and mapped and edit.get('R2G_USE_BOOTH')=='1'
            and binding.get('operand_source') and facts.get('booth_shapes_preopt')
            and direct and _number(trade.get('stdcell_excess'))):
        # Score only the measured parent timing opportunity. No credit for
        # assumed Booth improvement, no presumption that a product is critical.
        fit=min(1.,sums/gap) if gap else 0.
        relevance=min(1.,direct/gap) if gap else 0.
        kind='arithmetic_area'
    elif 'R2G_FA_MODE' in edit or 'SWAP_ARITH_OPERATORS' in edit:
        fit=min(1.,sums/gap) if gap else share
        relevance=min(1.,direct/gap) if mapped and gap and direct else share
        kind='sum_path'
    elif option.get('pack') and 'SETUP_SLACK_MARGIN' in edit:
        fit=min(1.,_number(float(edit['SETUP_SLACK_MARGIN']))/gap) if gap else 0.
        relevance=1.-share
        kind='cts'
    elif 'ENABLE_PLACE_REPAIR_TIMING' in edit:
        fit=min(1.,_number(-(facts.get('dp_wns_ns') or 0))/gap) if gap else 0.
        relevance=1.-share
        kind='placement'
    elif 'ABC_CLOCK_PERIOD_IN_PS' in edit:
        fit=min(1.,(logic-sums)/gap) if gap else 0.
        relevance=1.-share
        kind='other_logic'
    else:
        # An operand inventory gives no proof of a critical path through it.
        fit=0.
        relevance=0.
        kind='unlocalized'
    score=fit*relevance*(1.-min(1.,risk))
    # Area evidence travels only with the proposal that keeps this mapping.
    detail={}
    if residual and 'lever' in residual:
        measured=residual.get('response') or {}
        if measured.get('weight'):
            score*=measured['weight']
        detail.update(lever=residual['lever'],coverage=residual.get('coverage'),
                      observed_response=residual.get('response'),review_only=residual.get('review_only',False))
    if kind=='resize':
        # A residual timing deficit can still yield retained progress. An
        # area violation cannot. Compare support to the uncovered fraction
        # only for the same mapped netlist. No veto on a public edit.
        shortfall=1.-fit
        detail={'area':budget,'support':score,'uncovered':shortfall,
                'utility':score-shortfall}
        score=max(0.,detail['utility'])
    # Friction affects display order only. Never infer a physical failure.
    if score>0 and option.get('_effective_rank'):
        from effective_actions import continuation_value
        value=continuation_value(option,context)
        # Discount uncertainty and avoid giving a zero-score action authority.
        if value:
            detail.update(continuation_value=value,score_before_continuation=score)
            score+=score*(1-score)*value
        headroom=option.get('_residual_headroom')
        if headroom is not None and kind in ('placement','other_logic'):
            # Prefer a narrower placement intervention over resynthesis when
            # there is little area slack and the setup deficit is seen at DP.
            remaining=_number(context.get('deficit_ns'))
            dp=_number(-(facts.get('dp_wns_ns') or 0))
            if remaining and dp and kind=='other_logic':
                cost=min(1.,dp/remaining)/(1.+headroom)
                detail.update(restart_pressure=cost)
                score/=1+cost
    if option.get('pack'):
        # Exploratory combinations carry extra uncertainty. No efficacy inferred.
        if 'TNS_END_PERCENT' in edit and (not residual or residual.get('lever')!='placement'):
            score/=1+1/len(edit)
        if kind=='other_logic' and not trade and gap:
            # Scale exposure by requested mapping change relative to the measured gap.
            # This is a search heuristic, never evidence of a WNS improvement.
            step=max(0.,(_number(facts.get('abc_target_ps'))-float(edit['ABC_CLOCK_PERIOD_IN_PS']))/1000)
            score*=min(1.,step/gap)
    penalty=option.get('mixed_area_risk',{}).get('soft_penalty',0.)
    if penalty:
        detail.update(mixed_area_penalty=penalty)
        score/=1+penalty
    cost=option.get('_preflight_count',0)
    if cost:
        detail.update(preflight_count=cost,score_before_friction=score)
        score/=1+cost
    return {**detail,'target':kind,'fit':fit,'relevance':relevance,'risk':risk,
            'score':score,'changes':len(edit)}


def rank(options,context):
    """Score first, break ties by restart cost, edit count and stable identity."""
    def order(row):
        o,s=row
        return (-s['score'],o['proposed_operation']['arguments']['rerun_from']=='synth',
                s['changes'],bool(o.get('test_only')),o['id'],digest(o))
    return sorted(((o,factors(o,context or {})) for o in options),key=order)


def choose(options,selected,context):
    pool=list(options)
    if selected and selected.get('_binding',{}).get('tradeoff') and selected not in pool:
        pool.append(selected)
    ranked=rank(pool,context)
    if not ranked:
        return (selected if selected and priority(selected)>0 else None),[]
    best,details=ranked[0]
    # An existing unrelated evidence-backed reference keeps its own score.
    if selected and selected not in pool and priority(selected)>0 and priority(selected)>=details['score']:
        best=selected
    elif details['score']<=0:
        best=None
    return best,[dict(id=o['id'],**s) for o,s in ranked]


def describe(option):
    """A single small contrast with the attempted edit, no history dump."""
    binding=option.get('_binding',{})
    trial=binding.get('tradeoff')
    if not trial:
        return option
    edit=option['proposed_operation']['arguments']['set']
    if 'GPL_KEEP_OVERFLOW' in edit:
        change='Keep remap and timing weights. Defer GPL resize retention.'
    elif 'GPL_TIMING_DRIVEN' in edit:
        change='Keep remap. Disable timing-driven GPL to test resize growth.'
    elif 'SWAP_ARITH_OPERATORS' in edit:
        change='Keep map off. NEW hierarchical arithmetic swaps and GIA mapping. Check swaps and equivalence.'
    elif 'R2G_FA_MODE' in edit:
        change='Keep platform map. Extract only half adders instead of disabling all adder mapping.'
    else:
        change=('Keep platform map. Test Booth alone on a product matching the path endpoints.'
                if binding.get('product_hint') else
                'Keep platform map. Test Booth on variable multipliers. Criticality unknown.')
    joint=binding.get('joint')
    drc='' if not joint else f" DRC {sum(joint['drc_before'].values())} to {sum(joint['drc_after'].values())}."
    note=(f"Rolled back remap improved WNS by {trial['wns_gain']:.3f} ns.{drc} "
          f"Stdcell excess {trial['stdcell_excess']:.2f} um2.")
    if 'GPL_KEEP_OVERFLOW' in edit or 'GPL_TIMING_DRIVEN' in edit:
        budget=trial.get('placement_budget')
        if budget:
            note+=(f" GPL opportunity ~{budget['gross']:.0f}, later growth "
                   f"{budget['downstream_growth']:.0f} um2. Recheck final area.")
    if set(binding.get('limits',[])) & {'core','die'}:
        note+=' Geometry also exceeded limits.'
    profile=trial.get('growth')
    if profile:
        note+=f" Growth signal {profile['stage']}. First excess {profile['first_excess']}."
    return dict(option,current_match=note,difference=change)
