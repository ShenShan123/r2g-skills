"""Isolated, synthetic evidence. No model, network, EDA or filesystem writes."""
from copy import deepcopy
from hashlib import sha256

import pytest

from r2g_agent import harness_forge as forge, harness_scheduler28 as s, rsi_evidence as ev
from tools.rsi_eco_probe import ROUTE, SCHEMA


def job(name="a", *, case="C12345", cells=300, tns=-30, wns=-10, count=4):
    return dict(id=name,case=case,cells=cells,
                features=dict(setup_tns=tns,setup_wns=wns,setup_violating_endpoints=count),
                program=forge.build([["setup",10,50]]))


def observed(j, *, seconds=2., unchanged=False):
    before = {"def":"a"*64,"v":"b"*64}
    return dict(schema=SCHEMA,case=j["case"],id=j["id"],ok=True,seconds=seconds,
                control="1"*64,site=ROUTE,compiler="7"*64,cached=False,signoff=False,
                log="3"*64,request=ev.digest(j["id"]),script="c"*64,
                checkpoint={"4_cts.odb":"4"*64,"4_cts.sdc":"5"*64},before=before,
                eco=sha256(forge.tcl(j["program"]).encode()).hexdigest(),
                after=before if unchanged else {"def":"6"*64,"v":"8"*64})


def receipt(j,seconds=30.,ok=True,**other):
    row = dict(id=j["id"],case=j["case"],program=j["program"],ok=ok,seconds=seconds)
    row.update(other)
    return dict(row,receipt=ev.digest(row))


def choose(jobs,enabled=True,**kw):
    return s.choose(jobs,enabled=enabled,**dict({"remaining":200,"limit":100},**kw))


def probe(j,enabled=True,**kw):
    return s.probe_decision(j,enabled=enabled,**dict({"remaining":200,"limit":100},**kw))


def test_order_hides_outcome_cost_and_identifiers_and_preserves_coverage():
    a,b = job("z",case="C10000",cells=1000),job("a",case="C10001")
    assert choose([a,b],False)=="z"
    assert choose([a,b])=="a"
    paid = [dict(case=b["case"],seconds=2,reason="improved")]
    assert choose([a,b],history=paid)=="z"
    paid.append(dict(case=a["case"],seconds=8))
    assert choose([a,b],history=paid)=="a"
    # Future receipt and scoring labels cannot influence selection.
    paid[0].update(reason="regressed",score=-1e8)
    b.update(seconds=1e8,score=0,metrics={"setup_tns":-1e9})
    assert choose([a,b],history=paid)=="a"
    assert choose([dict(a,id="q",case="C00001"),dict(b,id="k",case="C00002")])=="k"
    assert choose([a,dict(a,id="b")])=="z"


def test_concentration_control_time_and_action_tiebreak():
    a,b = job("a",tns=-40), job("b",tns=-10)
    assert choose([a,b])=="b"
    assert choose([dict(a,control_seconds=8),dict(b,control_seconds=60)])=="a"
    assert choose([dict(a,program=forge.build([["power",2]])),dict(a,id="other")])=="other"
    assert choose([a],remaining=99.99) is None
    assert choose([a],remaining=100)=="a"
    assert choose([]) is None


@pytest.mark.parametrize("bad",[dict(enabled=1),dict(remaining=-1),dict(limit=0),
        dict(remaining=float("inf")),dict(limit=True),dict(history=[dict(case="x",seconds=-5)])])
def test_invalid_budget_and_observations(bad):
    with pytest.raises(ValueError):
        choose([job()],**bad)


def test_bad_jobs():
    for items in ([job(),job()], [dict(job(),program={})], [job(wns=float("nan"))],
                  [job(cells=True)], [dict(job(),alternatives=-1)], [job(count=0)]):
        with pytest.raises(ValueError):
            choose(items)


def test_probe_economics_reserve_and_protected_phases():
    j = dict(job(),alternatives=1)
    assert probe(j,remaining=145)
    assert not probe(j,remaining=144.99)
    assert not probe(j,False)
    assert not probe(job())
    assert probe(job(),history=[dict(case=j["case"],seconds=30)])
    assert not probe(dict(j,control_seconds=12))
    assert not probe(dict(j,probe_seconds=30))
    for phase in ("monitor","challenge","replication","unknown"):
        assert not probe(dict(j,phase=phase))


