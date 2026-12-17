"""One fallible counterexample, never an executable rule or a parameter ban."""
from collections import defaultdict
from t2_tehm_execution_policy import edits,same_edits,value
from t2_tehm_effective_state import load_registry,resolve
from t2_tehm_flexible_policy import family_id
from t2_memory_short_view import stable
from t2_tehm_scoped_view import digest
VERSION='negative-reference-cold-parity-v1'
MIN_GROUPS=2
BUDGET=192  # local reference-token bound, NOT provider billing

from t2_tehm_local_capacity import capacity_groups

def render_negative(*,signature,situation,cfg,units,index,excluded,manifest,blocked,tokenizer,budget=BUDGET):
    receipt={'version':VERSION,'reason':'no_replicated_exact_counterexample','context_tokens':0,'selected_ids':[],
      'extra_model_requests':0,'execution_authority':False,'causal_authority_granted':False,'write_back':False}
    if not signature or any(v in signature.split(':') for v in ('None','UNKNOWN','')):return '',[],receipt
    fields=['platform','check','die_mode','util_band','timeout']
    if situation.get('check') in ('orfs_stage','drc'):fields.append('violation_class')
    if situation.get('check')=='orfs_stage':fields.append('error_code')
    if any(situation.get(k) is None for k in fields):return '',[],receipt
    allowed=set(manifest.get('allowlist') or {})-set((manifest.get('immutable') or {}).get('knobs') or [])
    registry=load_registry();buckets=defaultdict(list);contradicted=set();seen=set()
    for u in units:
        uid=u['unit_id']
        if uid in seen:continue
        seen.add(uid);lab=u.get('shared_label') or {};raw=u.get('raw_row') or {};sit=raw.get('situation') or {}
        if not u.get('source_eligible') or lab.get('signature')!=signature or any(sit.get(k)!=situation[k] for k in fields):continue
        if (lab.get('binding') or {}).get('pre')!='KNOWN' or (lab.get('binding') or {}).get('post')!='KNOWN' or not raw.get('pre_run_tag') or not raw.get('post_run_tag'):continue
        action=edits(raw);stage=raw.get('from_stage')
        if not action or not set(action)<=allowed or stage not in ('synth','floorplan','place','cts','route'):continue
        cur=resolve(cfg,action,registry);old=resolve(raw.get('config_before') or {},action,registry,historical_unit=u)
        if any(cur[k]['status']!='KNOWN' or old[k]['status']!='KNOWN' or value(cur[k]['value'])!=value(old[k]['value']) for k in action):continue
        if all(value(cur[k]['value'])==value(v) for k,v in action.items()):continue
        entries=[e for e in index.get('entries',[]) if e.get('unit_id')==uid and e.get('signature')==signature and e.get('ip_family') not in excluded]
        identities={(e.get('source_group'),e.get('ip_family')) for e in entries}
        if len(identities)!=1 or not all(next(iter(identities))):continue
        # All moves in the whole action must be represented by this unit's index.
        from tehm_v2.policy import moves
        mv=moves(action,raw.get('config_before') or {})
        if set(e['knob'] for e in entries)!=set(mv) or any(e['direction']!=mv[e['knob']][2] or value(e.get('before'))!=value(mv[e['knob']][0]) or value(e.get('after'))!=value(mv[e['knob']][1]) for e in entries):continue
        fid='negative:'+family_id(signature,stage,action,raw.get('config_before') or {})
        if fid in blocked:continue
        before={k:cur[k]['value'] for k in action};key=stable([stage,before,action])
        if lab.get('outcome_class')!='no_change' or {e.get('outcome') for e in entries}!={'no_change'}:
            contradicted.add(key);continue
        rb=lab.get('rolled_back') or {}
        if rb.get('status')!='KNOWN' or type(rb.get('value')) is not bool or raw.get('rolled_back') is not rb['value']:continue
        group,family=next(iter(identities));buckets[key].append({'unit_id':uid,'source_group':group,'family':family,'action':action,'before':before,'stage':stage,'family_id':fid})
    ranked=[]
    for key,examples in buckets.items():
        groups=sorted({e['source_group'] for e in examples})
        if key not in contradicted and len(groups)>=MIN_GROUPS:ranked.append((key,examples,groups))
    ranked.sort(key=lambda x:(-len(x[2]),x[0]))
    for key,examples,groups in ranked:
        ex=examples[0];ids=sorted(e['unit_id'] for e in examples);ref=digest(ids)
        card={'kind':'historical_no_progress','failure':signature,'before':ex['before'],'tried':ex['action'],
          'rerun_from':ex['stage'],'independent_sources':len(groups),
          'meaning':'This exact action made no measured progress on other designs with matching recorded conditions.',
          'use':'Consider a different plan; retry or adapt if current evidence justifies it. This is not a ban or a causal verdict.',
          'verify':'Obey task bounds and fresh full acceptance.','ref':ref}
        text=stable(card);n=tokenizer.count(text)
        if n>min(budget,BUDGET):continue
        receipt.update(reason='one_replicated_no_progress_card',context_tokens=n,selected_ids=[ex['family_id']],
          selected_card_sha256=digest(card),reference_token_budget=min(budget,BUDGET),tokenizer=tokenizer.identity,
          audit_card={'card':card,'unit_ids':ids,'source_groups':groups},
          limitation='Historical no-progress; no prediction of the current outcome or automatic execution')
        return text,[ex['family_id']],receipt
    return '',[],receipt
