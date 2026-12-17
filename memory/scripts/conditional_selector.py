"""Isolated experimental entry gate; never grants native execution authority.

Callers supply the ORIGINAL evidence validators and state identity. Passing a
unit test or a catalogue label is not a native validation receipt. This module
does not edit files, run tools, or replace the production TEHM consumer.
"""
import copy
from dataclasses import dataclass
from decimal import Decimal,InvalidOperation
import hashlib
import json


def canonical(x):
    if isinstance(x,dict):return {k:canonical(v) for k,v in x.items()}
    if isinstance(x,list):return [canonical(v) for v in x]
    if isinstance(x,(str,int,float)) and not isinstance(x,bool):
        try:
            d=Decimal(str(x))
            if d.is_finite():return {'number':str(d.normalize())}
        except InvalidOperation:pass
    return x


def digest(x):
    return hashlib.sha256(json.dumps(x,sort_keys=True,allow_nan=False).encode()).hexdigest()


def action_key(a):
    return digest(canonical({k:((a.get(k) or {}) if k.endswith('_edits') else a.get(k)) for k in
        ['config_edits','sdc_edits','env_edits','rerun_from','recheck']}))


class StaleChoice(RuntimeError):pass


@dataclass(frozen=True)
class ReferenceAssessment:
    # UNKNOWN is None, never coerced to useful/valid.
    valid:object=None
    new_relevant_fact_ids:tuple=()


@dataclass(frozen=True)
class Selection:
    mode:str
    reason:str
    action:object=None
    reference:object=None


class ConditionalSelector:
    def __init__(self,event=lambda kind,data:None):
        self.attempted=False;self.event=event;self.bound=None

    def select(self,actions,reference,*,validate_local,assess_reference,
               state_key,gateway,prefix,observation=None,decision_required=False):
        self.bound=None
        if self.attempted:return Selection('BASE','decision_already_spent')
        state=state_key();eligible={}
        for raw in actions:
            a=copy.deepcopy(raw)
            if validate_local(a,state) is True:
                eligible.setdefault(action_key(a),a)
        assessment=assess_reference(reference,state) if reference else ReferenceAssessment()
        informative=(assessment.valid is True and bool(assessment.new_relevant_fact_ids))
        if state_key()!=state:raise StaleChoice('State changed during eligibility checks')
        if len(eligible)==1 and not decision_required:reason='single_unambiguous_action'
        elif not eligible and not informative:reason='no_demonstrated_selection_conflict'
        elif gateway.remaining()<2:reason='preserve_solving_opportunity'
        else:reason=None
        if reason:
            self.event('conditional_decision_skip',{'reason':reason,'state_key':state,
                'eligible_distinct_actions':len(eligible),'reference_information_gap':informative})
            return Selection('BASE',reason)
        options={'NO_MEMORY':{'meaning':'ordinary solving without cross-task memory'}}
        for key,a in eligible.items():
            options['LOCAL:'+key]={'action':{k:a[k] for k in ['id','config_edits','sdc_edits','env_edits','rerun_from','recheck'] if k in a},'execution_requires_original_recheck':True}
        if informative:options['REFERENCE']={'card':reference,'authority':'reference_only'}
        self.attempted=True
        self.bound={'state':state,'actions':copy.deepcopy(eligible),'reference':copy.deepcopy(reference),
                    'reference_digest':digest(reference),'choice':None}
        messages=[{'role':'system','content':'Choose exactly one offered option to achieve strict acceptance at low total model/tool cost. Return only '
            '{"choice":"exact option key"}. Do not generate edits or new options. '
            'This call consumes one of three total online requests. All execution '
            'and final verification remain with the original executor.'},
            {'role':'user','content':json.dumps({'state_key':state,'observation':observation,'options':options},sort_keys=True)}]
        reply,usage=gateway.call(messages,prefix,purpose='rerank',candidate_generating=False)
        if state_key()!=state:raise StaleChoice('State changed during model request')
        try:
            decoded=json.loads(reply)
            valid=(isinstance(decoded,dict) and set(decoded)=={'choice'} and
                   isinstance(decoded['choice'],str) and decoded['choice'] in options)
        except (ValueError,TypeError):valid=False
        if not valid:
            self.event('conditional_decision_invalid',{'usage':usage,'no_retry':True})
            return Selection('BASE','invalid_choice_original_policy')
        self.bound['choice']=decoded['choice']
        self.event('conditional_decision',{'choice':decoded['choice'],'usage':usage,
                   'offered':list(options),'state_key':state,'new_execution_authority':False})
        return self.consume(validate_local=validate_local,assess_reference=assess_reference,state_key=state_key)

    def consume(self,*,validate_local,assess_reference,state_key):
        b=self.bound
        if not b or b['choice'] is None:raise StaleChoice('No valid bound choice')
        if state_key()!=b['state']:raise StaleChoice('State changed before consumption')
        choice=b['choice']
        if choice.startswith('LOCAL:'):
            key=choice.removeprefix('LOCAL:');a=copy.deepcopy(b['actions'][key])
            if action_key(a)!=key or validate_local(a,b['state']) is not True:
                raise StaleChoice('Local action no longer passes original gate')
            result=Selection('LOCAL','chosen_existing_eligible_action',action=a)
        elif choice=='REFERENCE':
            a=assess_reference(b['reference'],b['state'])
            if (digest(b['reference'])!=b['reference_digest'] or a.valid is not True
                    or not a.new_relevant_fact_ids):
                raise StaleChoice('Reference no longer valid or informative')
            result=Selection('REFERENCE','chosen_existing_reference',reference=copy.deepcopy(b['reference']))
        else:result=Selection('NO_MEMORY','chosen_ordinary_solving')
        if state_key()!=b['state']:raise StaleChoice('State changed during consumption checks')
        return result
