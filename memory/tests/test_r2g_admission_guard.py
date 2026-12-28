"""Canonical capture may never promote unobserved or discarded repair results."""
from pathlib import Path

import pytest

from tehm import evidence
from tehm.adapters import r2g_evidence as adapter
from tehm.canonical.transition import ObservationDelta, classify_outcome
from tehm.canonical.verifier import VerifierSnapshot


def row(**changes):
    return {**dict(fix_session_id='session', iter=1, strategy='density_relief',
                   check='drc', before=3, after=0, verdict='cleared',
                   rolled_back=False, after_status='clean'), **changes}


def record(*rows):
    return adapter.build_execution_records({
        'project':Path('unused'), 'config':{'DESIGN_NAME':'block','PLATFORM':'sky130hd'},
        'reports':{}, 'fix_log':list(rows),
    })[-1]


def kind(r):
    outcome = classify_outcome(ObservationDelta.from_dict(r.observation_delta),
                               VerifierSnapshot.from_dict(r.verification))
    return evidence.classify(outcome, r.verification, r.observation_delta)


@pytest.mark.parametrize('edits', [
    {'after_status':'skipped'}, {'after_status':' UNKNOWN '}, {'after_status':'unconstrained'},
    {'after_status':'crash'}, {'after_status':'timeout'}, {'after_status':'failed'},
    {'after_status':'vendor-unrecognized'}, {'before_status':'skipped'}, {'before_status':'UNKNOWN'},
    {'verdict':'UNKNOWN'}, {'verdict':'skipped'}, {'verdict':'unverified'},
    {'verdict':'recheck_unparsed'}, {'verdict':'no_target', 'before':0},
    {'verdict':'budget_exhausted'}, {'verdict':'technical_stop'},
    {'verdict':'not_cleared'}, {'verdict':'no_improvement'}, {'verdict':'apply_failed'},
    {'strategy':'none'}, {'before':None}, {'after':None}, {'before':True},
    {'before':'inf'}, {'after':'NaN'}, {'after':-1}, {'after':False},
    {'step_check':{'status':'unknown', 'count':0}},
    {'step_check':{'status':'clean', 'count':1}},
    {'step_check':{'status':'clean', 'graded_post_run':False}},
    {'rolled_back':True, 'rollback_reason':'safety_stop'},
    {'verdict':'applied','after':1,'after_status':'violations','rolled_back':True},
    {'rolled_back':'true'},
])
def test_unverified_or_reverted_clear_is_not_a_repair(edits):
    raw = row(**edits)
    r = record(raw)
    assert adapter.measured_outcome(raw) is None
    assert r.verification['verdict']=='UNKNOWN' and not r.verification['oracle_complete']
    assert r.observation_delta['original_failure']=='UNKNOWN'
    assert r.observation_delta['failing_tests'] is None
    assert r.observation_delta['experiment_kind']=='OBSERVATION'
    assert r.episode['terminal_status']!='VERIFIED_REPAIR'
    assert r.after['reports']['drc']=={'status':'unknown'}
    assert r.provenance['record_row']==raw
    assert kind(r)=='no_evidence'


@pytest.mark.parametrize('details', [
    {'verdict':'regression'}, {'verdict':'REGRESSION'}, {'global_regressions':['timing']},
    {'verdict':'regression', 'rolled_back':True, 'global_regressions':['lvs']},
])
def test_measured_regression_survives_clean_target_but_never_proves_clear(details):
    r = record(row(**details))
    assert r.verification['verdict']=='FAIL' and r.verification['oracle_complete']
    assert r.observation_delta['original_failure']!='REMOVED'
    assert r.episode['terminal_status']!='VERIFIED_REPAIR'
    assert kind(r)=='harmful'


@pytest.mark.parametrize('after,expected', [(3,'no_clear'), (5,'harmful')])
def test_measured_negative_kept_despite_rollback(after, expected):
    r = record(row(rolled_back=True, verdict='no_improvement', after_status='violations', after=after))
    assert r.verification['verdict']=='FAIL'
    assert kind(r)==expected


def test_raw_clean_without_counts_cannot_override_a_regression():
    r = record(row(verdict='regression', before=None, after=None, rolled_back=True))
    assert r.verification['verdict']=='FAIL' and not r.verification['oracle_complete']
    assert r.observation_delta['original_failure']=='UNKNOWN'
    assert r.episode['terminal_status']!='VERIFIED_REPAIR'
    assert kind(r)=='no_evidence'


def test_final_status_uses_current_verified_step_only():
    assert record(row()).episode['terminal_status']=='VERIFIED_REPAIR'
    assert kind(record(row()))=='positive'
    assert kind(record(row(rolled_back=None)))=='rollback_unknown'
    assert record(row(rolled_back=None)).episode['terminal_status']!='VERIFIED_REPAIR'
    latest = record(row(), row(iter=2, verdict='regression', after_status='violations', after=5))
    assert latest.episode['terminal_status']!='VERIFIED_REPAIR'
    assert kind(latest)=='harmful'


def test_diagnosed_stage_aborts_do_not_inherit_stale_clean_counts():
    raw = row(check='orfs_stage', verdict='rerun_failed_still_congested', before=None, after='0',
              rerun_failure={'rc':2, 'run':'RUN_1', 'stage':'route', 'error_code':'GRT-0116'})
    r = record(raw)
    assert r.verification['verdict']=='FAIL' and r.verification['oracle_complete']
    assert r.observation_delta['original_failure']=='PRESENT'
    assert r.observation_delta['failing_tests']=={'before':1,'after':1}
    assert r.episode['terminal_status']!='VERIFIED_REPAIR'


@pytest.mark.parametrize('details', [
    {'before':0}, {'after':2}, {'after_status':'violations'},
    {'check':'timing', 'after_status':'severe'}, {'step_check':{'graded_post_run':'false'}},
])
def test_no_target_or_contradictory_state_cannot_be_a_positive(details):
    assert kind(record(row(**details)))=='no_evidence'


def test_before_unknown_cannot_seed_a_diagnostic_violation():
    r = record(row(before_status='skipped', before_categories={'li.3':{'count':3}}))
    assert r.before['reports']['drc']=={'status':'unknown'}
