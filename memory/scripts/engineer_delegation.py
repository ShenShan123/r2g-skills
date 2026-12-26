"""Episode-local consent for bounded, independently checked engineering experiments."""
import json
import shutil
from t2_agent_dispatch import IntegrityStop
from engineer_options import key
from bound_signoff import read_transition
from repair_context import capture

LIMIT=10
POLICY='agent-delegated-engineer-trials-v1'

def instruction(left):
    return (f' Optional on tool or repair: add "local_trials":N INSIDE arguments (integer 0..{left}, default 0) '
            'to authorize up to N subsequent local engineering trials after this action, even after your last request. '
            'Each costs EDA time but no model request. Re-rank after each, verify, roll back regressions, stop if none fit. '
            'Direct engineering actions share this cap. For one checked follow-up choose local_trials=1. '
            'No permission by default. Use 0 or omit to retain control.')

def unpack(content):
    from t2_agent_runtime import read_decision_json
    try:
        obj=read_decision_json(content)
    except (TypeError, ValueError):
        return content,0
    args=obj.get('arguments') if isinstance(obj,dict) else None
    if not isinstance(args,dict) or 'local_trials' not in args:
        return content,0
    n=args['local_trials']
    if obj.get('operation') not in ('tool','repair') or type(n)!=int or not 0<=n<=LIMIT:
        return content,0  # normal decoder rejects the extra field
    del args['local_trials']
    return json.dumps(obj),n

def composite_overlap(offer, decision, execution):
    """Report actual parameter overlap only. This confers no execution authority."""
    if (not offer or decision.get('operation') != 'repair'
            or execution.get('flow_launched') is not True):
        return False
    template = offer['card']['proposed_operation']['arguments']
    required = template.get('set') or {}
    actual = execution.get('effective_delta') or {}
    proposed = decision.get('arguments', {}).get('set') or {}
    if not required or template.get('unset') or not required.keys() < actual.keys():
        return False
    return all(k in proposed and str(proposed[k]) == str(v) == str(actual[k])
               for k, v in required.items())


