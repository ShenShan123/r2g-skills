"""A tokenizer-bounded model view; never changes evidence or execution authority.

The tokenizer is explicitly a local reference, NOT DeepSeek billing. All safety
fields are atomic: if the complete card cannot fit, emit nothing. No LLM calls.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

VERSION = 'tehm-short-card-v1'
BUDGETS = (256, 512, 1024)


def stable(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


class ReferenceTokenizer:
    def __init__(self, asset, sha256):
        from tiktoken.load import load_tiktoken_bpe
        import tiktoken
        asset = Path(asset)
        if hashlib.sha256(asset.read_bytes()).hexdigest() != sha256:
            raise ValueError('Tokenizer asset hash mismatch')
        # Reconstruct locally; no tokenizer network access during a repair.
        # Avoid o200k_base() factory, which may fetch another cache location.
        self.encoding = tiktoken.Encoding(name='pinned_o200k_base',
            pat_str='|'.join([
                r"[^\r\n\p{L}\p{N}]?[\p{Lu}\p{Lt}\p{Lm}\p{Lo}\p{M}]*[\p{Ll}\p{Lm}\p{Lo}\p{M}]+(?i:'s|'t|'re|'ve|'m|'ll|'d)?",
                r"[^\r\n\p{L}\p{N}]?[\p{Lu}\p{Lt}\p{Lm}\p{Lo}\p{M}]+[\p{Ll}\p{Lm}\p{Lo}\p{M}]*(?i:'s|'t|'re|'ve|'m|'ll|'d)?",
                r'\p{N}{1,3}', r' ?[^\s\p{L}\p{N}]+[\r\n/]*', r'\s*[\r\n]+', r'\s+(?!\S)', r'\s+',
            ]), mergeable_ranks=load_tiktoken_bpe(str(asset)), special_tokens={})
        self.identity = {'name':'o200k_base', 'asset_sha256':sha256,
                         'basis':'reference tokenizer, not provider billed tokens'}

    def count(self, text):
        return len(self.encoding.encode(text, disallowed_special=()))


def applicable_fields(situation):
    """Native typed fields only: no paths, run ids or arbitrary module names.

    Keep correctness-critical fields when present. This is display, NEVER an
    authorization key; native matching and fresh input hashes still govern apply.
    """
    keys = ('platform', 'check', 'violation_class', 'error_code', 'die_mode',
            'util_band', 'timeout', 'count_band', 'perimeter_band',
            'interface', 'width', 'timing_requirement', 'local_structure')
    return {k: situation[k] for k in keys if k in situation}


def render(text, ids, situation, tokenizer, budget=512):
    if budget not in BUDGETS:
        raise ValueError('Unregistered short-card budget')
    receipt = {'version':VERSION, 'budget':budget, 'tokenizer':tokenizer.identity,
               'original_tokens':tokenizer.count(text), 'context_tokens':0,
               'original_ids':list(ids), 'selected_ids':[], 'omitted':[],
               'automatic_execution':False, 'causal_authority_granted':False,
               'provider_usage':'use actual request ledger, never this estimate'}
    if not text:
        receipt['reason'] = 'empty_native_context'
        return '', [], receipt
    data = json.loads(text)
    if data.get('mode') != 'experience_assisted':
        raise ValueError('Expected the native structured evidence view')
    for block in data.get('selected_evidence', []):
        ident = block.get('id')
        evidence = block.get('evidence') or {}
        if block.get('kind') == 'validated_mechanism_knowledge':
            receipt['omitted'].append({'id':ident, 'reason':'unstructured_mechanism_requires_typed_card'})
            continue
        if ident not in ids or not block.get('reference_action_edits'):
            receipt['omitted'].append({'id':ident, 'reason':'no_selected_bound_reference_action'})
            continue
        positive = sum(evidence.get(k, 0) for k in ('support', 'partial'))
        harmful = evidence.get('harm', 0)
        ref = block.get('evidence_reference')
        # A rule name, UNKNOWN clear or generic similarity alone supplies no
        # independently supported advisory value. Do not invent one in a view.
        if not ref or not ref.get('selected_unit_ids') or not ref.get('index_sha256') or not (positive or harmful):
            receipt['omitted'].append({'id':ident, 'reason':'no_bound_helpful_observation'})
            continue
        card = {
            'when':applicable_fields(situation),
            'action':{'reference_edits':block['reference_action_edits'],
                      'rerun_from':block.get('reference_rerun_from'),
                      'binding':'adapt to current authorized config; ambiguous targets require independent reasoning'},
            'avoid':'Do not copy paths, change RTL/SDC/clock, bypass task bounds, or treat UNKNOWN as verified.',
            'verify':'Check target and full task acceptance on fresh bound outputs; rollback regressions.',
            'evidence':{k:evidence.get(k, 0) for k in ('support','partial','harm','ineffective','unconfirmed')},
            'ref':{'id':ident,'index_sha256':ref['index_sha256'],'units':ref['selected_unit_ids']},
            'authority':'fallible observation; not a causal claim or execution permission',
            'use':'avoid this historically harmful action' if harmful and not positive else 'adapt or ignore; conflicting evidence is retained',
        }
        output = stable(card)
        count = tokenizer.count(output)
        if count > budget:
            receipt['omitted'].append({'id':ident, 'reason':'complete_safety_card_exceeds_budget', 'tokens':count})
            continue
        receipt.update(selected_ids=[ident], context_tokens=count, reason='one_complete_card',
                       context_sha256=hashlib.sha256(output.encode()).hexdigest())
        return output, [ident], receipt
    receipt['reason'] = 'no_complete_helpful_card'
    return '', [], receipt
