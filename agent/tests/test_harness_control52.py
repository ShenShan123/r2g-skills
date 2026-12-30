"""No EDA. Exercise boundaries and cross-family policy using synthetic receipts."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from r2g_agent import (backend, harness_alternative52 as alt,
    harness_checkpoint52 as cp, harness_decision52 as dec,
    harness_portfolio52 as port, pipeline, rsi_evidence as ev)


def snap(key="parent", drc=None, debt=100, worst=-15, hold=0):
    n=sum((drc or {}).values())
    return dict(run='RUN_'+key,metrics=dict(
        drc_rules=drc or {},drc_violations=n,lvs='clean',time_unit='ps',
        setup_tns=-debt,setup_wns=worst if debt else 2,setup_violating_endpoints=10 if debt else 0,
        hold_tns=hold,hold_wns=hold,hold_violating_endpoints=int(hold<0),power=100.,area=100.,
        leakage=50.,report=ev.digest('report'+key),gds=ev.digest(key)),
        geometry={'die':23,'core':20},rtl={'rtl/top.v':ev.digest('rtl')},sdc='1'*64,applied='0'*64,
        diagnosis={'mechanism':'setup'})


def test_clock():
    clock=cp.PrefixClock(cp.Limits(120,180,70))
    assert clock.remaining('synth',100,2000)==120
    assert clock.remaining('flow',130,30)==30
    assert clock.remaining('flow',185)==35
    assert clock.remaining('signoff',219)==180
    assert clock.remaining('signoff',300)==99
    with pytest.raises(pipeline.DesignBudgetExpired):
        clock.remaining('signoff',399)
    with pytest.raises(ValueError):
        clock.remaining('flow',400)
    assert cp.Limits().prefix_minutes==175


@pytest.mark.parametrize('bad',[0,-2,1.4,True,'4',None])
def test_bad_limits(bad):
    for key in vars(cp.Limits()):
        with pytest.raises(ValueError):
            cp.Limits(**{key:bad})


def test_interrupted_implementation():
    clock=cp.PrefixClock(cp.Limits())
    assert clock.remaining('synth',1)==6000
    with pytest.raises(pipeline.DesignBudgetExpired):
        clock.remaining('flow',6001)


@pytest.mark.parametrize('metric,value',[
 ('setup_tns',-101),('setup_wns',-15.01),('setup_violating_endpoints',11),
 ('area',105.1),('power',105.1),('leakage',52.51)])
def test_protect_original(metric,value):
    orig=snap(drc={'M5.S.4':7})
    better=snap('p',debt=90)
    assert port.compare(orig,orig,better)['accepted']
    better['metrics'][metric]=value
    d=port.compare(orig,orig,better)
    assert not d['accepted'] and metric in d['risks']


def test_incumbent_and_new_hold():
    orig=snap(drc={'M5.S.4':4})
    a=snap('a',debt=80)
    b=snap('b',debt=90)
    assert port.compare(orig,orig,b)['accepted']
    assert not port.compare(orig,a,b)['accepted']
    assert not port.compare(orig,a,snap('h',debt=60,hold=-.01))['accepted']
    assert port.compare(orig,a,snap('clean',debt=0))['closed']


@pytest.mark.parametrize('key',['rtl','geometry','applied','sdc','run'])
def test_no_mixed_inputs(key):
    a=snap()
    b=snap('b',debt=40)
    b[key]=a['run'] if key=='run' else 'changed'
    with pytest.raises(ValueError):
        port.compare(a,a,b)


def cfg():
    base=port.signoff_scripts().parent/'assets/platforms/asap7'
    return (f'override export TECH_LEF = {base}/asap7_tech_asym.lef\n'
            f'export SC_LEF = {base}/asap7sc7p5t_R_side_safe_pin_window.lef\n')


def test_fused_and_exclusive(tmp_path,monkeypatch):
    monkeypatch.delenv('R2G_REPAIR_ACTION_POLICY_FILE',raising=False)
    m=snap(drc={'GATE.S.3':1,'M5.S.5':13,'V1.S.1':1,'M1.S.2':2,'Other':1})['metrics']
    r=port.targets(m)
    assert r==dict(edits={'TECH_LEF':port.UM,'POST_GLOBAL_ROUTE_TCL':port.GAP,'SC_LEF':port.XOR},
                   uncovered=['Other'],from_stage='synth')
    text=port.materialize(cfg(),m)
    assert text.count(port.XOR)==1 and port.OBS not in text
    pad=alt.pad_config(text,tmp_path,None)
    assert 'gap_close' not in pad and 'R2G_GAP_MODE' not in pad and 'PLACEMENT = 1' in pad
    with pytest.raises(ValueError):
        port.materialize(text,m)
    with pytest.raises(ValueError):
        alt.pad_config(pad,tmp_path,'script')
    assert port.targets(snap(drc={'V1.S.1':1})['metrics'])['edits']=={'SC_LEF':port.OBS}
    assert not port.targets(snap(drc={'V1.S.1':0})['metrics'])['edits']


@pytest.mark.parametrize('key',['TECH_LEF','SC_LEF','PRE_GLOBAL_ROUTE_TCL','POST_GLOBAL_ROUTE_TCL',
                                 'CELL_PAD_IN_SITES_DETAIL_PLACEMENT','R2G_REPAIR_ACTION_POLICY_FILE'])
def test_reject_external_overrides(monkeypatch,key):
    monkeypatch.setenv(key,'override')
    with pytest.raises(ValueError):
        port.materialize(cfg(),snap(drc={'V1.S.1':3})['metrics'])


def cts(tmp_path):
    run=tmp_path/'backend/RUN_123'
    run.mkdir(parents=True)
    cfg=tmp_path/'constraints/config.mk'
    cfg.parent.mkdir()
    cfg.write_text('export DESIGN_NAME = ctstest\n')
    (run/'run-meta.json').write_text(json.dumps(dict(run_tag=run.name,platform='asap7',
        config_mk=str(cfg),finish_completed=False,make_status=2)))
    (run/'stage_log.jsonl').write_text(json.dumps(dict(stage='cts',status=2)))
    log='[INFO RSZ-0032] Inserted 1220 hold buffers.\n[ERROR RSZ-0060] Max buffer count reached.'
    (run/'flow.log').write_text(log)
    return run,log


def test_cts_bounded(tmp_path,monkeypatch):
    run,log=cts(tmp_path)
    monkeypatch.delenv('R2G_CTS_HOLD_RECOVERY',raising=False)
    assert backend.candidate(tmp_path,'asap7',log,run=run) is None
    monkeypatch.setenv('R2G_CTS_HOLD_RECOVERY','1')
    a=backend.candidate(tmp_path,'asap7',log,run=run)
    assert a['from_stage']=='cts' and set(a['config_edits'])=={'PRE_CTS_TCL'}
    assert '-max_buffer_percent 40' in Path(a['config_edits']['PRE_CTS_TCL']).read_text()
    backend.apply(tmp_path,a)
    assert backend.candidate(tmp_path,'asap7',log,run=run) is None


@pytest.mark.parametrize('fault',['stage','empty','hook','policy','other','missing','stale'])
def test_reject_wrong_cts_failure(tmp_path,monkeypatch,fault):
    run,log=cts(tmp_path)
    monkeypatch.setenv('R2G_CTS_HOLD_RECOVERY','1')
    if fault=='stage':(run/'stage_log.jsonl').write_text('{"stage":"place","status":2}')
    if fault=='empty':(run/'stage_log.jsonl').write_text('')
    if fault=='hook':monkeypatch.setenv('PRE_CTS_TCL','someone.tcl')
    if fault=='policy':monkeypatch.setenv('R2G_REPAIR_ACTION_POLICY_FILE','extern')
    if fault=='other':(run/'flow.log').write_text('another error')
    if fault=='missing':(run/'run-meta.json').unlink()
    if fault=='stale':(run/'run-meta.json').write_text('{}')
    assert backend.candidate(tmp_path,'asap7',log,run=run) is None


def make_case(family='test',wave=4,role='rescue'):
    a=snap(family+'orig',drc={'M5.S.4':2})
    b=snap(family+'phys',debt=110 if role=='rescue' else 80)
    a['rtl']=b['rtl']={'rtl/top.v':ev.digest(family)}
    return dec.ticket(family,wave,a,b,300)


def example(n,won=False,cpu=200):
    c=make_case('reference'+str(n),wave=1)
    entry=dict(version=dec.VERSION,side='ON',ticket=c,evidence=ev.digest(n),kind='signed',
               won=won,knobs=[1,1],risks=[] if won else ['setup_wns'],lead=.001,incremental_cpu=cpu,cpu=cpu,seconds=115)
    return dict(entry,proof=ev.digest(entry))


def probes(offer,delta=.2):
    rows={}
    for k,prog in offer['programs'].items():
        d=delta if k=='m1_p1' else 0
        raw=f'''BEFORE
tns max -100
worst slack max -20
tns min 0
worst slack min 3
R2G_ECO_BEGIN
R2G_ECO_END
AFTER
tns max {-100+d}
worst slack max -20
tns min 0
worst slack min 2
FINISH
'''
        rows[k]=dict(dec.timing.measure(raw),rc=0,
                     program=dec.timing.digest(dec.forge.tcl(prog)),raw=raw,source='0'*64)
    return rows


@pytest.mark.parametrize('bad',['side','future','same_family','same_layout','rtl','proof','cost','version','duplicate','false_win'])
def test_leakage_and_history(bad):
    a=make_case()
    r=example(1)
    if bad=='side':r['side']='OFF'
    if bad=='future':r['ticket']['wave']=4
    if bad=='same_family':r['ticket']['family']=a['family']
    if bad=='same_layout':r['ticket']['layout']=a['original']
    if bad=='rtl':r['ticket']['rtl']=a['rtl']
    if bad=='cost':r['cpu']=0
    if bad=='version':r['version']='different'
    if bad=='false_win':r.update(kind='negative_screen',won=True)
    if bad=='proof':r['won']=True
    else:r['proof']=ev.digest({k:v for k,v in r.items() if k!='proof'})
    with pytest.raises(ValueError):
        dec.proposal(a,[r,r] if bad=='duplicate' else [r])


@pytest.mark.parametrize('count,delta,skip',[(0,.2,False),(1,.2,False),(2,.2,True),(2,5,False)])
def test_stop_only_after_repeated_paid_misses(count,delta,skip):
    case=make_case()
    hist=[example(i) for i in range(count)]
    offer=dec.proposal(case,hist)
    r=dec.plan(case,hist,offer,probes(offer,delta))
    assert r['front']==['m1_p1']
    assert (r['selected'] is None)==skip
    assert (r['reason']=='repeated_costly_miss')==skip


@pytest.mark.parametrize('other',['success','cheap','role'])
def test_keep_estimate(other):
    case=make_case(role='refine' if other=='role' else 'rescue')
    hist=[example(1),example(2,won=other=='success',cpu=1 if other=='cheap' else 40)]
    offer=dec.proposal(case,hist)
    r=dec.plan(case,hist,offer,probes(offer))
    assert r['selected']=='m1_p1'


def test_mixed_cts_is_error():
    case=make_case()
    offer=dec.proposal(case,[])
    rows=probes(offer)
    rows['m1_p1']['source']='1'*64
    with pytest.raises(ValueError):
        dec.plan(case,[],offer,rows)


def test_no_missing_evidence():
    case=make_case()
    offer=dec.proposal(case,[])
    rows=probes(offer)
    del rows['m1_p1']
    with pytest.raises(ValueError):
        dec.plan(case,[],offer,rows)
    for row in probes(offer).values():assert row['after']['hold_tns']==0
    assert dec.feedback(case,dict(side='ON',error='timeout',trial={})) is None
    with pytest.raises(ValueError):
        dec.feedback(case,dict(side='OFF',trial=None))


def shadow_data():
    """No intermediate signoff information or synthetic DRC result is passed."""
    from r2g_agent import harness_defer52 as shadow
    orig = snap(drc={"M5.S.4": 7})
    after = snap("new", debt=110)
    fields = ["area", "leakage", "power", *(p+"_"+m for p in ("setup", "hold")
              for m in ("wns", "tns", "violating_endpoints"))]
    screen = dict(run=after["run"], observed={k: after["metrics"][k] for k in fields},
                  sta=ev.digest("sta"), risks=["setup_tns"])
    files = {"4_cts.odb": ev.digest("odb"), "4_cts.sdc": ev.digest("sdc")}
    source = dict(schema="r2g-checkpoint-33-v1", files=files,
                  context=shadow.trials.checkpoint(after, "top", files))
    inputs = dict(parent=orig, screen=screen, family="target", wave=3,
                  layout=after["metrics"]["gds"], history=[], top="top",
                  manifest=source, setup_only=True)
    offer = dec.proposal(dec.ticket("target", 3, orig, after, 30.), [])
    rows = probes(offer)
    for v in rows.values():
        v.update(source=shadow.trials.cache.digest(source))
    inputs.update(probes=rows)
    return shadow, inputs


def no_safe_action():
    shadow, args = shadow_data()
    for row in args["probes"].values():
        raw = row["raw"].replace("worst slack min 2", "worst slack min -1")
        row.update(dec.timing.measure(raw), raw=raw)
    return shadow, args


def test_defer_requires_every_continuation_to_abstain():
    s, args = no_safe_action()
    assert s.shadow(**args) == dict(opportunity=True, reason="all_abstain", variants=2)
    args["history"] = [example(1, won=True)]
    assert s.shadow(**args)["reason"] == "history_needs_other_probes"


def test_preserve_measured_setup_rescue():
    s, args = shadow_data()
    assert s.shadow(**args)["reason"] == "preserve_recovery"


@pytest.mark.parametrize("reason", ["extra", "timeout", "missing", "gap", "safe"])
def test_defer_is_conservative(reason):
    s, a = no_safe_action()
    if reason == "extra":
        a["setup_only"] = False
    if reason == "timeout":
        a["probes"]["m1_p1"]["rc"] = 124
    if reason == "missing":
        a["probes"].pop("m1_p50")
    if reason == "gap":
        a["parent"]["metrics"]["drc_rules"] = {"GATE.S.1": 7}
    if reason == "safe":
        a["screen"]["observed"]["setup_tns"] = -99
        a["screen"]["risks"] = []
    assert not s.shadow(**a)["opportunity"]


@pytest.mark.parametrize("fault", ["mixed", "stale", "same_gds", "future", "veto", "program", "raw"])
def test_defer_rejects_invalid_inputs(fault):
    s, a = no_safe_action()
    if fault == "mixed":
        a["probes"]["m1_p1"]["source"] = "f"*64
    if fault == "stale":
        a["screen"]["run"] += "_late"
    if fault == "same_gds":
        a["layout"] = a["parent"]["metrics"]["gds"]
    if fault == "future":
        a.update(wave=1, history=[example(3)])
    if fault == "veto":
        a["screen"]["risks"] = []
    if fault == "program":
        a["probes"]["m1_p1"]["program"] = ev.digest("other")
    if fault == "raw":
        a["probes"]["m1_p1"]["after"]["setup_tns"] = -20
    with pytest.raises(ValueError):
        s.shadow(**a)
