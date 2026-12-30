"""GF180 serial signoff contract with synthetic decks and XML, no installed PDK."""
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
import xml.etree.ElementTree as ET

import pytest

import gf180_drc as drc


CLEAN = 'Klayout DRC run is clean. GDS has no DRC violations.'
DIRTY = 'Klayout DRC run is not clean.'
SCOPE = {'main': 'DRC Run Report at', 'antenna': 'GF180 ANTENNA DRC Run Report at'}
TOP = 'tt_um_mock'


def write_report(path, scope, count=0, top=TOP):
    root = ET.Element('report-database')
    ET.SubElement(root, 'description').text = SCOPE[scope]
    ET.SubElement(root, 'top-cell').text = top
    category = ET.SubElement(ET.SubElement(root, 'categories'), 'category')
    ET.SubElement(category, 'name').text = scope
    cell = ET.SubElement(ET.SubElement(root, 'cells'), 'cell')
    ET.SubElement(cell, 'name').text = top
    items = ET.SubElement(root, 'items')
    for _ in range(count):
        item = ET.SubElement(items, 'item')
        ET.SubElement(item, 'cell').text = top
        ET.SubElement(item, 'category').text = scope
    ET.ElementTree(root).write(path)


@pytest.fixture
def case(tmp_path, monkeypatch):
    """The fake runner produces the same two files as the single-worker PDK."""
    project = tmp_path / 'project'
    (project / 'constraints').mkdir(parents=True)
    (project / 'constraints/config.mk').write_text('export ADDITIONAL_GDS += ram.gds\n')
    gds = project / '6_final.gds'
    gds.write_bytes(b'original layout')
    rules = tmp_path / 'gf180mcuC/libs.tech/klayout/drc/rule_decks'
    rules.mkdir(parents=True)
    runner = rules.parent / 'run_drc.py'
    runner.write_text('raise AssertionError("must never execute")\n')
    tables = ['antenna.drc', 'comp.drc', 'metal.drc']
    for name in ['main.drc', *tables, 'tail.drc', 'layers_def.drc', 'density.drc']:
        (rules / name).write_text(name + '\n' + ('Executing rule\n' * 601 if name == 'comp.drc' else ''))
    deck = b''.join((rules / n).read_bytes() for n in ['main.drc', *tables, 'tail.drc'])
    manifest = tmp_path / 'platforms/gf180/drc_tables.json'
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({
        'tables': tables,
        'baseline_deck_sha256': hashlib.sha256(deck).hexdigest(),
        'baseline_layers_sha256': drc.sha(rules / 'layers_def.drc'),
    }))
    monkeypatch.setattr(drc, '__file__', str(tmp_path / 'gf180_drc.py'))
    monkeypatch.delenv('R2G_GF180_DRC_NO_FALLBACK', raising=False)
    monkeypatch.setenv('R2G_GF180_DRC_PYTHON', '/fake/pdk-python')
    for key in ('PYTHONHOME', 'PYTHONPATH', 'PYTHONEXECUTABLE', '__PYVENV_LAUNCHER__'):
        monkeypatch.setenv(key, '/should/not/leak')
    monkeypatch.setattr('sys.argv', ['gf180_drc.py', '--project', str(project), '--gds', str(gds),
                                    '--pdk', str(tmp_path), '--top', TOP, '--klayout', '/fake/klayout',
                                    '--timeout', '87'])
    monkeypatch.setattr(drc.subprocess, 'Popen', lambda *a, **kw: pytest.fail('unexpected process'))
    monkeypatch.setattr(drc.subprocess, 'check_output', lambda *a, **kw: 'KLayout 0.29.12\n')
    c = SimpleNamespace(rules=rules, gds=gds, runner=runner, out=project / 'drc', calls=[],
                        counts=(0, 0), rc=0, message=CLEAN, mutate=None)

    def fake_run(cmd, cwd, log, timeout, env):
        folder = log.parent / 'official'
        c.calls.append((cmd, cwd, folder, timeout, env))
        logic = [p for p in rules.glob('*.drc') if p.name in ('comp.drc', 'metal.drc')]
        (folder / 'main.drc').write_bytes(b''.join(
            p.read_bytes() for p in (rules / 'main.drc', *logic, rules / 'tail.drc')))
        (folder / 'layers_def.drc').write_bytes((rules / 'layers_def.drc').read_bytes())
        for role, count in zip(('main', 'antenna'), c.counts):
            write_report(folder / f'6_final_{role}.lyrdb', role, count)
        log.write_text(c.message + '\n')
        if c.mutate:
            c.mutate(folder)
        return c.rc

    monkeypatch.setattr(drc, 'run', fake_run)
    return c


