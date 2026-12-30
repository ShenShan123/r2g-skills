"""R65 development advice. No file access, adapters, tool dispatch or policy writes.

The caller supplies a completed prefix of independently audited development
families. A False signed flag means verified non-closure, never a failed tool.
The anonymous request and deterministic control are frozen together.
"""
from __future__ import annotations

import json
import math

from . import rsi_evidence as ev
from .rsi_evidence import check

INITIAL = "ks_none0_map9_b1_c"
LEADER = "ksB_dc22_nf_b1_c"
PAIR = (INITIAL, LEADER)
# Crossover of existing structural choices. Fixed buffers, sizing and period.
# [adder, Booth, two dc2 passes, LUT rewrite rounds, mapper]
CODES = ((1,0,0,0,1), (1,0,1,1,1), (0,0,1,1,1), (4,0,1,1,1),
         (2,0,0,0,0), (3,0,0,1,1), (1,1,0,0,0), (1,1,0,1,1))


def _key(code):
    a, b, dc, n, mapper = code
    return (("fa", "ks", "hc", "sk", "bk")[a] + ("B" if b else "") + "_" +
            ("dc2" if dc else "none") + str(n) + ("_nf" if mapper else "_map9") + "_b1_c")


NOVEL = tuple(map(_key, CODES))
ENGINES = {"codex": "gpt-6.3-astra", "deepseek": "deepseek/deepseek-v4-flash"}
ADAPTER = "23e76c04bfc33e0ded757208392b9c4f3d90c8c3c92674b56fdc7c8ded62319e"
MAX_CASES = 12
THRESHOLD = .10


def _family(name):
    check(type(name) is str and 0 < len(name) <= 512 and name.strip(), "missing family")
    return name.strip().casefold()


def _row(x):
    n, p, t, w, e = (x[k] for k in ("cells", "period", "setup_tns", "setup_wns",
                                     "setup_violating_endpoints"))
    check(type(n) is int and 0 < n <= 10**8 and ev.number(p) and 0 < p <= 10**6
          and ev.number(t) and ev.number(w) and -10**11 <= t <= 0 and abs(w) <= 10**8
          and (t <= w or math.isclose(t, w, rel_tol=1.e-5)) and type(e) is int
          and 0 <= e <= 10**8 and (t == 0) == (w >= 0) == (e == 0), "invalid setup prefix")
    f = x.get("features")
    check(f is None or (type(f) is list and len(f) == 10 and
          all(ev.number(v) and abs(v) < 100 for v in f)), "invalid structural features")
    paid = x.get("paid", {})
    check(type(paid) is dict and set(paid) <= set(PAIR), "extra probe information")
    for score, cpu in paid.values():
        check(ev.number(score) and 0 <= score <= 1 and ev.number(cpu) and 0 < cpu <= 86400,
              "invalid probe measurement")
    r = dict(family=_family(x["family"]), cells=n, period=p, setup_tns=t, setup_wns=w,
             setup_violating_endpoints=e, features=None if f is None else list(f),
             paid={k:list(v) for k,v in paid.items()})
    if "signed" in x:
        flags = x["signed"]
        check(type(flags) is dict and set(flags) <= set(PAIR)
              and all(type(v) is bool or v is None for v in flags.values()),
              "expected verified closure flags")
        r["signed"] = dict(flags)
    return r


def _prior(history, families):
    """Only previous shadow families. A failed trial consumes cost without a vote."""
    seen, clean = set(), []
    table = {k:dict(accepted=0, rejected=0, failed=0, cpu_s=0.) for k in NOVEL}
    for h in history:
        f, k, s, c = _family(h["family"]), h["key"], h["status"], h["cpu_s"]
        check(f not in families and k in NOVEL and (f,k) not in seen
              and s in ("accepted","rejected","failed") and ev.number(c) and 0 < c <= 10**6,
              "duplicate, overlapping or invalid historical trial")
        seen.add((f,k))
        table[k][s] += 1
        table[k]["cpu_s"] += c
        clean.append(dict(family=f,key=k,status=s,cpu_s=c))
    return clean, table


