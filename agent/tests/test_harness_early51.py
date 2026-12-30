"""Offline GRT estimates. No OpenROAD, project or signoff evidence is needed."""
import json

import pytest

from r2g_agent import harness_early51 as grt
from r2g_agent.rsi_evidence import digest


BASE = dict(setup_tns=-200., setup_wns=-20., hold_tns=0., hold_wns=3.)


def case(i, wave=0, *, cells=1000, parent=BASE):
    return grt.identity(f"family{i}", wave, digest(["cts", i]), cells, parent)


def attempt(action, gain, *, parent=BASE, **changes):
    candidate = None
    if gain is not None:
        candidate = dict(parent, setup_tns=parent["setup_tns"] * (1-gain),
                         setup_wns=parent["setup_wns"] * (1-gain))
        candidate.update(changes)
    return dict(action=action, **grt.judge(parent, candidate))


def pair(i, wide=.5, narrow=.25, **kw):
    return grt.evidence(case(i, **kw), "ON", [
        attempt(grt.WIDE, wide), attempt(grt.NARROW, narrow)])


def test_estimates_are_relative_to_the_same_parent_and_cannot_grant_delivery():
    assert grt.eligible(BASE) and not grt.eligible(None)
    clean = dict(BASE, setup_tns=0., setup_wns=1.)
    assert not grt.eligible(clean)
    with pytest.raises(ValueError):
        grt.judge(clean, BASE)
    assert grt.judge(BASE, clean) == dict(gain=1., gain_ps=200., risks=[])
    assert grt.judge(BASE, None) == dict(gain=0., gain_ps=0., risks=["unmeasured"])
    improved = dict(BASE, setup_tns=-160., hold_wns=.1)
    assert grt.judge(BASE, improved) == dict(gain=.2, gain_ps=40., risks=[])


@pytest.mark.parametrize("changes, risks", [
    (dict(setup_tns=-201.), ["setup_tns"]),
    (dict(setup_wns=-21.), ["setup_wns"]),
    (dict(hold_tns=-1., hold_wns=-1.), ["hold_tns", "hold_wns"]),
    (dict(setup_tns=-200.), ["unchanged"]),
])
def test_timing_floors_are_independent(changes, risks):
    r = attempt(grt.WIDE, .25, **changes)
    assert r["risks"] == risks and r["gain"] == r["gain_ps"] == 0


def test_existing_hold_debt_is_compared_against_its_own_baseline():
    bad = dict(BASE, hold_tns=-10., hold_wns=-2.)
    assert attempt(grt.NARROW, .5, parent=bad)["gain"] == .5
    assert attempt(grt.NARROW, .5, parent=bad, hold_tns=-11.)["risks"] == ["hold_tns"]
    assert attempt(grt.NARROW, .5, parent=bad, hold_wns=-3.)["risks"] == ["hold_wns"]
    assert grt.distance(case(0), case(1, parent=bad)) == 1.


@pytest.mark.parametrize("changes", [
    dict(setup_tns=.1), dict(hold_tns=.1), dict(setup_wns=float("inf")),
    dict(hold_wns=float("nan")), dict(hold_tns=False),
])
def test_bad_measurement_is_not_a_vote(changes):
    with pytest.raises(ValueError):
        grt.judge(BASE, dict(BASE, **changes))


@pytest.mark.parametrize("changes", [
    dict(setup_tns=0., setup_wns=-1.), dict(setup_tns=-1., setup_wns=-5.),
    dict(setup_tns=-1., setup_wns=1.), dict(hold_tns=0., hold_wns=-.1),
    dict(hold_tns=-.1, hold_wns=.1),
])
def test_contradictory_grt_reports_do_not_earn_gains_or_enter_history(changes):
    invalid = dict(BASE, **changes)
    with pytest.raises(ValueError):
        grt.judge(BASE, invalid)
    with pytest.raises(ValueError):
        case(0, parent=invalid)


@pytest.mark.parametrize("tns,wns", [(0., -1e-5), (-1., -1.00001), (-.0001, -0.)])
def test_five_digit_rounding_is_allowed(tns, wns):
    reading = dict(BASE, setup_tns=tns, setup_wns=wns)
    assert grt.judge(BASE, reading)["gain"] > 0


@pytest.mark.parametrize("family,wave,cells", [
    (" ", 0, 11), ("alu", -1, 11), ("alu", False, 11), ("alu", 0, 0), ("alu", 0, True),
])
def test_invalid_case(family, wave, cells):
    with pytest.raises(ValueError):
        grt.identity(family, wave, digest("layout"), cells, BASE)


def test_only_paid_on_observations_enter_the_prior():
    failed = attempt(grt.WIDE, None)
    with pytest.raises(ValueError):
        grt.evidence(case(0), "OFF", [attempt(grt.WIDE, .5)])
    assert grt.evidence(case(0), "ON", [failed]) is None
    vote = pair(0, wide=None, narrow=0.)
    assert vote["chosen"] is None
    assert vote["samples"] == [attempt(grt.NARROW, 0.)]
    assert vote["proof"] == digest({k:v for k,v in vote.items() if k != "proof"})
    assert grt.prior(case(1, 1), json.loads(json.dumps([vote]))) == [vote]


