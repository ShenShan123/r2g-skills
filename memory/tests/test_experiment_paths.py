"""Old names are input aliases only. No fixture writes outside its own temporary tree."""
import hashlib
import json
from pathlib import Path
import sys

import pytest

_MEMORY = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(_MEMORY/'scripts'), str(_MEMORY)]
import experiment_paths as EP


@pytest.fixture
def layout(monkeypatch, tmp_path):
    homes = tuple(tmp_path/name/'zhangdy' for name in ('data1','data2'))
    runs = homes[0]/'Typed-Executable-Hardware-Memory/experiments/runs'
    monkeypatch.setattr(EP, '_HOMES', homes)
    monkeypatch.setattr(EP, '_ROOTS', {'tehm-experiments': runs})
    return homes[0]/'tehm-experiments', homes[1]/'tehm-experiments', runs


def test_relocated_input_mapping_retains_entire_path(layout):
    old, alternate, runs = layout
    suffix = Path('run-x/history/shared/manifest.json')
    assert EP.relocated(old/suffix) == EP.relocated(alternate/suffix) == runs/suffix
    assert EP.relocated(runs/suffix) == runs/suffix
    assert not runs.exists()
    for path in (Path('/another/user/tehm-experiments')/suffix,
                 old.parent/'tehm-experiments-backup'/suffix, suffix):
        assert EP.relocated(path) == path


def test_before_during_and_after_move(layout):
    old, _, runs = layout
    source = old/'x.dat'
    source.parent.mkdir(parents=True)
    source.write_bytes(b'old')
    assert EP.relocated(source) == source
    runs.mkdir(parents=True)
    with pytest.raises(ValueError, match='Ambiguous'):
        EP.relocated(source)
    source.rename(runs/source.name)
    old.rmdir()
    assert EP.relocated(source).read_bytes() == b'old'
    assert not source.exists()


def test_no_traversal_or_external_link(layout, tmp_path):
    old, _, runs = layout
    runs.mkdir(parents=True)
    (runs/'link').symlink_to(tmp_path, target_is_directory=True)
    for path in (old/'..'/'etc', runs/'a'/'..'/'b', old/'link'/'file', runs/'link'):
        with pytest.raises(ValueError):
            EP.relocated(path)


def test_conflicting_relocation_pins_do_not_overwrite(layout):
    old, alternate, runs = layout
    first, second = {str(old/'a'):'x'}, {str(alternate/'a'):'x'}
    assert EP.relocated_pins(first, second) == {str(runs/'a'):'x'}
    with pytest.raises(ValueError, match='Conflicting input'):
        EP.relocated_pins(first, {str(alternate/'a'):'y'})


def test_legacy_policy_paths_bound_to_exact_index(layout):
    from t2_tehm_execution_policy import load_evidence

    old, alternate, runs = layout
    root = runs/'trial'
    (root/'shared').mkdir(parents=True)
    (root/'tehm-import').mkdir()
    (root/'tehm-import/source_export.jsonl').write_bytes(b'')
    (root/'shared/shared_units.jsonl').write_bytes(b'')
    (root/'shared/manifest.json').write_text(json.dumps({'units_sha256':hashlib.sha256(b'').hexdigest()}))
    (root/'exclusions.json').write_text(json.dumps({'kept_unit_ids': [], 'excluded_origins': []}))
    index = root/'evidence-index.json'
    index.write_bytes(b'{"entries":[]}')
    policy = root/'tehm-v2-policy.json'
    original = json.dumps({'index':str(alternate/'trial'/index.name),
                           'index_sha256':hashlib.sha256(index.read_bytes()).hexdigest()})
    policy.write_text(original)
    env = {'R2G_TEHM_V2_POLICY':str(old/'trial'/policy.name)}
    units, observed, _, refs = load_evidence(old/'trial',env)
    assert units == [] and observed == {'entries':[]}
    assert refs['policy_sha256'] == hashlib.sha256(original.encode()).hexdigest()
    index.write_bytes(b'{"entries":[1]}')
    with pytest.raises(ValueError, match='index changed'):
        load_evidence(old/'trial',env)
    assert policy.read_text() == original and not old.exists() and not alternate.exists()


def test_diagnosis_verifies_archived_index_even_after_move(layout, monkeypatch):
    reports = _MEMORY.parent/'r2g-skills/signoff-loop/scripts/reports'
    monkeypatch.syspath_prepend(str(reports))
    import diagnose_signoff_fix as diagnosis
    from tehm_v2 import policy

    old, alternate, runs = layout
    runs.mkdir(parents=True)
    index = runs/'evidence-index.json'
    index.write_bytes(b'{"entries":[]}')
    config = {'schema':'tehm-v2-policy-v1','mechanisms':dict.fromkeys(policy.MECHANISMS,True),
              'index':str(alternate/index.name), 'index_sha256':hashlib.sha256(index.read_bytes()).hexdigest()}
    (runs/'policy.json').write_text(json.dumps(config))
    monkeypatch.setenv('R2G_TEHM_V2_POLICY',str(old/'policy.json'))
    args = ({'strategies':[]},runs,'timing',{},None,None,{'wns':-0.05},None)
    assert diagnosis._apply_tehm_v2(*args)['tehm_v2']['state']['signature']=='setup'
    index.write_bytes(b'{"entries":[1]}')
    with pytest.raises(ValueError, match='hash mismatch'):
        diagnosis._apply_tehm_v2(*args)


def test_historical_template_rebased_only_after_identity_check(layout):
    from engineer_component_dev import rebase_config
    old, alternate, runs = layout
    src = runs/'experiment/tasks/example'
    old_src = alternate/'experiment/tasks/example'
    project = runs/'paired/episodes/one'
    cfg = {'SDC_FILE':str(old_src/'constraints/clock.sdc'), 'RTL':str(old_src/'rtl/a.v'),
           'OTHER':str(old_src)+'-different/file'}
    rebased = rebase_config(cfg, src, project, old_src)
    assert rebased == {'SDC_FILE':str(project/'constraints/clock.sdc'), 'RTL':str(project/'rtl/a.v'),
                       'OTHER':cfg['OTHER']}
    with pytest.raises(ValueError, match='Unrelated template'):
        rebase_config(cfg, src, project, old/'other')


def test_archived_inputs_checked_before_new_registration(tmp_path,monkeypatch):
    monkeypatch.setattr(EP, 'RUNS', tmp_path/'runs')
    monkeypatch.setattr(EP, 'ARCHIVE', tmp_path)
    src = EP.RUNS/'past/registration.json'
    src.parent.mkdir(parents=True)
    src.write_bytes(b'original')
    (tmp_path/'input-digests.json').write_text(json.dumps({'past/registration.json':hashlib.sha256(b'original').hexdigest()}))
    EP.verify_migrated_inputs([src])
    src.write_bytes(b'changed')
    with pytest.raises(ValueError, match='Archived experiment input changed'):
        EP.verify_migrated_inputs([src])
