import copy,json,sys
from pathlib import Path
import pytest
sys.path[:0]=[str(Path(__file__).parents[1]/'scripts'),str(Path(__file__).parents[1])]
from test_tehm_flexible_memory import case,select
from t2_tehm_scoped_view import render,load_settings
from t2_tehm_geometry_screen import screen

def view(a=None,**kwargs):
 a=a or case();tok,budget=load_settings()
 return render(select(a),a['situation'],tok,budget,**kwargs)

def test_one_card_total_budget_and_no_history_dump():
 a=case();cards=select(a);tok,budget=load_settings()
 text,ids,receipt=render(cards*4,a['situation'],tok,budget)
 assert text and len(ids)==1 and tok.count(text)<=512
 c=json.loads(text);assert c['authority']=='reference_only; target_success UNKNOWN'
 assert 'independent-a' not in text and 'examples' not in c
 assert receipt['selected_card_sha256'] and receipt['audit_card']==cards[0]
 assert c['observed_action']=={'CORE_UTILIZATION':'17'}

def test_negative_and_unknown_counts_cannot_disappear():
 a=case();cards=select(a);cards[0]['outcomes'].update(harm=3,cleared_unconfirmed=2)
 tok,budget=load_settings();text,_,_=render(cards,a['situation'],tok,budget)
 assert json.loads(text)['family_outcomes']['harm']==3
 assert json.loads(text)['family_outcomes']['cleared_unconfirmed']==2
 assert 'full task' in text

def test_long_mandatory_content_drops_whole_card_not_safety():
 a=case();cards=select(a);cards[0]['context_note']='irrelevant'*10000
 tok,budget=load_settings();base,_,_=render(cards,a['situation'],tok,budget)
 assert base
 cards[0]['examples'][0]['after']['MANY']='unsafe '*10000
 assert render(cards,a['situation'],tok,budget)[0]==''

def test_no_useful_history_no_injection():
 a=case()
 for u in a['units']:u['shared_label'].update(admitted=False,outcome_class='no_change')
 for e in a['index']['entries']:e['outcome']='no_change'
 assert view(a)[0]==''

def test_geometry_never_grants_authority_or_chooses_new_value():
 g={'status':'BOUND','width_um':17.48,'strap_width_um':28.5,'offset_um':2.0,'utilization':20.0}
 c={'config_edits':{'CORE_UTILIZATION':'14'},'rerun_from':'floorplan'}
 r=screen(g,c);assert r['status']=='ESTIMATED_INSUFFICIENT' and not r['allow_local']
 assert r['predicted_width_um']==pytest.approx(20.892596)
 assert r['authoritative_infeasibility'] is False and 'recommended_action' not in r
 g['width_um']=26.6;r=screen(g,c)
 assert r['allow_local'] and r['status']=='ESTIMATED_POSSIBLE'
 assert r['execution_authority_granted'] is False

@pytest.mark.parametrize('change',[{'status':'UNKNOWN'},{'width_um':None},{'utilization':0}])
def test_geometry_unknown_cannot_mean_safe(change):
 g={'status':'BOUND','width_um':17.48,'strap_width_um':28.5,'offset_um':2.,'utilization':20.,**change}
 assert not screen(g,{'config_edits':{'CORE_UTILIZATION':'14'},'rerun_from':'floorplan'})['allow_local']

def test_multi_parameter_action_not_misjudged_by_util_only_formula():
 g={'status':'BOUND','width_um':17.48,'strap_width_um':28.5,'offset_um':2.,'utilization':20.}
 r=screen(g,{'config_edits':{'CORE_UTILIZATION':'14','CORE_ASPECT_RATIO':'3'},'rerun_from':'floorplan'})
 assert r['status']=='UNKNOWN' and not r['allow_local']

