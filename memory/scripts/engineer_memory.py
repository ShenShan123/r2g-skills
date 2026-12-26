"""Engineering references at the TEHM local, assisted and no-experience boundary."""
from hashlib import sha256
import json
from pathlib import Path
import sys

import t2a_envelope as envelope
from menu_memory import MenuMemory
from skill_observation import observation_for, select
from t2_agent_dispatch import IntegrityStop
from t2_tehm_agent_memory import digest, verify_request
from t2_tehm_local_capacity import VERSION as LOW_OVERHEAD_VERSION


def match(project, manifest, last, *, allow_other_known_failures=False):
    return select(project, manifest, observation_for(project, last), last,
                  allow_other_known_failures=allow_other_known_failures)


def apply_probe(host, project, env, manifest, last, card, *, allow_other_known_failures=False):
    """Apply one bound knob-only observation via the existing config editor."""
    if match(project, manifest, last, allow_other_known_failures=allow_other_known_failures) != card:
        raise IntegrityStop('Engineering observation changed before apply')
    return apply_bound_edit(host, project, env, manifest, card)


def apply_bound_edit(host, project, env, manifest, card):
    args = card['proposed_operation']['arguments']
    path = project/'constraints/config.mk'
    original = path.read_text()
    sys.path.insert(0, str(host.SKILL/'scripts/reports'))
    from diagnose_signoff_fix import apply_edits

    revised = apply_edits(original, args['set'])
    before, after = map(envelope.effective_config, (original, revised))
    delta = {key: after.get(key) for key in before.keys() | after.keys()
             if before.get(key) != after.get(key)}
    if delta != args['set'] or not envelope.check_config(manifest, after, project=project, env=env)['ok']:
        raise IntegrityStop('Engineering action has no effect or violates the task contract')
    path.write_text(revised)
    return args['rerun_from'], args


