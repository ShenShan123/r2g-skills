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
        dict(type='llm_request', hold_id=tag, model_reported='deepseek-flash', request_bytes=size,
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
