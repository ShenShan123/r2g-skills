"""Common observed-tuple enumerator; unchanged producer and consumer vetoes.

Both arms receive this adapter. All tuple parameters come from full measured
historical actions; every item is independently checked by the existing native
router, policy, exact-action source gate, geometry screen and task contract.
"""
import copy
import json
from pathlib import Path
import types

from conditional_selector import ConditionalSelector,ReferenceAssessment,digest,action_key,canonical
import t2_agent_memories as M
import t2a_envelope as E
from experiment_paths import relocated
from t2_tehm_execution_policy import (OBSERVED_TRIAL_SOURCE, edits, value, sha,
                                      trial_situation_fields, whole_task_config_witness)
from t2_tehm_geometry_screen import load_geometry
from t2_tehm_effective_state import current_execution
from tehm_v2 import policy as P

VERSION = 'observed-complete-menu-v2'


def tuple_candidates(plan,units,cfg):
    """Enumerate only complete observed tuples for the native rule's knob set."""
    out=[];seen=set();signature=(plan.get('tehm_v2') or {}).get('state',{}).get('signature')
    for original in plan.get('strategies') or []:
        if original.get('source')!='tehm_rule':
            out.append(original);continue
        keys=set(original.get('config_edits') or {})
        options=[copy.deepcopy(original)]
        for u in units:
            lab=u.get('shared_label') or {};raw=u.get('raw_row') or {};delta=edits(raw)
            if (lab.get('signature')!=signature or raw.get('from_stage')!=original.get('rerun_from')
                    or set(delta)!=keys or lab.get('admitted') is not True
                    or any(value(raw.get('config_before',{}).get(k))!=value(cfg.get(k)) for k in keys)):
                continue
            candidate=copy.deepcopy(original);candidate['config_edits']=delta;options.append(candidate)
        # Preserve the native head, then canonical order. Not target outcome order.
        options=options[:1]+sorted(options[1:],key=action_key)
        for c in options:
            key=action_key(c)
            if key in seen:continue
            seen.add(key);c['id']=original['id']+':observed_'+key[:16]
            c['witness_binding']={'version':'observed-complete-menu-v1','candidate_generation_only':True,
                'original_rule_id':original.get('rule_id'),'observed_action_sha256':key,
                'independent_source_gate_required':True,'causal_authority_granted':False}
            out.append(c)
    return out


def observed_plan(*, plan, situation, units, index, cfg, exclude_families,
                  router_applicability, episode, flags):
    """Add independently observed whole actions to the existing TEHM search space."""
    native = plan.get('tehm_v2')
    if not native or plan.get('technical_failures'):
        return plan
    state = {**native.get('state', {}), 'cfg': cfg}
    prior = native.get('decisions', [])
    blocked_ids = {d.get('id') for d in prior if d.get('memory') and
                   (d.get('decision') != 'kept' or d.get('deferred'))}
    available = [c for c in plan.get('strategies', []) if c['id'] not in blocked_ids]
    candidates = tuple_candidates({**plan, 'strategies': available}, units, cfg)
    signature = state.get('signature')
    fields = trial_situation_fields(situation)
    applicability = router_applicability or {}
    if (signature and state.get('failures') == [signature] and state.get('timing_unconstrained') is False
            and applicability.get('negative_vetoes') == []
            and applicability.get('integrity_errors') == []
            and not blocked_ids and all(situation.get(k) is not None for k in fields)):
        known_actions = {action_key(c) for c in candidates if str(c.get('source', '')).startswith('tehm')}
        check = situation['check']
        additional = {}
        for unit in sorted(units, key=lambda u: u['unit_id']):
            lab, raw = unit.get('shared_label') or {}, unit.get('raw_row') or {}
            historical = raw.get('situation') or {}
            if (lab.get('signature') != signature
                    or any(historical.get(k) != situation[k] for k in fields)
                    or raw.get('from_stage') not in ('synth', 'floorplan', 'place', 'cts', 'route')
                    or not whole_task_config_witness(unit)):
                continue
            candidate = {'source': OBSERVED_TRIAL_SOURCE, 'config_edits': edits(raw),
                         'rerun_from': raw['from_stage'], 'recheck': 'route' if check == 'orfs_stage' else check,
                         'auto_apply': True, 'memory_trial': True}
            key = action_key(candidate)
            if key not in known_actions:
                additional.setdefault(key, {**candidate, 'id': OBSERVED_TRIAL_SOURCE + '_' + key[:20]})
        candidates.extend(additional[key] for key in sorted(additional))
    ordered, decisions = P.decide(candidates, state, index, episode, flags, exclude_families)
    return {**plan, 'strategies': ordered,
            'tehm_v2': {**native, 'decisions': decisions + [d for d in prior if d.get('id') in blocked_ids]},
            'menu_generation': VERSION}


