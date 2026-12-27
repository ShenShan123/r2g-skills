"""DEV evidence from a completed edit. A recommendation never confers authority.

A fact describes one physically bound action in one failure context. The
collector authenticates its sources. Held-out groups never vote on their own
ranking. Even an exact cross-design match cannot authorize a production edit.
"""
from collections import defaultdict
from dataclasses import asdict, dataclass
from math import isfinite
from statistics import median
import re

from asap7_threeway import valid_action, public_choice
from asap7_slew_trial import assess_verified, propose, allowed_margins


def require(condition):
    if not condition:
        raise ValueError("Incomplete action evidence")


def digest(x):
    return isinstance(x, str) and re.fullmatch('[0-9a-f]{64}', x)


@dataclass(frozen=True)
class Effect:
    group: str
    scope: str
    state: str
    proof: str
    corner: str
    slew: int
    cap: int
    result: str
    gain: float
    area_growth: float
    hold_loss_ps: float
    setup_loss_ps: float

    def __post_init__(self):
        require(isinstance(self.group, str) and self.group.strip()
                and all(digest(k) for k in (self.state, self.scope, self.proof)))
        require(self.corner in ('SS','FF') and type(self.slew) is int and self.slew > 0
                and type(self.cap) is int and self.cap >= 0)
        require(all(type(x) in (int, float) and isfinite(x) and x >= 0 for x in
                    (self.gain, self.area_growth, self.hold_loss_ps, self.setup_loss_ps)))
        require(self.result in ('no_progress', 'adverse', 'partial', 'clear')
                and ((self.gain == 1 and self.result == 'clear')
                     or (0 < self.gain < 1 and self.result == 'partial')
                     or (self.gain == 0 and self.result in ('no_progress','adverse'))))

    def key(self):
        return self.corner, self.slew, self.cap

    def evidence(self):
        return dict(**asdict(self), authority='stage_trial_only', admitted_positive=False,
                    formal_launch_allowed=False, strict='UNKNOWN')


def transition(reference, trial, *, same_inputs, area_ok, routed_grt):
    """New observations invalidate the old candidate list, even for a partial gain."""
    if same_inputs is not True or type(area_ok) is not bool or not digest(routed_grt):
        return 'hold_for_evidence'
    decision = assess_verified(reference, trial, controls_matched=True)
    reason = decision['reason']
    if reason in ('incomplete_extraction_or_coverage', 'interface_or_path_groups_changed',
                  'unmatched_control'):
        return 'hold_for_evidence'
    if area_ok is not True:
        return 'restore_and_replan'
    if reason == 'extracted_clear':
        return 'stop_slew_only'
    if reason == 'extracted_partial':
        # Keep the parent GRT and its verification together. The next proposal
        # must be derived from the retained implementation's own new probe.
        return 'keep_and_reprobe'
    return 'restore_and_replan'


def measured_effect(group, scope, state, proof, action, reference, trial, *, same_inputs,
                    area_ok, routed_grt):
    next_step = transition(reference, trial, same_inputs=same_inputs, area_ok=area_ok,
                           routed_grt=routed_grt)
    if next_step == 'hold_for_evidence':
        return None
    before, after = reference['metrics'], trial['metrics']
    if before['SS']['slew'] <= 0:
        return None
    gain = 1 - after['SS']['slew']/before['SS']['slew']
    verdict = {'stop_slew_only':'clear', 'keep_and_reprobe':'partial'}.get(next_step)
    if not verdict:
        verdict = ('adverse' if not area_ok or gain < 0 or trial['routing']['router_errors']
                   or after['FF']['slew'] else 'no_progress')
        gain = 0.
    def loss(k):
        return max(0.,*(before[c][k]-after[c][k] for c in ('SS','FF')))
    growth = trial['routing']['rounded_area_um2']/reference['routing']['rounded_area_um2']-1
    return Effect(group, scope, state, proof, 'SS', action['slew'], action['cap'], verdict,
                  gain, max(0.,growth), loss('hold_ps'), loss('setup_ps'))


