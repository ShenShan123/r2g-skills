"""Selection is the only experimental difference. No network or external receipts."""
from copy import deepcopy

import pytest

from r2g_agent import harness_context28 as context, harness_forge as forge, rsi_evidence as ev

HELP = """repair_timing [-setup] [-setup_margin x] [-repair_tns n] [-recover_power q]
repair_design [-slew_margin x]
estimate_parasitics -placement
detailed_placement
check_placement -verbose
"""
SCOPE = ev.digest(["ASAP7","RVT"])
TASK = dict(scope=SCOPE,context="UM|setup",case="C00100")
INITIAL = dict(lvs="clean", time_unit="ps", setup_tns=-500,setup_wns=-30,
               setup_violating_endpoints=25,hold_wns=3,hold_tns=0,
               hold_violating_endpoints=0,drc_violations=0,drc_rules={})


def request(previous=()):
    return dict(forge.packet(INITIAL,dict(context="/secret/current"),HELP,previous),**TASK)


def example(i, **changes):
    item = dict(case=f"C{i:05d}",scope=SCOPE,context="UM|setup",features=INITIAL.copy(),
                reason="setup",revisit=["setup_tns"],program=forge.build([["setup",i,30]]),
                seconds=40)
    return dict(item,**changes)


def test_identical_prefix_and_budget_with_recent_control():
    cards = [example(1),example(2,features=dict(INITIAL,setup_tns=-50,setup_violating_endpoints=2))]
    task = request([dict(program=forge.build([["buffer",3],["setup",5,100]]),reason="no_gain")])
    old = deepcopy((task,cards))
    plain = context.compose(task,cards,enabled=False)
    ranked = context.compose(task,cards,enabled=True)
    assert plain["selected_indices"] == [1,0]
    assert ranked["selected_indices"] == [0,1]
    assert ranked["chars"] == plain["chars"] == len(plain["text"])
    for out in (ranked,plain):
        assert out["text"].startswith(context.compose(task,[],enabled=False)["text"])
        assert "B03S05100=no_gain" in out["text"]
        assert "S01030" in out["text"] and "S02030" in out["text"]
        assert "hold_WNS=3" in out["text"] and "TNS=-500" in out["text"]
        assert out["eligible"] == 2
    assert (task,cards)==old


def test_complementary_counterexample_is_preferred_over_repetition():
    rows = [example(1,revisit=["setup_violating_endpoints"]),example(2),example(3)]
    out = context.compose(request(),iter(rows),enabled=True)
    assert out["selected"] == ["C00003","C00001","C00002"]
    assert context.compose(request(),rows,enabled=False)["selected_indices"] == [2,1,0]


def test_distinct_design_and_program_outcome_deduplication():
    rows = [example(1),example(2),example(3),example(4,program=example(1)["program"]),
            example(5,program=example(1)["program"],reason="improved",revisit=[]),
            example(2,reason="no_gain")]
    enabled = context.compose(request(),rows,enabled=True)
    assert enabled["eligible"] == 6 and enabled["omitted"] == 2
    assert set(enabled["selected_indices"]) == {2,3,4,5}
    assert context.compose(request(),rows,enabled=False)["selected_indices"] == [5,4,3,2,1,0]


def test_inconclusive_control_does_not_outweigh_safe_evidence():
    rows = [example(1,features=dict(INITIAL,setup_tns=-100)), example(2,reason="unsafe_control")]
    assert context.compose(request(),rows,enabled=True)["selected_indices"] == [0,1]


@pytest.mark.parametrize("enabled",[True,False])
def test_budget_never_splits_actions_or_erases_the_current_failure(enabled):
    task, cards = request(), [example(1)]
    all_text = context.compose(task,cards,enabled=enabled)
    minimum = context.compose(task,[],enabled=enabled)
    for n in (0,1,minimum["chars"]-1):
        out=context.compose(task,cards,enabled=enabled,max_chars=n)
        assert out["status"]=="insufficient_budget" and out["chars"]==0 and not out["selected"]
    for n in (minimum["chars"],all_text["chars"]-1):
        out=context.compose(task,cards,enabled=enabled,max_chars=n)
        assert out["text"]==minimum["text"] and out["selected"]==[]
    assert context.compose(task,cards,enabled=enabled,max_chars=all_text["chars"]) == all_text


@pytest.mark.parametrize("enabled",[True,False])
def test_filters_are_identical_and_only_closed_fields_reach_the_model(enabled):
    bad = "/tmp/not-a-label"
    rows = [example(2,case=bad),example(3,scope=ev.digest("another")),
            example(4,context="timing_only|setup"),example(5,case=TASK["case"]),
            example(6,reason=bad),example(7,revisit=[bad]),
            example(8,seconds=float("nan")),example(9,features=dict(INITIAL,setup_tns=-float("inf"))),
            example(10,program={"steps":[["exec",0]]}),example(11,seconds=False),
            example(12,note=bad,features=dict(INITIAL,txt=bad))]
    task = dict(request(),objective=bad,diagnostic=bad,output=bad)
    out = context.compose(task,rows,enabled=enabled)
    assert out["eligible"] == 1 and out["selected_indices"] == [10]
    assert not any(k in out["text"] for k in ("C00012","C00100",bad,SCOPE,task["request"]))


def test_ambiguous_plain_packet_cannot_mix_scopes():
    task = forge.packet(INITIAL,dict(context=""),HELP)
    assert context.compose(task,[example(1)],enabled=True)["eligible"] == 1
    with pytest.raises(ValueError):
        context.compose(task,[example(1),example(2,scope=ev.digest("new"))],enabled=True)


@pytest.mark.parametrize("change",[dict(units="s"),dict(bounds={}),dict(schema="other"),
                          dict(current=dict(INITIAL,setup_wns="NaN"))])
def test_bad_task_cannot_request_prompt(change):
    with pytest.raises(ValueError):
        context.compose(dict(request(),**change),[],enabled=True)


@pytest.mark.parametrize("args",[dict(enabled=1),dict(enabled=False,max_chars=-1),
                        dict(enabled=True,max_chars=True)])
def test_invalid_budget(args):
    with pytest.raises(ValueError):
        context.compose(request(),[],**args)
