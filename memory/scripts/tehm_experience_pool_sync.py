#!/usr/bin/env python3
"""Incrementally collect declared shared packages and committed LC writes.

Never scrapes running attempts, repairs annotations or changes experiment
bindings. Historical verifications are recorded as such, not freshly asserted.
"""
import argparse
import importlib.util
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tehm.experience_pool import Pool, sha, stable, atomic_json


def read(path):
    return json.loads(Path(path).read_text())


def lines(path):
    return [json.loads(s) for s in Path(path).read_text().splitlines() if s.strip()]


def pin(inputs, path, expected=None):
    path = Path(path).resolve(); actual = sha(path.read_bytes())
    if expected and expected != actual:
        raise ValueError('frozen input changed: ' + str(path))
    inputs[str(path)] = actual
    return path


def metadata(units, annotations=(), index=None, origins=None):
    ann = {u['unit_id']: u for p in annotations for u in lines(p)}
    indexed = {}
    for e in (index or {}).get('entries', []):
        indexed.setdefault(e.get('unit_id'), set()).add((e.get('source_group'), e.get('ip_family')))
    result = {}
    for u in units:
        uid = u['unit_id']; a = ann.get(uid, {}).get('identity') or {}
        def value(k):
            v = a.get(k) or {}
            return v.get('value') if v.get('status') == 'KNOWN' else None
        group, family = value('source_group'), value('ip_family')
        pairs = indexed.get(uid) or set()
        if len(pairs) == 1:
            g, f = next(iter(pairs)); group = group or g; family = family or f
        did = u.get('source_handoff_id') or (u.get('identity') or {}).get('design')
        origin = (origins or {}).get(did) or {}
        group = group or origin.get('repository')
        family = family or origin.get('verified_ip_key')
        result[uid] = {'source_design': did, 'source_group': group, 'ip_family': family,
                       'rtl_hashes': origin.get('core_rtl_hashes') or [],
                       'identity_basis': 'original annotation/index and exact origin registry; no author-name inference',
                       'evidence_status': 'RECORDED_SOURCE_ANNOTATION', 'execution_authority': False}
    return result


def verifier_receipt(receipt, annotation, source):
    r = read(receipt)
    if r.get('gate') != 'PASS' or r.get('critical') != 0:
        raise ValueError('annotation did not pass its verifier')
    i = r.get('inputs') or {}
    if i.get('annotation_sha256') != sha(annotation.read_bytes()) or i.get('source_export_sha256') != sha(source.read_bytes()):
        raise ValueError('verifier receipt is not bound to annotation and source')
    if r.get('records') != len(lines(source)):
        raise ValueError('verifier receipt record coverage mismatch')
    return r


def source_manifest(manifest, source):
    """DEV exporters bind bytes in the verifier, neutral exporters in manifest."""
    sm = read(manifest)
    if 'export_sha256' in sm:
        if sm['export_sha256'] != sha(source.read_bytes()):
            raise ValueError('write source manifest mismatch')
    elif sm.get('schema') != 'ann-v2-devhist-candidate-v1':
        raise ValueError('source manifest has no recognized hash binding')
    if sm.get('units') != len(lines(source)):
        raise ValueError('write source manifest coverage mismatch')
    return sm


def load_runtime(plan, inputs):
    runtime = Path(plan['runtime']).resolve()
    for rel, expected in plan['runtime_pins'].items():
        pin(inputs, runtime/rel, expected)
    sys.path[:0] = [str(runtime/'memory/scripts'), str(runtime/'memory')]
    spec = importlib.util.spec_from_file_location('pool_shared_builder', runtime/'memory/scripts/t2_shared_history.py')
    shared = importlib.util.module_from_spec(spec); spec.loader.exec_module(shared)
    # Standalone verifier has no dependency on another tehm package's __path__.
    spec = importlib.util.spec_from_file_location('pool_authority_verifier', runtime/'memory/tehm/shared_import.py')
    verify = importlib.util.module_from_spec(spec); spec.loader.exec_module(verify)
    return shared, verify


