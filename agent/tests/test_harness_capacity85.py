"""R85 diagnostics and proposal selection with synthetic logs only."""
from copy import deepcopy
import json

import pytest

from r2g_agent import harness_capacity85 as h

RUN, TOP, VAR = "RUN_demo01", "example", "case0"
PATH = "/work/demo/constraints/config.mk"
META = dict(run_tag=RUN, platform="asap7", design_name=TOP, flow_variant=VAR,
            config_mk=PATH, finish_completed=False, make_status=2)
STEPS = [dict(stage=s,status=n) for s,n in zip(("synth","floorplan","place","cts"),(0,0,0,2))]
ERROR = ("[INFO RSZ-0032] Inserted 157 hold buffers.\n"
         "[ERROR RSZ-0060] Max buffer count reached.\n"
         "Error: cts.tcl, 142 RSZ-0060\n")
CAP, HOLD = h.CAP, h.HOLD
FILES = {CAP:"/work/hold85/cts_hold_capacity.tcl", HOLD:"/work/hold85/hb_hold.tcl"}
CONFIG = "export DESIGN_NAME = example\nexport PLATFORM = asap7\n"


def diagnose(meta=META, steps=STEPS, raw=ERROR, run=RUN):
    return h.diagnosis(meta,steps,raw,run,TOP,VAR,PATH)


def test_capacity_diagnosis_requires_agreeing_failure_evidence():
    assert diagnose() == 157
    with pytest.raises(ValueError):
        diagnose(dict(META,run_tag="RUN_../bad"),run="RUN_../bad")
    for steps in (STEPS[:-1],STEPS[::-1],STEPS+STEPS[-1:],
                  STEPS[:-1]+[dict(stage="cts",status=0)],
                  [dict(stage="synth",status=2)]+STEPS[1:]):
        with pytest.raises(ValueError):
            diagnose(steps=steps)


@pytest.mark.parametrize("change", [dict(run_tag="RUN_2"),dict(platform="sky130hd"),
    dict(design_name="different"),dict(flow_variant="other"),dict(config_mk=PATH+".old"),
    dict(finish_completed=True),dict(make_status=0)])
def test_other_run_is_not_diagnosable(change):
    with pytest.raises(ValueError):
        diagnose(dict(META,**change))


@pytest.mark.parametrize("raw", [
    "",ERROR+ERROR,ERROR+"[ERROR OTHER-1234] fatal\n",ERROR.replace("157","0"),
    ERROR.replace("157","-1"),ERROR.replace("hold buffers","setup buffers"),
    ERROR.replace("buffers.\n","buffers.\nintervening action\n"),
    ERROR.replace("cts.tcl","route.tcl"),ERROR.replace("142 RSZ-0060","142 RSZ-00600"),
    ERROR.replace("Max buffer count reached.","wrong cause"),ERROR.split("Error:")[0]])
def test_unrelated_or_ambiguous_cause_is_rejected(raw):
    with pytest.raises(ValueError):
        diagnose(raw=raw)


@pytest.mark.parametrize("key", [CAP,HOLD])
def test_append_only_to_preapproved_template(key):
    # The worker authenticates the original configuration and hook hashes.
    # configure itself is only asked to check the pinned template for conflicts.
    path = FILES[key]
    suffix = "\nexport PRE_CTS_TCL = "+path+"\n"
    if key == HOLD:
        suffix += "export PRE_GLOBAL_ROUTE_TCL = "+path+"\nexport R2G_MAX_BUFFER_PERCENT = 40\n"
    result = h.configure(CONFIG,key,path)
    assert result == CONFIG+suffix
    with pytest.raises(ValueError):
        h.configure(result,key,path)


@pytest.mark.parametrize("text", [
    "export PRE_CTS_TCL = old","POST_CTS_TCL := old","PRE_GLOBAL_ROUTE_TCL ?= old",
    "R2G_MAX_BUFFER_PERCENT = 7","SKIP_CTS_REPAIR_TIMING = 1","HOLD_SLACK_MARGIN = 1",
    "SETUP_SLACK_MARGIN = 1","DONT_USE_CELLS = cells","include extra.mk",
    "  -include extra.mk","FOO = one\\\ntwo","FOO = $(OTHER)","FOO = \x60other\x60"])
