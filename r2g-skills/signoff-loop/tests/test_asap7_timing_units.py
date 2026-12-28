"""Exercise the real extract/check/acceptance CLIs on synthetic local reports."""
import json
from pathlib import Path
import subprocess
import sys

import pytest

import extract_ppa
import presynth

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
RUN = Path('backend/RUN_test')
REPORT = RUN / 'logs/6_report.json'


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


def read(path):
    return json.loads(path.read_text())


@pytest.fixture
def project(tmp_path):
    p = tmp_path / 'design_cases' / 'demo'
    write(p / 'manifest.json', {'platform': 'asap7', 'sta_time_unit': '1ps'})
    (p / 'constraints').mkdir()
    (p / 'constraints/config.mk').write_text('export PLATFORM = asap7\n')
    (p / 'constraints/constraint.sdc').write_text(
        '# set clk_period 1\nset clk_period 5000\ncreate_clock -name clk -period $clk_period [get_ports clk]\n')
    write(p / RUN / 'run-meta.json', {'platform': 'asap7', 'run_tag': RUN.name})
    write(p / REPORT, {
        'finish__timing__setup__ws': -59.092834, 'finish__timing__setup__tns': -2500,
        'finish__timing__hold__ws': 48.563457, 'finish__timing__hold__tns': 0,
        'finish__clock__skew__setup': 15, 'finish__clock__skew__hold': -5,
        'finish__timing__drv__max_cap': 2, 'finish__timing__drv__max_slew': 0,
        'finish__timing__drv__setup_violation_count': 3,
    })
    write(p / RUN / 'logs/2_1_floorplan.json', {'floorplan__timing__setup__ws': 250})
    write(p / RUN / 'logs/3_4_place_resized.json',
          {'placeopt__timing__setup__ws': 125, 'placeopt__timing__setup__tns': 0})
    return p


def cli(script, *args, rc=0):
    result = subprocess.run([sys.executable, '-B', SCRIPTS / script, *args], capture_output=True, text=True)
    assert result.returncode == rc, result.stdout + result.stderr


def extract(project, *args):
    out = project / 'reports/ppa.json'
    cli('extract/extract_ppa.py', project, out, *args)
    return read(out)


def check(project, rc=0):
    cli('reports/check_timing.py', project, rc=rc)
    return read(project / 'reports/timing_check.json')


def acceptance(project):
    cli('reports/acceptance_check.py', project, '--expected-clock-period', '5')
    return read(project / 'reports/acceptance.json')['checks']


def test_finish_is_normalized_once_and_counts_stay_counts(project):
    ppa = extract(project)
    assert extract(project) == ppa
    assert ppa['timing_units']['source_unit'] == '1ps'
    assert ppa['timing_units']['raw_timing']['setup_wns'] == -59.092834
    t = ppa['summary']['timing']
    assert t == pytest.approx(dict(setup_wns=-.059092834, setup_tns=-2.5, hold_wns=.048563457,
                                  hold_tns=0, clock_skew_setup=.015, clock_skew_hold=-.005,
                                  setup_violation_count=3, max_cap_violations=2, max_slew_violations=0))
    assert ppa['summary']['timing_staged'] == pytest.approx(
        dict(floorplan_setup_ws=.25, place_setup_ws=.125, finish_setup_ws=-.059092834))
    assert presynth.extract_presynth_features(project)['clock_period_ns'] == 5
    gate = check(project, 1)
    assert gate['tier'] == 'minor' and gate['drv']['total'] == 2
    assert gate['wns_ns'] == gate['wns'] == t['setup_wns']
    assert gate['tns'] == -2.5 and gate['clock_period_ns'] == gate['clock_period'] == 5
    checks = acceptance(project)
    assert checks['A6_setup']['result'] == checks['A8_drv_limits']['result'] == 'fail'
    assert checks['A7_hold']['result'] == checks['A9_task_clock']['result'] == 'pass'
    assert checks['A9_task_clock']['detail']['final_period'] == 5


def test_fmax_keeps_raw_but_place_probe_cannot_pass_signoff(project):
    assert extract_ppa.parse_stage_metrics(project / RUN, 'place')['setup_wns'] == 125
    ppa = extract(project, '--stage', 'place')
    assert ppa['summary']['timing']['setup_wns'] == .125
    assert check(project, 1)['tier'] == 'unknown'
    assert acceptance(project)['A6_setup']['result'] == 'unknown'