def test_skip_never_uses_single_noop_changed_environment_or_same_receipt():
    j,k=job("p"),job("q")
    a,b=observed(j,unchanged=True),observed(k,unchanged=True)
    assert not s.probe_skip(a,[],enabled=True)
    assert not s.probe_skip(a,[a],enabled=True)
    assert not s.probe_skip(b,[a],enabled=False)
    assert s.probe_skip(b,[a],enabled=True)
    stale = deepcopy(a)
    stale["checkpoint"]["4_cts.odb"]="a"*64
    for bad in [None,{},stale,dict(a,case="C00001"),dict(a,compiler="f"*64),
                dict(a,after={"def":"d"*64,"v":"b"*64}),dict(a,ok=False),
                dict(a,signoff=True),dict(a,log="missing"),dict(a,seconds=0),
                dict(a,control="f"*64),dict(a,request=b["request"]),
                dict(a,phase="challenge")]:
        assert not s.probe_skip(b,[bad],enabled=True)
        assert not s.probe_skip(bad,[b],enabled=True)


class PaidOnly(dict):
    """Raise on any lookup of unpurchased evidence."""
    def __getitem__(self, key):
        assert key in self, key
        return super().__getitem__(key)

    def get(self,key,default=None):
        return self[key]


def test_skip_and_dependency_no_leakage():
    a,b = job("a"),job("b")
    c = dict(job("c"),requires=["b"])
    jobs = [a,b,c]
    probes = PaidOnly(a=observed(a),b=observed(b))
    out = s.replay(jobs,enabled=True,budget=300,limit=100,outcomes=PaidOnly(a=receipt(a)),
                   probes=probes)
    assert out["spent"]==34 and out["probe_seconds"]==4
    assert out["skipped"]==["b"] and out["unreached"]==["c"]
    assert out["gain"] is None and not out["promotion_authorized"]
    base = s.replay(jobs,enabled=False,budget=300,limit=100,probes=PaidOnly(),
                    outcomes={j["id"]:receipt(j) for j in jobs})
    assert base["spent"]==90 and base["skipped"]==base["unreached"]==[]
    with pytest.raises(ValueError):
        s.replay([c],enabled=True,budget=300,limit=100,outcomes={},probes={})


def test_failed_probe_full_cost_and_incomplete_coverage():
    a,b=job("a"),job("b")
    v=s.replay([a,b],enabled=True,budget=250,limit=100,
               outcomes={"a":receipt(a,ok=False),"b":receipt(b)},
               probes={"a":dict(observed(a),ok=False)})
    assert v["spent"]==62 and v["missing_probes"]==[]
    w=s.replay([a,b],enabled=True,budget=250,limit=100,
               outcomes={"a":receipt(a),"b":receipt(b)},probes={})
    assert w["spent"]==60 and w["missing_probes"]==["a"]
    assert not v["skipped"] and v["branch_seconds"]==60
    with pytest.raises(ValueError):
        s.replay([a,b],enabled=True,budget=250,limit=100,
                 outcomes={},probes={"a":dict(observed(a),eco="f"*64)})


def test_timeout_spends_reserve_without_peeking_next_job():
    a,b=job("a"),job("b")
    v=s.replay([a,b],enabled=True,budget=100,limit=100,outcomes=PaidOnly(a=receipt(a,101)),
               probes=PaidOnly())
    assert v["spent"]==100 and v["remaining"]==0 and v["unreached"]==["b"]
    assert not v["events"][0]["ok"] and v["events"][0]["timeout"]
    with pytest.raises(ValueError):
        s.replay([a],enabled=True,budget=100,limit=100,
                 outcomes={"a":dict(receipt(a),seconds=1)},probes={})


def test_gain_once_per_design_only_from_verified_pair():
    a,b=job("a"),job("b")
    def m(tns):
        return dict(a["features"],setup_tns=tns,setup_wns=tns/3,lvs="clean",
                    hold_wns=1,hold_tns=0,hold_violating_endpoints=0,drc_rules={},
                    drc_violations=0,area=1,power=2,leakage=1,gds=ev.digest([tns,"g"]),
                    report=ev.digest([tns,"r"]))
    ref=receipt(dict(a,id="control",program=None),metrics=m(-30),binding={})
    jobs=[dict(j,features=m(-30),baseline=m(-60),control=ref) for j in (a,b)]
    pairs={j["id"]:receipt(j,control=ref["receipt"],metrics=m(-15),binding={}) for j in jobs}
    v=s.replay(jobs,enabled=False,budget=300,limit=100,outcomes=pairs,probes={})
    assert v["gain"]==pytest.approx(.55*.25)
    assert not v["promotion_authorized"]
    bad={"a":receipt(a,control=ref["receipt"],metrics=dict(m(-15),setup_violating_endpoints=5),
                     binding={})}
    w=s.replay(jobs[:1],enabled=False,budget=300,limit=100,outcomes=bad,probes={})
    assert w["gain"]==0
