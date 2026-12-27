"""Synthetic two-corner sequence scoring and recovery admission. No tools or model."""
from copy import deepcopy

import pytest

from test_feedback_planner import A, B, SCOPE, choose, p, state
import feedback_sequences as seq

C = dict(op='size', amount=3)


def start(group='target', **kw):
    return state(group, **dict(dict(setup=100, count=4, slew=2), **kw))


def observation(root, **counts):
    return dict(status='MEASURED', endpoints=root['metrics']['SS']['setup_count'],
                binding=root['binding'], layout=root['odb_sha256'],
                checks={'SS.slew':dict(dict(pins=4, edge=4, indirect=0), **counts)})


def edit(group, root, parent, action, **kw):
    trial = state([group, parent['odb_sha256'], action, kw], parent=parent, action=action, **kw)
    return trial, p.make_fact(group, SCOPE, root, parent, trial, p.digest(trial))


def chain(group, *, first=A, setup=80, wall=3, **last):
    root = start(group)
    mid, pre = edit(group, root, root, first, setup=setup, count=4, wall=wall)
    _, post = edit(group, root, mid, B, **dict(dict(setup=0, wall=7), **last))
    return [pre, post]


def plan(pool, **kw):
    root = start()
    return choose(pool, **dict(dict(state=p.read_state(root), observation=observation(root),
                                    local_left=2), **kw))


def test_overlap_uses_only_measured_failing_edges_on_current_layout():
    root = start()
    current = p.read_state(root)
    obs = observation(root, pins=3, edge='UNKNOWN', edge_min=2, indirect=1)
    assert seq.overlap(current, obs, 'SS.slew') == .5
    assert seq.overlap(current, observation(root, edge='UNKNOWN'), 'SS.slew') is None
    assert seq.overlap(current, observation(root, edge=0), 'SS.slew') == 0
    for bad in [dict(status='UNKNOWN'), dict(binding='stale'), dict(layout='other'),
                dict(endpoints=3), dict(checks={})]:
        assert seq.overlap(current, dict(obs, **bad), 'SS.slew') is None
    for bad in [dict(pins=2), dict(edge=True), dict(edge=-1), dict(indirect=1)]:
        assert seq.overlap(current, observation(root, **bad), 'SS.slew') is None
    one = start(count=1)
    obs = observation(one, pins=1, edge=1)
    assert seq.overlap(p.read_state(one), dict(obs, endpoints=True), 'SS.slew') is None


def test_joint_bonus_changes_tehm_order_only_with_measured_shared_effects():
    pool = []
    for g in 'ab':
        root = start(g)
        for action, setup, wall in [(A,80,3), (B,100,2)]:
            pool.append(edit(g, root, root, action, setup=setup, count=4, wall=wall)[1])
    assert plan(pool, observation=dict(status='UNKNOWN'))['action'] == B
    result = plan(pool)
    assert result['route'] == 'local' and result['action'] == A
    a, b = result['ranking']
    assert a['joint'] == dict(checks=['SS.slew','SS.setup'], overlap=1.,
                              joint_gain_groups=2, bonus=.5, status='hypothesis')
    assert b['joint']['joint_gain_groups'] == b['joint']['bonus'] == 0
    for arm in ['RECIPE', 'R2G']:
        assert plan(pool, arm=arm) == plan(pool, arm=arm, observation=None)


def test_shared_setup_cannot_earn_two_electrical_bonuses():
    root = start()
    root['metrics']['SS']['cap'] = 1
    obs = observation(root)
    obs['checks']['SS.cap'] = dict(pins=4, edge=2, indirect=0)
    pool = []
    for g in 'ab':
        base = start(g)
        base['metrics']['SS']['cap'] = 1
        pool.append(edit(g, base, base, A, setup=0)[1])
    joint = plan(pool, state=p.read_state(root), observation=obs)['ranking'][0]['joint']
    assert joint['checks'] == ['SS.slew','SS.setup']
    assert joint['bonus'] == pytest.approx(1/3)


