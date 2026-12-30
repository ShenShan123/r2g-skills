"""Offline safety tests. No EDA command or outside data is needed."""
from copy import deepcopy
import pytest
from r2g_agent import (harness_period52 as period, harness_gate52 as gate,
                       harness_audit52 as audit, harness_checkpoint52 as cp,
                       rsi_evidence as ev)


@pytest.mark.parametrize("reference", [0,252.45,195.66,1357.6,13392.79])
def test_measured_floorplan(reference):
    def measure(p):
        return min(.65*(p-reference), .9*(p-reference)+30)
    ps=[]
    if reference==0:
        with pytest.raises(ValueError):
            period.estimate(measure,200,ps)
        return
    p=period.estimate(measure,measure(2000),ps)
    assert p==ps[-1][0] and abs(ps[-1][1])<.1 and abs(reference-p)<.15
    assert abs(period.target(p)-p*.65)<.0051


@pytest.mark.parametrize('value',[False, '0.5',0,10,1e30, float('inf'), float('nan')])
def test_prohibit_clamping(value):
    with pytest.raises(ValueError):
        period.target(value)


@pytest.mark.parametrize('fn,ws',[(lambda p:1,1),(lambda p:float('nan'),.1),
                                    (lambda p:-p,-2000),(lambda p:p-2000,1),
                                    (lambda p:float('inf'),0)])
def test_bad_measurements(fn,ws):
    with pytest.raises(ValueError):
        period.estimate(fn,ws,[])


def case(debt=100.,count=3,price=20.):
    metrics=dict(setup_tns=-100.,setup_wns=-10.,setup_violating_endpoints=12,
                 hold_tns=0.,hold_wns=1.,hold_violating_endpoints=0,area=1.,leakage=2.,power=5.)
    x=dict(run="RUN_a",rtl={"file.v":ev.digest('target')},metrics=dict(metrics,gds=ev.digest('original')))
    route=dict(run="RUN_b",observed=dict(metrics,setup_tns=-debt),sta=ev.digest("b"),
               risks=["setup_tns"] if debt>100 else [])
    rows=[dict(risks=["setup_wns"],family=str(i),cpu=price,gds=ev.digest(str(i)),
               post=ev.digest(['post',i]),rtl=[ev.digest(['file',i])],end=100,
               receipt=ev.digest(['receipt',i]),signoff_s=1) for i in range(count)]
    rule=gate._rule(rows)
    args=dict(family="target", begin=101,terminal=True, rule=rule,pinned=ev.digest(rule))
    return x,route,args


@pytest.mark.parametrize("n,price,debt,halt", [(3,20,101,True),(2,900,101,False),
                             (3,10,101,False),(4,15,100,False),(4,20,99,False)])
def test_trigger_only_with_hard_loss_and_cost(n,price,debt,halt):
    orig,r,a=case(debt,n,price)
    assert gate.screen(orig,r,**a)["stop"] is halt


@pytest.mark.parametrize('issue',["nonterminal","unknown","pin","tamper","timing","family","rtl",
             "layout","reuse","future","cost","bad","zero","count","missing","duplicate"])
def test_untrusted_gate(issue):
    orig,r,a=case(101)
    h=a["rule"]["rows"]
    if issue=="nonterminal":a["terminal"]=False
    if issue=="unknown":r["risks"].append("drc")
    if issue=="pin":a["pinned"]="f"*64
    if issue=='timing':r["observed"]["setup_tns"]=-99
    if issue=='family':a["family"]="0"
    if issue=='rtl':orig["rtl"]["x"]=h[0]["rtl"][0]
    if issue=='layout':orig["metrics"]["gds"]=h[0]["post"]
    if issue=='reuse':r["run"]=orig["run"]
    if issue=='future':a["begin"]=100
    if issue=='cost':h[0]["cpu"]=-1
    if issue=='bad':r['observed']['area']=float('nan')
    if issue=='zero':r['observed']['leakage']=0
    if issue=='count':r['observed']['hold_violating_endpoints']=1.5
    if issue=='missing':r['observed'].pop('power')
    if issue=='duplicate':h[0]=deepcopy(h[1])
    if issue=='tamper':a['rule']['enabled']=False
    if issue in ("cost","tamper","duplicate"):
        a["pinned"]=ev.digest(a["rule"])
    with pytest.raises(ValueError):gate.screen(orig,r,**a)


def test_wrong_digest_or_command_bill():
    audit.sealed(dict(x=1,proof=ev.digest(dict(x=1))))
    with pytest.raises(ValueError):audit.sealed(dict(x=2,proof=ev.digest(dict(x=1))))
    call=dict(key="job",cpu=12.,seconds=7.)
    audit.costs([call],13.,8.)
    for calls in [[call,call],[dict(call,cpu=-1)],[dict(call,seconds=9)],[dict(call,cpu=15)]]:
        with pytest.raises(ValueError):audit.costs(calls,13.,8.)
