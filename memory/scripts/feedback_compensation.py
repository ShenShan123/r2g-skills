"""One isolated SS setup repair after a rejected electrical repair.

The host verifies provenance, retains the old database, supplies already authorized
candidates and rechecks execution permission immediately before dispatch. The
host also enforces single use. These pure functions grant no execution authority.

The scratch risk limit is a development heuristic. Permit at most 5% growth
in EACH open SS setup deficit (worst slack magnitude, TNS magnitude, endpoints)
relative to the retained layout. Thus a falling total cannot mask a larger
worst-path loss. The trial must have removed a slew or cap violation family and
improved overall severity. No tolerance applies at settlement.
"""
import feedback_planner as planner

MAX_GROWTH = .05
FLAGS = dict(execution_authority=False, write_back=False, strict='UNKNOWN')
INVALID = (KeyError, ValueError, AttributeError, TypeError, ArithmeticError)


def _decline(reason):
    return dict(eligible=False, reason=reason, action=None, **FLAGS)


def _state(row):
    planner.check(row.get('strict','UNKNOWN') == 'UNKNOWN' and all(row.get(k,False) is False
                  for k in ('write_back','paper_data','automatic_execution','formal_launch_allowed')),
                  'not a scratch observation')
    planner.check(all(isinstance(row[k],str) and row[k] for k in ('binding','odb_sha256')),
                  'unbound observation')
    state = planner.read_state(row)
    planner.check(state['area_ok'], 'area out of scope')
    return state


def _setup(action):
    return (type(action) is dict and set(action)=={'op','margin'} and action['op']=='setup'
            and type(action['margin']) is int and action['margin'] in (0,200))


def _slew(action):
    return (type(action) is dict and set(action)=={'op','slew','cap'} and action['op']=='slew'
            and type(action['slew']) is int and action['slew'] in (10,20,40)
            and type(action['cap']) is int and action['cap'] in (0,10,20,40))


def assess(origin, retained, trial, *, remaining, headroom, candidates):
    """Offer at most one follow-up. Headroom is a fraction of retained cell area."""
    if type(remaining) is not int or remaining < 1:
        return _decline('no_remaining_step')
    if type(headroom) not in (float,int) or not 0 < headroom < 1e20:
        return _decline('no_area_headroom')
    if not isinstance(candidates,(list,tuple)):
        return _decline('missing_menu')
    compatible = [x for x in candidates if _setup(x)]
    if not compatible:
        return _decline('no_authorized_setup')
    try:
        start, pre, mid = map(_state,(origin,retained,trial))
        move = planner.transition(origin,retained,trial)
        if not _slew(trial['action']) or mid['layout'] in (start['layout'],pre['layout']):
            return _decline('not_an_isolated_electrical_edit')
        if move['keep'] or move['new'] or move['worsened'] != ['SS.setup']:
            return _decline('not_an_isolated_setup_regression')
        if move['benefit'] <= 0 or not {'SS.slew','SS.cap'}.intersection(move['cleared']):
            return _decline('insufficient_electrical_benefit')
        if mid['area'] - pre['area'] >= pre['area'] * headroom:
            return _decline('no_followup_headroom')
        before, after = (v['deficits']['SS.setup'] for v in (pre,mid))
        if any(y > x*(1+MAX_GROWTH) for x,y in zip(before,after)):
            return _decline('excessive_setup_loss')
        action = min(compatible,key=lambda a:a['margin']).copy()
        # Detect changed observations or offer parameters between the two
        # calls. This consistency check does not authenticate the caller.
        binding = planner.digest([origin,retained,trial,action,remaining,headroom])
        return dict(eligible=True, reason='bounded_setup_regression', action=action,
                    remaining=remaining, headroom=headroom, binding=binding,
                    cleared=move['cleared'], temporary=move['worsened'], **FLAGS)
    except INVALID:
        return _decline('invalid_evidence')


def _rollback(reason):
    return dict(keep=False, reason=reason, measurement=None, **FLAGS)


def settle(origin, retained, trial, follow, assessment):
    """Check both real edges. Compare the final state directly to the retained one.

    Each setup deficit must return to or below its pre-trial magnitude. Original
    violations can remain if the repaired electrical checks stay clear and the
    combined move improves the fixed-denominator severity without other losses.
    """
    try:
        if assessment['eligible'] is not True:
            return _rollback('not_offered')
        offer = assess(origin,retained,trial,remaining=assessment['remaining'],
                       headroom=assessment['headroom'], candidates=[assessment['action']])
        if not offer['eligible'] or planner.digest(offer) != planner.digest(assessment):
            return _rollback('changed_assessment')
        if not _setup(follow['action']) or follow['action'] != offer['action']:
            return _rollback('wrong_followup')
        start, pre, mid, post = map(_state,(origin,retained,trial,follow))
        # Validate the actual trial -> follow edge. Do not fabricate a direct
        # retained -> follow parent hash or alter either raw measurement.
        edge = planner.transition(origin,trial,follow)
        if post['layout'] in (start['layout'], pre['layout'], mid['layout']):
            return _rollback('reused_layout')
        if post['area'] - pre['area'] > pre['area'] * offer['headroom']:
            return _rollback('area_limit')
        a,b = pre['deficits'],post['deficits']
        new = sorted(b.keys() - a.keys())
        losses = sorted(k for k in a.keys() & b.keys() if any(y>x for x,y in zip(a[k],b[k])))
        before = planner.residual(start,pre)
        after = planner.residual(start,post)
        gain = before['severity'] - after['severity']
        # A temporary improvement on another open deficit may be smaller
        # after compensation. Only the retained parent sets the loss bound.
        if edge['new'] or new:
            reason = 'new_or_reopened_fault'
        elif losses:
            reason = 'incomplete_compensation'
        elif gain <= 1e-9:
            reason = 'no_verified_improvement'
        else:
            reason = 'compensated'
        keep = reason == 'compensated'
        measurement = dict(outcome=('partial' if b else 'clear') if keep else 'regression',
                           keep=keep, cleared=sorted(a.keys()-b.keys()), new=new,
                           worsened=losses, benefit=round(gain,9), attempted=after,
                           current=after if keep else before, compensation=[],
                           area_delta=post['area']-pre['area'])
        return dict(keep=keep, reason=reason, measurement=measurement, **FLAGS)
    except INVALID:
        return _rollback('invalid_evidence')