def shared_package(pool, spec, common, SH, V):
    p = Path(spec['units']).resolve(); manifest = Path(spec['manifest']).resolve()
    man = read(manifest); units = lines(p); inputs = dict(common)
    pin(inputs, p, man['units_sha256']); pin(inputs, manifest)
    if man.get('units') != len(units):
        raise ValueError('shared manifest unit count mismatch')
    annotations = []
    for name, expected in (man.get('inputs') or {}).items():
        pin(inputs, name, expected)
        if Path(name).name == 'ann_v2_dev.jsonl':
            annotations.append(Path(name))
    origins = {}
    if spec.get('origin_registry'):
        rp = pin(inputs, spec['origin_registry']); origins = read(rp)
    index = None
    if spec.get('index'):
        ip = pin(inputs, spec['index']); index = read(ip)
    md = metadata(units, annotations, index, origins)
    if spec.get('native_export'):
        ep = pin(inputs, spec['native_export']); exports = {u['unit_id']: u for u in lines(ep)}
        if set(exports) != {u['unit_id'] for u in units}:
            raise ValueError('native export coverage mismatch')
        for original in SH.tehm_view(units):
            export = exports[original['unit_id']]
            if {k:v for k,v in export.items() if k!='shared_evidence_proof'} != original:
                raise ValueError('native export differs from shared package')
            V.verified_label(export)
            md[original['unit_id']].update(evidence_status='ORIGINAL_IMPORT_AUTHORITY_RECHECKED',
                                         import_proof=export['shared_evidence_proof'])
            auth = pin(inputs, export['shared_evidence_proof']['authority'], export['shared_evidence_proof']['authority_sha256'])
            # Keep a local byte copy of the proof dependencies, not just their paths.
            for name, expected in read(auth).get('files', {}).items():
                pin(inputs, name, expected)
    return pool.ingest(name=spec['name'], role=spec['role'], units=units, inputs=inputs, metadata=md)


def sync(pool, plan_path):
    plan_path = Path(plan_path).resolve(); plan = read(plan_path)
    common = {}; pin(common, plan_path)
    SH, V = load_runtime(plan, common)
    receipts = []
    for spec in plan.get('shared_packages', []):
        receipts.append(shared_package(pool, spec, common, SH, V))
    if plan.get('learning_curve'):
        root = Path(plan['learning_curve']); head = read(root/'growth/head.json')
        # Only committed versions named by this head can contribute writes.
        commits = {}
        v = head['version']
        while v != 'v000':
            c = read(root/'growth/versions'/v/'commit.json')
            if c.get('status') != 'COMMITTED':
                raise ValueError('noncommitted growth version')
            commits[c['step']] = (v, c); v = c['parent_version']
        reg = read(root/'registration.json'); split = root/'split-contract.json'
        total = positive = 0
        for step, (v, commit) in sorted(commits.items(), key=lambda item:item[1][0]):
            work = root/'growth/writes'/step; receipt = read(work/'receipt.json')
            if receipt.get('status') != 'COMMITTED' or receipt.get('version') != v:
                raise ValueError('write receipt/version ownership mismatch')
            source, ann = work/'source/source_export.jsonl', work/'ann/ann_v2_dev.jsonl'
            report, overrides = work/'verification.json', work/'overrides.json'
            verifier_receipt(report, ann, source)
            source_manifest(work/'source/source_manifest.json', source)
            us, _ = SH.build([source], [ann], read(split)['split'], 't2', read(overrides))
            admitted = sum(u['shared_label']['admitted'] for u in us)
            if len(us) != commit['units'] or admitted != commit['admitted']:
                raise ValueError('reconstructed write differs from committed growth')
            inputs = dict(common)
            for path in [source,ann,report,overrides,work/'source/source_manifest.json',work/'receipt.json',
                         root/'growth/versions'/v/'commit.json',split]:
                pin(inputs, path)
            md = metadata(us, [ann])
            for m in md.values():
                m.update(evidence_status='RECORDED_BOUND_VERIFIER_PASS', annotation=str(ann),
                         verification_receipt=str(report), overrides=str(overrides), growth_version=v)
            receipts.append(pool.ingest(name='LC-v1/'+v, role='LC_LEARN', units=us, inputs=inputs, metadata=md))
            total += len(us); positive += admitted
        if total != head['written_units'] or positive != head['written_admitted']:
            raise ValueError('growth totals do not reconcile to head')
    result = {'schema':'tehm-experience-pool-sync-v1','source_plan':str(plan_path),
              'source_plan_sha256':sha(plan_path.read_bytes()), 'receipts':receipts,
              'verification':pool.verify(), 'model_requests':0, 'EDA_flows':0,
              'native_runtime_bindings_changed':False}
    result['snapshot'] = pool.snapshot()
    (pool.root/'receipts').mkdir(exist_ok=True)
    output = pool.root/'receipts'/('sync-'+sha(result)+'.json')
    atomic_json(output, result)
    atomic_json(pool.root/'latest-sync.json', {'receipt':str(output),'sha256':sha(output.read_bytes()),
                                             'snapshot':result['snapshot']})
    return result


if __name__=='__main__':
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--pool',type=Path,required=True);ap.add_argument('--plan',type=Path,required=True)
    a=ap.parse_args();r=sync(Pool(a.pool),a.plan)
    print(json.dumps({'receipts':len(r['receipts']),'new_experiences':sum(x['new_experiences'] for x in r['receipts']),
                      'summary':r['verification'],'snapshot':r['snapshot']},ensure_ascii=False,indent=2))
