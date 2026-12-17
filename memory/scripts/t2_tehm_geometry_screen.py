"""Cheap, current-run-bound PDN screening. Estimates never create authority.

Only util-only replay in the same initial floorplan model is estimated. Other
edits or uncertain provenance go to the Agent, not an invented numeric repair.
"""
import hashlib,json,math,re
from pathlib import Path

def positive(x):
 try:return math.isfinite(float(x)) and float(x)>0
 except (ValueError,TypeError):return False

def load_geometry(project,env):
 from t2a_runtime import partial_execution_proof
 p=Path(project);proof=partial_execution_proof(p,env=env)
 if not proof or proof.get('error_code')!='PDN-0185' or proof.get('failed_stage')!='floorplan':
  return {'status':'UNKNOWN','reason':'no_current_input_bound_pdn_failure'}
 try:raw=(Path(proof['run_dir'])/'flow.log').read_bytes()
 except OSError:return {'status':'UNKNOWN','reason':'failure_log_unavailable'}
 if hashlib.sha256(raw).hexdigest()!=proof['flow_log_sha256']:
  return {'status':'UNKNOWN','reason':'failure_log_changed'}
 matches=set(re.findall(r'\[ERROR PDN-0185\] Insufficient width \(([0-9.eE+-]+) um\).*?total strap width ([0-9.eE+-]+) um and offset ([0-9.eE+-]+) um',raw.decode(errors='replace')))
 if len(matches)!=1:return {'status':'UNKNOWN','reason':'ambiguous_or_missing_width'}
 ep=Path(proof['run_dir'])/'effective-config.json'
 try:
  data=ep.read_bytes();e=json.loads(data)
  if e.get('status')!='PASS' or e.get('errors') or e.get('project_config_sha256')!=proof['config_sha256']:
   return {'status':'UNKNOWN','reason':'effective_config_not_bound'}
  cfg=e['effective']
  # A fixed area makes inverse-utilization scaling inapplicable.
  if any((cfg.get(k) or {}).get('value') for k in ['CORE_AREA','DIE_AREA','FLOORPLAN_DEF','FOOTPRINT']):
   return {'status':'UNKNOWN','reason':'not_utilization_floorplan'}
  u=cfg['CORE_UTILIZATION']['value'];ar=cfg['CORE_ASPECT_RATIO']['value']
  if not positive(u) or not positive(ar):return {'status':'UNKNOWN','reason':'unknown_floorplan_parameters'}
  w,s,o=map(float,next(iter(matches)))
  return {'status':'BOUND','width_um':w,'strap_width_um':s,'offset_um':o,'utilization':float(u),
    'aspect_ratio':float(ar),'proof':proof,'effective_config_sha256':hashlib.sha256(data).hexdigest(),
    'assumptions':'same netlist area/aspect ratio, utilization-only action; site rounding and hidden hooks not proven',
    'measurement_scope':'current failed PDN; no prediction is a signoff result'}
 except (OSError,ValueError,KeyError,TypeError):return {'status':'UNKNOWN','reason':'effective_config_unavailable'}

def screen(geometry,candidate):
 base={'status':'UNKNOWN','allow_local':False,'execution_authority_granted':False,'authoritative_infeasibility':False}
 edits=candidate.get('config_edits') or {}
 if (geometry.get('status')!='BOUND' or set(edits)!={'CORE_UTILIZATION'}
     or candidate.get('rerun_from')!='floorplan' or not all(positive(geometry.get(k)) for k in ['width_um','strap_width_um','utilization'])
     or not positive(edits.get('CORE_UTILIZATION'))):
  return {**base,'reason':'unsupported_or_unbound_estimate'}
 pred=geometry['width_um']*math.sqrt(geometry['utilization']/float(edits['CORE_UTILIZATION']))
 # Use only the logged strap width, a conservative necessary dimension. We do
 # not infer the PDN generator's complete offset/pitch feasibility inequality.
 insufficient=pred<geometry['strap_width_um']
 return {**base,'status':'ESTIMATED_INSUFFICIENT' if insufficient else 'ESTIMATED_POSSIBLE',
   'allow_local':not insufficient,'predicted_width_um':pred,'current_width_um':geometry['width_um'],
   'minimum_strap_width_um':geometry['strap_width_um'],
   'reason':'defer_to_agent_on_likely_dimension_shortfall' if insufficient else 'retain_original_evidence_gate',
   'assumptions':'fixed netlist area/aspect ratio; approximate, not proof; other edits may work'}
