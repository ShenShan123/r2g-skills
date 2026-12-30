"""Fixed-budget proposal logic. Ideal-wire data never establishes closure."""
import pytest

from r2g_agent import harness_remap96 as p


def snap(i, **values):
    before = dict(wns=-50.,tns=-100.,cells=1000,area=100.,leak=10.,power=20.)
    return dict(key=p.INCUMBENT if i==0 else p.ORDER[i-1],status="ok",period=100.,
                sdc="a"*64,odb="b"*64,mapped=str(i)*64,script="c"*64,log="d"*64,
                before=before,after=dict(before,**values))


def decide(*rows, **edits):
    args = dict(period=100.,mapped="0"*64,sdc="a"*64,slack=-40.)
    args.update(edits)
    return p.plan(snap(0),list(rows),**args)


def test_fixed_prefix_and_exact_boundary():
    order = ("ks_none2_map9_b1_c","fa_none2_map9_b1_c","ks_none0_nf_b1_none",
             "fa_none2_nf_b1_c","bk_dc21_map_b0_c")
    assert p.INCUMBENT=="ks_none0_map9_b1_c" and p.ORDER==order
    trials = []
    for i,key in enumerate(order):
        assert decide(*trials)["next_key"]==key
        row = snap(i+1,wns=-9.,tns=-100.,area=110.,leak=11.,power=22.)
        result = decide(*trials,row)
        assert result["next_key"] is None and result["selected"]==key and result["mapped"]==row["mapped"]
        trials.append(snap(i+1,wns=-9.00001))
    final = decide(*trials)
    assert final["selected"] is final["next_key"] is final["mapped"] is None
    assert [r["veto"] for r in final["results"]]==[["gap"]]*5


def test_same_mapping_includes_failed_trials_and_incumbent():
    one,two,three = snap(1),snap(2,wns=1.,tns=0.),snap(3,wns=1.,tns=0.)
    two["mapped"] = one["mapped"]
    three["mapped"] = "0"*64
    r = decide(one,two,three)
    assert [q["veto"] for q in r["results"]]==[["gap"],["same_mapping"],["same_mapping"]]
    assert r["next_key"]==p.ORDER[3]


@pytest.mark.parametrize("key,value",[("power",22.0001),("leak",11.0001),("area",110.0001),
                                       ("tns",-100.0001)])
def test_independent_regressions_block_positive_projected_margin(key,value):
    assert decide(snap(1,wns=-8.,**{key:value}))["results"][0]["veto"]==[key]


def test_forbid_reordering_and_continuation():
    for rows in ([snap(2)],[snap(1,wns=1.,tns=0.),snap(2)],[snap(1),snap(1)],
                 [snap(i) for i in range(1,6)]+[snap(1)]):
        with pytest.raises(ValueError):
            decide(*rows)


@pytest.mark.parametrize("key,value",[("period",0.),("slack",0.),("slack",float("-inf")),
                                       ("mapped","f"*64),("sdc","f"*64)])
def test_incumbent_identity_and_gap_required(key,value):
    with pytest.raises(ValueError):
        decide(**{key:value})


def test_invalid_identity_or_metrics_cannot_look_cheap():
    for key,value in (("status","failed"),("period",101.),("sdc","f"*64),("log","bad"),
                      ("script","A"*64),("odb","x"*64),("mapped","")):
        with pytest.raises(ValueError):
            decide(dict(snap(1),**{key:value}))
    for stage in ("before","after"):
        for key,value in (("tns",-49.),("wns",0.),("cells",True),("area",float("nan")),
                          ("leak",0.),("power",1.),("power",float("inf"))):
            bad = snap(1)
            bad[stage][key] = value
            with pytest.raises(ValueError):
                decide(bad)
