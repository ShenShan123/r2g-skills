"""Export a clean maintenance checkout, never the contents of another experiment."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import sys

SOURCE = Path(__file__).resolve().parents[1]


def check_signoff(code):
    flow = code / 'r2g-skills/signoff-loop/scripts/flow'
    gate = code / 'r2g-skills/def-graph/scripts/flow/signoff_gate.py'
    for path in (gate, flow/'run_strict_signoff.sh', flow/'stage_artifacts.py',
                 flow/'effective_stages.py', flow.parent/'reports/acceptance_check.py'):
        if not path.is_file() or not path.resolve().is_relative_to(code.resolve()):
            raise ValueError(f'Incomplete strict signoff runtime: {path}')
    subprocess.run([sys.executable, '-B', gate, '--help'], check=True,
                   stdout=subprocess.DEVNULL, timeout=20)


def export(destination):
    def git(*args):
        return subprocess.check_output(['git', '-C', str(SOURCE), *args], text=True).strip()

    if git('branch', '--show-current') != 'maint/tehm-runtime' or git('status', '--porcelain'):
        raise ValueError('Use a clean maint/tehm-runtime checkout')
    rev = git('rev-parse', 'HEAD')
    destination.mkdir(parents=True, exist_ok=False)
    code = destination / 'code'
    code.mkdir()
    with tempfile.TemporaryFile() as stream:
        subprocess.run(['git', '-C', str(SOURCE), 'archive', '--format=tar', rev,
                        'memory', 'r2g-skills/signoff-loop', 'r2g-skills/def-graph/scripts/flow',
                        'tools/freeze_runtime.py',
                        ':(exclude)memory/evaluation', ':(exclude)memory/fixtures'],
                       check=True, stdout=stream)
        stream.seek(0)
        subprocess.run(['tar', '-xf', '-', '-C', str(code)], stdin=stream, check=True)
    check_signoff(code)
    hashes = {}
    for p in sorted(code.rglob('*')):
        if p.is_symlink():
            raise ValueError(f'External code link: {p}')
        if p.is_file():
            hashes[str(p.relative_to(code))] = hashlib.sha256(p.read_bytes()).hexdigest()
            p.chmod(p.stat().st_mode & ~0o222)
    receipt = dict(source=str(SOURCE), revision=rev, files=hashes)
    (destination / 'snapshot.json').write_text(json.dumps(receipt, indent=2) + '\n')
    print(rev, len(hashes), code)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('destination', type=Path)
    export(parser.parse_args().destination.resolve())
