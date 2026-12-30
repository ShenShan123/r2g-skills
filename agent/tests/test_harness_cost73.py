import copy
from hashlib import sha256
import math
import pytest

from r2g_agent import harness_cost73 as price

KEY=price.policy.KEYS[0]


def evidence(i, *, status="screened", signal="severe"):
    return dict(family="f"+str(i), rtl=["%064x"%i], key=KEY, signal=signal,
                status=status, cells=4000+i, probe=12, receipt="%064x"%(i*2),
                stages=dict(dict.fromkeys(price.STAGES,0.), route=1000.), ppa=True)


def forecast(rows=None, cells=4001):
    if rows is None:
        rows=[evidence(1),evidence(2)]
    return price.forecast(rows,key=KEY,family="new",hashes=["f"*64],cells=cells)


def signal(p, *, quote=None, probe_cpu=22):
    quote=quote or forecast()
    def one(key,a):
        return dict(status="ok",key=key,tag="t",period=231,
                    after=dict(area=a,power=10,leak=1,cells=4001))
    return price.advise(quote,one("fa_none0_map9_b1_c",100),
                        None if p is None else one(KEY,p),period=231,probe_cpu=probe_cpu)


@pytest.mark.parametrize("size", [100,4000,4003,200000])
def test_extrapolation(size):
    assert not forecast(cells=size)["buy"]


@pytest.mark.parametrize("status", ["accepted","rejected","failed"])
def test_no_policy_from_mismatches(status):
    x=forecast([evidence(1),evidence(2),evidence(3,status=status)])
    assert not x["buy"] and x["protected"]


@pytest.mark.parametrize("rows", [
    [],[evidence(1)], [evidence(1),dict(evidence(2),ppa=False)],
    [dict(evidence(i),probe=2500) for i in range(1,9)]])
def test_weak_or_costly(rows):
    assert not forecast(rows)["buy"]


def test_one_vote_and_ledger_integrity():
    for override in [dict(family="new"),dict(family="f1"),dict(rtl=["f"*64]),
                     dict(rtl=["%064x"%1]),dict(stages={"route":-1}),dict(probe=math.nan),
                     dict(key=price.policy.KEYS[1]),dict(status="unconfirmed")]:
        with pytest.raises(ValueError):
            forecast([evidence(1),dict(evidence(2),**override)])


@pytest.mark.parametrize("area", [None,100,105,120,125])
def test_never_veto_normal_or_marginal(area):
    assert signal(area)["label"]=="keep"


def test_signal_is_only_a_prospective_audit():
    q=forecast()
    assert q["buy"] and q["stages"]["route"] > 900
    r=signal(126,quote=q)
    assert not r["enforce"] and r["label"] in ("audit","would_skip")
    assert not signal(126,probe_cpu=1001)["enforce"]
    assert signal(126,probe_cpu=1001)["label"]=="keep"
    with pytest.raises(ValueError):signal(127,probe_cpu=-1)
    with pytest.raises(ValueError):signal(127,quote=forecast(cells=4002))


def test_no_double_billing():
    def timer(n):
        return f"Elapsed time: 0:02.1[h:]min:sec. CPU time: user {n} sys 0.1 (99%).\n"
    log=(timer(1)+timer(2)+"Running synth.tcl, stage 1_synth\n"+timer(3)
         +"Running grt.tcl, stage 5_1_grt\n"+timer(4)).encode()
    calls=[dict(complete=True,issues=[],command_id=i,cpu=20.,meter_cpu=.01,
                stage=stage,sha256=sha256(log).hexdigest()) for i,stage in enumerate(
                    ("flow","equivalence56","signoff","signoff","recheck52"))]
    fees=price.breakdown(105,calls,{0:log})
    assert math.isclose(fees["synth"],6.3) and math.isclose(fees["route"],4.1)
    assert fees["signoff"]==fees["retry"]==20
    assert math.fsum(fees.values())==105
    other=price.breakdown(105,calls,{})
    assert other["route"]==0 and other["unallocated"]==25
    with pytest.raises(ValueError):price.breakdown(105,calls,{0:log+b"!"})
    with pytest.raises(ValueError):price.breakdown(75,calls,{0:log})
    with pytest.raises(ValueError):price.breakdown(135,calls+[calls[1]],{0:log})