def test_geometry_card_does_not_expand_to_run_log():
 a=case();tok,budget=load_settings();g={'status':'ESTIMATED_INSUFFICIENT','predicted_width_um':20.89,'minimum_strap_width_um':28.5,'log':'sensitive/huge/log'*10000}
 text,_,_=render(select(a),a['situation'],tok,budget,geometry=g)
 assert '20.89' in text and 'sensitive' not in text and tok.count(text)<=512

def test_native_claim_is_one_card_not_appended_to_history():
 a=case();tok,budget=load_settings()
 claim={'knowledge_id':'k','version':1,'status':'validated','antecedent':{'failure':'x'},'intervention':{'action':'x'},
  'positive_applicability':[{'platform':'sky130hd'}],'negative_applicability':[{'unsafe':'x'}],
  'preserved_obligations':['timing'],'known_failure_modes':['regression'],'evidence_level':'L2_CONTROLLED_INTERVENTION',
  'expected_outcome':{'target':'clear'},'mechanism_family':'routing','compatibility_profile':'v1'}
 native={'knowledge':[claim],'selected_claim_ids':['k@1']}
 text,ids,receipt=render(select(a),a['situation'],tok,budget,native=native)
 assert ids==['k@1'] and receipt['reason']=='one_native_card'
 assert 'observed_action' not in text and json.loads(text)['negative_applicability']
 assert tok.count(text)<=512
 claim['negative_applicability']=[{'must_keep':'risk '*10000}]
 text,ids,receipt=render([],a['situation'],tok,budget,native=native)
 assert text=='' and ids==[]  # never trim away a mandatory applicability guard

def test_geometry_deferral_keeps_reference_channel_and_does_not_mutate_candidate(tmp_path, monkeypatch):
 import t2_tehm_scoped_memory as S
 a=case();candidate=a['plan']['strategies'][0];candidate.update(source='tehm_rule',recheck='route')
 a['situation'].update(check='orfs_stage',violation_class='PDN-0185',error_code='PDN-0185')
 state=a['plan']['tehm_v2']['state'];state.update(signature='floorplan:PDN-0185',failures=['floorplan:PDN-0185'])
 for u in a['units']:
  u['raw_row']['situation']=dict(a['situation']);u['shared_label']['signature']='floorplan:PDN-0185'
 for e in a['index']['entries']:e['signature']='floorplan:PDN-0185'
 obj=S.ScopedMemory.__new__(S.ScopedMemory);obj.project=tmp_path;obj.env={};obj.blocked_families=set()
 obj.root=tmp_path
 (tmp_path/'registration.json').write_text('{}')
 monkeypatch.setattr(S,'load_geometry',lambda *args:dict(status='BOUND',width_um=17.48,strap_width_um=28.5,offset_um=2.,utilization=20.))
 before=copy.deepcopy(candidate)
 args={k:v for k,v in a.items() if k not in ['manifest','blocked']}
 decision=obj.choose_procedure(**args)
 assert decision['candidate'] is None
 assert decision['geometry_screen'][0]['screen']['status']=='ESTIMATED_INSUFFICIENT'
 assert obj.blocked_families==set() and candidate==before
 assert select(a)  # same evidence can still assist independent model adaptation
 monkeypatch.setattr(S,'load_geometry',lambda *args:dict(status='BOUND',width_um=29.07,strap_width_um=28.5,offset_um=2.,utilization=20.))
 assert obj.choose_procedure(**args)['candidate']==before