@pytest.mark.parametrize('counts', [(0, 0), (2, 0), (0, 1), (2, 3)])
def test_serial_verdict_and_evidence(case, counts):
    total = sum(counts)
    case.counts = counts
    if total:
        case.rc, case.message = 1, DIRTY
    assert drc.main() == 0
    result = json.loads((case.out / 'drc_result.json').read_text())
    assert result['checker'] == 'gf180_official_serial'
    assert result['checker_exit_code'] == case.rc and result['exit_code'] == 0
    assert result['status'] == ('violations' if total else 'clean')
    assert result['violations'] == total
    assert int((case.out / '6_drc_count.rpt').read_text()) == total
    merged = ET.parse(case.out / '6_drc.lyrdb')
    assert merged.findtext('top-cell') == TOP
    assert merged.findtext('description') == 'GF180 DRC combined rule tables and antenna'
    assert {n.text for n in merged.findall('categories/category/name')} == set(SCOPE)
    assert sorted(n.text for n in merged.findall('items/item/category')) == (
        ['antenna'] * counts[1] + ['main'] * counts[0])
    (cmd, cwd, folder, timeout, env), = case.calls
    assert cwd == case.runner.parent and timeout == 87
    assert cmd[:2] == ['/fake/pdk-python', str(case.runner)]
    assert set(cmd[2:]) == {'--variant=C', '--path=' + str(case.gds), '--run_dir=' + str(folder),
                           '--topcell=' + TOP, '--mp=1', '--thr=4', '--antenna', '--no_offgrid',
                           '--run_mode=flat'}
    assert Path(env['PATH'].split(os.pathsep)[0]) == folder.parent / 'bin'
    assert not {'PYTHONHOME', 'PYTHONPATH', 'PYTHONEXECUTABLE', '__PYVENV_LAUNCHER__'} & env.keys()
    assert result['official_runner_sha256'] == drc.sha(case.runner)
    assert result['deck_sha256'] == drc.sha(folder / 'main.drc')
    assert result['report_sha256'] == {p.name: drc.sha(p) for p in folder.glob('*.lyrdb')}
    assert result['gds_sha256'] == drc.sha(case.gds)


def assert_rejected(case, status='failed'):
    # A stale pass must not survive a failed rerun.
    case.out.mkdir(exist_ok=True)
    (case.out / '6_drc_count.rpt').write_text('0\n')
    (case.out / '6_drc.lyrdb').write_text('<stale/>')
    (case.out / 'drc_result.json').write_text('{"status":"clean"}')
    assert drc.main() == 1
    result = json.loads((case.out / 'drc_result.json').read_text())
    assert result['status'] == status and result['reason']
    assert not (case.out / '6_drc_count.rpt').exists()
    assert not (case.out / '6_drc.lyrdb').exists()


@pytest.mark.parametrize('rc, counts, message', [
    (1, (0, 0), CLEAN), (0, (1, 0), DIRTY), (1, (0, 1), CLEAN),
    (0, (0, 0), DIRTY), (0, (0, 0), ''), (1, (1, 1), ''),
    (0, (0, 0), CLEAN + '\n' + DIRTY), (1, (1, 0), CLEAN + '\n' + DIRTY),
    (0, (0, 0), CLEAN + '\n' + CLEAN),
    (0, (0, 0), 'ERROR: RuntimeError\n' + CLEAN),
    (1, (1, 0), 'Traceback (most recent call last)\n' + DIRTY),
    (2, (0, 0), CLEAN), (124, (0, 0), CLEAN),
])
def test_disagreement_or_execution_error_never_passes(case, rc, counts, message):
    case.rc, case.counts, case.message = rc, counts, message
    assert_rejected(case, 'timeout' if rc == 124 else 'failed')


@pytest.mark.parametrize('role', ['main', 'antenna'])
@pytest.mark.parametrize('fault', ['missing', 'wrong_top', 'wrong_scope', 'truncated',
                                   'no_description', 'no_categories', 'no_items', 'no_cells'])
def test_each_report_must_be_complete_and_correctly_scoped(case, role, fault):
    def mutate(folder):
        path = folder / f'6_final_{role}.lyrdb'
        if fault == 'missing':
            path.unlink()
        elif fault == 'wrong_top':
            write_report(path, role, top='other')
        elif fault == 'wrong_scope':
            write_report(path, 'main' if role == 'antenna' else 'antenna')
        elif fault == 'truncated':
            path.write_text('<report-database>')
        else:
            xml = ET.parse(path)
            xml.getroot().remove(xml.find(fault[3:]))
            xml.write(path)
    case.mutate = mutate
    assert_rejected(case)


@pytest.mark.parametrize('fault', ['unreviewed', 'extra_rule', 'extra_report', 'changed_source',
                                   'changed_layout', 'bad_deck', 'bad_layers'])
def test_unreviewed_or_changed_inputs_are_rejected(case, fault):
    if fault == 'unreviewed':
        (case.rules / 'antenna.drc').write_text('modified before signoff')
    elif fault == 'extra_rule':
        (case.rules / 'unexpected.drc').write_text('unexpected rule')

    def mutate(folder):
        if fault == 'extra_report':
            write_report(folder / '6_final_other.lyrdb', 'main')
        elif fault == 'changed_source':
            (case.rules / 'antenna.drc').write_text('changed during signoff')
        elif fault == 'changed_layout':
            case.gds.write_bytes(b'changed layout')
        elif fault == 'bad_deck':
            (folder / 'main.drc').write_bytes((case.rules / 'antenna.drc').read_bytes())
        elif fault == 'bad_layers':
            (folder / 'layers_def.drc').write_text('wrong layers')
    case.mutate = mutate
    assert_rejected(case)
    if fault == 'unreviewed':
        assert not case.calls


def test_frozen_experiment_rejects_antenna_only_fast_output(case, monkeypatch):
    monkeypatch.setenv('R2G_GF180_DRC_NO_FALLBACK', '1')

    def fast(cmd, cwd, log, timeout, env=None):
        assert log.name == 'fast.log'
        write_report(log.parent / 'fast.lyrdb', 'antenna')
        return 0

    monkeypatch.setattr(drc, 'run', fast)
    assert_rejected(case)
