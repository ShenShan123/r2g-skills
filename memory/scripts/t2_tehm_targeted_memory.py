"""v4 opt-in, unchanged execution gates, constraint-only inapplicable reference."""
import json
import t2_agent_memories as M
from t2_tehm_scoped_memory import ScopedMemory
from t2_tehm_scoped_view import load_settings,digest
from t2_tehm_geometry_screen import load_geometry,screen
from t2_tehm_targeted_view import VERSION,render

class TargetedMemory(ScopedMemory):
    def __init__(self,H,project,arm,root,env):
        M.Memory.__init__(self,H,project,arm,root,env)
        if self.execution_policy!=VERSION:raise M.IntegrityStop('Targeted selector needs a v4 registration')
        if json.loads((self.root/'registration.json').read_text()).get('tehm_model_view') is not None:
            raise M.IntegrityStop('Targeted view cannot be wrapped in another view')
        self.blocked_families=set();self.active_references=[];self.active_knowledge=[]
        self.geometry_decisions=[];self.geometry_family=None
        self.tokenizer,self.reference_budget=load_settings()

    def render_context(self,cards,sit,signature,native):
        geometry={}
        if cards and signature=='floorplan:PDN-0185':
            current=load_geometry(self.project,self.env)
            for card in cards:
                examples=card.get('examples') or []
                if examples:
                    geometry[digest(card)]=screen(current,{'config_edits':examples[0]['after'],'rerun_from':card['rerun_from']})
        return render(cards,sit,self.tokenizer,self.reference_budget,geometry_by_card=geometry,native=native)
