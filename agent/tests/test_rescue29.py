"""R29 integration with synthetic signed prefixes and a deterministic decoder."""
from copy import deepcopy
from hashlib import sha256
from types import SimpleNamespace

import pytest

from r2g_agent import (harness_forge as forge, harness_lab as lab,
                       harness_memory29 as memory, harness_rescue as rescue,
                       rsi_evidence as ev)
from tools import rsi_rescue_model as model
from test_forge27 import lab_db, sample
from test_scheduler28 import receipt

MODEL = "synthetic"


def _metrics(case, name, tns=-50, **changes):
    return dict(dict(sample(), setup_tns=tns, setup_wns=tns/3 if tns else 2,
                     setup_violating_endpoints=15 if tns else 0,
                     area=1, power=1, leakage=1,
                     gds=ev.digest([case, name, "g"]), report=ev.digest([case, name, "r"])),
                **changes)


def _control(project):
    case = project["case"]
    return receipt(dict(case=case, id="control", program=None), control=None, seconds=42,
                   metrics=_metrics(case, "control"), project=project["receipt"],
                   family_hash=project["family_hash"], binding=dict(ckpt=ev.digest(case)))


def _row(c, name, program, metrics, seconds=30):
    return receipt(dict(case=c["case"], id=name, program=program), metrics=metrics,
                   ok=metrics is not None, seconds=seconds, project=c["project"],
                   control=c["receipt"], binding=c["binding"])


def _seal(row, **updates):
    changed = {k:v for k,v in dict(row, **updates).items() if k != "receipt"}
    return dict(changed, receipt=ev.digest(changed))


def _infer(payload, label="T", reverse=False):
    def decode(prompt, valid):
        if valid == set(rescue.ROLES):
            assert prompt == rescue.diagnostic(payload)
            return label, 55
        assert prompt.endswith(" ".join(sorted(valid, reverse=reverse)))
        return sorted(valid)[0], 88
    return model.infer(payload, MODEL, decode, reverse=reverse)


@pytest.fixture
def lab29(lab_db):
    split, _, projects = lab_db
    p = projects[-1][0]
    c = _control(p)
    calls, prompts = [], []
    bad = _metrics(c["case"], "bad", -60)
    win = _metrics(c["case"], "win", -40)

    def execute(level, program, cap):
        assert cap == 100
        calls.append((level, program))
        return _row(c, "trial" + str(len(calls)), program, bad if level == "L0" else win)

    def provide(payload):
        prompts.append(deepcopy(payload))
        return _infer(payload)

    def run(**opts):
        ctrl = opts.pop("ctrl", c)
        return rescue.run(p, ctrl, **dict(dict(split=split, execute=execute, limit=100,
                                               model=MODEL, provider=provide, budget=200), **opts))
    return SimpleNamespace(run=run, ctrl=c, p=p, paid=calls, prompts=prompts, execute=execute,
                           dev=[project for project, _ in projects[:2]], split=split,
                           bad=bad, win=win)


def _default(s):
    return forge.synthesize(s.ctrl["metrics"])


def _payload(s):
    return rescue.task(s.ctrl["metrics"], [dict(program=_default(s), metrics=s.bad)])


@pytest.mark.parametrize("mode", ["auto", "default", "model", "guarded", "challenge", "expert", "fixed"])
def test_default_success_never_buys_exploration(lab29, mode):
    s = lab29
    def buy(level, program, cap):
        assert level == "L0" and program == _default(s)
        return _row(s.ctrl, "default", program, _metrics(s.ctrl["case"], "clean", 0))
    r = s.run(mode=mode, execute=buy)
    assert r["stop"] == "safe_improvement" and r["selected"] == "default"
    assert r["gain"] > 0 and r["closed"] and not r["promotion_authorized"]
    assert len(r["events"]) == 1 and not s.prompts and r["model"] is None
    assert r["control_s"] == 42 and r["spent"] == 30


@pytest.mark.parametrize("mode, levels", [
    ("default", ["L0"]), ("fixed", ["L0", "fixed"]), ("expert", ["L0", "L3"]),
    ("model", ["L0", "L4"]), ("auto", ["L0", "L3"]), ("challenge", ["L0"]),
])
def test_modes_with_a_default_regression(lab29, mode, levels):
    s = lab29
    r = s.run(mode=mode)
    assert [e["level"] for e in r["events"]] == levels == [k for k,_ in s.paid]
    assert r["spent"] == 30 * len(levels)
    assert r["events"][0]["reason"] == "setup"
    assert bool(r["gain"]) == (len(levels) == 2)
    if mode == "fixed":
        assert s.paid[1][1] == forge.build([["setup", 1, 5]])
    if levels[-1] == "L4":
        assert s.prompts == [_payload(s)]
        assert r["model"]["calls"] == 2 and r["model"]["tokens"] == 143
        assert r["model"]["script_sha256"] == sha256(forge.tcl(s.paid[1][1]).encode()).hexdigest()
    else:
        assert not s.prompts and r["model"] is None


