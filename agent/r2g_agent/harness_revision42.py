"""Withdraw unsafe shortcuts; recover a compatible, previously untried joint action."""
from __future__ import annotations
from . import (harness_audit42 as audit, harness_joint42 as joint, harness_mechanism42 as planner,
               harness_pipeline33 as native, harness_joint as protections, rsi_evidence as ev)


def learn(pairs, *, enrollment, expected):
    ev.check(ev.digest(enrollment)==expected and set(pairs)<=set(enrollment) and
             len(set(enrollment.values()))==len(enrollment),'held-out or duplicated family')
    rejected=[]; protected=[]; costs=[]
    for case,(b,e) in sorted(pairs.items()):
        ev.check(enrollment[case]==b['family'], 'wrong family')
        check=audit.compare(b,e,version=planner.VERSION)
        if check['loss'] or check['risks']:
            rejected.append(check['receipt'])
            protected.append(b['record'].get('refinement') or b['record']['action'])
        if check['identical'] and e['seconds']>b['seconds'] and e['cpu']>b['cpu']:
            costs.append(check['receipt'])
    content=dict(parent=planner.VERSION,panel=expected,removed_primary=bool(rejected),
                 speed_only_on_miss=bool(rejected),preserve=sorted(set(v for v in protected if v)),
                 veto_evidence=rejected, additional_order_tests='shadow_only' if len(costs)>=2 else 'undecided',
                 costs=costs,production_authorized=False,skip_authorized=False)
    return dict(content,version=ev.digest(content))


def recovery(initial,intermediate,failed,*,expected,remaining_s,macro_count):
    """Use a verified failure only for the exact same intermediate, never for release."""
    ev.check(ev.digest(failed)==expected and failed['status']=='evaluated'
             and failed['received']['raw']==initial and failed['received']['parent']==intermediate,
             'mismatched failure record')
    arm=failed['arm']
    previous=joint.propose(initial,intermediate,remaining_s=490,macro_count=macro_count)
    ev.check(previous and previous==arm['proposal'] and previous['action']=='speed'
             and arm['selected']==initial['run'] and arm['decision'].get('screened')
             and not arm['decision']['accepted'] and arm['timing_screen']['skipped_signoff']
             and 'setup_tns' in protections.timing_risks(initial['metrics'],arm['timing_screen']['observed'])
             and arm['timing_screen']['observed']['setup_tns']<intermediate['metrics']['setup_tns']
             and ev.number(remaining_s) and remaining_s>=270,'no evidenced need for an alternative')
    return dict(previous,action='light',prior=expected,limit_s=min(remaining_s,490),
                requires='upper_metal_repair',reason='remapping_regressed_setup')


def trial(worker,jid,name,path,original,intermediate,*,remaining_s,macro_count,failed,expected):
    native.site()
    native.check_environment()
    rule=recovery(original,intermediate,failed,expected=expected,remaining_s=remaining_s,macro_count=macro_count)
    ev.check(native.observe(path)==intermediate and
             'asap7_tech_um_skip.lef' in (path/'constraints/config.mk').read_text(),
             'wrong physical state')
    out={'proposal':rule,'selected':original['run'],'promotion_authorized':False}
    with native.reversible(path):
        decision=worker._branch(jid,name,path,original,intermediate,original,'light',out,limit=rule['limit_s'])
        out['decision']=decision
        if decision['accepted']:
            candidate=native.observe(path)
            ev.check(candidate==out['candidate'] and candidate['run']!=intermediate['run']
                     and native.decide(original,original,candidate)==decision,'bad recovery')
            out['selected']=candidate['run']
    ev.check(native.observe(path)==intermediate,'recovery failed to restore the parent')
    return out


def request_extra(receipt, *, incumbent=None):
    """Only on a complete, unsuccessful standard setup sweep with clean estimated hold."""
    measured=receipt['trials']
    if (incumbent is not None or receipt.get('denied') or not measured or
            any(t['rc']!=0 for t in measured.values()) or
            receipt['plan']['reason']!='no_safe_estimated_gain' or receipt['plan']['selection'] is not None):
        return False
    before=measured['light']['before']
    return bool(before['hold_tns']==0 and before['hold_wns']>=0 and before['setup_tns']<0)


def allow_fallback(project, parent, receipt, *, incumbent):
    """Give the existing residual route priority before any new probe."""
    from . import harness_closure37 as residual
    if not request_extra(receipt, incumbent=incumbent):
        return False
    return residual.select(project, parent, receipt, {}) is None


def tie_break(plan):
    """Prefer a measured single action to a tied combination. Never change an unequal result."""
    p=planner.PREFIX
    scores=plan.get('eligible',{})
    winner=plan['selection']
    if winner not in (p+'AB',p+'BA'):
        return plan
    for simpler in (p+'A',p+'B'):
        if simpler in scores and scores[simpler]==scores[winner]:
            return dict(plan,selection=simpler,reason='equal_gain_single_action')
    return plan


def verify(revision, expected):
    ev.check(ev.digest({k:v for k,v in revision.items() if k!='version'})==revision['version']==expected and
             revision['parent']==planner.VERSION and revision['speed_only_on_miss'] and
             revision['additional_order_tests']=='shadow_only' and
             revision['veto_evidence'] and not revision['production_authorized']
             and not revision['skip_authorized'],'revision not bound to counterexamples')
    return expected


class RecoveryPipeline(native.MechanismPipeline):
    """Authenticated research replay only. Never removes or replaces a R37 decision."""
    cross42 = 'fallback'

    def __init__(self, store, *, revision, expected):
        self.worker_policy='rsi-recovery-42-'+verify(revision,expected)
        super().__init__(store)

    def _choose_stage42(self, parent, remaining, record):
        return 'probe'