class EngineerMemory(MenuMemory):
    """Use the existing auto gate; expose matched but unadmitted trials to the agent."""

    repair_request_limit = None
    logic_only_policy = LOW_OVERHEAD_VERSION
    allow_other_known_failures = False

    def __init__(self, base):
        super().__init__(base, 'ADAPTIVE')
        self.manifest = json.loads(Path(base.env['R2G_TASK_MANIFEST']).read_text())
        self.reference_attempted = set()
        self.offer = None
        self.request_receipt = None

    def native_outcome(self, action, result):
        self.base.native_outcome(action, result)
        if result.get('flow_launched'):
            self.reference_attempted.add(digest([action.get('rerun_from'), action.get('config_edits')]))

    def observe_current(self, last):
        self.last = last
        self.offer = None
        self.request_receipt = None

    def signoff_tag(self):
        """A partial recovery authorizes more decisions, never a signoff-bound edit."""
        v = self.last
        if (v.get('final_layout') is False or v.get('continuation_only') or v.get('partial_execution')
                or v.get('native_failure_receipt') or v.get('execution_recovery')=='PARTIAL_VERIFIED'):
            return None
        return v.get('judged_run')

    def require_signoff_tag(self):
        tag = self.signoff_tag()
        if not tag:
            raise IntegrityStop('No judged signoff run for this engineering edit')
        return tag

    def agent_context(self, observation, gateway):
        self.offer = None
        project = self.base.project
        card = None if not self.signoff_tag() or self.base.procedure_route_blocked() else match(
            project,self.manifest,self.last,allow_other_known_failures=self.allow_other_known_failures)
        context = ''
        selected = None
        if card:
            edit = card.get('proposed_operation', {}).get('arguments')
            identity = digest([edit['rerun_from'], edit['set']]) if edit else None
            if edit and identity not in self.reference_attempted:
                token = digest([self.require_signoff_tag(), (project/'constraints/config.mk').read_text(), card])
                tool = 'engineer-reference@'+token[:16]
                self.offer = {'tool_id':tool,'token':token,'card':card,'identity':identity}
                selected = card['id']
                context = json.dumps({
                    'tool_id':tool,'source':card['source'],'historical_outcomes':card['measured_dev_outcomes'],
                    'current_full_adder_sum_arcs':card['observed_full_adder_sum_arcs'],
                    'edit':edit['set'],'rerun_from':edit['rerun_from'],
                    'risk':'Synthesis rerun and possible standard-cell area growth. Full signoff is required.',
                    'how_to_use':'Choose this tool_id to test the bound edit, or use any normal repair operation.'},
                    separators=(',', ':'))
            elif not edit and not self.reference_attempted:
                selected = card['id']
                context = json.dumps({
                    'source':card['source'],'how_to_use':card['verification']},separators=(',', ':'))
        self.request_receipt = {'selected_skill':selected,'tool_id':self.offer['tool_id'] if self.offer else None,
            'route':'experience_assisted_online' if context else 'no_experience_online',
            'judged_run':self.last.get('judged_run'),'context_sha256':sha256(context.encode()).hexdigest(),
            'context_bytes':len(context.encode()),'automatic_execution':False,'write_back':False}
        self.event('engineering_skill_route',self.request_receipt)
        return context

    def consume(self, messages, prefix):
        receipt = {**self.request_receipt,'request_prefix':Path(prefix).name,
                   'messages_sha256':digest(messages)}
        verified = verify_request(self.base.project,receipt)
        if not verified['serialized_request_present']:
            raise IntegrityStop('Engineering route has no serialized request')
        self.event('engineering_skill_consumption',verified)

    def has_reference_tool(self, tool_id):
        return self.offer is not None and self.offer['tool_id'] == tool_id

    def apply_reference_tool(self, tool_id):
        if not self.has_reference_tool(tool_id):
            raise IntegrityStop('Reference tool was not offered for this turn')
        project, card = self.base.project,self.offer['card']
        token = digest([self.require_signoff_tag(),(project/'constraints/config.mk').read_text(),card])
        if token!=self.offer['token'] or self.offer['identity'] in self.reference_attempted:
            raise IntegrityStop('Reference tool inputs changed or the action was already attempted')
        return apply_probe(self.base.H,project,self.base.env,self.manifest,self.last,card,
                           allow_other_known_failures=self.allow_other_known_failures)

    def observe_decision(self, row):
        if self.offer is None:
            return
        execution = row.get('execution') or {}
        if not execution.get('flow_launched'):
            return
        decision = row['decision']
        args = decision['arguments']
        action = self.offer['card']['proposed_operation']['arguments']
        selected = decision['operation']=='tool' and self.has_reference_tool(args.get('tool_id'))
        manually_adapted = decision['operation']=='repair' and (
            args['rerun_from']==action['rerun_from']
            and all(args.get('set',{}).get(k)==v for k,v in action['set'].items()))
        if selected or manually_adapted:
            self.reference_attempted.add(self.offer['identity'])
            self.event('engineering_skill_execution',{'tool_id':self.offer['tool_id'],
                'route':'experience_assisted_online','agent_selected':selected,'agent_proposed':manually_adapted,
                'flow_launched':True,'rolled_back':execution['rolled_back'],
                'strict_accepted':bool((execution.get('verdict') or {}).get('accepted')),
                'partial_retained':bool((execution.get('partial_continuation') or {}).get('retained')),
                'status':execution['status'],'action':action,'extra_online_requests':0,'write_back':False})


def install(path):
    """Wire an optional memory-owned tool into the existing checked executor."""
    content = path.read_text()
    replacements = {
        "'An engineer_skill_reference is optional and must comply with the task contract.')":
        """'The selected historical memory, when present, may list one engineering reference tool_id. '
        'Use the same tool operation to test it directly. It is optional, checked, and may be rolled back. '
        'You can instead choose a public tool, propose another edit, or stop.')""",
        "        if memory is not None:\n            # The method must implement this policy boundary.":
        "        if memory is not None:\n            if hasattr(memory,'observe_current'):\n"
        "                memory.observe_current(last)\n            # The method must implement this policy boundary.",
        "            if ident not in public_tools.offered:\n":
        """            if (memory is not None and hasattr(memory,'has_reference_tool')
                    and memory.has_reference_tool(ident)):
                T.event(H,project,'repair_route',{'choice':'experience_assisted_online',
                    'arm':arm,'tool':ident,'strict_checked_trial':True})
                result=execute_candidate(H,project,env,manifest,json.dumps(decision['arguments']),usage,
                    sequence,failed,native_apply=lambda:memory.apply_reference_tool(ident),
                    component='memory',require_full_acceptance=True)
                T.event(H,project,'repair_candidate',result)
                row.update(status=result['status'],execution=result)
                if not result['rolled_back'] and result.get('verdict'):last=result['verdict']
            elif ident not in public_tools.offered:
""",
    }
    for source, replacement in replacements.items():
        if content.count(source)!=1:
            raise ValueError('Agent entry point changed: '+source)
        content = content.replace(source,replacement)
    compile(content,str(path),'exec')
    path.write_text(content)
