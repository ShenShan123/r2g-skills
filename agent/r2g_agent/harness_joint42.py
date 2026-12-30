"""Quarantined continuation of a DRC-clean, timing-unsafe intermediate.

Independent archives remain protected. Never use a degraded parent as the
reference for final acceptance or as a delivery fallback.
"""
from __future__ import annotations

from . import harness_pipeline33 as native, harness_mechanism42 as planner, rsi_evidence as ev


def propose(original, intermediate, *, remaining_s, macro_count):
    verdict = native.decide(original,original,intermediate)
    a,b=original['metrics'],intermediate['metrics']
    if (type(macro_count) is not int or macro_count!=0 or b['drc_violations'] or b['hold_tns']
            or b['lvs']!='clean' or a['lvs']!='clean' or not a['drc_violations']
            or a['hold_tns'] or a['setup_tns']>=0 or b['setup_tns']>=0
            or a['time_unit']!='ps' or b['time_unit']!='ps'
            or not verdict['risks'] or set(verdict['risks'])-{
                'setup_tns','setup_wns','setup_violating_endpoints'}):
        return None
    stage=planner.stage(intermediate,remaining_s=remaining_s)
    if stage['action'] is None:
        return None
    action='speed' if stage['action']=='speed' else 'light'
    return dict(action=action, trigger=verdict['risks'], bound=ev.digest([original,intermediate]),
                rollback=original['run'], limit_s=min(490,remaining_s), promotion_authorized=False)


def trial(worker,jid,name,path,original,intermediate,*,remaining_s,macro_count):
    native.site()
    native.check_environment()
    rule = propose(original,intermediate,remaining_s=remaining_s,macro_count=macro_count)
    ev.check(rule and native.observe(path)==intermediate,'no eligible signed intermediate')
    out={'proposal':rule,'selected':original['run'],'promotion_authorized':False}
    with native.reversible(path):
        decision=worker._branch(jid,name,path,original,intermediate,original,
                                rule['action'],out,limit=rule['limit_s'])
        out['decision']=decision
        if decision['accepted']:
            candidate=native.observe(path)
            ev.check(candidate==out['candidate'] and candidate['run']!=intermediate['run']
                     and native.decide(original,original,candidate)==decision,'unverified joint result')
            out['selected']=candidate['run']
    ev.check(native.observe(path)==intermediate,'experiment did not restore intermediate')
    return out
