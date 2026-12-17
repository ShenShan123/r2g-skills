"""Opt-in benefit-protecting ordering, with no execution or provider authority.

Native callers must validate every action before constructing this input. Source
counts, step clears and similarity are not expected whole-task repair gain.
Unknown metrics are retained as unknown. No scalar utility weights are invented.
"""
from dataclasses import dataclass,field
import math
from typing import Mapping,Optional,Tuple

VERSION='benefit-protected-routing-v1'


@dataclass(frozen=True)
class Metric:
    low:float
    high:float
    unit:str
    comparison_scope:str
    evidence_refs:Tuple[str,...]
    verified:bool=False
    evidence_level:str='UNKNOWN'

    def known(self):
        return (self.verified is True and self.evidence_level=='whole_task'
            and bool(self.evidence_refs) and bool(self.comparison_scope) and bool(self.unit)
            and all(isinstance(v,(int,float)) and not isinstance(v,bool) and math.isfinite(v)
                    for v in (self.low,self.high)) and self.low<=self.high)


@dataclass(frozen=True)
class Profile:
    action_id:str
    qualified:object
    # An observed full-task contrast supplied by the original evidence reader;
    # not model confidence or a calibrated target success probability.
    gain:Optional[Metric]=None
    costs:Mapping[str,Metric]=field(default_factory=dict)
    action_family:str='UNKNOWN'
    cheap_score:Optional[float]=None


@dataclass(frozen=True)
class State:
    known_failure_types:Tuple[str,...]=()
    recent_failed_attempts:int=0
    # Explicitly observed interacting constraints, never inferred from RTL size.
    interacting_constraints:bool=False
    design_cells:Optional[int]=None


@dataclass(frozen=True)
class Route:
    mode:str  # LOCAL, DECISION, BASE
    ordered_ids:Tuple[str,...]
    frontier_ids:Tuple[str,...]
    protected_ids:Tuple[str,...]
    reason:str
    selected_id:Optional[str]=None
    unknown_gain_ids:Tuple[str,...]=()
    provisional:bool=False


def comparable(a,b):
    return (a is not None and b is not None and a.known() and b.known()
            and a.unit==b.unit and a.comparison_scope==b.comparison_scope)


def dominates(a,b,cost_objectives):
    """Conservative interval dominance; partial/unknown data cannot dominate."""
    if not comparable(a.gain,b.gain) or a.gain.low<b.gain.high:return False
    strict=a.gain.low>b.gain.high
    for key in cost_objectives:
        x,y=a.costs.get(key),b.costs.get(key)
        if not comparable(x,y) or x.high>y.low:return False
        strict=strict or x.high<y.low
    return strict


def _cheap_key(p):
    known=(isinstance(p.cheap_score,(int,float)) and not isinstance(p.cheap_score,bool)
           and math.isfinite(p.cheap_score))
    return (not known,-p.cheap_score if known else 0.,p.action_id)


def route(profiles,state,*,online_remaining=3,selector_spent=False,
          cost_objectives=('online_tokens','flows','wall_s','area_growth')):
    if (isinstance(online_remaining,bool) or not isinstance(online_remaining,int)
            or online_remaining<0 or online_remaining>3):raise ValueError('Invalid online allowance')
    items=[p for p in profiles if p.qualified is True]
    if len({p.action_id for p in profiles})!=len(profiles):raise ValueError('Duplicate action id')
    ordered=tuple(p.action_id for p in sorted(items,key=_cheap_key))
    unknown=tuple(p.action_id for p in items if p.gain is None or not p.gain.known())
    frontier=tuple(p.action_id for p in items if not any(
        dominates(other,p,cost_objectives) for other in items if other.action_id!=p.action_id))
    # Every non-dominated alternative remains protected. No menu is truncated.
    protected=tuple(p for p in frontier if p!=next(iter(ordered),None))
    def result(mode,reason,selected=None,provisional=False):
        return Route(mode,ordered,frontier,protected,reason,selected,unknown,provisional)
    if not items:return result('BASE','no_qualified_memory_use_ordinary_solver')
    if selector_spent:return result('BASE','selector_already_spent_keep_remaining_calls')
    hard=(len(set(state.known_failure_types))>1 or state.recent_failed_attempts>0
          or state.interacting_constraints)
    families={p.action_family for p in items}
    cross_family=len(families)>1 or (len(items)>1 and 'UNKNOWN' in families)
    if hard:reason='measured_state_difficulty'
    elif cross_family:reason='different_or_unknown_action_families'
    elif len(items)==1:return result('LOCAL','single_unambiguous_qualified_action',ordered[0])
    else:
        winners=[p for p in items if all(other.action_id==p.action_id or
            dominates(p,other,cost_objectives) for other in items)]
        if len(winners)==1:return result('LOCAL','comparable_full_task_gain_and_cost_dominate',winners[0].action_id)
        any_gain=any(p.gain is not None and p.gain.known() for p in items)
        any_cost=any(m.known() for p in items for m in p.costs.values())
        if any_gain or any_cost:
            reason='gain_cost_tradeoff_or_incomplete_comparability'
        else:
            scores=[p.cheap_score for p in items]
            finite=all(isinstance(x,(int,float)) and not isinstance(x,bool) and math.isfinite(x) for x in scores)
            if finite and len(set(scores))==len(scores):
                # This is an inexpensive provisional trial, NOT a proof of
                # optimal gain. Unknown alternatives remain in frontier/menu.
                return result('LOCAL','homogeneous_simple_state_provisional_cheap_order',ordered[0],True)
            reason='cheap_estimate_tied_or_unknown'
    if online_remaining<2:return result('BASE','reserve_last_online_call_for_solver')
    return result('DECISION',reason)