def test_conflicting_template_is_refused(text):
    with pytest.raises(ValueError):
        h.configure(CONFIG+text,CAP,FILES[CAP])


def test_no_foreign_key_hook_or_uncontrolled_path():
    for key,path in (("unknown",FILES[CAP]),(CAP,FILES[HOLD]),(HOLD,FILES[CAP]),
                     (CAP,FILES[CAP][1:]),(CAP,"/tmp/.."+FILES[CAP]),
                     (CAP,"/tmp a"+FILES[CAP]),(CAP,"/tmp\nx"+FILES[CAP])):
        with pytest.raises(ValueError):
            h.configure(CONFIG,key,path)


def restart(stage):
    steps = ["synth","floorplan","place"] + (["cts"] if stage=="route" else [])
    parents = {s:dict(run_tag=RUN,artifact=f"{i}_{s}.odb",sha256=str(i)*64)
               for i,s in enumerate(steps,start=1)}
    evidence = {s:dict(verified=True,parent_run=r["run_tag"],artifact=r["artifact"],
                       sha256=r["sha256"],parent_sha256=r["sha256"]) for s,r in parents.items()}
    return dict(from_stage=stage,enforced=True,platform="asap7",design=TOP,flow_variant=VAR,
                no_clean=False,reused_stages=steps,violations=[],parent_lineage=evidence),parents


@pytest.mark.parametrize("stage", ["cts","route"])
def test_restart_requires_all_and_only_the_correct_predecessors(stage):
    meta,parents = restart(stage)
    h.lineage(meta,stage,TOP,VAR,parents)
    for updates in (dict(from_stage="place"),dict(platform="other"),dict(design="other"),
                    dict(flow_variant=VAR+"2"),dict(no_clean=True),dict(enforced=False),
                    dict(reused_stages=meta["reused_stages"][::-1]),dict(violations=["unexpected"]),
                    dict(parent_lineage=dict(meta["parent_lineage"],other={})),dict(parent_lineage={})):
        with pytest.raises(ValueError):
            h.lineage(dict(meta,**updates),stage,TOP,VAR,parents)
    del parents["place"]
    with pytest.raises(ValueError):
        h.lineage(meta,stage,TOP,VAR,parents)


def test_no_unregistered_restart_even_with_matching_predecessors():
    meta,parents = restart("route")
    with pytest.raises(ValueError):
        h.lineage(dict(meta,from_stage="finish"),"finish",TOP,VAR,parents)


@pytest.mark.parametrize("change", [dict(verified=False),dict(parent_run="RUN_later"),
    dict(artifact="another.odb"),dict(sha256="f"*64),dict(parent_sha256="f"*64),
    dict(sha256="f"*64,parent_sha256="f"*64)])
def test_mismatched_checkpoint_is_rejected(change):
    meta,parents = restart("route")
    meta["parent_lineage"]["cts"].update(change)
    with pytest.raises(ValueError):
        h.lineage(meta,"route",TOP,VAR,parents)


def test_equal_but_malformed_digest_is_rejected():
    meta,parents = restart("cts")
    meta["parent_lineage"]["place"].update(sha256="bad",parent_sha256="bad")
    parents["place"]["sha256"] = "bad"
    with pytest.raises(ValueError):
        h.lineage(meta,"cts",TOP,VAR,parents)


CAP_TOKEN = "R2G_CTS_BUFFER_PERCENT 40\n"
HOLD_TOKEN = "R2G_HB_HOLD split: setup pass, then hold pass with 12 HB cells allowed\n"
ACTION = "repair_timing -setup_margin 0 -hold_margin 0 -repair_tns 100 -max_buffer_percent 40 -verbose\n"
SETUP = ACTION.replace("-max_buffer", "-setup -max_buffer")
HOLD_PASS = ACTION.replace("-max_buffer", "-hold -max_buffer")
INSERTED = "[INFO RSZ-0032] Inserted 23 hold buffers.\n"
ONE = CAP_TOKEN+ACTION+INSERTED
TWO = HOLD_TOKEN+SETUP+HOLD_PASS+INSERTED


