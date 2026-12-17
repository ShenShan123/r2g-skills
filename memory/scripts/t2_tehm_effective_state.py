"""Version-bound preconditions, independent of success/admission annotations.

An omitted setting is not an unknown value when the exact ORFS declaration is
bound. Historical omissions need their own hash-bound toolchain provenance;
they never borrow the current tool's default merely because a knob has a name.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path


REGISTRY = Path(__file__).with_name('figure2-effective-defaults.json')


def unit_digest(unit):
    return hashlib.sha256(json.dumps(unit, sort_keys=True, separators=(',', ':'),
                                     allow_nan=False).encode()).hexdigest()


def load_registry():
    registry = json.loads(REGISTRY.read_text())
    if registry.get('schema') != 'figure2-effective-defaults-v1':
        raise ValueError('Unregistered effective-defaults schema')
    def local_path(name):
        if Path(name).is_absolute():
            return name
        home=os.environ.get('FLOW_HOME')
        if not home and not os.environ.get('ORFS_ROOT'):
            raise ValueError('Set FLOW_HOME or ORFS_ROOT to the pinned ORFS checkout')
        flow=Path(home) if home else Path(os.environ['ORFS_ROOT'])/'flow'
        return str((flow/name).resolve())
    registry['variables_file']=local_path(registry['variables_file'])
    source = Path(registry['variables_file'])
    if hashlib.sha256(source.read_bytes()).hexdigest() != registry['variables_sha256']:
        raise ValueError('Frozen ORFS defaults declaration changed')
    for key, specification in registry.get('literal_file_knobs', {}).items():
        if key != 'ADDER_MAP_FILE':
            raise ValueError('Unregistered literal config field')
        specification['path']=local_path(specification['path'])
        contents=Path(specification['path']).read_bytes()
        if hashlib.sha256(contents).hexdigest()!=specification['sha256']:
            raise ValueError('Frozen adder technology map changed')
    return registry


def current_execution(project, config_path):
    """Only the active, configuration-bound run can supply current values."""
    project=Path(project)
    try:
        pointer=json.loads((project/'backend/.r2g_signoff_run').read_text())
        run=Path(pointer['run_dir']).resolve()
        if (run.parent!=(project/'backend').resolve() or not run.name.startswith('RUN_')
                or pointer.get('run_tag')!=run.name):return None
        path=run/'effective-config.json';raw=path.read_bytes();receipt=json.loads(raw)
        if (receipt.get('status')!='PASS' or receipt.get('errors') or receipt.get('run_dir')!=str(run) or
            receipt.get('project_config_sha256')!=hashlib.sha256(Path(config_path).read_bytes()).hexdigest()):
            return None
        return {'values':receipt['effective'],'path':str(path),'sha256':hashlib.sha256(raw).hexdigest()}
    except (OSError,ValueError,KeyError,TypeError):
        return None


def resolve(cfg, knobs, registry, *, historical_unit=None, execution=None):
    """Return value AND authority; UNKNOWN is never converted to a default."""
    result = {}
    for knob in knobs:
        literal = registry.get('literal_file_knobs', {}).get(knob)
        if literal:
            result[knob]=resolve_literal_file(knob,cfg,literal,registry,historical_unit,execution)
            continue
        if knob in cfg:
            raw = cfg[knob]
            source = 'explicit_config'
            bound = True
        else:
            source = 'bound_effective_execution'
            bound = True
            if historical_unit is not None:
                proof = registry.get('historical_units', {}).get(historical_unit['unit_id'])
                bound = bool(proof and proof.get('unit_sha256') == unit_digest(historical_unit))
                execution=None
                if bound and proof.get('pre_execution'):
                    ref=proof['pre_execution'];path=Path(ref['path']);data=path.read_bytes()
                    if hashlib.sha256(data).hexdigest()!=ref['sha256']:
                        raise ValueError('Historical effective-state receipt changed')
                    receipt=json.loads(data)
                    if receipt.get('status')=='PASS' and not receipt.get('errors'):
                        execution={'values':receipt.get('effective',{}),**ref}
            effective=(execution or {}).get('values',{}).get(knob) or {}
            raw=effective.get('value') if bound and effective.get('origin') not in (None,'undefined') else None
            if raw is not None and effective.get('origin')=='file':
                try:
                    if float(raw)==registry.get('defaults',{}).get(knob):source='hash_bound_orfs_default'
                except (TypeError,ValueError):pass
        try:
            number = float(raw) if not isinstance(raw, bool) else float('nan')
        except (ValueError, TypeError):
            number = float('nan')
        if not math.isfinite(number):
            result[knob] = {'status':'UNKNOWN', 'value':None,
                'reason':'historical_toolchain_unbound' if not bound else 'effective_value_unresolved'}
        else:
            result[knob] = {'status':'KNOWN', 'value':number, 'source':source}
            if source != 'explicit_config':
                result[knob].update(execution_receipt=(execution or {}).get('path'),
                                    execution_sha256=(execution or {}).get('sha256'))
            if source == 'hash_bound_orfs_default':
                result[knob].update(variables_file=registry['variables_file'],
                                    variables_sha256=registry['variables_sha256'])
    return result

def resolve_literal_file(knob,cfg,literal,registry,historical_unit,execution):
    """Require an executed literal, and only admit the pinned map or its empty override."""
    unknown={'status':'UNKNOWN','value':None,'reason':'unbound_literal_file'}
    if historical_unit is not None:
        proof=registry.get('historical_units',{}).get(historical_unit['unit_id']) or {}
        if proof.get('unit_sha256')!=unit_digest(historical_unit) or not proof.get('pre_execution'):
            return unknown
        ref=proof['pre_execution']
        contents=Path(ref['path']).read_bytes()
        if hashlib.sha256(contents).hexdigest()!=ref['sha256']:
            raise ValueError('Historical effective-state receipt changed')
        receipt=json.loads(contents)
        if receipt.get('status')!='PASS' or receipt.get('errors'):
            return unknown
        execution={'values':receipt['effective'],**ref}
    if not execution or not execution.get('path') or not execution.get('sha256'):
        return unknown
    effective=execution.get('values',{}).get(knob) or {}
    value=effective.get('value')
    if (effective.get('origin') not in ('file','command line') or value not in ('',literal['path'])
            or (knob in cfg and cfg[knob]!=value)):
        return unknown
    contents=Path(literal['path']).read_bytes()
    if hashlib.sha256(contents).hexdigest()!=literal['sha256']:
        raise ValueError('Frozen adder technology map changed')
    return {'status':'KNOWN','value':value,'source':'bound_effective_literal',
            'execution_receipt':execution['path'],'execution_sha256':execution['sha256'],
            'technology_map_sha256':literal['sha256']}