def test_adaptive_context_has_one_bounded_payload_not_the_native_dump(tmp_path,monkeypatch):
 from types import SimpleNamespace
 import t2_tehm_scoped_memory as S
 a=case();obj=S.ScopedMemory.__new__(S.ScopedMemory)
 obj.project=tmp_path;obj.env={'R2G_TASK_MANIFEST':str(tmp_path/'manifest.json')}
 (tmp_path/'constraints').mkdir();(tmp_path/'constraints/config.mk').write_text('export CORE_UTILIZATION = 20\n')
 (tmp_path/'manifest.json').write_text(json.dumps(a['manifest']))
 obj.H=SimpleNamespace();obj.execution_policy=S.VERSION;obj.blocked_families=set();obj.fallback_reason=None
 obj.route_state={'knowledge_route':'NO_SKILL','no_skill_reason':'NO_MATCH'}
 obj.inner=SimpleNamespace(last_receipt={})
 obj.tokenizer,obj.reference_budget=load_settings()
 obj.route_knowledge=lambda *args:('an unstructured long string '*5000,['never-inject'])
 obj.diagnose=lambda:a['plan'];obj.evidence=lambda:(a['units'],a['index'],a['exclude_families'],{'verified':True})
 events=[];monkeypatch.setattr(S.M.T,'event',lambda *args:events.append((args[2],args[3])))
 text,ids=obj.adaptive_context('',a['situation'])
 assert text and obj.tokenizer.count(text)<=512 and 'unstructured' not in text
 assert len(ids)==1 and obj.guidance_active
 assert events[0][0]=='memory_scoped_view' and events[0][1]['audit_card']

def test_no_implicit_view_opt_in_or_provider():
 import t2_agent_memories as M
 assert M.TM0_SCOPED_POLICY in M.LOCAL_POLICIES
 assert M.TM0_FLEXIBLE_POLICY=='tehm-flexible-reference-v2'
 # The selector has no provider dependency; online requests remain with the existing gateway.
 import t2_tehm_scoped_memory as S
 assert not hasattr(S,'requests')

def test_omitted_first_card_cannot_lend_geometry_to_second():
 from t2_tehm_scoped_view import digest
 a=case();cards=select(a);first=copy.deepcopy(cards[0]);second=copy.deepcopy(first)
 first['examples'][0]['after']['MANY']='must keep '*10000
 second['family_id']='another-family'
 tok,budget=load_settings()
 text,ids,_=render([first,second],a['situation'],tok,budget,
  geometry={'status':'ESTIMATED_INSUFFICIENT','predicted_width_um':12345},geometry_card_sha256=digest(first))
 assert ids==['another-family'] and 'current_geometry' not in json.loads(text)

@pytest.mark.parametrize('defect',['none','missing_log','changed_log','ambiguous_log','stale_config','fixed_area'])
def test_geometry_loader_rejects_unbound_or_inapplicable_evidence(tmp_path,monkeypatch,defect):
 import hashlib
 import t2a_runtime as T
 from t2_tehm_geometry_screen import load_geometry
 raw=b'[ERROR PDN-0185] Insufficient width (17.48 um) for total strap width 28.5 um and offset 2 um\n'
 if defect=='ambiguous_log':raw+=raw.replace(b'17.48',b'25.00')
 (tmp_path/'flow.log').write_bytes(raw)
 cfg={'status':'PASS','errors':[],'project_config_sha256':'cfg',
   'effective':{'CORE_UTILIZATION':{'value':'20'},'CORE_ASPECT_RATIO':{'value':'1'}}}
 proof={'run_dir':str(tmp_path),'error_code':'PDN-0185','failed_stage':'floorplan','config_sha256':'cfg',
   'flow_log_sha256':hashlib.sha256(raw).hexdigest()}
 if defect=='missing_log':(tmp_path/'flow.log').unlink()
 if defect=='changed_log':(tmp_path/'flow.log').write_bytes(raw+b'changed')
 if defect=='stale_config':cfg['project_config_sha256']='old-config'
 if defect=='fixed_area':cfg['effective']['DIE_AREA']={'value':'0 0 10 10'}
 (tmp_path/'effective-config.json').write_text(json.dumps(cfg))
 monkeypatch.setattr(T,'partial_execution_proof',lambda *a,**kw:proof)
 result=load_geometry(tmp_path,{})
 assert result['status']==('BOUND' if defect=='none' else 'UNKNOWN')