def test_memory_challenge_and_supported_reuse_are_separate(lab29):
    s = lab29
    mem = memory.Memory(s.split)
    program = forge.build([["setup", 8, 100]])
    def observe(p, phase):
        ctrl = _control(p)
        row = _row(ctrl, "prior", program, _metrics(p["case"], "prior", -35))
        mem.observe(lab.observation(p, ctrl, row, phase=phase, development=[lab.source(s.dev[0])]))
    observe(s.dev[0], "discovery")
    assert mem.propose(s.p) == [program] and mem.recommend(s.p) == []
    rev = mem.revision
    assert s.run(memory=mem)["events"][-1]["level"] == "L3"
    trial = s.run(mode="challenge", memory=mem)
    assert trial["events"][-1]["level"] == "L1" and s.paid[-1][1] == program
    assert mem.revision == rev and not s.prompts
    observe(s.dev[1], "challenge")
    assert mem.propose(s.p) == [] and mem.recommend(s.p) == [program]
    assert s.run(mode="challenge", memory=mem)["stop"] == "no_independent_trial"
    assert s.run(memory=mem)["events"][-1]["level"] == "L1"
    assert not s.prompts


def test_skip_duplicates_and_escalate_only_with_two_retries(lab29):
    s = lab29
    next_program = forge.build([["power", 4]])
    dup = SimpleNamespace(recommend=lambda p: [_default(s), next_program])
    def buy(level, program, cap):
        return _row(s.ctrl, level.lower(), program, s.win if level == "L4" else s.bad)
    for extra, budget, stop in [(1, 200, "reuse_exhausted"), (2, 159, "budget")]:
        r = s.run(memory=dup, max_extra=extra, budget=budget, execute=buy)
        assert r["stop"] == stop and r["events"][-1]["program"] == next_program
        assert r["selected"] == "control" and not s.prompts
    r = s.run(memory=dup, max_extra=2, budget=160, execute=buy,
              recheck=lambda t: _infer(t, reverse=True), token_cap=4096)
    assert [e["level"] for e in r["events"]] == ["L0", "L1", "L4"]
    assert len({ev.digest(e["program"]) for e in r["events"]}) == 3
    assert [a["program"] for a in s.prompts[0]["attempts"]] == [_default(s), next_program]
    assert r["spent"] == 90 and r["gain"] > 0


@pytest.mark.parametrize("changes,reason", [
    (dict(setup_violating_endpoints=16), "setup"), (dict(setup_wns=-18), "setup"),
    (dict(drc_violations=1, drc_rules={"M5": 1}), "drc"),
    (dict(hold_tns=-2, hold_wns=-1, hold_violating_endpoints=2), "hold"),
    (dict(leakage=1.06), "leakage"), (dict(power=1.06), "power"), (dict(area=1.06), "area"),
])
def test_improved_tns_cannot_mask_other_harm(lab29, changes, reason):
    s = lab29
    def buy(level, program, cap):
        return _row(s.ctrl, "trial", program, dict(s.win, **changes))
    r = s.run(mode="default", execute=buy)
    assert r["events"][0]["reason"] == reason
    assert not r["gain"] and r["selected"] == "control"


def test_failed_unsafe_closed_and_drifted_control(lab29):
    s = lab29
    assert s.run(ctrl=_seal(s.ctrl, ok=False, metrics=None))["stop"] == "control_failed"
    assert s.run(ctrl=_seal(s.ctrl, metrics=dict(s.win, area=1.12)))["stop"] == "unsafe_control"
    closed = _seal(s.ctrl, metrics=_metrics(s.p["case"], "closed", 0))
    assert s.run(ctrl=closed)["closed"]
    for wrong in (dict(s.ctrl, seconds=4), _seal(s.ctrl, project="1"*64),
                  _seal(s.ctrl, family_hash="2"*64), _seal(s.ctrl, control="3"*64),
                  _seal(s.ctrl, ok=1), _seal(s.ctrl, ok=False)):
        with pytest.raises(ValueError):
            s.run(ctrl=wrong)
    assert not s.paid and not s.prompts


@pytest.mark.parametrize("field,value", [("control", "wrong"), ("binding", {}), ("ok", False),
                                          ("case", "C00000"), ("program", forge.build([["power", 1]]))])
def test_buy_must_match_physical_pair(lab29, field, value):
    s = lab29
    def buy(*args):
        return _seal(s.execute(*args), **{field:value})
    with pytest.raises(ValueError):
        s.run(execute=buy)
    assert len(s.paid) == 1 and not s.prompts