def test_other_edge_indirect_and_unknown_do_not_increase_score():
    pool = [chain(g)[0] for g in 'ab']
    baseline = plan(pool, observation=dict(status='UNKNOWN'))['ranking'][0]
    for counts in [dict(edge=0, other_edge=4), dict(pins=0, edge=0, indirect=4),
                   dict(edge='UNKNOWN', other_edge_min=3)]:
        row = plan(pool, observation=observation(start(), **counts))['ranking'][0]
        assert row['score'] == baseline['score']
        assert row['joint'] is None or row['joint']['bonus'] == 0


def test_joint_support_requires_consistent_independent_sources():
    # Two different trials from one source still cast one vote.
    pool = [chain('a', setup=s)[0] for s in (70,80)]
    assert plan(pool)['route'] == 'assisted'
    pool.extend(chain('b', setup=s)[0] for s in (80,100))
    row = plan(pool)['ranking'][0]
    assert row['support'] == ['a','b']
    assert row['joint']['joint_gain_groups'] == 1 and row['joint']['bonus'] == 0
    pool.append(chain('c')[0])
    joint = plan(pool)['ranking'][0]['joint']
    assert joint['joint_gain_groups'] == 2 and joint['bonus'] == pytest.approx(1/3)


def test_completion_price_can_reverse_preference_for_cheap_first_step():
    pool = []
    for g in 'ab':
        root = start(g)
        pool.extend(chain(g, setup=20, wall=1))
        pool.append(edit(g, root, root, C, setup=0, wall=4)[1])
    menu = [A,B,C]
    assert plan(pool, actions=menu, observation=None)['action'] == A
    result = plan(pool, actions=menu)
    assert result['action'] == C
    row = next(r for r in result['ranking'] if r['action'] == A)
    summary = row['sequence']
    assert summary['observed_s'] == summary['completion_estimate_s'] == 8
    assert summary['tail_estimate_s'] == 0 and summary['clear_share'] == 1
    assert summary['orders'] == [dict(actions=[A,B], groups=2, complete_groups=2)]
    # Only eligible starters set the price of the remaining setup edit.
    for options, price in [(dict(actions=[A]),1), (dict(actions=menu, local_left=1),2.5)]:
        rows = plan(pool, **options)['ranking']
        short = next(r['sequence'] for r in rows if r['action'] == A)
        assert short['observed_s'] == 1 and short['tail_estimate_s'] == price
        assert short['clear_share'] == 0 and short['completion_estimate_s'] == 1 + price
        assert short['orders'] == [dict(actions=[A], groups=2, complete_groups=0)]


def test_rejected_steps_cost_time_but_no_retained_gain_or_order_vote():
    pool = chain('a') + chain('a', setup=70) + chain('b', area_ok=False)
    summary = plan(pool)['ranking'][0]['sequence']
    assert summary['groups'] == 2 and summary['clear_share'] == .5
    assert summary['observed_s'] == 10
    assert summary['tail_estimate_s'] == 1.5 and summary['completion_estimate_s'] == 11.5
    assert summary['retained_gain'] == pytest.approx((1 + (1 + .4/3)/2)/2)
    assert summary['orders'] == [dict(actions=[A,B], groups=1, complete_groups=1)]


def test_compounded_growth_and_unresolved_checks_use_full_path():
    root = start('a')
    mid, pre = edit('a', root, root, A, setup=80, count=4, slew=1, area=106, wall=3)
    _, post = edit('a', root, mid, B, setup=0, area=111, wall=7)
    assert seq.estimate([pre], 3, .10)['tail'] == 6
    assert seq.estimate([pre,post], 3, .10)['over'] == 1
    assert seq.estimate([pre,post], 3, .11)['over'] == 0


