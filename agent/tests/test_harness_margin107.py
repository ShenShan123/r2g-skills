"""R107 diagnostic only. No design files or physical tools."""
import pytest

from r2g_agent import harness_margin107 as p


def sample():
    m = dict(lvs="clean",time_unit="ps",drc_rules={"M5.S.4":3,"V1.S.1":2},drc_violations=5,
             setup_wns=-5.01,setup_tns=-8.,setup_violating_endpoints=5,
             hold_wns=8.,hold_tns=0,hold_violating_endpoints=0,
             area=100.,power=20.,leakage=10.)
    obs = dict(setup_wns=0.,setup_tns=0.,setup_violating_endpoints=0,
               hold_wns=8.,hold_tns=0.,hold_violating_endpoints=0,area=106.,power=20.,leakage=11.)
    return m,dict(observed=obs,risks=["area","leakage"])


@pytest.mark.parametrize("wns,margin",[(-6.,8),(-5.01,8),(-5.,7),(-.03,3)])
def test_margin_rounds_up_then_adds_two_ps(wns,margin):
    m,s = sample()
    r = p.plan(dict(m,setup_wns=wns),s)
    assert r["setup_margin_ps"]==margin and r["hold_margin_ps"]==0
    assert r["keep_mapper"] and not r["apply"] and not r["route"]["uncovered"]
    assert r["route"]["edits"]==dict(TECH_LEF=p.port.UM,SC_LEF=p.port.OBS)
    text = "export DESIGN_NAME = demo\n"
    assert p.amend(text,r)==text+f"\noverride export SETUP_SLACK_MARGIN = {margin}\n"


def test_route_targets_follow_actual_violations():
    m,s = sample()
    m.update(drc_rules={"M1.S.2":1,"GATE.S.3":4})
    assert p.plan(m,s)["route"]["edits"]==dict(
        TECH_LEF=p.port.UM,SC_LEF=p.port.XOR,POST_GLOBAL_ROUTE_TCL=p.port.GAP)
    for counts in ({"M3.S.1":5},{"M5.S.1":1,"M2.S.2":4},{}, {"M1.S.2":0}):
        assert p.plan(dict(m,drc_rules=counts,drc_violations=sum(counts.values())),s) is None


def test_gate_requires_small_setup_only_and_both_ppa_risks():
    m,s = sample()
    for patch in (dict(setup_wns=-6.0001),dict(setup_violating_endpoints=6),dict(hold_wns=7.99),
                  dict(hold_wns=-.1,hold_tns=-1.,hold_violating_endpoints=1),
                  dict(setup_wns=0.,setup_tns=0.,setup_violating_endpoints=0)):
        assert p.plan(dict(m,**patch),s) is None
    for risks in (["area"],["leakage"],[],["area","leakage","power"]):
        assert p.plan(m,dict(s,risks=risks)) is None
    for patch in (dict(setup_wns=-.1),dict(hold_wns=-.1),dict(setup_tns=-.1),
                  dict(hold_tns=-.1),dict(setup_violating_endpoints=1),
                  dict(hold_violating_endpoints=1),dict(area=105.),dict(leakage=10.5),
                  dict(leakage=float("inf"))):
        assert p.plan(m,dict(s,observed=dict(s["observed"],**patch))) is None
    for patch in (dict(time_unit="ns"),dict(lvs="unknown"),dict(setup_wns=float("nan"))):
        with pytest.raises(ValueError):
            p.plan(dict(m,**patch),s)


def test_only_unambiguous_original_configuration():
    action = p.plan(*sample())
    for key in ("SETUP_SLACK_MARGIN","HOLD_SLACK_MARGIN","R2G_STRUCTURAL"):
        with pytest.raises(ValueError):
            p.amend(f"export {key} = 0\n",action)
    for patch in (dict(setup_margin_ps=2),dict(setup_margin_ps=9),dict(setup_margin_ps=8.),
                  dict(hold_margin_ps=1)):
        with pytest.raises(ValueError):
            p.amend("",dict(action,**patch))


@pytest.mark.parametrize("s",[0,8])
def test_four_ordered_invocations_required(s):
    main = f"repair_timing -setup_margin {s} -hold_margin 0 -repair_tns 100 "
    post = 'repair_timing -setup -sequence "vt_swap reroute" -skip_last_gasp -repair_tns 0 -verbose'
    rows = [main+"-setup -skip_last_gasp -sequence unbuffer,sizeup,swap,vt_swap -verbose",
            main+"-verbose",main+"-verbose",post+(f" -setup_margin {s}" if s else "")]
    text = "\n".join(rows)
    assert p.commands(text,s)==rows
    for wrong in (text.replace("hold_margin 0","hold_margin 1",1),"\n".join(rows[:-1]),
                  "\n".join(rows[::-1]),text+"\n"+rows[0],text.replace("repair_tns 100","repair_tns 0")):
        with pytest.raises(ValueError):
            p.commands(wrong,s)
    with pytest.raises(ValueError):
        p.commands(text,8-s)


@pytest.mark.parametrize("key",("setup_wns","hold_wns","setup_tns","hold_tns","hold_violating_endpoints",
                               "setup_violating_endpoints","area","power","leakage"))
@pytest.mark.parametrize("invalid",(False,None,float("inf"),float("nan"),"0"))
def test_reject_ambiguous_observation(key,invalid):
    m,s=sample()
    s["observed"][key]=invalid
    assert p.plan(m,s) is None


def test_recheck_power_and_endpoint_type_even_if_risks_omit_them():
    m,s=sample()
    for patch in ({"power":22.},{"hold_violating_endpoints":0.0},{"leakage":-1.0}):
        assert p.plan(m,dict(s,observed=dict(s["observed"],**patch))) is None
