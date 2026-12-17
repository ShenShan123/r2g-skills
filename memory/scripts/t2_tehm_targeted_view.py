"""Keep useful constraints without advertising a predicted-inapplicable action."""
from t2_tehm_scoped_view import digest,render as original_render
from t2_memory_short_view import stable

VERSION='tehm-targeted-reference-v4'

def render(cards,situation,tokenizer,budget,*,geometry_by_card=None,native=None):
    geometry_by_card=geometry_by_card or {}
    # A selected native claim retains its own complete applicability contract.
    if native:
        text,ids,receipt=original_render([],situation,tokenizer,budget,native=native)
        if text:
            receipt['version']=VERSION
            return text,ids,receipt
    omitted=[]
    for raw in cards:
        g=geometry_by_card.get(digest(raw))
        if not g or g.get('status')!='ESTIMATED_INSUFFICIENT':
            text,ids,receipt=original_render([raw],situation,tokenizer,budget,
                geometry=g,geometry_card_sha256=digest(raw))
            if text:
                receipt.update(version=VERSION,omitted=omitted+receipt['omitted'])
                return text,ids,receipt
            omitted+=receipt['omitted']
            continue
        # No donor parameter, success-count endorsement, or interpolated repair.
        # A heuristic may justify a caution; it does not prove infeasibility.
        measurements={k:g[k] for k in ['current_width_um','minimum_strap_width_um'] if k in g}
        card={'kind':'current_applicability_caution',
            'when':{k:situation[k] for k in ['platform','check','violation_class','error_code'] if k in situation},
            'current_dimensions_um':measurements,
            'assessment':'Historical parameter replay is estimated insufficient in the current geometry.',
            'use':'Reason from current constraints; independently choose parameters or another action.',
            'limit':'Approximate fixed-area/aspect estimate; not proof that this task or other actions cannot work.',
            'verify':'Obey task bounds; fresh full acceptance required; rollback regressions.',
            'authority':'reference_only; target_success UNKNOWN','ref':digest(raw)}
        text=stable(card);n=tokenizer.count(text)
        if n>budget:
            omitted.append({'id':raw['family_id'],'reason':'complete_caution_exceeds_budget','tokens':n})
            continue
        return text,[raw['family_id']],{'version':VERSION,'reason':'constraint_only_reference',
            'selected_ids':[raw['family_id']],'selected_card_sha256':digest(raw),'audit_card':raw,
            'geometry_audit':g,'historical_parameters_presented':False,'context_tokens':n,
            'reference_token_budget':budget,'tokenizer':tokenizer.identity,'omitted':omitted,
            'extra_model_requests':0,'provider_usage':'actual provider ledger; not reference tokenizer'}
    return '',[],{'version':VERSION,'reason':'no_complete_helpful_card','selected_ids':[],
        'context_tokens':0,'reference_token_budget':budget,'tokenizer':tokenizer.identity,
        'omitted':omitted,'extra_model_requests':0}
