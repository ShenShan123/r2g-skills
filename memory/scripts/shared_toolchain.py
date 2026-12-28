"""Bind the shared EDA inputs of a registered comparison, independent of task paths."""
from hashlib import sha256
import json
from pathlib import Path
import re


def bindings(pins, root, tools, platform):
    """Select actual registered tool inputs, never RTL or per-arm working files."""
    selected = {}
    for name, digest in pins.items():
        path = Path(name)
        if any(path.is_relative_to(tools/p) for p in (
                'tehm-toolchain','OpenROAD-flow-scripts-clean/flow/scripts',
                'OpenROAD-flow-scripts-clean/flow/platforms')):
            key = 'tools/' + str(path.relative_to(tools))
        elif path.is_relative_to(root/'orfs/flow') or path in (
                root/'inputs/checker.json', root/'inputs/env.local.sh'):
            key = str(path.relative_to(root))
        else:
            continue
        if key in selected or '..' in path.parts or not re.fullmatch(r'[0-9a-f]{64}', digest):
            raise ValueError('Invalid shared input: '+key)
        selected[key] = (path, digest)
    required = {'orfs/flow/Makefile', 'orfs/flow/scripts/cts.tcl',
                'tools/tehm-toolchain/openroad-matched/bin/openroad',
                'tools/tehm-toolchain/yosys/bin/yosys',
                'tools/tehm-toolchain/yosys/bin/yosys-abc'}
    if platform == 'asap7':
        required.update({'tools/tehm-toolchain/sta/bin/sta', 'tools/tehm-toolchain/klayout/bin/klayout.bin',
                         'orfs/flow/platforms/asap7/config.mk'})
    elif platform == 'sky130hd':
        required.update({'inputs/checker.json','inputs/env.local.sh',
                         'tools/OpenROAD-flow-scripts-clean/flow/platforms/sky130hd/config.mk'})
    else:
        raise ValueError('Unregistered toolchain profile')
    if required - selected.keys():
        raise ValueError('Missing shared inputs: '+str(sorted(required - selected.keys())))
    return selected


def identity(pins, root, tools, platform, *, recheck=False):
    selected = bindings(pins, root, tools, platform)
    if recheck:
        for path, expected in selected.values():
            h = sha256()
            with path.open('rb') as stream:
                for chunk in iter(lambda: stream.read(1 << 20), b''):
                    h.update(chunk)
            if h.hexdigest() != expected:
                raise ValueError('Shared tool drift: '+str(path))
    stable = {key: value for key, (_, value) in selected.items()}
    return sha256(json.dumps([platform, stable], sort_keys=True).encode()).hexdigest()


def matched(expected, *rows):
    return bool(rows and isinstance(expected, str) and re.fullmatch('[0-9a-f]{64}', expected)
                and all(r.get('toolchain_before') == r.get('toolchain_after') == expected for r in rows))