@pytest.mark.parametrize("error", [
    "same_wave", "future", "current_family", "current_layout", "repeat_family",
    "repeat_layout", "other_version", "control", "changed_measurement",
])
def test_no_leakage_or_duplicate_votes_even_outside_the_neighborhood(error):
    current = case(2, 1)
    row = pair(1, cells=100000)
    if error == "same_wave":
        row["case"]["wave"] = 1
    elif error == "future":
        row["case"]["wave"] = 2
    elif error in ("current_family", "current_layout", "repeat_family", "repeat_layout"):
        source, field = error.split("_")
        row["case"][field] = (current if source == "current" else case(0))[field]
    elif error == "other_version":
        row["version"] = "signoff"
    elif error == "control":
        row["side"] = "OFF"
    if error == "changed_measurement":
        row["samples"][0]["gain"] = .9
    else:
        row["proof"] = digest({k:v for k,v in row.items() if k != "proof"})
    with pytest.raises(ValueError):
        grt.plan(current, [pair(0), row])


def test_nearest_five_with_reproducible_ties_and_distance_cutoff():
    current = case(9, 1)
    similar = [pair(i) for i in range(6)]
    distant = pair(6, cells=100000)
    assert grt.prior(current, [distant]) == []
    expected = sorted(similar, key=lambda r:r["proof"])[:5]
    for rows in (similar + [distant], [distant] + similar[::-1]):
        assert grt.prior(current, rows) == expected
        assert grt.plan(current, rows)["refs"] == [r["proof"] for r in expected]


def test_cold_start_transfer_and_head_to_head_stop():
    current = case(9, 1)
    assert grt.plan(current, []) == dict(action=[1,50], reason="anchor", refs=[])
    assert grt.plan(current, [], attempt(grt.WIDE, .9))["action"] == [1,1]
    history = [pair(0, .1, .4), pair(1, .1, .3)]
    first = grt.plan(current, history)
    assert first["action"] == grt.NARROW and first["reason"] == "transfer"
    with pytest.raises(ValueError):
        grt.plan(current, history, attempt(grt.WIDE, .25))
    stop = grt.plan(current, history, attempt(first["action"], .25))
    assert stop == dict(action=None, reason="confirmed_lead", refs=first["refs"])
    for missed in (0., None):
        assert grt.plan(current, history, attempt(grt.NARROW, missed))["action"] == grt.WIDE


@pytest.mark.parametrize("extra", ["none", "skipped", "unmeasured", "tie", "contrary"])
def test_two_strict_paired_wins_are_needed_for_early_stop(extra):
    history = [pair(0)]
    if extra == "skipped":
        history.append(grt.evidence(case(1), "ON", [attempt(grt.WIDE, .75)]))
    elif extra == "unmeasured":
        history.append(pair(1, narrow=None))
    elif extra == "tie":
        history.append(pair(1, narrow=.5))
    elif extra == "contrary":
        history.extend([pair(1), pair(2, .1, .8)])
    second = grt.plan(case(9, 1), history, attempt(grt.WIDE, .5))
    assert second["action"] == grt.NARROW and second["reason"] == "complement"


def test_single_win_tie_transfers_nearest_but_repeatable_winner_takes_priority():
    current = case(9, 1)
    nearest = pair(1, .1, .5)
    far = pair(2, cells=2000)
    for rows in ([nearest, far], [far, nearest]):
        assert grt.plan(current, rows)["action"] == grt.NARROW
        assert grt.plan(current, rows + [pair(3, cells=2500)])["action"] == grt.WIDE


@pytest.mark.parametrize("worst, cells, action", [
    (20., 1000, [2,10]), (100., 5000, [3,3]), (500., 100, [8,95]),
])
def test_only_observed_primary_misses_can_generate_bounded_alternative(worst, cells, action):
    base = dict(BASE, setup_wns=-worst, setup_tns=-10*worst)
    current = case(9, 1, cells=cells, parent=base)
    history = [grt.evidence(case(i, cells=cells, parent=base), "ON", [
        attempt(grt.WIDE, 0., parent=base), attempt(grt.NARROW, 0., parent=base)])
        for i in (0, 1)]
    miss = attempt(grt.WIDE, 0., parent=base)
    assert grt.plan(current, history[:1], miss)["reason"] == "complement"
    assert grt.plan(current, history, attempt(grt.WIDE, None))["reason"] == "complement"
    new = grt.plan(current, history, miss)
    assert new["action"] == action and new["reason"] == "new_scope"
    hold = attempt(grt.WIDE, .25, parent=base, hold_tns=-1., hold_wns=-1.)
    assert grt.plan(current, history, hold)["action"] == [1, min(12, action[1])]


def test_new_scope_can_transfer_to_a_later_independent_design():
    history = [pair(i, .0, .0) for i in (0,1)]
    first = attempt(grt.WIDE, .0)
    action = grt.plan(case(2, 1), history, first)["action"]
    win = attempt(action, .4)
    history.append(grt.evidence(case(2, 1), "ON", [first, win]))
    selected = grt.plan(case(3, 2), history)
    assert selected["action"] == action and selected["reason"] == "transfer"
    assert grt.plan(case(3, 2), history, win)["action"] == grt.NARROW


@pytest.mark.parametrize("hold", [True, False])
def test_two_measured_failures_of_generated_scope_restore_complement(hold):
    history = [pair(i, .0, .0) for i in (0,1)]
    first = (attempt(grt.WIDE, .5, hold_tns=-1., hold_wns=-1.)
             if hold else attempt(grt.WIDE, 0.))
    action = grt.plan(case(2, 1), history, first)["action"]
    assert action == ([1,10] if hold else [2,10])
    history.append(grt.evidence(case(2, 1), "ON", [first, attempt(action, 0.)]))
    current = case(4, 2)
    for prior_gain, expected in [(None, action), (.0, grt.NARROW)]:
        second = grt.evidence(case(3, 1), "ON", [first, attempt(action, prior_gain)])
        result = grt.plan(current, history + [second], first)
        assert result["action"] == expected
        assert result["reason"] == ("new_scope" if prior_gain is None else "complement")
