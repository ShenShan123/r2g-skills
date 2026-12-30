"""Materialize one evidence-linked development proposal. Everything exported stays inactive."""
from __future__ import annotations
import json
from pathlib import Path
from . import (harness_ledger39 as ledger,harness_memory40 as memory,
               harness_learning46 as learn,rsi_evidence as ev)


def render(study, *, evaluator, remaining_s=None, future=None):
    patch=learn.revise(study)
    failures=[v for records in patch['errors'].values() for v in records]
    voters={r['source']:dict(negative=[r['receipt']],positive=[]) for r in failures}
    group=dict(scope=evaluator,mechanism='repeated_null',stage='proposal',symptom='lost_repair',
               size='observed_only',voters=voters)
    card=memory.propose(group,layer='optimizer',edit='remove_omission_authority',
                        beneficiary='unresolved_setup',exceptions='new_source_or_changed_constraints',
                        expected='no_lost_repair',controls=['paid_search','fixed','adaptive'],
                        stop='any_verified_miss',cap_s=0)
    gate=memory.admit(card,remaining_s=remaining_s,future=future)
    recipe=dict(schema='r2g-review-46',status='inactive',hypothesis=card,
                prevented_states=sorted(patch['errors']),skip_authorized=False,
                fallback='retain_original_measured_branch',binding=patch['digest'])
    doc=('## Timing escalation after a failed attempt\n\n'
         'This draft applies only to an isolated development review. Preserve the signed parent and fixed clock. '
         'A repeated unsuccessful attempt may lower priority. It cannot veto a new family. '
         'Check setup/hold slack, endpoints, DRC classes, LVS and PPA before accepting a replacement.\n\n')
    doc+=''.join(f"- {r['source']} lost a safe repair. Receipt `{r['receipt']}`.\n" for r in failures)
    return dict(patch=patch,admission=gate,recipe=recipe,markdown=doc,
                evaluator=evaluator,production_authorized=False)


def store(root, proposal, *, expected):
    """Immutable, idempotent and separated from any executable source or live workspace."""
    ev.check(ev.digest(proposal)==expected and not proposal['production_authorized'] and
             proposal['recipe']['status']=='inactive' and not proposal['recipe']['skip_authorized'],
             'unreviewed or changed artifact')
    root=Path(root)
    version=ledger.DevelopmentVersions(root)
    scope={'rules':proposal['evaluator'],'layer':'optimizer'}
    key=version.draft(scope,proposal)
    prior=version.pin(scope)
    ev.check(prior['candidate']!=key,'active policy cannot be redrafted as deferred')
    folder=root/'proposals'/expected
    folder.mkdir(parents=True,exist_ok=True)
    files={'SKILL.md':proposal['markdown'],'recipe.json':json.dumps(proposal['recipe'],indent=2,sort_keys=True),
           'review.json':json.dumps(proposal,indent=2,sort_keys=True)}
    for name,text in files.items():
        dest=folder/name
        try:
            with dest.open('x') as f:f.write(text)
        except FileExistsError:
            ev.check(not dest.is_symlink() and dest.read_text()==text,'changed proposal file')
    return dict(proposal=expected,candidate=key,stable=prior['candidate'],active=False)
