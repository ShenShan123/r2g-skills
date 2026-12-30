"""Experimental, full-flow alternative derived from a failed R49.1 route.

Only the shipped router LEF and a bounded timing hook can be installed.
Signoff decks, constraints and admission criteria remain external.
"""
from __future__ import annotations
from pathlib import Path
import hashlib
import math
import re

from . import harness_eco49 as eco, harness_forge as forge, rsi_evidence as ev

ASSET = 'r2g-skills/signoff-loop/assets/platforms/asap7/recipes/asap7_tech_um_skip.lef'
LEF = 'b85075d3d09115984491fd3f4410c6dbadc8eea745c41428e57a0eabd812e372'
HOOK = 'rsi492.tcl'


def reason(rows):
    """Derive the single revision trigger strictly from audited development cases."""
    ev.check(rows and all(r['wave'] == 0 for r in rows), 'not development')
    failures = []
    for row in rows:
        a = row['alternatives'].get('eco')
        b = row['default']
        if not (a and a['verified'] and b['verified'] and b['accepted']):
            continue
        original = row['original']['metrics']
        overlap = set(original['drc_rules']) & set(a['candidate']['metrics']['drc_rules'])
        if (not eco._layers(original) or b['kept']['metrics']['drc_violations']
                or not any(a['candidate']['metrics']['drc_rules'][k] for k in overlap)):
            continue
        risks = sorted(k for k in a['risks'] if k.startswith('setup_'))
        failures.append(dict(case=row['case'], evidence=row['receipt'], risks=risks))
    if not failures:
        return None
    return dict(failures=failures, adverse=sum(len(x['risks']) for x in failures))


def compile_recipe(parent, archive, family, previous, trigger):
    original = eco.propose(parent, archive, family=family)
    ev.check(original and ev.digest(original) == ev.digest(previous), 'unregistered route')
    n = trigger['adverse']
    ev.check(trigger['failures'] and type(n) is int and 0 <= n == sum(
        len(f['risks']) for f in trigger['failures']) and all(
        ev.HEX.fullmatch(f['evidence']) and all(k.startswith('setup_') for k in f['risks'])
        for f in trigger['failures']), 'invalid trigger')
    coverage = math.ceil(original['parameters']['repair_tns_pct'] / (1+n))
    program = forge.tcl(forge.build([['setup', 1, coverage]]))
    text = 'puts "R2G492_BEGIN"\n' + program + 'puts "R2G492_END"\n'
    doc = dict(recipe='asap7_upper_metal_skip', trigger=ev.digest(trigger), lef=LEF,
               prior=original['proof'], setup_margin_ps=1, repair_tns_pct=coverage,
               program=text, sha256=eco.timing.digest(text), production_authorized=False)
    return dict(doc, proof=ev.digest(doc))


def edits(path, repo):
    hook = path/'constraints'/HOOK
    lef = repo/ASSET
    ev.check(all(p.is_absolute() and '..' not in p.parts and
                 re.fullmatch('/[A-Za-z0-9_./-]+', str(p)) for p in (hook, lef)), 'unsafe path')
    return f'\noverride export TECH_LEF = {lef}\nexport PRE_GLOBAL_ROUTE_TCL = {hook}\n'


def install(path, repo, history, tag, family):
    case = history['cases'][tag]
    card = compile_recipe(case['original'], history['archive'], family, case['previous'], history['trigger'])
    ev.check(ev.digest(case['recipe']) == ev.digest(card), 'changed program')
    eco.native.site()
    eco.native.check_environment()
    eco.policy.require_timing_edit('PRE_GLOBAL_ROUTE_TCL', HOOK, hook=card['program'])
    config = path/'constraints/config.mk'
    lef = repo/ASSET
    hook = config.parent/HOOK
    suffix = edits(path, repo)
    ev.check(config.resolve() == config and lef.resolve() == lef and not hook.is_symlink() and
             hashlib.sha256(eco.physical._read(lef)).hexdigest() == LEF, 'unregistered router')
    before = eco.physical._read(config).decode()
    ev.check(all(k not in before for k in ['PRE_GLOBAL_ROUTE_TCL', 'POST_GLOBAL_ROUTE_TCL', 'TECH_LEF']),
             'existing intervention')
    with hook.open('x') as f:
        f.write(card['program'])
    config.write_text(before + suffix)
    return dict(proof=card['proof'], before=before, after=config.read_text(),
                script=eco.timing.digest(hook.read_text()), lef=LEF)