def test_exact_consumed_action_and_insertion_counts():
    assert h.consumed(CAP,ONE) == [23]
    assert h.consumed(HOLD,TWO+INSERTED.replace("23","0")) == [23,0]
    assert h.consumed(HOLD,HOLD_TOKEN+SETUP+HOLD_PASS) == []


@pytest.mark.parametrize("key,raw", [
    ("unknown",ONE),(CAP,TWO),(HOLD,ONE),(CAP,ONE+ACTION),(CAP,ONE+HOLD_TOKEN),
    (CAP,CAP_TOKEN+SETUP),(CAP,CAP_TOKEN+HOLD_PASS),(CAP,ACTION),(CAP,CAP_TOKEN+ONE),
    (CAP,ONE.replace("PERCENT 40","PERCENT 400")),(HOLD,TWO+CAP_TOKEN),(HOLD,TWO+HOLD_TOKEN),
    (HOLD,TWO.replace("12 HB","0 HB")),(HOLD,HOLD_TOKEN+HOLD_PASS+SETUP),
    (HOLD,HOLD_TOKEN+SETUP+SETUP),(HOLD,HOLD_TOKEN+SETUP),(HOLD,SETUP+HOLD_PASS)])
def test_wrong_hook_marker_or_split_is_rejected(key,raw):
    with pytest.raises(ValueError):
        h.consumed(key,raw)


@pytest.mark.parametrize("before,after", [
    ("-hold_margin 0","-hold_margin 1"),("-setup_margin 0","-setup_margin 0 -setup_margin -1"),
    ("-repair_tns 100","-repair_tns 20"),("-max_buffer_percent 40","-max_buffer_percent 400"),
    ("-verbose","-max_buffer_percent 5 -verbose"),("-verbose","-hold_margin 5 -verbose"),
    ("-verbose","-allow_setup_violations -verbose"),("-verbose","-unknown -verbose"),
    ("-verbose",""),("-setup_margin 0 -hold_margin 0","-hold_margin 0 -setup_margin 0")])
def test_drift_or_conflicting_option_is_detected_in_each_pass(before,after):
    for key,raw,action in ((CAP,ONE,ACTION),(HOLD,TWO,SETUP),(HOLD,TWO,HOLD_PASS)):
        with pytest.raises(ValueError):
            h.consumed(key,raw.replace(action,action.replace(before,after)))



DPL = ("cts__utilization__before__dpl","cts__design__instance__displacement__total",
       "cts__design__instance__displacement__mean","cts__design__instance__displacement__max",
       "cts__route__wirelength__estimated","cts__dpl__hpwl__delta","cts__dpl__hpwl__delta__percent")
AREA = "cts__design__instance__area"
TIMING = ("cts__timing__setup__tns","cts__timing__setup__ws",
          "cts__timing__hold__tns","cts__timing__hold__ws")


def metrics(setup=(-10.,-3.), hold=(-5.,-1.), area=987.6):
    return dict(zip((*TIMING,AREA),(*setup,*hold,area)))


def encoded(*extra):
    # Use a list of pairs to retain duplicates in the actual JSON text.
    pairs = [*metrics().items(),*extra]
    return ("{"+",".join(json.dumps(k)+":"+json.dumps(v) for k,v in pairs)+"}").encode()


def test_only_timing_and_area_retained_despite_repeated_dpl_counters():
    diagnostics = [(k,n) for n in (1.,2.) for k in DPL]
    extra = ("cts__timing__hold__violations",6)
    parsed = h.parse_metrics(encoded(*diagnostics,extra,("route__timing__setup__ws",20),
                                     ("cts__design__instance__area__stdcell",43)))
    assert parsed == {**metrics(),extra[0]:extra[1]}
    assert h.measures(parsed) == dict(setup_tns=-10.,setup_ws=-3.,hold_tns=-5.,hold_ws=-1.,area=987.6)


@pytest.mark.parametrize("key", DPL)
def test_only_two_numeric_diagnostics_per_allowlisted_name(key):
    assert h.parse_metrics(encoded((key,1.2),(key,7.))) == metrics()
    with pytest.raises(ValueError):
        h.parse_metrics(encoded((key,1.),(key,1.),(key,1.)))
    for value in (None,True,"1",float("nan")):
        with pytest.raises(ValueError):
            h.parse_metrics(encoded((key,1.),(key,value)))