class MenuMemory:
    repair_request_limit=2
    def __init__(self,base,variant):
        self.base=base;self.variant=variant;self.forced=None;self.selection=None;self.cached=None
        self.selector=ConditionalSelector(self.event)
        self.original_diagnose=base.diagnose;self.original_choose=base.choose_procedure
        base.diagnose=types.MethodType(lambda b,apply=None:self.diagnose(apply),base)
        def chosen(b,**kwargs):
            if self.forced is not None:
                plan=kwargs['plan'];kwargs['plan']={**plan,'strategies':[
                    c for c in plan.get('strategies',[]) if c['id']==self.forced]}
            return self.original_choose(**kwargs)
        base.choose_procedure=types.MethodType(chosen,base)

    def __getattr__(self,name):return getattr(self.base,name)
    def event(self,kind,data):M.T.event(self.base.H,self.base.project,kind,{'version':'conditional-observed-menu-v1',**data})
    def state_key(self):
        p=self.base.project;pointer=p/'backend/.r2g_signoff_run'
        return digest({'config':(p/'constraints/config.mk').read_text(),'run':pointer.read_text() if pointer.exists() else None,
            'repair_binding':(getattr(self.base,'repair_context',None) or {}).get('proof'),
            'used':self.base.used,'blocked':sorted(self.base.blocked_families),
            'evidence':self.base.evidence()[3]})

    def diagnose(self,apply=None):
        raw=self.original_diagnose()
        if not raw:return raw
        units,index,excluded,refs=self.base.evidence()
        cfgpath=self.base.project/'constraints/config.mk'
        cfg=E.effective_config(cfgpath.read_text())
        log=self.base.project/'reports/fix_log.jsonl'
        rows=[json.loads(s) for s in log.read_text().splitlines()] if log.exists() else []
        flags=json.loads(relocated(self.base.env['R2G_TEHM_V2_POLICY']).read_text())['mechanisms']
        receipt=self.base.inner.last_receipt or {}
        applicability=(receipt.get('decision') or {}).get('applicability')
        plan=observed_plan(plan=raw,situation=self.base.current_situation(),units=units,
                           index=index,cfg=cfg,exclude_families=excluded,router_applicability=applicability,
                           episode=P.episode_rows(rows),flags=flags)
        ordered=plan.get('strategies',[])
        self.last_plan=plan
        self.event('observed_tuple_menu',{'actions':[{'id':c['id'],'edits':c.get('config_edits')} for c in ordered if str(c.get('source','')).startswith('tehm')],
            'evidence_binding':refs,'menu_generation':VERSION,'producer_vetoes_recomputed':True,
            'execution_authority_granted':False})
        if apply is None:return plan
        selected=self.base.local_selection
        matches=[c for c in ordered if c['id']==apply]
        if (len(matches)!=1 or not selected or selected['action']!=matches[0]
                or selected['config_sha256']!=sha(cfgpath) or selected['evidence_binding']!=refs):
            raise M.IntegrityStop('Observed menu action or input changed before apply')
        c=matches[0];updated=dict(cfg)
        for k,v in c['config_edits'].items():
            if v=='<unset>':updated.pop(k,None)
            else:updated[k]=v
        manifest=json.loads(Path(self.base.env['R2G_TASK_MANIFEST']).read_text())
        if not E.check_config(manifest,updated,project=self.base.project,env=self.base.env)['ok']:
            raise M.IntegrityStop('Observed action outside task contract')
        cfgpath.write_text(''.join('export '+k+' = '+str(v)+'\n' for k,v in updated.items()))
        return {'status':'applied','applied':c['id'],'config_edits':c['config_edits'],'rerun_from':c['rerun_from']}

    def eligible_menu(self):
        key=self.state_key()
        if self.cached and self.cached['state']==key:return copy.deepcopy(self.cached['actions'])
        self.forced=None;self.last_plan={};self.base.native_action()
        plan=getattr(self,'last_plan',{});ids=[c['id'] for c in plan.get('strategies',[]) if str(c.get('source','')).startswith('tehm')]
        actions=[];proofs={};seen=set()
        try:
            for cid in ids:
                self.forced=cid;a=self.base.native_action()
                if a is not None and action_key(a) not in seen:
                    seen.add(action_key(a))
                    actions.append(copy.deepcopy(a));proofs[cid]=copy.deepcopy(self.base.last_native_decision)
        finally:self.forced=None
        if self.state_key()!=key:raise M.IntegrityStop('Menu preparation changed task state')
        self.cached={'state':key,'actions':actions,'proofs':proofs}
        self.event('qualified_selection_menu',{'state_key':key,'actions':actions,'proofs':proofs,
            'eligible_distinct_actions':len(actions),'model_requests':0})
        return copy.deepcopy(actions)

    def validate(self,a,state):
        if self.state_key()!=state:return False
        previous=self.forced
        try:
            self.forced=a['id'];current=self.base.native_action()
            return current==a
        finally:self.forced=previous

    def prepare_choice(self,gateway):
        self.selection=None;self.forced=None
        if self.variant!='DECISION' or self.selector.attempted:return
        actions=self.eligible_menu();geometry=load_geometry(self.base.project,self.base.env)
        proof=geometry.pop('proof',None)
        observation={'failure':self.base.current_situation(),'geometry':geometry,
            'geometry_is_estimate_not_acceptance':True,
            'history_sources':{cid:proof.get('source_groups') for cid,proof in (self.cached or {}).get('proofs',{}).items()}}
        facts=(getattr(self.base,'repair_context',None) or {}).get('facts')
        if facts:observation['worst_setup_path']=facts
        self.selection=self.selector.select(actions,None,validate_local=self.validate,
            assess_reference=lambda *args:ReferenceAssessment(),state_key=self.state_key,
            gateway=gateway,prefix=self.base.project/'memory-decision-1',observation=observation)

    def native_action(self):
        if self.selection and self.selection.mode=='LOCAL':
            a=self.selection.action;self.forced=a['id'];current=self.base.native_action()
            if current!=a:raise M.IntegrityStop('Selected menu item no longer eligible')
            return current
        if self.selection and self.selection.mode in ('NO_MEMORY','REFERENCE'):return None
        self.forced=None;return self.base.native_action()

    def agent_context(self,observation,gateway):
        context=self.base.agent_context(observation,gateway)
        if self.selection and self.selection.mode=='NO_MEMORY':
            self.base.guidance_active=False
            self.base.receipt={**self.base.receipt,'selected_ids':[],'context_sha256':__import__('hashlib').sha256(b'').hexdigest(),
                'context_bytes':0,'mode':'no_experience','decision_selector':'conditional-observed-menu-v1'}
            return ''
        return context
