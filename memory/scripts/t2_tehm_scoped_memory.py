"""Explicit v3 opt-in: current-state screen and exactly one short reference."""
import json
from pathlib import Path
import t2_agent_memories as M
from t2_tehm_flexible_memory import FlexibleMemory
from t2_tehm_flexible_policy import choose,references
from t2_tehm_geometry_screen import load_geometry,screen
from t2_tehm_scoped_view import VERSION,load_settings,render,digest

class ScopedMemory(FlexibleMemory):
 def __init__(self,H,project,arm,root,env):
  M.Memory.__init__(self,H,project,arm,root,env)
  if self.execution_policy!=VERSION:raise M.IntegrityStop('Scoped selector requires a new registration')
  if json.loads((self.root/'registration.json').read_text()).get('tehm_model_view') is not None:
   raise M.IntegrityStop('Scoped view must not be compressed again by a legacy view')
  self.blocked_families=set();self.active_references=[];self.active_knowledge=[]
  self.geometry_decisions=[];self.geometry_family=None
  self.tokenizer,self.reference_budget=load_settings()

 def choose_procedure(self,**kwargs):
  plan=kwargs['plan'];remaining=list(plan.get('strategies') or []);self.geometry_decisions=[]
  self.geometry_family=None
  while True:
   decision=choose(**{**kwargs,'plan':{**plan,'strategies':remaining}},blocked=self.blocked_families)
   candidate=decision.get('candidate')
   if candidate is None:
    self._last_local_choice={**decision,'policy':getattr(self,'execution_policy',VERSION),'geometry_screen':self.geometry_decisions};return self._last_local_choice
   signature=(plan.get('tehm_v2') or {}).get('state',{}).get('signature')
   # Registered ablation: bypass only local geometry, after the evidence gate.
   if signature=='floorplan:PDN-0185' and (json.loads((self.root/'registration.json').read_text()).get('ablation') or {}).get('disable_local_geometry_screen') is not True:
    geometry=load_geometry(self.project,self.env);result=screen(geometry,candidate)
    entry={'candidate_id':candidate['id'],'family_id':decision['family_id'],'screen':result,'evidence':geometry}
    self.geometry_decisions.append(entry)
    if not result['allow_local']:
     # Defer this exact candidate only. Do not revoke tools, other candidates,
     # all values of the same direction, or the family's advisory channel.
     remaining=[c for c in remaining if c['id']!=candidate['id']]
     continue
   self._last_local_choice={**decision,'policy':getattr(self,'execution_policy',VERSION),'geometry_screen':self.geometry_decisions}
   return self._last_local_choice

 def adaptive_context(self,query,sit):
  self.guidance_active=False;self.active_references=[];self.active_knowledge=[]
  text,ids=self.route_knowledge(query,sit)
  if self.procedure_route_blocked():
   M.T.event(self.H,self.project,'memory_execution_choice',{'policy':getattr(self,'execution_policy',VERSION),'choice':'no_experience_online','reason':'native_router_veto','extra_requests':0})
   return '',[]
  plan=self.diagnose() or {};units,index,excluded,refs=self.evidence()
  cfg=M.E.effective_config((self.project/'constraints/config.mk').read_text())
  manifest=json.loads(Path(self.env['R2G_TASK_MANIFEST']).read_text())
  cards=references(plan=plan,situation=sit,cfg=cfg,units=units,index=index,exclude_families=excluded,
                   manifest=manifest,blocked=self.blocked_families)
  signature=(plan.get('tehm_v2') or {}).get('state',{}).get('signature')
  native=None
  if self.route_state.get('knowledge_route') in ('CONSIDER','APPLY'):
   try:
    payload=json.loads(text.split('\n',1)[1]);claim_ids=self.inner.last_receipt.get('selected_knowledge_ids',[])
    permitted=[i for i in claim_ids if 'knowledge:'+M.digest([signature,i]) not in self.blocked_families]
    native={**payload,'selected_claim_ids':permitted}
   except (ValueError,IndexError,TypeError):
    raise M.IntegrityStop('Selected native knowledge lacks a structured bounded view')
  context,selected,receipt=self.render_context(cards,sit,signature,native)
  receipt.update(evidence_binding=refs,write_back=False,automatic_execution=False)
  M.T.event(self.H,self.project,'memory_scoped_view',receipt)
  self.scoped_view_receipt={k:v for k,v in receipt.items() if k!='audit_card'}
  if context:
   self.guidance_active=True;self.fallback_reason=None
   if receipt['reason']=='one_native_card':self.active_knowledge=['knowledge:'+M.digest([signature,i]) for i in selected]
   else:self.active_references=selected
  else:self.fallback_reason=receipt['reason']
  M.T.event(self.H,self.project,'memory_execution_choice',{'policy':getattr(self,'execution_policy',VERSION),
   'choice':'experience_assisted_online' if context else 'no_experience_online',
   'selected_ids':selected,'context_reference_tokens':receipt['context_tokens'],
   'reason':receipt['reason'],'agent_may_adapt_or_ignore':True,'extra_requests':0,'write_back':False})
  return context,selected

 def render_context(self,cards,sit,signature,native):
  # Recompute geometry for the exact example being shown, never attach a
  # screening result for a different historical parameter to this card.
  geometry=None
  if cards and signature=='floorplan:PDN-0185':
   example=cards[0]['examples'][0]
   geometry=screen(load_geometry(self.project,self.env),{'config_edits':example['after'],'rerun_from':cards[0]['rerun_from']})
  return render(cards,sit,self.tokenizer,self.reference_budget,geometry=geometry,geometry_card_sha256=digest(cards[0]) if cards else None,native=native)
