"""Export a clean maintenance checkout, never the contents of another experiment."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import sys

SOURCE = Path(__file__).resolve().parents[1]
BRANCH = 'maint/tehm-runtime'
WORKSPACE = Path('/data1/zhangdy/Typed-Executable-Hardware-Memory/experiments')
MAINTENANCE = WORKSPACE / 'runtime'
RUNS = WORKSPACE / 'runs'
EXPORT = ('memory', 'r2g-skills/signoff-loop', 'r2g-skills/def-graph/scripts/flow',
          'tools/freeze_runtime.py', ':(exclude)memory/evaluation',
          ':(exclude)memory/fixtures')


def check_signoff(code):
    flow = code / 'r2g-skills/signoff-loop/scripts/flow'
    gate = code / 'r2g-skills/def-graph/scripts/flow/signoff_gate.py'
    for path in (gate, flow/'run_strict_signoff.sh', flow/'stage_artifacts.py',
                 flow/'effective_stages.py', flow.parent/'reports/acceptance_check.py'):
        if not path.is_file() or not path.resolve().is_relative_to(code.resolve()):
            raise ValueError(f'Incomplete strict signoff runtime: {path}')
    subprocess.run([sys.executable, '-B', gate, '--help'], check=True,
                   stdout=subprocess.DEVNULL, timeout=20)


def _git(*args):
    return subprocess.check_output(['git', '-C', str(SOURCE), *args], text=True)


def _source_state():
    if SOURCE != MAINTENANCE or SOURCE.resolve() != MAINTENANCE:
        raise ValueError('Use the registered experiment maintenance worktree')
    rev = _git('rev-parse', 'HEAD').strip()
    # Tracked changes anywhere still invalidate the maintenance revision.
    # Untracked helpers outside the archive cannot contribute any bytes.
    if (_git('branch', '--show-current').strip() != BRANCH
            or _git('status', '--porcelain', '--untracked-files=no')
            or _git('ls-files', '-z', '--others', '--exclude-standard', '--', *EXPORT)):
        raise ValueError(f'Use a clean {BRANCH} checkout')
    expected = set()
    for row in _git('ls-files', '-z', '--stage', '--', *EXPORT).split('\0'):
        if not row:
            continue
        metadata, name = row.split('\t', 1)
        if metadata.split()[0] not in ('100644', '100755'):
            raise ValueError(f'Unsupported code link or submodule: {name}')
        expected.add(name)
    if not expected:
        raise ValueError('Empty runtime export')
    return rev, expected


def export(destination):
    destination = Path(destination)
    if not destination.is_absolute() and len(destination.parts) == 1:
        destination = RUNS / destination
    if (not destination.name or destination.name in ('.', '..') or
            destination.parent != RUNS or destination.resolve() != destination):
        raise ValueError('Choose a fresh run name immediately under '+str(RUNS))
    rev, expected = _source_state()
    destination.mkdir(parents=True, exist_ok=False)
    code = destination / 'code'
    code.mkdir()
    with tempfile.TemporaryFile() as stream:
        subprocess.run(['git', '-C', str(SOURCE), 'archive', '--format=tar', rev, *EXPORT],
                       check=True, stdout=stream)
        stream.seek(0)
        subprocess.run(['tar', '-xf', '-', '-C', str(code)], stdin=stream, check=True)
    hashes = {}
    directories = [code]
    for p in sorted(code.rglob('*')):
        if p.is_symlink():
            raise ValueError(f'External code link: {p}')
        if p.is_dir():
            directories.append(p)
            continue
        if not p.is_file() or p.stat().st_nlink != 1:
            raise ValueError(f'Unsupported runtime entry: {p}')
        hashes[str(p.relative_to(code))] = hashlib.sha256(p.read_bytes()).hexdigest()
        p.chmod(p.stat().st_mode & ~0o222)
    if set(hashes) != expected or _source_state() != (rev, expected):
        raise ValueError('Runtime file set or maintenance revision changed during export')
    for p in reversed(directories):
        p.chmod(p.stat().st_mode & ~0o222)
    check_signoff(code)
    receipt = dict(source=str(SOURCE), destination=str(destination), branch=BRANCH, revision=rev, files=hashes)
    manifest = destination / 'snapshot.json'
    with manifest.open('x') as f:
        f.write(json.dumps(receipt, indent=2) + '\n')
    manifest.chmod(manifest.stat().st_mode & ~0o222)
    print(rev, len(hashes), code)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('destination', type=Path)
    export(parser.parse_args().destination)
