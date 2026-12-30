"""Offline regression for cost-aware interpolation on previous ON families."""
import json

import pytest

from r2g_agent import harness_coverage51 as coverage, harness_early51 as early
from r2g_agent.rsi_evidence import digest


BASE = dict(setup_tns=-200., setup_wns=-20., hold_tns=0., hold_wns=3.)
TARGET = early.identity("target", 2, digest("target"), 1000, BASE)


def observations(i, *, wide=.5, narrow=.25, cpu=(6., 1.), cells=1000,
                 wave=0, second=early.NARROW):
    case = early.identity(f"family{i}", wave, digest(i), cells, BASE)
    arm = dict(side="ON", calls=[], trials=[])
    for action, gain, cost in [(early.WIDE, wide, cpu[0]), (second, narrow, cpu[1])]:
        if action is None:
            continue
        after = None if gain is None else dict(
            BASE, setup_tns=-200.*(1-gain), setup_wns=-20.*(1-gain))
        arm["calls"].append(dict(action=action, cpu=cost, rc=0 if after else 1,
                                 err=None if after else "timeout",
                                 measured=after and dict(before=BASE, after=after)))
        arm["trials"].append(dict(action=action, **early.judge(BASE, after)))
    return early.evidence(case, "ON", arm["trials"]), arm


def lesson(i, **kw):
    return coverage.lesson(*observations(i, **kw))


def test_prior_uses_gain_per_cpu_and_one_neutral_vote():
    rows = [lesson(0), lesson(1, wave=1)]
    # Wide achieves greater absolute improvement, narrow is three times as
    # effective per CPU second. Each family contributes preference +1/2.
    assert all(r["label"]["chosen"] == early.WIDE for r in rows)
    assert rows[0]["obs"] == {"1": dict(gain=.25, cpu=1.), "50": dict(gain=.5, cpu=6.)}
    plan = coverage.candidate(TARGET, json.loads(json.dumps(rows)))
    assert plan["score"] == pytest.approx(1/3)
    assert plan["reason"] == "interpolate" and plan["action"] == [1, 14]
    assert plan["version"] == coverage.VERSION != early.VERSION
    assert plan["history"] == digest(rows)
    assert [r["preference"] for r in plan["refs"]] == pytest.approx([.5, .5])
    assert not {"kept", "accepted", "verified", "promoted"}.intersection(plan)


@pytest.mark.parametrize("kind", ["cold", "single", "equal", "wide_wins", "rounds_to_anchor"])
def test_anchor_requires_no_extrapolation(kind):
    options = {"equal": (2., 1.), "wide_wins": (1., 1.), "rounds_to_anchor": (2.001, 1.)}
    count = {"cold": 0, "single": 1}.get(kind, 2)
    history = [lesson(i, cpu=options.get(kind, (6., 1.))) for i in range(count)]
    plan = coverage.candidate(TARGET, history)
    assert plan["reason"] == "anchor" and plan["action"] == early.WIDE
    if kind in ("single", "rounds_to_anchor"):
        assert plan["score"] > 0


def test_ineligible_pairs_never_supply_second_vote():
    valid = lesson(0)
    excluded = [
        lesson(1, narrow=None), lesson(2, wide=None), lesson(3, second=None),
        lesson(4, second=[2,1]), lesson(5, wide=0., narrow=0.), lesson(6, cells=100000),
    ]
    plan = coverage.candidate(TARGET, excluded + [valid])
    assert [v["proof"] for v in plan["refs"]] == [valid["proof"]]
    assert plan["action"] == early.WIDE
    assert plan["history"] == digest(excluded + [valid])


def test_nearest_five_eligible_pairs_are_stable_under_reordering():
    # More than five closer, incomplete records must not crowd out valid pairs.
    incomplete = [lesson(i, narrow=None) for i in range(6)]
    paired = [lesson(i, wide=0., cells=2000) for i in range(6, 12)]
    history = incomplete + paired + [lesson(12, cells=4000, narrow=0.)]
    expected = sorted(r["proof"] for r in paired)[:5]
    a, b = [coverage.candidate(TARGET, h) for h in (history, history[::-1])]
    assert [v["proof"] for v in a["refs"]] == expected
    assert all(v["distance"] == 1.25 for v in a["refs"])
    assert a["score"] == pytest.approx(5/(5+2.25))
    assert a["history"] != b["history"]
    assert dict(a, history=b["history"]) == b


def test_locality_and_per_family_normalization():
    close = lesson(0, wide=0., cpu=(100., 100.))
    far = lesson(1, narrow=0., cells=2000, cpu=(.01, .01))
    plan = coverage.candidate(TARGET, [far, close])
    assert [v["preference"] for v in plan["refs"]] == [1., -1.]
    assert plan["score"] == pytest.approx((1-1/2.25)/(2+1/2.25))
    assert 1 < plan["action"][1] < 50


@pytest.mark.parametrize("defect", [
    "off", "missing_call", "wrong_action", "replicate", "no_reading", "failed",
    "error", "zero_cpu", "negative_cpu", "boolean_cpu", "infinite_cpu", "changed_label",
])
def test_invalid_command_or_unbound_label_cannot_teach(defect):
    label, arm = observations(0, second=early.WIDE if defect == "replicate" else early.NARROW)
    if defect == "off":
        arm["side"] = "OFF"
    elif defect == "missing_call":
        arm["calls"].pop()
    elif defect == "changed_label":
        label = dict(label, chosen=early.NARROW)
    elif defect != "replicate":
        changes = dict(wrong_action=dict(action=early.WIDE), no_reading=dict(measured=None),
                       failed=dict(rc=1), error=dict(err="interrupted"), zero_cpu=dict(cpu=0.),
                       negative_cpu=dict(cpu=-1.), boolean_cpu=dict(cpu=True),
                       infinite_cpu=dict(cpu=float("inf")))
        arm["calls"][1].update(changes[defect])
    with pytest.raises(ValueError):
        coverage.lesson(label, arm)


def sign(row):
    return dict(row, proof=digest({k:v for k,v in row.items() if k != "proof"}))


@pytest.mark.parametrize("defect", [
    "current_wave", "future", "current_family", "current_layout", "repeat_family",
    "repeat_layout", "changed_cost", "changed_label", "version", "label_version", "control",
])
def test_validate_the_whole_prefix_before_filtering_pairs(defect):
    first = lesson(0)
    row = lesson(1, narrow=None, cells=100000)
    label = row["label"]
    if defect in ("current_wave", "future"):
        label["case"]["wave"] = 2 if defect == "current_wave" else 3
    elif defect.endswith(("_family", "_layout")):
        who, field = defect.split("_")
        source = TARGET if who == "current" else first["label"]["case"]
        label["case"][field] = source[field]
    elif defect == "version":
        row["version"] = early.VERSION
    elif defect == "label_version":
        label["version"] = coverage.VERSION
    elif defect == "control":
        label["side"] = "OFF"
    if defect == "changed_cost":
        row["obs"]["50"]["cpu"] *= .25
    elif defect == "changed_label":
        row = sign(dict(row, label=dict(label, chosen=None)))
    else:
        row = sign(dict(row, label=sign(label)))
    with pytest.raises(ValueError):
        coverage.candidate(TARGET, [first, row])