def _control(x, menu, table):
    # A cheap, predeclared heuristic, not an estimate of post-route gain.
    f, paid = x["features"], x["paid"]
    if f is not None and (f[3] >= .1 or f[4] >= .25):
        order = (7,6,2)
    elif len(paid) == 2 and paid[LEADER][0] > paid[INITIAL][0]:
        order = (1,0,2)
    elif x["setup_violating_endpoints"] >= 32:
        order = (4,3,0)
    else:
        order = (0,1,5)

    def rank(i):
        h = table[NOVEL[i]]
        efficiency = h["accepted"]/h["cpu_s"] if h["accepted"] >= 2 else 0.
        return -efficiency, order.index(i) if i in order else len(order), i
    return min(menu, key=rank)


def plan(rows, *, max_cases, budget_s, model_s, probe_s, history=()):
    """Freeze equal slots per arm. Reserve one call and one trial per selected family.

    budget_s is the remaining serial wall allowance per arm, after the shared
    prefix. probe_s is a ceiling for one lab trial (including routing if used).
    The external worker enforces these limits and meters real CPU separately.
    """
    check(all(type(v) is int for v in (max_cases,budget_s,model_s,probe_s))
          and 0 <= max_cases <= MAX_CASES and 0 <= budget_s <= 10**6
          and 1 <= model_s <= 600 and 3 <= probe_s <= 12000, "invalid spending envelope")
    check(len(rows) <= 2000 and len(history) <= 16000, "prefix too large")
    rows = [_row(r) for r in rows]
    families = {r["family"] for r in rows}
    check(len(families) == len(rows), "one independent row per family required")
    history, table = _prior(history, families)
    # Pause unproductive candidates after two independently paid misses.
    menu = [i for i,k in enumerate(NOVEL) if table[k]["accepted"]
            or table[k]["rejected"] + table[k]["failed"] < 2]
    signed = any("signed" in r for r in rows)
    status, hard = [], []
    for i, r in enumerate(rows):
        evidence = r.get("signed", {}) if signed else r["paid"]
        if r["setup_tns"] == 0:
            reason = "no_setup"
        elif set(evidence) != set(PAIR) or None in evidence.values():
            reason = "incomplete_pair"
        elif (any(evidence.values()) if signed else any(v[0] >= THRESHOLD for v in evidence.values())):
            reason = "already_closed" if signed else "probe_hit"
        else:
            hard.append(i)
            reason = "budget"
        status.append(reason)
    slots = min(max_cases, max(0, budget_s - model_s)//probe_s)
    selected = []
    for i in hard:
        if len(hard) < 2:
            status[i] = "not_recurring"
        elif not menu:
            status[i] = "paused"
        elif len(selected) < slots:
            status[i] = "propose"
            selected.append(dict(index=i, control=_control(rows[i], menu, table)))
    return dict(schema="r2g-shadow65.1", rows=rows, history=history, prior=table, menu=menu,
                evidence="signed" if signed else "probe", status=status, selected=selected,
                limits=dict(max_cases=max_cases,budget_s=budget_s,model_s=model_s,probe_s=probe_s),
                auto_release=False, auto_execute=False)


def validate(p):
    check(ev.digest(p) == ev.digest(plan(p["rows"], history=p["history"], **p["limits"])),
          "changed proposal plan")
    return p


def _dump(x):
    return json.dumps(x, allow_nan=False, separators=(",",":"))


def prompt(p):
    """No interpolation of free text. Never transmit family, paths, code, or handles."""
    validate(p)
    check(p["selected"], "nothing to propose")
    cases = []
    for chosen in p["selected"]:
        x = p["rows"][chosen["index"]]
        measurements = [x["cells"], x["period"], x["setup_tns"], x["setup_wns"],
                        x["setup_violating_endpoints"]]
        probes = [round(x["paid"][k][0], 4) if k in x["paid"] else -1 for k in PAIR]
        features = [round(v,4) for v in (x["features"] or [])[3:]]
        cases.append([[round(v,4) for v in measurements], probes, features])
    menu = []
    for i in p["menu"]:
        h = p["prior"][NOVEL[i]]
        menu.append([CODES[i], h["accepted"], h["rejected"], h["failed"], round(h["cpu_s"], 2)])
    evidence = ("Neither parent strategy closed signoff." if p["evidence"] == "signed"
                else "Both synthesis probes missed a ten percent delay improvement. Signoff is unknown.")
    return ("Choose one alternative ASAP7 synthesis combination per case in order. " + evidence +
            " Maximize chance of setup recovery at unchanged clock, preserving function, DRC, LVS, "
            "hold and PPA. Prefer less compute. Only return JSON {\"choices\":[[a,b,d,r,m],...]} "
            "with exact allowed vectors, or [] in place of a vector to abstain. "
            "a=adder 0 dedicated,1 Kogge Stone,2 Han Carlson,3 Sklansky,4 Brent Kung. "
            "b=Booth, d=two dc2 passes, r=rewrite rounds, m=0 map with bias 0.9 or 1 nf. "
            "Buffering and sizing fixed. Menu [vector,prior accepted,rejected,failed,CPU seconds] "
            + _dump(menu) + ". Cases [[cells,period ps,setup TNS ps,WNS ps,failing endpoints],"
            "[ideal delay gains for [1,0,0,0,0] and [1,1,1,2,1], -1 unavailable],"
            "[scaled cell fractions for adders x20,XOR x5,flops x4,AO x4,buffers x4,gates x4,"
            "majority x10] or []] " + _dump(cases))


def _decisions(p, indices, reason):
    result = []
    for slot, i in zip(p["selected"], indices, strict=True):
        result.append(dict(index=slot["index"], key=NOVEL[i] if i is not None else None,
                           status="proposal" if i is not None else reason,
                           control=NOVEL[slot["control"]], same=i == slot["control"],
                           pins="both", auto_execute=False, auto_release=False))
    return result


def offline(p):
    validate(p)
    return _decisions(p, [item["control"] for item in p["selected"]], "hold")


def parse(p, raw):
    def unique(pairs):
        check(len(pairs) == len(dict(pairs)), "duplicate key")
        return dict(pairs)
    validate(p)
    check(type(raw) is str and len(raw) <= 1024, "invalid model answer")
    a = json.loads(raw, object_pairs_hook=unique)
    check(type(a) is dict and set(a) == {"choices"} and type(a["choices"]) is list and
          0 < len(a["choices"]) == len(p["selected"]), "wrong answer shape")
    for vector in a["choices"]:
        check(type(vector) is list and all(type(x) is int for x in vector)
              and (not vector or tuple(vector) in [CODES[i] for i in p["menu"]]),
              "unapproved combination")
    return a


def _usage(u):
    return (type(u) is dict and set(u) == {"input_tokens","output_tokens","cached_tokens","usd"}
            and type(u["input_tokens"]) is int and 0 < u["input_tokens"] <= 24000
            and type(u["output_tokens"]) is int and 0 < u["output_tokens"] <= 768
            and type(u["cached_tokens"]) is int and 0 <= u["cached_tokens"] <= u["input_tokens"]
            and (u["usd"] is None or ev.number(u["usd"]) and u["usd"] >= 0))


def proposal(p, receipt):
    """Unusable advice holds the parent. The separate control remains available."""
    check(receipt.get("proof") == ev.digest({k:v for k,v in receipt.items() if k != "proof"})
          and receipt["adapter"] == ADAPTER and receipt["weight_pin"] is None
          and ev.number(receipt["local_cpu_s"]) and receipt["local_cpu_s"] >= 0
          and receipt["plan"] == ev.digest(p) and receipt["request"] == ev.digest(prompt(p))
          and receipt["engine"] in ENGINES and receipt["model"] == ENGINES[receipt["engine"]]
          and ev.number(receipt["seconds"]) and receipt["seconds"] > 0,
          "unbound model receipt")
    status = receipt["status"]
    if status != "ok":
        check(status in ("timeout","transport_error","invalid_usage","invalid_answer")
              and receipt["answer"] is None, "invalid failure receipt")
        return _decisions(p, [None]*len(p["selected"]), status)
    check(_usage(receipt["usage"]) and receipt["seconds"] <= p["limits"]["model_s"],
          "missing usage or late answer")
    a = parse(p, _dump(receipt["answer"]))
    return _decisions(p, [CODES.index(tuple(v)) if v else None for v in a["choices"]], "abstained")
