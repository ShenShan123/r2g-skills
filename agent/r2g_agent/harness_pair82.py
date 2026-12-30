"""Development-only paired ECO suggestion from one paid timing path.

The second site must be visible in the structural parent's report. The
selector takes no v1 layout, signed outcomes or residual-path report. Only
the evaluator may compare its output with historical physical receipts.
"""
from . import harness_load72 as v, rsi_evidence as ev
from .rsi_evidence import check

VERSION = "pre-route-pair-82"
LIMIT = 4
SECONDS = 90


def _sealed(**kwargs):
    return dict(kwargs,proof=ev.digest(kwargs))


def _valid(m):
    return (set(m) == set(v.sta.FIELDS)
            and all(ev.number(w) and abs(w)<1e30 for w in m.values())
            and all(m[p+"_tns"] <= min(0,m[p+"_wns"])
                    and (m[p+"_tns"]==0)==(m[p+"_wns"]>=0) for p in ("setup","hold")))


def plan(source, report, anchor, estimate, *, available):
    """Allow a small STA-only search before any further physical work."""
    current = source["candidate"]
    v.audit.signed(current, source["signed"], source["audit"], period_ps=source["period"])
    check(source["decision"]["accepted"] and source["verdict"]["dual_clean"] is True
          and v.base.eligible(current["metrics"]) and anchor in v.base.candidates(current,report)
          and _valid(estimate) and ev.number(available) and available >= 0,
          "unbound anchor, timing estimate or budget")
    reason = None
    choices = []
    if estimate["setup_wns"] <= 0 or estimate["hold_wns"] <= 0:
        reason = "no_clean_anchor"
    elif available < LIMIT*SECONDS:
        reason = "insufficient_probe_budget"
    else:
        for leaf,item in v._buffers(current,report).items():
            if anchor["leaf"] == leaf:
                continue
            for rank, target in enumerate(v._targets(item)):
                buf = dict(item,leaf=leaf,target=target,original_load_ff=item["load_ff"],
                           input_ff=v._CAP[item["master"]],new_input_ff=v._CAP[target])
                pair = dict(anchor=anchor,buffer=buf)
                v._edits(pair)
                choices.append((rank,-max(item["delay"],item["slew"]),leaf,pair))
        if not choices:
            reason = "no_independent_site"
    return _sealed(version=VERSION, source=ev.digest(source), inputs=source["audit"]["inputs"],
                   report=v.ph._sha(report), anchor=anchor, estimate=estimate, available=available,
                   pairs=[p[-1] for p in sorted(choices)[:LIMIT]],reason=reason,allow_apply=False)


def select(request, observations):
    """An incomplete slate abstains. Additional slack is not a signoff."""
    v.audit.sealed(request)
    expected = request["pairs"]
    check(request["version"] == VERSION and request["allow_apply"] is False
          and len(expected) <= LIMIT and len(observations) <= len(expected)
          and _valid(request["estimate"]) and (not expected or
          (request["reason"] is None and request["estimate"]["setup_wns"]>0
           and request["estimate"]["hold_wns"]>0 and request["available"]>=SECONDS*len(expected)))
          and all(p["anchor"]==request["anchor"] for p in expected)
          and len({v._edits(p) for p in expected})==len(expected), "invalid pair slate")
    for i,r in enumerate(observations):
        check(r["inputs"]==request["inputs"] and r["edit"]==expected[i]
              and _valid(r["observed"]) and ev.HEX.fullmatch(r["receipt"]), "mismatched estimate")
    base = request["estimate"]
    candidates = [(m["setup_wns"],m["hold_wns"],-i) for i,r in enumerate(observations)
                  for m in (r["observed"],) if m["setup_wns"]>base["setup_wns"]
                  and m["hold_wns"]>=base["hold_wns"] and m["hold_wns"]>0
                  and m["setup_tns"]==m["hold_tns"]==0]
    idx = -max(candidates)[2] if candidates and len(observations)==len(expected) else None
    return _sealed(request=request["proof"], observations=ev.digest(observations), index=idx,
                   pair=expected[idx] if idx is not None else None,
                   status="suggest" if idx is not None else "retain",allow_apply=False)
