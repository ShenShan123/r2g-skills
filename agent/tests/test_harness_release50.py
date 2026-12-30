"""The setup release cannot expand its execution rights by editing itself."""
from copy import deepcopy
from hashlib import sha256
import json

import pytest

from r2g_agent import harness_forge as forge, harness_release50 as release, rsi_evidence as ev


def measurement(source, *, endpoints=35, **overrides):
    r = dict(gds=ev.digest(["layout", source]), report=ev.digest(["signoff", source]),
             area=40.0, power=0.001, leakage=1e-8, time_unit="ps", drc_violations=0,
             drc_rules={}, lvs="clean", hold_wns=4., hold_tns=0, hold_violating_endpoints=0,
             setup_wns=-20., setup_tns=-10 * endpoints, setup_violating_endpoints=endpoints)
    return dict(r, **overrides)


def samples(seconds=95.):
    return [dict(family=k, metrics=measurement(k), seconds=seconds, receipt=ev.digest(k))
            for k in ["bus-controller", "tiny_uart"]]


@pytest.mark.parametrize("iteration,standard,focused", [(0, 50, 1), (1, 25, 2), (2, 100, 5)])
def test_assignment_consumes_markdown_recipe_script_and_schedule(iteration, standard, focused):
    card = release.propose(samples(), iteration=iteration)
    assert set(card["files"]) == set(release.FILES)
    assert ev.digest({k: v for k, v in card.items() if k != "version"}) == card["version"]
    assert card == release.verify(json.loads(json.dumps(card)), expected=card["version"])
    files = card["files"]
    assert all(r["family"] not in "".join(files.values()) for r in samples())
    for n, percent, filename in [(34, standard, "candidate.tcl"), (35, focused, "critical.tcl")]:
        decision = release.resolve(card, measurement("test", endpoints=n), remaining_s=250)
        assert decision["program"] == forge.build([["setup", 1, percent]])
        assert decision["guide"] == files["SKILL.md"]
        assert "at least 35" in decision["guide"]
        assert "Keep the requested clock fixed." in decision["guide"]
        assert decision["limit_s"] == 250
        assert decision["recipe"] == "setup_after_cts"
        assert decision["hook"] == filename
        script = forge.tcl(decision["program"])
        assert script == files[filename]
        assert sha256(script.encode()).hexdigest() == decision["files"][filename]


def test_concurrent_record_order_independent_and_pins():
    rows = samples()
    card = release.propose(rows)
    assert release.propose(rows[::-1]) == card
    with pytest.raises(ValueError, match="changed release"):
        release.verify(release.propose(rows, iteration=1), expected=card["version"])
    copy = deepcopy(card)
    copy["evidence"][0]["seconds"] += 1
    with pytest.raises(ValueError):
        release.verify(copy, expected=card["version"])


@pytest.mark.parametrize("edits", [
    {"drc_rules": {"M5.S.5": 1}, "drc_violations": 1},
    {"drc_rules": {"M5.S.5": 0}},
    {"lvs": "violations"}, {"time_unit": "ns"}, {"platform": "gf180"},
    {"macro_count": 1}, {"macro_count": False}, {"blackboxed_macros": ["mem"]},
    {"setup_tns": 0., "setup_wns": 2., "setup_violating_endpoints": 0},
    {"setup_wns": -1e-323}, {"setup_wns": 3}, {"setup_violating_endpoints": -1},
    {"setup_violating_endpoints": 2**64}, {"setup_tns": float("-inf")},
    {"hold_wns": -1, "hold_tns": -1, "hold_violating_endpoints": 1},
    {"hold_wns": 1e30}, {"hold_wns": float("nan")}, {"constrained": False},
    {"gds": ""}, {"report": "../unbound"}, {"area": True}, {"leakage": 0}, {"power": -1},
])
def test_nonqualifying_target_declined_and_training_rejected(edits):
    card = release.propose(samples())
    bad = measurement("test", **edits)
    assert release.resolve(card, bad, remaining_s=1500) is None
    with pytest.raises(ValueError):
        release.propose([samples()[0], dict(samples()[1], metrics=bad)])