@pytest.mark.parametrize('fault', ['manifest', 'config', 'run', 'no_finish', 'old_ppa', 'twice', 'drift'])
def test_missing_conflicting_or_stale_evidence_cannot_pass(project, fault):
    if fault == 'manifest':
        write(project / 'manifest.json', {'platform': 'asap7'})
    elif fault == 'config':
        (project / 'constraints/config.mk').write_text('export PLATFORM = sky130hd\n')
    elif fault == 'run':
        (project / RUN / 'run-meta.json').unlink()
    elif fault == 'no_finish':
        (project / REPORT).unlink()
        (project / RUN / 'flow.log').write_text('wns 100\ntns 0\n')
    ppa = extract(project)
    if fault in {'manifest', 'config', 'run', 'no_finish'}:
        assert ppa['summary']['timing'] == {}
    if fault == 'old_ppa':
        ppa.pop('timing_units')
    elif fault == 'twice':
        ppa['summary']['timing']['setup_wns'] /= 1000
    elif fault == 'drift':
        write(project / REPORT, {'finish__timing__setup__ws': 0})
    write(project / 'reports/ppa.json', ppa)
    gate = check(project, 1)
    assert gate['tier'] == 'unknown' and gate['wns_ns'] is None
    checks = acceptance(project)
    assert all(checks[key]['result'] == 'unknown' for key in ['A6_setup', 'A7_hold', 'A8_drv_limits'])


@pytest.mark.parametrize('value', [None, False, 'bad', float('nan')])
def test_missing_or_invalid_tns_never_defaults_to_clean(project, value):
    r = read(project / REPORT)
    r['finish__timing__setup__ws'] = 10
    r['finish__timing__setup__tns'] = value
    write(project / REPORT, r)
    assert 'setup_tns' not in extract(project)['summary']['timing']
    assert check(project, 1)['tier'] == 'unknown'
    assert acceptance(project)['A6_setup']['result'] == 'unknown'


@pytest.mark.parametrize('value', [1e30, 1e31, 1e39])
def test_sentinel_survives_scaling(project, value):
    r = read(project / REPORT)
    r['finish__timing__setup__ws'] = r['finish__timing__hold__ws'] = value
    write(project / REPORT, r)
    assert extract(project)['summary']['timing']['hold_wns'] == value
    assert check(project, 1)['tier'] == 'unconstrained'
    checks = acceptance(project)
    assert checks['A6_setup']['result'] == checks['A7_hold']['result'] == 'fail'


def test_asap7_clock_not_silently_interpreted_as_ns(project):
    extract(project)
    sdc = project / 'constraints/constraint.sdc'
    sdc.write_text('set clk_period 5\ncreate_clock -period 5 [get_ports clk]\n')
    assert check(project, 1)['clock_period_ns'] == .005
    assert acceptance(project)['A9_task_clock']['result'] == 'fail'
    sdc.write_text('set clk_period 5000\ncreate_clock -period 5 [get_ports clk]\n')
    assert check(project, 1)['tier'] == 'unknown'
    assert acceptance(project)['A9_task_clock']['result'] == 'unknown'


def test_existing_ns_platform_keeps_legacy_schema(project):
    write(project / 'manifest.json', {'platform': 'sky130hd'})
    (project / 'constraints/config.mk').write_text('export PLATFORM = sky130hd\n')
    (project / 'constraints/constraint.sdc').write_text('set clk_period 5\n')
    write(project / RUN / 'run-meta.json', {'platform': 'sky130hd'})
    ppa = extract(project)
    assert 'timing_units' not in ppa and ppa['summary']['timing']['setup_wns'] == -59.092834
    assert check(project, 1)['tier'] == 'severe'
    assert acceptance(project)['A9_task_clock']['result'] == 'pass'


@pytest.fixture
def db(tmp_knowledge_dir):
    import knowledge_db
    conn = knowledge_db.connect(tmp_knowledge_dir / 'runs.sqlite')
    knowledge_db.ensure_schema(conn, schema_path=tmp_knowledge_dir / 'schema.sql')
    yield conn
    conn.close()