def plan(ctx, *, group, scope, effects, session, area_headroom, current='bound'):
    """A current-state gate followed by ranking. All decisions are advisory."""
    def choice(step, **rest):
        return dict(step=step, automatic_execution=False, write_back=False, **rest)
    if current != 'bound':
        return choice('reprobe_before_reuse')
    if not group or not digest(scope) or type(area_headroom) not in (int,float) or not (
            0 <= area_headroom < 1e9):
        return choice('hold_for_evidence')
    binding = ctx['binding']
    ref = ctx['reference']
    if assess_verified(ref, ref, controls_matched=True)['reason']!='benefit_did_not_survive_routing':
        return choice('review_other_checks')
    if ref['metrics']['SS']['slew']==0:
        return choice('stop_slew_only')
    manifest = ctx['manifest']
    pre = propose(manifest,ctx['probe'],ctx['baseline'],scratch=True,live_corner='SS',
                  binding=binding)
    if pre['next_step'] != 'scratch_trial':
        return choice('reprobe_before_reuse', reason=pre['reason'])
    state = binding['input_sha256']
    past = [e for e in session if (e.state,e.scope,e.group)==(state,scope,group)]
    if any(e.result in ('partial','clear') for e in past):
        return choice('reprobe_before_reuse')
    tried = {e.key() for e in past}
    peer = defaultdict(lambda: defaultdict(list))
    seen = {}
    for e in effects:
        if e.group == group or e.scope!=scope or e.state==state:
            continue
        if e.proof in seen:
            require(seen[e.proof]==e)
            continue
        seen[e.proof]=e
        peer[e.key()][e.group].append(e)
    public = public_choice(manifest,ctx['public'])
    actions = [valid_action(manifest,m,0) for m in allowed_margins(manifest)] + [public]
    for corner,slew,cap in sorted(peer):
        if corner == 'SS':
            try:
                item = valid_action(manifest,slew,cap)
            except ValueError:
                continue
            if item not in actions:
                actions.append(item)
    candidates = []
    for a in actions:
        k = 'SS', a['slew'], a['cap']
        if k in tried:
            continue
        groups = peer[k]
        # Give each independent group one conservative vote. No inferences
        # from unknown trials, a different corner or only partial measurements.
        gains = [min(e.gain for e in v) for v in groups.values()]
        risk = [e for v in groups.values() for e in v]
        def loss_overflow(attr, slack):
            peak = max((getattr(e,attr) for e in risk), default=0.)
            return max(0.,peak-slack)/max(1e-9,peak)
        def slack(k):
            return min(m[k] for m in ref['metrics'].values())
        overshoot = (loss_overflow('area_growth',area_headroom)
                     +loss_overflow('hold_loss_ps',slack('hold_ps'))
                     +loss_overflow('setup_loss_ps',slack('setup_ps')))
        similar = sum(e.result=='adverse' and e.corner=='SS' and
                      k[1]>=e.slew and k[2]>=e.cap for e in past)
        support = sum(g>0 for g in gains)
        score = (median(gains) if support>=2 else 0.) - overshoot - similar
        candidates.append(dict(action=a,support=sorted(groups),evidence_score=score,
                               independent_gains=support,overflow_risk=overshoot,similar_regressions=similar))
    candidates.sort(key=lambda r:(-r['evidence_score'],sum(r['action'].values()),r['action']['cap']))
    common = dict(candidates=candidates, skipped=[list(k) for k in sorted(tried)],
                  state=state, changed_view=any(e.corner!='SS' for e in past))
    if (not candidates or candidates[0]['evidence_score'] <= 0
            or candidates[0]['overflow_risk'] > 0):
        return choice('agent_or_new_diagnosis', **common)
    return choice('suggest_stage_trial',suggest=candidates[0]['action'], **common)
