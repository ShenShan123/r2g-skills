"""Read-only completeness checks for the two registered ASAP7 donor orders."""
from hashlib import sha256
import json
from pathlib import Path

from asap7_sta_audit import check, read, sha
from feedback_planner import digest, read_state


def _receipt(folder, name, task, action, parent=None):
    """Bind a step to its actual input layout and the exact parent receipt at launch."""
    raw = (folder/'result.json').read_bytes()
    row = json.loads(raw)
    check(row['name'] == name and folder.resolve() == folder and row['out'] == str(folder)
          and row['period_ps'] == task['period_ps'] and digest(row['action']) == digest(action)
          and row['strict'] == 'UNKNOWN' and row['binding'], f'wrong donor step {folder}')
    artifacts = row['artifacts']
    check({'inputs.json', 'constraint.sdc'} <= artifacts.keys()
          and artifacts['constraint.sdc'] == task['sdc_hash']
          and all(Path(k).name == k and sha(folder/k) == value for k,value in artifacts.items()),
          f'changed artifacts {folder}')
    inputs = read(folder/'inputs.json')
    pins = inputs['files']
    check(inputs['binding'] == row['binding'] and inputs['sdc'] == task['sdc']
          and pins[task['sdc']] == pins[str(folder/'constraint.sdc')] == task['sdc_hash'],
          f'wrong donor constraints {folder}')
    if parent is None:
        check(row['parent_sha256'] is None and inputs['source_odb'] == task['odb']
              and pins[task['odb']] == row['odb_sha256'] == task['odb_hash']
              and row['status'] == 'MEASURED', f'wrong donor start {folder}')
    else:
        previous, receipt = parent
        check(previous['binding'] == row['binding'] and inputs['source_odb'] == previous['odb']
              and previous['odb_sha256'] == pins[previous['odb']] == row['parent_sha256']
              and pins[str(Path(previous['out'])/'result.json')] == receipt,
              f'wrong donor parent {folder}')
    if row['status'] == 'MEASURED':
        read_state(row)
        db = folder/'trial.odb'
        check(row['odb'] == str(db) and sha(db) == row['odb_sha256'], f'changed layout {folder}')
    else:
        # An unsuccessful execution must still have its own bound receipt.
        check(row['status'] == 'UNKNOWN' and row['error'], f'invalid donor failure {folder}')
    return row, sha256(raw).hexdigest()


def _index(folder, name, task, definition):
    origin = _receipt(folder/'start', name, task, None)
    expected = []
    for order in definition['orders']:
        parent = origin
        prev = 'start'
        for key in order:
            # Match asap7_feedback_sources.needed, including a cap-only failure.
            deficits = read_state(parent[0])['deficits']
            kinds = ('slew','cap') if key == 'slew' else ('setup',)
            if not any(k.split('.')[1] in kinds for k in deficits):
                break
            tag = key if prev == 'start' else prev + '-' + key
            action = definition['actions'][key]
            trial, receipt = _receipt(folder/tag, name, task, action, parent)
            expected.append(dict(parent=prev, trial=tag, action=action,
                                 status=trial['status'], receipt=receipt))
            if trial['status'] != 'MEASURED' or not trial['area_ok'] or not trial['placement_ok']:
                break
            parent, prev = (trial, receipt), tag
    raw = (folder/'index.json').read_bytes()
    index = dict(name=name, group=task['group'], root_odb=task['odb_hash'],
                 strict='UNKNOWN', base=origin[1], transitions=expected)
    check(digest(json.loads(raw)) == digest(index), f'incomplete or changed donor index {name}')
    check({p.name for p in folder.iterdir() if p.is_dir()} == {'start', *(e['trial'] for e in expected)},
          f'unindexed donor branch {name}')
    return sha256(raw).hexdigest()


def verify_coverage(source_dir, definition):
    """Return the verified index hashes for pinning in a development registration."""
    root = Path(source_dir).resolve()
    try:
        raw = (root/'registration.json').read_bytes()
        check(sha256(raw).hexdigest() == (root/'sha256').read_text().strip()
              and digest(json.loads(raw)) == digest(definition), 'changed donor definition')
        check(definition['tasks'] and set(definition['actions']) == {'setup','slew'}
              and sorted(definition['orders']) == [['setup','slew'],['slew','setup']],
              'expected both donor orders')
        result = {}
        for name,task in definition['tasks'].items():
            check(name and Path(name).name == name and name != '..', 'invalid donor name')
            result[name] = _index(root/name, name, task, definition)
        return result
    except (OSError, KeyError, TypeError, AttributeError) as exc:
        raise ValueError(f'missing or malformed donor evidence: {exc}') from exc