def test_admission_and_failed_attempts_are_billed(lab29):
    s = lab29
    assert s.run(budget=99)["spent"] == 0 and not s.paid
    assert s.run(budget=129)["stop"] == "budget"
    assert s.run(mode="model", token_cap=2047)["stop"] == "no_model_budget"
    assert s.run(mode="guarded", recheck=_infer, token_cap=4095)["stop"] == "no_model_budget"
    assert s.run(mode="guarded", token_cap=4096)["stop"] == "no_model_budget"
    assert s.run(max_extra=0)["stop"] == "default_only"
    assert s.run(mode="model", provider=None)["stop"] == "no_model_budget"
    assert not s.prompts
    for seconds, measured in ((25, None), (107, s.win), (107, None)):
        def buy(level, program, cap):
            return _row(s.ctrl, "default", program, measured, seconds=seconds)
        result = s.run(execute=buy, budget=100)
        assert result["spent"] == seconds and result["overrun"] == max(0, seconds-100)
        assert result["stop"] == "execution_failed" and not result["gain"]
        assert result["selected"] == "control"
        assert result["events"][0]["reason"] == ("timeout" if seconds > 100 else "failed")


def test_redaction_and_unavailable_role_fallback(lab29):
    s = lab29
    hold = dict(s.bad, hold_tns=-2, hold_wns=-1, hold_violating_endpoints=2)
    history = [dict(program=forge.build([["setup", 1, n]]), metrics=hold) for n in (10, 1)]
    task = rescue.task(s.ctrl["metrics"], history)
    text = rescue.diagnostic(task)
    assert s.p["case"] not in text and set(task["control"]) == set(rescue.FIELDS)
    assert "gds" not in text and "report" not in text
    _, choices, experts = rescue.options(task, "T")
    assert [r["role"] for r in experts] == ["physical", "ppa"]
    answer = _infer(task)
    chosen, _ = rescue.check_answer(task, answer, model=MODEL, token_cap=2048)
    assert chosen == choices[answer["code"]]
    assert any(op[0] == "buffer" for op in chosen["steps"])
    assert all(a["program"] not in choices.values() for a in history)
    failed = rescue.task(s.ctrl["metrics"], [dict(program=_default(s), metrics=None)])
    assert "execution failed" in rescue.diagnostic(failed)


def test_invalid_answers_and_menu_binding(lab29):
    task = _payload(lab29)
    original = _infer(task, "P")
    alternate = _infer(task, "P", reverse=True)
    assert original["prompts"] != alternate["prompts"]
    rescue.check_answer(task, alternate, model=MODEL, token_cap=2048, reverse=True)
    for row in [alternate] + [dict(original, **patch) for patch in (
            dict(code="exec"), dict(tokens=2049), dict(tokens=True), dict(seconds=0),
            dict(seconds=float("nan")), dict(role="?"), dict(model="fabricated"),
            dict(request="unbound"), dict(gain=1), dict(prompts="stale"))]:
        with pytest.raises(ValueError):
            rescue.check_answer(task, row, model=MODEL, token_cap=2048)
    task["attempts"][0]["metrics"]["setup_tns"] = -450
    with pytest.raises(ValueError):
        rescue.diagnostic(task)


def test_provider_cannot_rewrite_paid_history_or_inject_tcl(lab29):
    s = lab29
    def mutate(payload):
        payload["control"]["setup_tns"] = -300
        payload["attempts"][0]["program"]["steps"][0][1] = 66
        return _infer(_seal_task(payload))
    def _seal_task(payload):
        payload["request"] = ev.digest({k:v for k,v in payload.items() if k != "request"})
        return payload
    with pytest.raises(ValueError):
        s.run(mode="model", provider=mutate)
    assert s.paid == [("L0", _default(s))]
    with pytest.raises(ValueError):
        s.run(mode="model", provider=lambda query: dict(_infer(query), code="S01100; exec"))
    assert [step for step,_ in s.paid] == ["L0", "L0"]


@pytest.mark.parametrize("fees", [(-50, 100), (True, 10), (1, 0), (1025, 10), (10, 1025)])
def test_infer_charges_both_calls_individually(lab29, fees):
    remaining = iter(fees)
    with pytest.raises(ValueError):
        model.infer(_payload(lab29), MODEL, lambda text, choices: (sorted(choices)[0], next(remaining)))


