"""Resolve archived input names without rewriting receipts or choosing by basename.

Use RUNS, POOL, EXTERNAL and RUNTIME for new locations.  Only inputs from
archived receipts should pass through relocated().  The caller still verifies
the original hash before using the data.
"""
from pathlib import Path


_HOMES = (Path('/data1/zhangdy'), Path('/data2/zhangdy'))
WORKSPACE = _HOMES[0] / 'Typed-Executable-Hardware-Memory/experiments'
RUNS = WORKSPACE / 'runs'
RUNTIME = WORKSPACE / 'runtime'
EXTERNAL = WORKSPACE / 'external'
POOL = WORKSPACE / 'pool'
ARCHIVE = WORKSPACE / 'archive'
_ROOTS = {
    'tehm-experiments': RUNS,
    'tehm-runtime': RUNTIME,
    'tehm-integration-external': EXTERNAL,
    'tehm-memory': POOL,
}
LEGACY_EXTERNAL = _HOMES[0] / 'tehm-integration-external'
LEGACY_RUNS = _HOMES[0] / 'tehm-experiments'


def relocated(path):
    """Map known legacy roots only, retaining every component of the relative name.

    During a move the old root may still be the sole location. Never pick a
    different tree just because a file went missing, or guess which of two
    distinct copies is authoritative. Unrelated inputs keep their path.
    """
    path = Path(path)
    if '..' in path.parts:
        raise ValueError(f'Parent traversal in experiment input: {path}')
    for legacy, destination in _ROOTS.items():
        for root in (destination, *[home / legacy for home in _HOMES]):
            if not path.is_relative_to(root):
                continue
            chosen = destination
            if root != destination and (root.exists() or root.is_symlink()):
                if destination.exists() or destination.is_symlink():
                    if not root.samefile(destination):
                        raise ValueError(f'Ambiguous experiment roots: {root} and {destination}')
                else:
                    chosen = root
            if chosen.is_symlink():
                raise ValueError(f'Linked experiment root: {chosen}')
            result = chosen / path.relative_to(root)
            if not result.resolve().is_relative_to(chosen.resolve()):
                raise ValueError(f'Experiment input escapes its root: {path}')
            return result
    return path


def relocated_pins(*mappings):
    """Translate input keys only. Pin comparisons remain the caller's responsibility."""
    pins = {}
    for mapping in mappings:
        for original, digest in mapping.items():
            key = str(relocated(original))
            if key in pins and pins[key] != digest:
                raise ValueError(f'Conflicting input pins after migration: {key}')
            pins[key] = digest
    return pins


def verify_migrated_inputs(paths):
    """Use archived digests when a source predates this workspace.

    New inputs are bound by their own registration. Neither the archive nor
    the frozen inputs are rewritten when historical names are relocated.
    """
    import hashlib
    import json
    targets = [Path(p) for p in paths if Path(p).is_relative_to(RUNS)]
    if not targets:
        return
    archived = json.loads((ARCHIVE/'input-digests.json').read_bytes())
    for path in targets:
        relative = str(path.relative_to(RUNS))
        if relative in archived and hashlib.sha256(path.read_bytes()).hexdigest() != archived[relative]:
            raise ValueError('Archived experiment input changed: '+relative)
