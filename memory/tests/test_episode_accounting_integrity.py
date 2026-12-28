"""Check the episode ledger independently of the live gateway."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import t2a_runtime as T


def request(tag='paid', size=700):
    used = dict(llm_requests=1, tokens_in=123, tokens_out=8)
    return [
        dict(type='budget_hold', hold_id=tag, needs=dict(llm_requests=1, tokens_in=size, tokens_out=800)),
        dict(type='budget_settle', hold_id=tag, actual=used),
        dict(type='llm_request', hold_id=tag, role='auxiliary', model_reported='deepseek-flash', request_bytes=size,
             usage_reported=dict(prompt_tokens=123, completion_tokens=8))]


def test_settled_request_must_have_visible_usage():
    report = T.accounting_check(request()[:-1], [])
    assert not report['passed'] and not report['zero_online_requests']
    assert report['llm_requests'] == 1


@pytest.mark.parametrize('change', ['orphan', 'duplicate', 'missing', 'wrong_usage', 'negative', 'nan', 'boolean', 'swapped', 'reused'])
def test_each_request_needs_matching_hold_and_settlement(change):
    events = request()
    assert T.accounting_check(events, [])['passed']
    if change == 'orphan': del events[0]
    if change == 'duplicate': events.append(events[-1].copy())
    if change == 'missing': events = events[-1:]
    if change == 'wrong_usage': events[1]['actual']['tokens_in'] = 100
    if change == 'negative': events[2]['request_bytes'] = -1
    if change == 'nan': events[2]['request_bytes'] = float('nan')
    if change == 'boolean': events[1]['actual']['llm_requests'] = True
    if change == 'swapped': events[2]['hold_id'] = 'wrong'
    if change == 'reused': events += request()
    assert not T.accounting_check(events, [])['passed']


def test_zero_cost_cancellation_is_not_a_request():
    events = request()[:-1]
    events[1]['actual'] = dict(llm_requests=0, tokens_in=0, tokens_out=0)
    report = T.accounting_check(events, [])
    assert report['passed'] and report['zero_online_requests']
    events[1]['actual']['tokens_in'] = 123
    assert not T.accounting_check(events, [])['passed']


def test_registered_policy_and_each_request_need_to_agree(monkeypatch):
    from t2_agent_request_resume import policy
    stamped = dict(type='request_policy', **policy())
    events = [stamped] + request(size=97444)
    assert not T.accounting_check(events, [])['passed']
    monkeypatch.setattr(T, 'online_policy', policy)
    assert T.accounting_check(events, [])['passed']
    assert not T.accounting_check(events + request('unlogged', size=97000), [])['passed']
    assert not T.accounting_check([{**stamped, 'total_online_requests':9}]+request(), [])['passed']
    assert not T.accounting_check(sum(([stamped]+request(str(i)) for i in range(4)), []), [])['passed']


def test_incomplete_ledger_is_not_free_and_mirror_cannot_double_bill():
    values = T.request_token_totals(request()[:-1])
    assert values['llm_requests'] == values['unknown_usage_requests'] == 1
    assert values['total_tokens'] == 'UNKNOWN'
    assert T.request_token_totals(request() * 2)['total_tokens'] == 131


def turn(tag='turn', used=1):
    return (dict(type='budget_hold', hold_id=tag, needs=dict(repair_attempts=1.0)),
            dict(type='budget_settle', hold_id=tag, actual=dict(repair_attempts=used)))


@pytest.mark.parametrize('defect', [
    'missing_hold', 'wrong_turn', 'missing_id', 'bad_id', 'cancelled_turn',
    'orphan_turn', 'reuse', 'auxiliary', 'closed_too_early', 'oversized_turn',
    'missing_charge', 'wrong_role', 'mixed_hold', 'late_turn'])
def test_paid_repair_owns_one_live_charged_turn(defect):
    start, end = turn()
    req = request()
    req[-1].update(role='repair', repair_turn_id='turn', attempt=0)
    events = [start, *req, end]
    assert T.accounting_check(events, [])['passed']
    if defect == 'missing_hold': events = req
    if defect == 'wrong_turn': req[-1]['repair_turn_id'] = 'wrong'
    if defect == 'missing_id': del req[-1]['repair_turn_id']
    if defect == 'bad_id': req[-1]['repair_turn_id'] = []
    if defect == 'cancelled_turn': end['actual']['repair_attempts'] = 0
    if defect == 'orphan_turn': events = [start, end]
    if defect == 'reuse':
        retry = request('other')
        retry[-1].update(role='repair', repair_turn_id='turn')
        events = [start, *req, *retry, end]
    if defect == 'auxiliary': req[-1]['role'] = 'auxiliary'
    if defect == 'closed_too_early': events = [start, end, *req]
    if defect == 'oversized_turn': start['needs']['repair_attempts'] = 2
    if defect == 'missing_charge': end['actual'].clear()
    if defect == 'wrong_role': req[-1]['role'] = 'helper'
    if defect == 'mixed_hold': req[0]['needs']['repair_attempts'] = 1
    if defect == 'late_turn': events = [*req[:-1], start, req[-1], end]
    report = T.accounting_check(events, [])
    assert not report['passed'] and not report['zero_repair_success_possible']


def test_unused_turn_and_auxiliary_request_remain_distinct():
    req = request()
    req[-1].update(role='auxiliary', repair_turn_id=None)
    report = T.accounting_check([*turn(used=0), *req], [])
    assert report['passed'] and report['zero_repair_success_possible']
    assert not report['zero_online_requests']


def test_pending_request_is_not_an_observed_zero_or_an_assumed_dispatch():
    events = request() + request('pending')[:1]
    result = T.request_token_totals(events)
    assert not result['measurement_complete'] and result['total_tokens'] == 'UNKNOWN'
    assert result['pending_request_holds'] == 1 and result['llm_requests'] == 1
    assert result['unknown_usage_requests'] == 0  # no evidence that 'pending' was sent
    assert result['known_input_tokens'] == 123 and result['known_output_tokens'] == 8
    assert not T.accounting_check(events, [])['passed']
    events.append(dict(type='budget_settle', hold_id='pending',
                       actual=dict(llm_requests=0, tokens_in=0, tokens_out=0)))
    assert T.request_token_totals(events)['total_tokens'] == 131


def test_integral_usage_roundtrips_as_integer_counts():
    events = request()
    events[-1]['usage_reported'].update(prompt_tokens=123.0, completion_tokens=8.0)
    result = T.request_token_totals(events)
    assert result['total_tokens'] == 131 and type(result['total_tokens']) is int
