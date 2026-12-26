from pathlib import Path
import importlib.util
import json
import pytest
import subprocess
import sys


ROOT=Path(__file__).resolve().parents[2]
spec=importlib.util.spec_from_file_location("freeze_runtime", ROOT/"tools/freeze_runtime.py")
freeze=importlib.util.module_from_spec(spec)
spec.loader.exec_module(freeze)


def test_gate_dependency(tmp_path):
    freeze.check_signoff(ROOT)
    with pytest.raises(ValueError,match='signoff_gate'):
        freeze.check_signoff(tmp_path)


def test_missing_gate_is_a_technical_stop(tmp_path):
    shell=Path("r2g-skills/signoff-loop/scripts/flow/run_strict_signoff.sh")
    target=tmp_path/shell
    target.parent.mkdir(parents=True)
    target.write_bytes((ROOT/shell).read_bytes())
    p=subprocess.run(['bash',target,tmp_path],capture_output=True,text=True)
    assert p.returncode==76 and 'missing strict gate' in p.stderr
    assert not (tmp_path/'reports').exists()


def _git(repo, *args):
    return subprocess.check_output(['git', '-C', repo, *args], text=True).strip()


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    """A real Git archive with only the dependencies needed by the freeze gate."""
    repo = tmp_path/'maintenance'
    repo.mkdir()
    _git(repo, 'init', '-q', '-b', 'maint/tehm-runtime')
    for name in ('tools/freeze_runtime.py', 'memory/scripts/engineer_component_dev.py',
                 'r2g-skills/def-graph/scripts/flow/signoff_gate.py',
                 'r2g-skills/signoff-loop/scripts/flow/run_strict_signoff.sh',
                 'r2g-skills/signoff-loop/scripts/flow/stage_artifacts.py',
                 'r2g-skills/signoff-loop/scripts/flow/effective_stages.py',
                 'r2g-skills/signoff-loop/scripts/reports/acceptance_check.py'):
        p = repo/name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes((ROOT/name).read_bytes())
    (repo/'other.txt').write_text('tracked')
    _git(repo, 'add', '.')
    _git(repo, '-c', 'user.name=fixture', '-c', 'user.email=fixture@example.org',
         'commit', '-qm', 'snapshot')
    monkeypatch.setattr(freeze, 'SOURCE', repo)
    monkeypatch.setattr(freeze, 'MAINTENANCE', repo)
    monkeypatch.setattr(freeze, 'RUNS', tmp_path)
    return repo


def _validate(package):
    # Resolve only the omitted fixture dependencies from the local test checkout.
    return subprocess.run([sys.executable, '-B', '-c',
        "import sys; sys.path[:0] = sys.argv[1:]; import engineer_component_dev as dev; "
        "print(dev.validate_code())", package/'code/memory/scripts', ROOT/'memory/scripts',
        ROOT/'memory', ROOT/'r2g-skills/signoff-loop/scripts/flow'],
        cwd=package, text=True, capture_output=True, timeout=30)


def test_outside_untracked_is_not_exported(checkout, tmp_path):
    (checkout/'tools/portfolio_parallel_expand.py').write_text('untracked')
    target = tmp_path/'snapshot'
    freeze.export(target)
    assert not (target/'code/tools/portfolio_parallel_expand.py').exists()
    assert (checkout/'tools/portfolio_parallel_expand.py').read_text() == 'untracked'
    result = _validate(target)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == _git(checkout, 'rev-parse', 'HEAD')
    assert not list((target/'code').rglob('*.pyc'))
    with pytest.raises(FileExistsError):
        freeze.export(target)


@pytest.mark.parametrize('change', ['branch', 'tracked', 'staged', 'untracked', 'link'])
def test_dirty_or_wrong_checkout_fails(checkout, tmp_path, change):
    if change == 'branch':
        _git(checkout, 'switch', '-qc', 'scratch')
    elif change == 'tracked':
        (checkout/'other.txt').write_text('dirty outside export')
    elif change == 'staged':
        (checkout/'tools/freeze_runtime.py').write_text('changed')
        _git(checkout, 'add', 'tools/freeze_runtime.py')
    elif change == 'link':
        (checkout/'memory/scripts/link').symlink_to(tmp_path)
        _git(checkout, 'add', 'memory/scripts/link')
        _git(checkout, '-c', 'user.name=fixture', '-c', 'user.email=fixture@example.org',
             'commit', '-qm', 'linked code')
    else:
        (checkout/'memory/scripts/untracked.py').write_text('untracked')
    with pytest.raises(ValueError):
        freeze.export(tmp_path/'snapshot')
    assert not (tmp_path/'snapshot/snapshot.json').exists()


@pytest.mark.parametrize('change', [
    'extra', 'pyc', 'missing', 'changed', 'link', 'linked_dir', 'linked_root',
    'hardlink', 'empty_manifest',
])
def test_reject_runtime_drift_before_import(checkout, tmp_path, change):
    target = tmp_path/'snapshot'
    freeze.export(target)
    code = target/'code'
    tools = code/'tools'
    tools.chmod(0o700)
    script = tools/'freeze_runtime.py'
    if change == 'extra':
        scripts = code/'memory/scripts'
        scripts.chmod(0o700)
        (scripts/'engineer_executor.py').write_text('raise RuntimeError("shadow loaded")')
    elif change == 'pyc':
        (tools/'extra.pyc').write_bytes(b'additional bytecode')
    elif change == 'missing':
        script.unlink()
    elif change == 'changed':
        script.chmod(0o600)
        script.write_text('changed')
    elif change == 'link':
        script.unlink()
        script.symlink_to(checkout/'tools/freeze_runtime.py')
    elif change == 'linked_dir':
        (tools/'external').symlink_to(checkout, target_is_directory=True)
    elif change == 'linked_root':
        other = tmp_path/'other'
        other.mkdir()
        (other/'code').symlink_to(code, target_is_directory=True)
        target = other
    elif change == 'hardlink':
        (tmp_path/'alias').hardlink_to(script)
    else:
        receipt = target/'snapshot.json'
        info = json.loads(receipt.read_bytes())
        info['files'] = {}
        receipt.chmod(0o600)
        receipt.write_text(json.dumps(info))
    result = _validate(target)
    assert result.returncode and 'ValueError: Runtime' in result.stderr, result.stderr
    assert 'shadow loaded' not in result.stderr


def test_reject_export_outside_registered_workspace(checkout, tmp_path, monkeypatch):
    for path in (tmp_path.parent/'outside', tmp_path/'existing'/'code', Path('../escape')):
        with pytest.raises(ValueError, match='fresh run'):
            freeze.export(path)
    monkeypatch.setattr(freeze, 'MAINTENANCE', tmp_path/'other')
    with pytest.raises(ValueError, match='registered experiment'):
        freeze.export('experiment')


def test_simple_name_exports_in_runs(checkout, tmp_path):
    freeze.export('new-run')
    assert (tmp_path/'new-run/snapshot.json').exists()


def test_moved_snapshot_does_not_authorize_new_directory(checkout, tmp_path):
    original = tmp_path/'original'
    freeze.export(original)
    moved = original.rename(tmp_path/'moved')
    check = _validate(moved)
    assert check.returncode and 'metadata' in check.stderr