def test_ingest_backfill_rechecks_run_and_never_scales_ns_twice(project, db, tmp_knowledge_dir):
    import ingest_run
    extract(project)
    check(project, 1)
    rid = ingest_run.ingest(project, db, families_path=tmp_knowledge_dir / 'families.json')
    row = ('SELECT clock_period_ns, floorplan_setup_ws, place_setup_ws, finish_setup_ws, '
           'wns_ns, tns_ns, timing_tier FROM runs WHERE run_id=?')
    values = db.execute(row, (rid,)).fetchone()
    assert values[:-1] == pytest.approx((5, .25, .125, -.059092834, -.059092834, -2.5))
    assert values[-1] == 'minor'
    db.execute('UPDATE runs SET floorplan_setup_ws=NULL, place_setup_ws=NULL')
    # An unrelated later run may have changed the project directory mtime.
    write(project / 'backend/RUN_new/logs/2_1_floorplan.json', {'floorplan__timing__setup__ws': 800})
    assert ingest_run.backfill(project.parent, db) == 1
    assert db.execute(row, (rid,)).fetchone() == values
    assert ingest_run.backfill(project.parent, db) == 1
    assert db.execute(row, (rid,)).fetchone() == values
    (project / RUN / 'run-meta.json').unlink()
    assert ingest_run.backfill(project.parent, db) == 0
    assert ingest_run.ingest(project, db, families_path=tmp_knowledge_dir / 'families.json') == rid
    assert db.execute(row, (rid,)).fetchone() == (None, None, None, None, None, None, 'unknown')


def test_ingest_no_clock_fallback_for_unverified_asap7(project, db, tmp_knowledge_dir):
    import ingest_run
    extract(project)
    check(project, 1)
    (project / 'manifest.json').unlink()
    (project / 'constraints/config.mk').write_text('export PLATFORM = asap7\nexport CLOCK_PERIOD = 5000\n')
    rid = ingest_run.ingest(project, db, families_path=tmp_knowledge_dir / 'families.json')
    assert db.execute('SELECT clock_period_ns, wns_ns, timing_tier FROM runs WHERE run_id=?',
                      (rid,)).fetchone() == (None, None, 'unknown')
    assert presynth.extract_presynth_features(project)['clock_period_ns'] is None


@pytest.mark.parametrize('sdc', [
    'set clk_period 5000',
    'create_clock -period 5000 [get_ports clk]',
    'set clk_period 5000\n# create_clock -period 5000 [get_ports clk]',
    'set clk_period 5000\ncreate_clock -period 5000 clk\ncreate_clock -period 5000 clk2',
    'set clk_period 5000\ncreate_clock -period 5000 clk; create_clock -period 5000 clk2',
    'set clk_period 5000\ncreate_clock -period $clk_period clk\nset_units -time ns',
    'create_clock -period $clk_period clk\nset clk_period 5000',
    'set clk_period -5\ncreate_clock -period $clk_period clk',
])
def test_only_registered_single_clock_sdc_template_is_supported(project, sdc):
    (project / 'constraints/constraint.sdc').write_text(sdc + '\n')
    extract(project)
    assert presynth.extract_presynth_features(project)['clock_period_ns'] is None
    assert check(project, 1)['tier'] == 'unknown'
    assert acceptance(project)['A9_task_clock']['result'] == 'unknown'


def test_corrupt_json_replaces_prior_clean_result_with_unknown(project):
    r = read(project / REPORT)
    r.update({'finish__timing__setup__ws': 4935.907227, 'finish__timing__setup__tns': 0,
              'finish__timing__drv__max_cap': 0, 'finish__timing__drv__setup_violation_count': 0})
    write(project / REPORT, r)
    extract(project)
    gate = check(project)
    assert gate['tier'] == 'clean' and gate['wns_ns'] == pytest.approx(4.935907227)
    assert acceptance(project)['A6_setup']['result'] == 'pass'
    (project / REPORT).write_text('{"finish__timing__setup__ws":')
    (project / RUN / 'flow.log').write_text('wns --')
    assert extract(project)['summary']['timing'] == {}
    assert check(project, 1)['tier'] == 'unknown'
    assert acceptance(project)['A6_setup']['result'] == 'unknown'


@pytest.mark.parametrize('ws,tier', [(-45.18,'minor'),(-2400,'moderate'),(-6000,'severe')])
def test_fixed_clock_cannot_be_a_candidate(project,ws,tier):
    import diagnose_signoff_fix as fix
    data = read(project / REPORT)
    data['finish__timing__setup__ws'] = ws
    write(project / REPORT, data)
    extract(project)
    out = check(project, 1)
    assert out['tier'] == tier and not out['auto_fixable'] and out['fixed_clock'] is True
    assert not out['options'] and 'suggested_clock_period' not in out
    assert 'fixed' in out['message']
    for cfg in ({'PLATFORM':'asap7'}, {}):
        plan = fix._timing_plan(out, cfg, set(), routing_clean=True, fmax_mode=True)
        assert not any(s.get('sdc_edits') for s in plan['strategies'])