def test_partial_sequence_compares_last_retained_checks_to_original_values():
    root = start('a')
    mid, pre = edit('a', root, root, A, setup=60, tns=150, count=4)
    end, post = edit('a', root, mid, B, setup=60, tns=80, count=2)
    assert pre['after_checks'] == post['before_checks'] == p.read_state(mid)['deficits']
    assert post['after_checks'] == p.read_state(end)['deficits']
    result = seq.estimate([pre,post], 3, .1)
    # Slew clears. Only setup remains, with unequal WNS, TNS and endpoint ratios.
    assert result['gain'] == pytest.approx(1 - (60/100 + 80/200 + 2/4)/3/2)
    assert result['tail'] == 3 and result['clear'] == 0
    assert not seq.linked(pre, dict(post, before_checks={'SS.setup':[61,150,4]}))


def test_orphan_followups_cannot_be_used_as_initial_evidence():
    pool = chain('a') + chain('b')
    assert [r['initial'] for r in pool] == [True,False,True,False]
    state = p.read_state(start(slew=0, setup=80))
    for arm in ['TEHM','RECIPE']:
        result = choose(pool[1::2], actions=[B], state=state, arm=arm)
        assert result['route'] != 'local' and not result['ranking'][0]['exact']
    unbound = [dict(r) for r in pool[::2]]
    for r in unbound:
        r.pop('initial')
    assert plan(unbound)['route'] != 'local'


def test_followup_requires_same_incoming_action_signature_and_physical_edge():
    pool = chain('a') + chain('b')
    root = start()
    mid, prev = edit('target', root, root, A, setup=80, count=4)
    def follow(rows, past):
        return plan(rows, actions=[B], state=p.read_state(mid), past=past,
                    observation=observation(mid))
    assert follow(pool, [prev])['route'] == 'local'
    assert follow(pool, [])['route'] != 'local'
    for bad in [dict(action=C), dict(signature=['SS.setup']), dict(branch_only=True)]:
        assert follow(pool, [dict(prev, **bad)])['route'] != 'local'
    for bad in [dict(parent_odb='other'), dict(branch_only=True), dict(scope='other')]:
        rows = pool[:-1] + [dict(pool[-1], **bad)]
        assert follow(rows, [prev])['route'] != 'local'
        assert plan(rows)['ranking'][0]['forecast'] is None
    assert not seq.linked(pool[0], dict(pool[1], signature=['SS.slew']))
    assert not seq.linked(pool[0], dict(pool[1], group='b'))


def test_sequence_does_not_grant_authority_or_override_failed_attempt_or_budget():
    pool = chain('a') + chain('b')
    for answer in [False, None, 1, 'UNKNOWN']:
        assert plan(pool, authorize=lambda a,s: answer)['route'] != 'local'
    assert plan(pool, authorize=lambda a,s: a == B)['route'] != 'local'
    assert plan(pool, local_left=0)['route'] != 'local'
    root = start()
    _, failed = edit('target', root, root, A, setup=101, count=4)
    assert plan(pool, past=[failed])['route'] != 'local'


def test_forecast_alone_does_not_inflate_score_of_unreachable_order():
    # Identical edit prices hold the single-step reference price fixed.
    pool = chain('a', wall=7) + chain('b', wall=7)
    prefix = plan(pool[::2], actions=[A])['ranking'][0]
    linked = plan(pool, actions=[A])['ranking'][0]
    assert prefix['forecast'] is None and linked['forecast'] == B
    assert prefix['prior_score'] == linked['prior_score']
    assert prefix['score'] == linked['score']


def test_one_source_successor_cannot_supply_finish_credit():
    pool=chain('a') + chain('b')[:1]
    row=plan(pool)['ranking'][0]
    assert row['sequence']['clear_share']==.5
    assert row['reachable']['clear_share']==0
    assert row['reachable']['observed_s']==3
    assert row['reachable']['marginal']==0
    assert row['reachable']['unsupported_suffixes']==1
    full=plan(pool+chain('b')[1:])['ranking'][0]
    assert full['reachable']['marginal']>0
    assert full['reachable']['clear_share']==1
    assert full['reachable']['unsupported_suffixes']==0


