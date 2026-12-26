"""The same edit must keep its identity across rendering, rollback and billing."""
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from engineer_executor import VERSION
from engineer_options import key, reference_option
from engineering_pack import PACK
from experience_audit import operation
from portfolio_card import GoalDelegation, PortfolioCard


@pytest.mark.parametrize('name', ['focus_place_endpoints', 'cts_residual_margin'])
@pytest.mark.parametrize('choice', ['manual', 'tool'])
def test_restart_identity_through_rollback(tmp_path, monkeypatch, name, choice):
    item = PACK['actions'][name]
    edit = item['set']
    raw = dict(rerun_from=item['stage'], set=edit, unset=[])
    trial = dict(id=name, authority='optional_reference', risk=item['risk'],
                 current_match=item['when'], pack=PACK['version'], run_tag='active',
                 proposed_operation=dict(operation='repair', arguments=raw))
    ctx = dict(setup=True, deficit_ns=1.7, facts=dict(dp_wns_ns=-1.85),
               proof=dict(run='active', config_sha256='unchanged'), path=dict(family='f'))
    (tmp_path/'constraints').mkdir()
    (tmp_path/'constraints/config.mk').write_text('initial')
    events = []
    m = PortfolioCard.__new__(PortfolioCard)
    d = GoalDelegation(m)
    m.base = SimpleNamespace(project=tmp_path, repair_context=ctx,
                             experience_disabled=False, procedure_route_blocked=lambda: False)
    vars(m).update(manifest=dict(engineer_executor=VERSION), last=dict(judged_run='active'),
                   reference_attempted=set(), engineering_delegation=d, area_trials=[],
                   kept_steps={}, retained_runs=set(), selection=None, declined=set(),
                   advice_shown=set(), reference_friction={}, state_warnings=[], adder_evidence={},
                   native_reference=False, advisory=None, bypasses={},
                   event=lambda kind, data: events.append((kind, data)))
    monkeypatch.setattr('repair_context.capture', lambda *_: ctx)
    monkeypatch.setattr('short_card.candidates', lambda *a, **kw: [])
    monkeypatch.setattr('engineer_trials.trials', lambda *a, **kw: [])
    m.add_trials = lambda combos: [trial]
    m.coupled_trial = lambda _: None
    option = m.next_option(record=True)
    assert raw['rerun_from'] == item['stage'] != 'floorplan'
    assert operation(option) == key('floorplan', edit)
    obs = dict(available_repair_actions=[])
    m.present_menu(obs)
    shown, = obs['available_repair_actions']
    assert shown['rerun_from'] == 'floorplan'
    assert m.rebound_option() == option
    decision = dict(operation='tool', arguments=dict(tool_id=shown['tool_id']))
    if choice == 'manual':
        decision = dict(operation='repair', arguments=dict(rerun_from=shown['rerun_from'], set=edit))
        assert m.matches_offer(decision) and m.uses_offer(decision)
    row = dict(sequence=3, decision=decision, execution=dict(
        status='REGRESSION', flow_launched=True, rolled_back=True,
        effective_delta=edit, rerun_from='floorplan'))
    # A request for compensation still needs verified progress or a bound rejection.
    requested = 1 if choice == 'manual' else 0
    if requested:
        row['local_goal'] = 'setup_then_compensate'
    d.observe_online(row, requested, m.focus(decision))
    m.observe_decision(row)
    assert d.used == 1 and d.pending == 0
    assert dict(events)['engineering_action_identity']['relation'] == 'exact'
    assert 'engineering_skill_bypass' not in dict(events)
    assert m.next_option(record=True) is None
    assert m.reference_attempted == {key('floorplan', edit)}


def test_restart_requires_registered_executor_and_known_stage():
    edits = dict(TNS_END_PERCENT='5')
    enabled = dict(engineer_executor=VERSION)
    for manifest in (None, {}, dict(engineer_executor='other')):
        assert key('place', edits, manifest=manifest) == key('place', edits)
    for stage in (None, '', 'unknown', 'synth'):
        assert key(stage, edits, manifest=enabled) == key(stage, edits)
    assert key('place', edits, manifest=enabled) == key('floorplan', edits)
    assert key('synth', edits, manifest=enabled) != key('floorplan', edits)
    for option in ({}, {'proposed_operation': {'arguments': {'set': edits}}}):
        assert reference_option(option, enabled) is option
