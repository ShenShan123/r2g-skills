#!/usr/bin/env python3
"""Manage the append-only unified TEHM neutral experience pool."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tehm.experience_pool import Pool, sha


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--pool', required=True, type=Path)
    sub = p.add_subparsers(dest='command', required=True)
    for command in ('stats','verify','snapshot'):
        sub.add_parser(command)
    add = sub.add_parser('append')
    add.add_argument('--units', type=Path, required=True)
    add.add_argument('--name', required=True)
    add.add_argument('--role', required=True)
    add.add_argument('--metadata', type=Path)
    export = sub.add_parser('export')
    export.add_argument('--out', type=Path, required=True)
    export.add_argument('--platform')
    export.add_argument('--target', type=Path)
    export.add_argument('--exclude-role', action='append', default=[])
    a = p.parse_args(); pool = Pool(a.pool)
    if a.command == 'stats':
        result = pool.summary()
    elif a.command == 'verify':
        result = pool.verify()
    elif a.command == 'snapshot':
        result = pool.snapshot()
    elif a.command == 'append':
        data = a.units.read_bytes()
        units = [json.loads(s) for s in data.decode().splitlines() if s.strip()]
        inputs = {str(a.units.resolve()): sha(data)}
        metadata = {}
        if a.metadata:
            b = a.metadata.read_bytes(); inputs[str(a.metadata.resolve())] = sha(b)
            metadata = json.loads(b)
        result = pool.ingest(name=a.name, role=a.role, units=units, inputs=inputs, metadata=metadata)
    else:
        result = pool.export(a.out, platform=a.platform,
                             target=json.loads(a.target.read_text()) if a.target else None,
                             exclude_roles=a.exclude_role)
    if a.command == 'export':
        result = {**{k:v for k,v in result.items() if k!='dropped'},
                  'dropped_records':len(result['dropped']),
                  'full_manifest':str((a.out/'manifest.json').resolve())}
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