@pytest.mark.parametrize("mode", ["guarded", "auto"])
@pytest.mark.parametrize("change", ["none", "code", "role"])
def test_guarded_rechecks_budget_and_requires_stability(lab29, mode, change):
    s = lab29
    responses = []
    def provider(t):
        responses.append(_infer(t))
        return responses[-1]
    def recheck(t):
        assert len(responses) == 1 and len(s.paid) == 1
        item = _infer(t, label="B" if change == "role" else "T", reverse=True)
        if change == "code":
            item["code"] = max(rescue.options(t, "T", reverse=True)[1])
            assert item["code"] != responses[0]["code"]
        responses.append(item)
        return item
    r = s.run(mode=mode, provider=provider, recheck=recheck, token_cap=4096)
    record = r["model"]
    assert len(responses) == 2 and record["calls"] == 4
    assert record["tokens"] == 2*143 and record["seconds"] == sum(d["seconds"] for d in responses)
    assert record["stable"] == (change == "none")
    assert record["expert"] == "timing" and r["spent"] == 60
    assert [e["level"] for e in r["events"]] == ["L0", "L4" if change == "none" else "L3"]
    for event in r["events"]:
        assert event["script_sha256"] == sha256(forge.tcl(event["program"]).encode()).hexdigest()
    if change != "none":
        assert r["events"][-1]["program"] == record["specialists"][0]["program"]


def test_guarded_rejects_replayed_forward_response(lab29):
    s = lab29
    with pytest.raises(ValueError):
        s.run(mode="guarded", recheck=_infer, token_cap=4096)
    assert len(s.paid) == 1


def test_guarded_provider_cannot_mutate_forward_bill_on_recheck(lab29):
    s = lab29
    forward = _infer(_payload(s))
    def recheck(t):
        forward.update(tokens=-1000, seconds=-1)
        return _infer(t, reverse=True)
    r = s.run(mode="guarded", recheck=recheck, provider=lambda task: forward, token_cap=4096)
    assert r["model"]["tokens"] == 286 and r["model"]["seconds"] > 0


def test_model_record_distinguishes_unavailable_requested_role(lab29, monkeypatch):
    propose = rescue.experts.specialists
    def no_timing(*args):
        return [d for d in propose(*args) if d["role"] != "timing"]
    monkeypatch.setattr(rescue.experts, "specialists", no_timing)
    r = lab29.run(mode="model")
    assert r["model"]["role"] == "T" and r["model"]["expert"] == "physical"
    assert any(step[0] == "buffer" for step in r["events"][-1]["program"]["steps"])


@pytest.fixture
def calibration(lab_db):
    split, _, projects = lab_db
    state = rescue.Stability()
    paid, prompts = [], []

    def run(p, *, stable=False, identity=MODEL):
        ctrl = _control(p)
        def buy(level, program, cap):
            paid.append(level)
            return _row(ctrl, level.lower(), program, _metrics(p["case"], level, -60))
        def provide(task, reverse=False):
            prompts.append((identity, reverse))
            label = "T" if stable or not reverse else "P"
            return dict(_infer(task, label=label, reverse=reverse), model=identity)
        return state.run(p, ctrl, model=identity, execute=buy, provider=provide, split=split,
                         recheck=lambda t: provide(t, True), token_cap=4096, limit=100, budget=200)
    return SimpleNamespace(run=run, state=state, paid=paid, prompts=prompts,
                           projects=[p for p,_ in projects])


def test_two_independent_flips_pause_only_the_same_model_and_scope(calibration):
    s = calibration
    first, second, third = s.projects[:3]
    s.run(first)
    assert not s.state.paused(third, MODEL)
    s.run(second)
    assert s.state.paused(third, MODEL)
    assert not s.state.paused(dict(third, scope=ev.digest("other")), MODEL)
    assert s.run(third)["model"] is None
    assert len(s.prompts) == 4 and s.paid[-2:] == ["L0", "L3"]
    assert s.state.events[-1]["paused"] and s.state.events[-1]["stable"] is None
    assert not s.state.paused(third, "new-weights")
    new = s.run(third, identity="new-weights", stable=True)
    assert new["model"]["stable"] and s.paid[-1] == "L4"
    assert s.state.paused(third, MODEL) and len(s.prompts) == 6


def test_stable_menu_resets_the_flip_streak_even_without_eda_gain(calibration):
    s = calibration
    for p, stable in zip(s.projects, (False, True, False, False)):
        assert not s.run(p, stable=stable)["gain"]
    assert [e["consecutive_flips"] for e in s.state.events] == [1, 0, 1, 2]
    assert s.state.paused(s.projects[-1], MODEL)


def test_related_sources_never_spend_or_count_as_another_flip(calibration):
    s = calibration
    a, b = s.projects[:2]
    s.run(a)
    shared = dict(b["origin"], files=a["origin"]["files"])
    for p in (a, dict(b, family_hash=a["family_hash"]), dict(b, origin=shared)):
        with pytest.raises(ValueError, match="related calibration target"):
            s.run(p)
    assert len(s.state.events) == 1 and not s.state.paused(b, MODEL)
    assert s.paid == ["L0", "L3"] and len(s.prompts) == 2
