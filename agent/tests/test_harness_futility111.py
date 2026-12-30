"""Cross-check impossibility certificates against R74's actual closing rules."""
from itertools import product

import pytest

from r2g_agent import harness_assets74 as rule, harness_futility111 as gate
from r2g_agent.rsi_evidence import digest


A,B = rule.KEYS
UPPER = "setup_upper"
PROPOSAL = rule._version(A,UPPER,[digest(i) for i in (0,1)])


def _row(i,m=UPPER,kind="win"):
    phase = "discover" if i<12 else "validate"
    params = rule.actions(m,phase,A,None if i<12 else PROPOSAL)
    keys = params["keys"]
    arms = {}
    for k in keys:
        if kind=="pending" or (kind.startswith("A-") and k!=A) or (kind.startswith("B-") and k!=B):
            continue
        status = kind[2:] if kind.startswith(("A-","B-")) else "accepted"
        arms[k] = dict(proof=digest([i,k,status]),cpu_s=1,status="accepted" if status=="closed" else status,
                       closed=status=="closed")
    complete = set(keys)==set(arms)
    verdict = ("pending" if not complete else "skipped" if not keys else
               "fixed" if not params["candidate"] else kind)
    return rule.seal(phase=phase,order=i,tag=f"q{i}",family=f"F{i}",mechanism=m,changed=False,
                     base_cpu_s=1,arms=arms,complete=complete,verdict=verdict,reasons=[],
                     fixed=A,selected=A,candidate=params["candidate"],version=params["version"])


def _change(row,**updates):
    return rule.seal(**dict({k:v for k,v in row.items() if k!="proof"},**updates))


def test_unseen_families_remain_optimistic_and_known_pending_has_headroom():
    prefix = [_row(i,None) for i in range(10)]
    result = gate.assess("discover",prefix)
    assert result["remaining"]==result["upper_bound"]==2 and not result["impossible"]
    prefix.append(_row(10,kind="pending"))
    result = gate.assess("discover",prefix)
    assert result["upper_bound"]==2 and result["remaining"]==1 and not result["impossible"]
    assert result==gate.assess("discover",reversed(prefix))
    assert rule.close("discover",A,prefix[:-1]+[_row(10),_row(11)],None)["state"]=="proposed"


@pytest.mark.parametrize("partial",["A-screened","B-screened","A-failed","B-late",
                                    "B-unbound","B-rejected","A-closed","blocked","unconfirmed"])
def test_irreversible_nonwin_disqualifies_only_its_own_pool(partial):
    rows = [_row(i) for i in range(10)]+[_row(10,kind=partial)]
    result = gate.assess("discover",rows)
    assert result["impossible"] and result["upper_bound"]==1
    assert result["capacities"][UPPER]["blocked"][0]["order"]==10
    rows[0] = _row(0,"setup_pin")
    assert not gate.assess("discover",rows)["impossible"]


def test_rejected_a_may_be_replaced_and_unknown_mechanism_not_pooled():
    rows = [_row(i,"setup_other") for i in range(11)]
    assert gate.assess("discover",rows)["impossible"]
    rows[-1] = _row(10,kind="A-rejected")
    assert not gate.assess("discover",rows)["impossible"]
    rows[-1] = _row(10,kind="B-closed")
    assert not gate.assess("discover",rows)["impossible"]


def test_discovery_prefix_agrees_with_best_legal_completion():
    # For every prefix here the final unassigned task may choose *any*
    # eligible mechanism and win. Compare directly with frozen R74 close().
    for x,y in product((None,"setup_other",UPPER,"setup_pin"), repeat=2):
        for verdict in ("win","blocked","unconfirmed"):
            prefix = [_row(i,None) for i in range(9)]+[_row(9,x),_row(10,y,verdict)]
            result = gate.assess("discover",prefix)
            possible = any(rule.close("discover",A,prefix+[_row(11,m)],None)["state"]=="proposed"
                           for m in (*gate.POOLABLE,"setup_other",None))
            assert result["impossible"] is (not possible)


def test_validation_exact_threshold_and_unanimity_on_applicable_rows_only():
    rows = [_row(i,"setup_gate") for i in range(12,18)]
    def assess():
        return gate.assess("validate",rows,proposal=PROPOSAL)
    assert assess()["upper_bound"]==6 and not assess()["impossible"]
    rows.append(_row(18,kind="pending"))
    assert not assess()["impossible"]
    rows[-1] = _row(18,kind="A-screened")
    assert assess()["impossible"] and assess()["upper_bound"]==0
    rows[-1] = _row(18,None)
    assert assess()["impossible"] and assess()["upper_bound"]==5
    rows = [_row(i) for i in range(12,23)]
    assert not assess()["impossible"]
    rows.append(_row(23,kind="blocked"))
    assert assess()["impossible"]
    assert rule.close("validate",A,rows,PROPOSAL)["state"]=="rejected"


@pytest.mark.parametrize("n",range(13))
def test_validation_exhausts_all_remaining_wins(n):
    rows = [_row(i,None if i%3 else UPPER) for i in range(12,12+n)]
    terminal = rows+[_row(i) for i in range(12+n,24)]
    activation = rule.close("validate",A,terminal,PROPOSAL)["state"]=="activated"
    assert gate.assess("validate",rows,proposal=PROPOSAL)["impossible"] is (not activation)


def test_reject_malformed_or_duplicate_evidence_and_live_monitoring():
    r = _row(0)
    s = _row(1)
    for second in (r,dict(s,order=2),_change(s,family="f-0"),_change(s,mechanism="unknown"),
                   _change(s,arms=r["arms"]),_change(s,version="x"),
                   _change(_row(1,kind="pending"),verdict="blocked"),
                   _change(s,changed=True),_row(12)):
        with pytest.raises(ValueError):
            gate.assess("discover",[r,second])
    for phase in ("validate","reuse","accept"):
        with pytest.raises(ValueError):
            gate.assess(phase,[])
    with pytest.raises(ValueError):
        gate.assess("discover",[],proposal=PROPOSAL)