def test_successor_votes_require_same_context_and_consistent_sources():
    # A real action is not transferable to a state with a different open set.
    a=chain('a')
    b=chain('b')
    bad=chain('b',area_ok=False)
    assert plan(a+b+[bad[1]])['ranking'][0]['reachable']['marginal']==0
    c=start('c')
    mid,first=edit('c',c,c,A,setup=80,slew=1,count=4)
    _,second=edit('c',c,mid,B,setup=0)
    row=plan(a+[first,second])['ranking'][0]
    assert row['action']==A and row['reachable']['marginal']==0 and row['forecast'] is None
    assert plan(a+b,local_left=1)['ranking'][0]['reachable']['marginal']==0
    assert plan(a+b,actions=[A])['ranking'][0]['reachable']['marginal']==0
    assert plan(a+b+[bad[1]],authorize=lambda a,s: False)['route']!='local'


@pytest.fixture
def recovery():
    root = start()
    isolated, failed = edit('target', root, root, A, setup=101, count=4)
    assert not failed['measurement']['keep']
    return dict(state=p.read_state(root), isolated=isolated, actions=[A,B,C],
                pool=chain('a') + chain('b'), past=[failed], group='target',
                scope=SCOPE, headroom=.10, authorize=lambda a,s: True)


def test_recovery_reauthorizes_only_linked_followup_on_isolated_layout(recovery):
    calls = []
    def authorize(action, current):
        calls.append((action,current))
        return True
    before = deepcopy(recovery)
    assert p.recovery_menu(**dict(recovery, authorize=authorize)) == [B]
    assert calls == [(B,p.read_state(recovery['isolated']))]
    assert recovery == before
    for answer in [False, None, 1, 'UNKNOWN']:
        assert not p.recovery_menu(**dict(recovery, authorize=lambda a,s: answer))
    assert not p.recovery_menu(**dict(recovery, actions=[A,C]))
    assert not p.recovery_menu(**dict(recovery, past=[]))


def test_recovery_requires_two_independent_consistent_positive_orders(recovery):
    pool = recovery['pool']
    for pair in [chain('a'), chain('target'), chain('b', first=C),
                 chain('b', area=111), chain('b', setup=101)]:
        assert not p.recovery_menu(**dict(recovery, pool=pool[:2] + pair))
    for bad in [dict(branch_only=True), dict(parent_odb='other'), dict(scope='other')]:
        assert not p.recovery_menu(**dict(recovery, pool=pool[:-1]+[dict(pool[-1], **bad)]))
    base = start('b')
    mid, _ = edit('b', base, base, A, setup=80, count=4, wall=3)
    _, failed = edit('b', base, mid, B, setup=90, count=4)
    assert not p.recovery_menu(**dict(recovery, pool=pool+[failed]))


def test_recovery_rejects_wrong_branch_or_already_attempted_followup(recovery):
    last, = recovery['past']
    for bad in [dict(parent='wrong'), dict(output='wrong'), dict(action=C),
                dict(parent_odb='wrong'), dict(output_odb='wrong'),
                dict(group='other'), dict(scope='other'), dict(branch_only=True),
                dict(measurement=dict(last['measurement'], keep=True))]:
        assert not p.recovery_menu(**dict(recovery, past=[dict(last, **bad)]))
    trial = recovery['isolated']
    for bad in [dict(area_ok=False), dict(parent_sha256='wrong'), dict(action=C)]:
        assert not p.recovery_menu(**dict(recovery, isolated=dict(trial, **bad)))
    _, prior = edit('target', start(), trial, B, setup=0)
    assert not p.recovery_menu(**dict(recovery, past=[prior,last]))
