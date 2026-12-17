"""One atomic, bounded decision card. Full evidence stays in the audit receipt."""
from collections import Counter
import hashlib,json,sys,os
from functools import lru_cache
from pathlib import Path
from t2_memory_short_view import ReferenceTokenizer,stable
VERSION='tehm-scoped-reference-v3'
SETTINGS=Path(__file__).with_name('tehm-scoped-reference.json')

def digest(x):return hashlib.sha256(stable(x).encode()).hexdigest()
@lru_cache(maxsize=1)
def load_settings():
 c=json.loads(SETTINGS.read_text())
 if c['version']!=VERSION or c['max_cards']!=1 or c['reference_token_budget'] not in [256,512,1024]:raise ValueError('Invalid scoped view settings')
 root=Path(os.environ.get('TEHM_TOKENIZER_DIR',SETTINGS.parent))
 vendor=root/c['vendor_path']
 if vendor.is_dir():sys.path.insert(0,str(vendor))
 return ReferenceTokenizer(root/c['tokenizer_asset'],c['tokenizer_sha256']),c['reference_token_budget']

def render(cards,situation,tokenizer,budget,*,geometry=None,geometry_card_sha256=None,native=None):
 receipt={'version':VERSION,'reference_token_budget':budget,'tokenizer':tokenizer.identity,'context_tokens':0,
          'selected_ids':[],'omitted':[],'extra_model_requests':0,'provider_usage':'read provider ledger; reference counts are not billing'}
 # A natively selected validated claim remains eligible, but never append its
 # long explanation/examples. Preserve applicability and obligations atomically.
 if native:
  for claim in native.get('knowledge',[]):
   ident=claim.get('knowledge_id','')+'@'+str(claim.get('version',''))
   if ident not in native.get('selected_claim_ids',[]) or claim.get('status')!='validated':continue
   required=['antecedent','intervention','positive_applicability','negative_applicability','preserved_obligations','known_failure_modes','evidence_level','expected_outcome','mechanism_family','compatibility_profile']
   if not all(k in claim for k in required):continue
   card={'kind':'native_validated_reference',**{k:claim[k] for k in required},
      'authority':'selected native evidence; target_success UNKNOWN; no automatic execution',
      'verify':'Obey task bounds; full task acceptance required; may ignore.', 'ref':digest(claim)}
   text=stable(card);n=tokenizer.count(text)
   if n<=budget:
    receipt.update(selected_ids=[ident],context_tokens=n,selected_card_sha256=digest(claim),audit_card=claim,reason='one_native_card')
    return text,[ident],receipt
   receipt['omitted'].append({'id':ident,'reason':'complete_native_card_exceeds_budget','tokens':n})
 for raw in cards:
  examples=raw.get('examples') or []
  if not examples:continue
  # Reference only: one whole observed action; no interpolation or combining.
  counts=raw.get('outcomes') or {}
  if not any(counts.get(k,0) for k in ['admitted_positive','improved','harm','cleared_new_failure']):continue
  ex=examples[0]
  if not ex.get('after'):continue
  card={'when':{k:situation[k] for k in ['platform','check','error_code','violation_class','die_mode','timeout'] if k in situation},
    'observed_action':ex['after'],'observed_before':ex['before'],'rerun_from':raw['rerun_from'],
    'current_values':raw['current_values'],'observation_outcome':ex['outcome'],
    'observation_rollback':ex['rolled_back'], 'context_differences':ex.get('context_differences',{}),
    'family_outcomes':counts,'positive_family_sources':len(raw['positive_source_groups']),
    'other_direction_outcomes':[{k:o[k] for k in ['directions','outcomes']} for o in raw.get('other_direction_outcomes',[])],
    'use':'Adapt or ignore; observed values are not a formula; do not combine examples.',
    'avoid':'Obey immutable inputs and task bounds; UNKNOWN is not success.',
    'verify':'Fresh full task acceptance; rollback regressions.',
    'authority':'reference_only; target_success UNKNOWN','ref':digest(raw)}
  if geometry and (geometry_card_sha256 is None or geometry_card_sha256==digest(raw)):
   card['current_geometry']={k:geometry[k] for k in ['status','predicted_width_um','minimum_strap_width_um','current_width_um'] if k in geometry}
   card['geometry_limit']='Estimate only, fixed area/aspect assumption; not an infeasibility proof.'
  text=stable(card);n=tokenizer.count(text)
  if n>budget:
   receipt['omitted'].append({'id':raw['family_id'],'reason':'complete_card_exceeds_budget','tokens':n});continue
  receipt.update(selected_ids=[raw['family_id']],context_tokens=n,reason='one_historical_card',
                 selected_card_sha256=digest(raw),audit_card=raw)
  return text,[raw['family_id']],receipt
 receipt['reason']='no_complete_helpful_card'
 return '',[],receipt