@pytest.mark.parametrize("key", (*TIMING,AREA,"cts__timing__other","cts__not_on_list",
                                 "dpl__hpwl__delta","cts__design__instance__area__stdcell"))
def test_any_other_duplicate_is_ambiguous_even_with_identical_values(key):
    value = metrics().get(key,1.)
    pairs = [(key,value)] if key in metrics() else [(key,value)]*2
    with pytest.raises(ValueError):
        h.parse_metrics(encoded(*pairs))


def test_malformed_incomplete_and_invalid_timing_exports_cannot_vote():
    for raw in (b"[1]",b"true",b"not JSON",b"{}",encoded(("cts__timing__additional",False)),
                encoded(("cts__timing__extra",float("inf")))):
        with pytest.raises((KeyError,ValueError)):
            h.parse_metrics(raw)
    for key in metrics():
        incomplete = metrics()
        del incomplete[key]
        with pytest.raises((KeyError,ValueError)):
            h.parse_metrics(json.dumps(incomplete).encode())


def test_tns_roundoff_and_clean_slack_are_valid():
    assert h.measures(metrics((0.,0.),(0.,4.)))["hold_ws"] == 4.
    assert h.measures(metrics((-1.,-1.0009)))["setup_ws"] == -1.0009


@pytest.mark.parametrize("invalid", [
    metrics((1.,1.)),metrics((0.,-.1)),metrics((-1.,0.)),metrics((-2.,-2.002)),
    metrics(hold=(0.,-.001)),metrics(hold=(-2.,-.0)),metrics(hold=(1.,-1.)),
    metrics(area=0),metrics(area=-1),metrics(area=1e17),metrics(area=True),
    metrics(hold=(0.,float("inf"))),metrics(hold=(float("nan"),-1.)),
    metrics((-1e17,-1.)),metrics(("-1",-1.))])
def test_invalid_measures_and_sentinels_are_rejected(invalid):
    with pytest.raises(ValueError):
        h.measures(invalid)
    with pytest.raises(ValueError):
        h.parse_metrics(json.dumps(invalid).encode())


def pair(cap,hold):
    rows = {}
    for key,detail in ((CAP,cap),(HOLD,hold)):
        row = dict(key=key,parent="a"*64,placement={"sha256":"f"*64},
                   applied=False,confirmed=True,status="capacity_failed")
        if detail is not None:
            row.update(status="passed",metrics=detail)
        rows[key] = row
    return rows


@pytest.mark.parametrize("cap,hold,expected", [
    (None,None,None),(None,metrics(),HOLD),(metrics(),None,CAP),
    (metrics(),metrics(),CAP),
    (metrics(),metrics(hold=(-4.,-1.)),HOLD),
    (metrics(),metrics((-10.,-2.)),HOLD),
    (metrics((-9.,-3.)),metrics(),CAP),
    (metrics(hold=(-5.,-.8)),metrics(),CAP),
    (metrics((-9.,-4.)),metrics(),None),
    (metrics((-9.,-2.),(-6.,-2.)),metrics(),None),
    (metrics(),metrics(hold=(-4.,-1.1)),None)])
def test_buy_at_most_one_timing_dominant_action_or_abstain(cap,hold,expected):
    rows = pair(cap,hold)
    before = deepcopy(rows)
    assert h.propose(rows) == expected
    assert h.propose(dict(reversed(list(rows.items())))) == expected
    assert rows == before


def test_both_arms_must_be_bound_to_the_same_parent_even_if_one_failed():
    for second in (metrics(),None):
        rows = pair(metrics(),second)
        for edit in (dict(parent="b"*64),dict(placement={"sha256":"0"*64}),dict(key=CAP),
                     dict(status="failed"),dict(confirmed=False),dict(applied=True)):
            with pytest.raises(ValueError):
                h.propose({CAP:rows[CAP],HOLD:dict(rows[HOLD],**edit)})
        with pytest.raises(ValueError):
            h.propose({CAP:rows[CAP]})
        with pytest.raises(ValueError):
            h.propose(dict(rows,third=rows[CAP]))
    with pytest.raises(ValueError):
        h.propose(pair(metrics(area=0.),None))
