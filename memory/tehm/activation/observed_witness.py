"""Bind an observed whole parameter tuple, never coordinate-wise interpolation.

This only generates a candidate. Source independence, current preconditions,
adverse evidence, task authority, verification and rollback remain consumer gates.
"""
from collections import Counter
import hashlib
import json
import math
from tehm.ids import is_hole

LEGACY='legacy-median-v1'
OBSERVED='observed-joint-v1'
POLICIES=frozenset((LEGACY,OBSERVED))

def number(v):
    if isinstance(v,bool):return None
    try:n=float(v)
    except (ValueError,TypeError):return None
    return n if math.isfinite(n) else None

def stable(v):return json.dumps(v,sort_keys=True,separators=(',',':'),allow_nan=False)

def key(edits):
    return stable({k:('number',number(v)) if number(v) is not None else ('literal',str(v))
                   for k,v in edits.items()})

def bad_number(v):
    if isinstance(v,bool):return True
    try:return not math.isfinite(float(v))
    except (ValueError,TypeError):return False

def bind(knobs,after,substitutions,cfg,witnesses):
    receipt={'version':OBSERVED,'candidate_generation_only':True,
             'causal_authority_granted':False,'independent_source_gate_required':True,
             'witness_rows':len(witnesses),'complete_action_groups':0}
    def unresolved(reason):
        return {},list(knobs),[],{**receipt,'reason':reason}
    if any(bad_number(v) for w in witnesses for v in w.values()):
        return unresolved('invalid_witness_parameter')
    options=[];no_effect=0
    for witness in witnesses:
        # A witness may fill unbound holes, never contradict a structural binding.
        if any(h in substitutions and key({'v':v})!=key({'v':substitutions[h]})
               for h,v in witness.items()):continue
        subs={**witness,**substitutions};edits={};valid=True
        for knob in knobs:
            absolute=after.get(f'rewrite.knob.{knob}.abs')
            delta=after.get(f'rewrite.knob.{knob}.delta')
            absolute=subs.get(absolute) if is_hole(absolute) else absolute
            delta=subs.get(delta) if is_hole(delta) else delta
            if absolute is not None and not is_hole(absolute):
                if bad_number(absolute):valid=False;break
                edits[knob]=str(absolute)
            elif number(delta) is not None and number(cfg.get(knob)) is not None:
                target=number(cfg[knob])+number(delta)
                if not math.isfinite(target):valid=False;break
                edits[knob]='%g'%target
            else:
                valid=False;break
        if valid and len(edits)==len(knobs):
            if all(k in cfg and key({'v':cfg[k]})==key({'v':v}) for k,v in edits.items()):
                no_effect+=1
            else:options.append(edits)
    receipt['discarded_no_effect_rows']=no_effect
    if not options:return unresolved('no_complete_observed_parameter_tuple')
    # A common sign/intent cannot be invented from opposing successful moves.
    for knob in knobs:
        current=number(cfg.get(knob));signs=set()
        if current is None:continue
        for e in options:
            n=number(e[knob])
            if n is not None and n!=current:signs.add(1 if n>current else -1)
        if signs=={-1,1}:return unresolved('conflicting_observed_directions')
    counts=Counter(key(e) for e in options);representatives={}
    for e in sorted(options,key=stable):representatives.setdefault(key(e),e)
    def distance(e):
        total=0.
        for knob,v in e.items():
            a,b=number(cfg.get(knob)),number(v)
            total+=abs(a-b)/max(1.,abs(a)) if a is not None and b is not None else float(str(cfg.get(knob))!=v)
        return total
    selected=min(representatives,key=lambda k:(-counts[k],distance(representatives[k]),k))
    edits=representatives[selected]
    picked=[k for k in knobs if is_hole(after.get(f'rewrite.knob.{k}.abs'))
            or is_hole(after.get(f'rewrite.knob.{k}.delta'))]
    receipt.update(complete_action_groups=len(counts),selected_canonical_votes=counts[selected],
        selected_action_sha256=hashlib.sha256(selected.encode()).hexdigest(),
        input_witnesses_sha256=hashlib.sha256(stable(sorted(witnesses,key=stable)).encode()).hexdigest(),
        reason='observed_whole_tuple; frequency then least relative edit then canonical tie-break',
        note='Votes are canonical positive attempts, NOT independent source counts or execution approval.')
    return dict(edits),[],picked,receipt