class Delegation:
    def __init__(self,memory):
        self.m=memory
        self.used=0
        self.pending=0
        self.origin=None
        self.tried=set()
        self.excluded=set()

    @property
    def left(self):
        return LIMIT-self.used

    def log(self,kind,**data):
        self.m.event(kind,dict(policy=POLICY,used=self.used,left=self.left,
            pending=self.pending,origin=self.origin,write_back=False,**data))

    def charge(self,sequence,route):
        if self.left<=0:
            raise IntegrityStop('Engineering trial limit reached')
        self.used+=1
        self.log('engineering_trial_charge',sequence=sequence,route=route)

    def cancel(self,reason):
        if self.pending:
            self.pending=0
            self.log('engineering_delegation_ended',reason=reason)

    def scope(self,move):
        ctx=getattr(self.m.base,'repair_context',None) or {}
        return ((ctx.get('proof') or {}).get('config_sha256'),(ctx.get('path') or {}).get('family'),move)

    def observe_online(self,row,n,reference):
        self.pending=0
        self.origin=row['sequence']
        decision=row.get('decision') or {}
        x=row.get('execution') or {}
        m=self.m
        if reference and row.get('declined_tool_id'):
            # Never undo a refusal on the same layout following a recovery.
            self.excluded.add(self.scope(row.get('declined_identity',reference['identity'])))
        if reference and x.get('flow_launched') and (
                (decision.get('operation')=='tool' and (decision.get('arguments') or {}).get('tool_id')==reference['tool_id'])
                or m.uses_offer(decision)):
            self.charge(self.origin,'model_chosen_reference')
        elif not row.get('declined_tool_id') and composite_overlap(reference, decision, x):
            self.charge(self.origin, 'model_composite_overlap')
        if x.get('flow_launched'):
            from adaptive_repair import executed_move
            actual=executed_move(x)
            if actual:self.tried.add(self.scope(actual))
            if not reference and actual and actual==getattr(m,'advice_identity',None):
                self.charge(self.origin,'advice_overlap')
                self.log('engineering_advice_overlap',sequence=self.origin,executed=actual,
                         causal_use='UNKNOWN',delegable=False)
                n=0
        if (x.get('flow_launched') and x.get('status') not in ('UNVERIFIED','SAFETY_OR_ACCOUNTING_STOP')
                and not (x.get('verdict') or {}).get('accepted') and
                decision.get('operation') in ('tool','repair')):
            self.pending=min(n,self.left)
        self.log('engineering_delegation',requested=n,authorized=self.pending,
                 executed_parent=bool(x.get('flow_launched')),declined=row.get('declined_tool_id'))

    def prepare(self,project,last,ctx,sequence):
        if not self.pending:return
        m=self.m
        if not self.left or last.get('accepted') or m.no_memory() or m.base.procedure_route_blocked():
            self.cancel('gate_or_cap');return
        obs,_=read_transition(project,last)
        run=last.get('judged_run')
        if (not run or last.get('continuation_only') or obs.get('status')!='MEASURED_SIGNOFF'
                or obs.get('run')!=run or 'A6_setup' not in obs.get('failed_checks',[])
                or not ctx or ctx['proof'].get('run')!=run or ctx!=capture(project,last)):
            self.cancel('no_bound_setup');return
        # Present one fresh parameterized action, never an instruction-only note.
        card=m.next_option(record=True)
        args=(card or {}).get('proposed_operation',{}).get('arguments')
        if (not args or not args.get('set') or args.get('unset') or card.get('run_tag')!=run
                or card.get('authority')!='optional_reference'):
            self.cancel('no_bound_edit');return
        move=key(args['rerun_from'],args['set'])
        if self.scope(move) in self.tried or self.scope(move) in self.excluded:
            self.cancel('repeat_or_refused');return
        if shutil.disk_usage(project).free < 12*(1<<30):
            raise IntegrityStop('Insufficient workspace for trial and recovery')
        token=m.binding(card)
        m.offer=dict(tool_id='engineer-reference@'+token[:16],token=token,card=card,
                     identity=move,state_key=m.presentation_key(move))
        from experience_audit import current
        if current():current().offer(card,m.offer['tool_id'])
        self.pending-=1
        self.charge(sequence,'delegated_local')
        if getattr(m,'dynamic_policy',None):
            m.record_route('delegated_trial',skill=card['id'],origin=self.origin,binding=token)
        self.log('engineering_delegated_start',sequence=sequence,skill=card['id'],binding=token,
                 extra_online_requests=0,authority='experiment_only')
        return m.offer

    def trial(self,execute,H,project,env,manifest,last,ctx,seq,failed):
        offer=self.prepare(project,last,ctx,seq)
        if not offer:return
        ident=offer['tool_id']
        decision={'operation':'tool','arguments':{'tool_id':ident}}
        # Reserve before execution, but the pre-edit rebind must still see the offered action.
        x=execute(H,project,env,manifest,json.dumps(decision['arguments']),{},seq,failed,
            native_apply=lambda:self.m.apply_reference_tool(ident),component='memory',
            require_full_acceptance=True,partial_progress_from=last,partial_policy=self.m.reference_progress_policy,
            current_verdict=last,forecast_context=ctx,
            **({'execution_book':self.m.execution_book} if vars(self.m).get('execution_book') else {}),
            **({'area_history':self.m.area_trials} if getattr(self.m,'dynamic_policy',None) else {}))
        if x.get('flow_launched'):
            from adaptive_repair import executed_move
            move=executed_move(x)
            if move:self.tried.add(self.scope(move))
        row=dict(sequence=seq,decision=decision,execution=x,status=x['status'],
                 delegated_by=self.origin,skill=offer['card']['id'])
        self.m.observe_decision(row)
        self.log('engineering_delegated_result',sequence=seq,skill=row['skill'],status=x['status'],
                 flow_launched=x.get('flow_launched'),rolled_back=x.get('rolled_back'),extra_online_requests=0)
        if not x.get('flow_launched') or x.get('status') in ('UNVERIFIED','SAFETY_OR_ACCOUNTING_STOP'):
            self.cancel('unexecuted_or_unverified')
        return row
