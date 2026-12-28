"""Archive actual before-values outside disposable backend runs.

No action eligibility is inferred here. Bind an archived receipt to an
independently verified shared unit only when building a NEW registry.
"""
from hashlib import sha256
import json
from pathlib import Path
import re

from t2_tehm_effective_state import current_execution, unit_digest


def _check(ok):
    if not ok:
        raise ValueError('Mismatched pre-action receipt')


def _validate(data, ref):
    _check(sha256(data).hexdigest() == ref['sha256'])
    receipt = json.loads(data)
    run = Path(receipt['run_dir'])
    _check(run.name == ref['run_tag']
           and re.fullmatch(r'RUN_[A-Za-z0-9_-]+', run.name) and run.parent.name == 'backend'
           and receipt['status'] == 'PASS' and receipt['errors'] == []
           and receipt['project_config_sha256'] == ref['config_sha256']
           and receipt['manifest_sha256'] == ref['manifest_sha256']
           and isinstance(receipt['effective'], dict) and receipt['effective'])


def _measured(verdict):
    # The host also sets verification_stop=1 for fully measured check failures.
    # Never use a cached acceptance file by itself as a launch receipt.
    from t2a_runtime import terminal_status
    stop = verdict.get('verification_stop')
    if stop is None:
        return verdict.get('signoff_rc') in (None, 0)
    checks = verdict.get('acceptance') or {}
    return (type(stop) is int and stop == verdict.get('signoff_rc') == 1
            and verdict.get('accepted') is False and checks.get('accepted') is False
            and checks.get('unknown') == [] and checks.get('failed')
            and terminal_status(verdict) == 'NOT_ACCEPTED'
            and set(checks['failed']) == {k for k,v in checks['checks'].items() if v=='fail'})


def capture(project, entry, verdict, *, archive=None):
    """Call before *any* edit. Fail closed for evidence, leave ordinary repair available."""
    project = Path(project).resolve()
    unknown = dict(status='UNKNOWN', reason='unbound_pre_execution')
    try:
        tag = entry['pre_run_tag']
        if (not verdict or verdict.get('judged_run') != tag or verdict.get('final_layout') is not True
                or verdict.get('technical_signoff') or not _measured(verdict)):
            return unknown
        config = project/'constraints/config.mk'
        active = current_execution(project, config)
        if not active:
            return unknown
        src = Path(active['path'])
        _check(src == project/'backend'/tag/'effective-config.json' and src.resolve() == src)
        data = src.read_bytes()
        ref = dict(status='CAPTURED', run_tag=tag, action_id=entry['action_id'], sha256=active['sha256'],
                   manifest_sha256=sha256((project/'manifest.json').read_bytes()).hexdigest(),
                   config_sha256=sha256(config.read_bytes()).hexdigest())
        _validate(data, ref)
    except (OSError, KeyError, TypeError, AttributeError, ValueError):
        return unknown
    # Strictly content-addressed. Do not expose paths or full configs to the model.
    folder = Path(archive) if archive is not None else project/'reports/pre-execution'
    _check(folder.resolve() == folder.absolute())
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    dest = folder/(ref['sha256']+'.json')
    try:
        with dest.open('xb') as stream:
            stream.write(data)
    except FileExistsError:
        _check(not dest.is_symlink() and dest.is_file() and dest.read_bytes()==data)
    return ref


def historical_proof(unit, archive):
    """After independent import verification, prepare one historical_units entry.

    The archive directory is supplied by the operator, never read from a unit.
    Absence does not supply a value. A changed receipt invalidates the import.
    """
    raw = unit['raw_row']
    ref = raw.get('pre_execution_receipt') or {}
    if ref.get('status') in (None, 'UNKNOWN'):
        return None
    _check(ref['status']=='CAPTURED' and ref['run_tag']==raw['pre_run_tag']
           and ref['action_id']==raw['action_id'] and re.fullmatch('[a-f0-9]{64}', ref['sha256']))
    file = Path(archive).resolve()/(ref['sha256']+'.json')
    _check(file.resolve()==file and file.is_file())
    _validate(file.read_bytes(),ref)
    return dict(unit_sha256=unit_digest(unit), pre_execution=dict(path=str(file),sha256=ref['sha256']))