@pytest.mark.parametrize("m", [None, {}, [], "ok", 1])
def test_missing_inputs(m):
    assert release.resolve(release.propose(samples()), m, remaining_s=490) is None


@pytest.mark.parametrize("seconds,deadline", [(0.001, 240), (110, 280), (2000, 490)])
def test_cost_adaptation_and_limit(seconds, deadline):
    card = release.propose(samples(seconds))
    assert release.resolve(card, measurement("test"), remaining_s=deadline)["limit_s"] == deadline
    for low in [None, 0, True, float("inf"), float("nan"), deadline - 0.01]:
        assert release.resolve(card, measurement("test"), remaining_s=low) is None


def test_hold_tightening_and_actual_budget():
    m = measurement("test", hold_wns=.75)
    card = release.propose(samples())
    assert release.resolve(card, m, remaining_s=500)
    tighter = release.propose(samples(), iteration=1)
    assert release.resolve(tighter, m, remaining_s=500) is None


@pytest.mark.parametrize("group,n,focused", [(8, 31, False), (8, 32, True), (120, 63, False), (120, 64, True)])
def test_threshold_tracks_support_but_is_bounded(group, n, focused):
    rows = [dict(r, metrics=measurement(r["family"], endpoints=group)) for r in samples()]
    result = release.resolve(release.propose(rows), measurement("test", endpoints=n), remaining_s=500)
    assert (result["hook"] == "critical.tcl") is focused


@pytest.mark.parametrize("iteration", [True, -1, 3, 4.0, None])
def test_unbounded_iterations_not_admitted(iteration):
    with pytest.raises(ValueError):
        release.propose(samples(), iteration=iteration)


@pytest.mark.parametrize("reason", ["family", "receipt", "gds", "report", "platform", "macro_count",
                                    "seconds", "syntax", "missing", "name"])
def test_unique_observations(reason):
    rows = samples()
    a, b = rows
    if reason == "family":
        b[reason] = " BUS_controller "
    elif reason == "receipt":
        b[reason] = a[reason]
    elif reason in ("gds", "report"):
        b["metrics"][reason] = a["metrics"][reason]
    elif reason == "platform":
        b[reason] = "nangate45"
    elif reason == "macro_count":
        b[reason] = 1
    elif reason == "seconds":
        b[reason] = False
    elif reason == "name":
        b["family"] = "..."
    elif reason == "syntax":
        b["receipt"] = "/tmp/report"
    else:
        rows.pop()
    with pytest.raises(ValueError):
        release.propose(rows)


@pytest.mark.parametrize("edit", [*release.FILES, "forged_chain", "extra", "unauthorized"])
def test_rehashed_files_never_authorized(edit):
    card = release.propose(samples())
    files = card["files"]
    if edit == "forged_chain":
        recipe = json.loads(files["recipe.json"])
        recipe["variants"]["normal"]["program"] = forge.build([["buffer", 1]])
        text = forge.tcl(recipe["variants"]["normal"]["program"])
        files["candidate.tcl"] = text
        recipe["variants"]["normal"]["sha256"] = sha256(text.encode()).hexdigest()
        files["recipe.json"] = json.dumps(recipe, sort_keys=True, indent=2) + "\n"
    elif edit == "extra":
        files["another.tcl"] = "puts other"
    elif edit == "unauthorized":
        card["active"] = True
    else:
        files[edit] += "unexpected edit"
    card["version"] = ev.digest({k: v for k, v in card.items() if k != "version"})
    with pytest.raises(ValueError, match="changed release"):
        release.resolve(card, measurement("target"), remaining_s=250)


@pytest.mark.parametrize("invalid", [None, "unknown", {}, {"iteration": 0}, {"evidence": []}])
def test_malformed_release(invalid):
    with pytest.raises(ValueError):
        release.resolve(invalid, measurement("target"), remaining_s=250)
