"""Propose a shadow comparison from registered CTS failures. No delivery authority."""
from math import fsum
from . import harness_capacity85 as ctl, harness_stage83 as guard
from .rsi_evidence import check

HISTORY = {"Q00142": ("centaur", "741af4a7c7e5db556ad2a0ab616585f3478eeb14dd63723934f224c7a4ae6bc5"),
           "Q00143": ("openviterbi", "f146a067baba18c77b64e10522ce91ef3d90958c1cb666f7ff1fe5003c59e60b"),
           "Q00203": ("micro_architect", "a42f145d8cba7b03d5a77cf11dba85a37faf1c7aa89b7461d627f698dd85b9f9")}
PREVIOUS = "02b9dfcb6dcddb19c09266a8d2459370b6de3ae89b4702b6e9f9b877b0c3edd4"


def evaluate(a, b):
    """Support exploration only. Worsening timing must stay visible."""
    check(a["confirmed"] is b["confirmed"] is True and a["applied"] is b["applied"] is False
          and (a["key"], b["key"]) == (ctl.CAP, ctl.HOLD)
          and a["placement"] == b["placement"] and a["parent"] == b["parent"]
          and all(x["status"] in ("passed", "capacity_failed") for x in (a,b)),
          "unconfirmed comparison")
    if b["status"] != "passed":
        return False, None
    m = ctl.measures(b["metrics"])
    (na,), (nb,) = a["inserted"], b["inserted"]
    check(all(type(n) is int and n > 0 for n in (na,nb)), "invalid insertions")
    ok = m["hold_tns"] == 0 and m["hold_ws"] >= 0 and 2*nb < na
    if a["status"] == "capacity_failed":
        return ok, None
    ref = ctl.measures(a["metrics"])
    lost = ((ref["setup_tns"] == 0 and ref["setup_ws"] >= 0)
            and (m["setup_tns"] != 0 or m["setup_ws"] < 0))
    return ok and not lost and m["area"] < ref["area"], m["setup_tns"] - ref["setup_tns"]


def learn(pairs, previous):
    guard.audit.sealed(previous)
    check(set(pairs) == set(HISTORY) and previous["proof"] == PREVIOUS
          and previous["status"] == "verified" and previous["key"] == ctl.HOLD
          and previous["proposal"] == HISTORY["Q00142"][1] and previous["applied"] is False,
          "unbound history")
    setup = {}
    supported = True
    for tag,(family,pin) in HISTORY.items():
        name, pair = pairs[tag]
        guard.audit.sealed(pair)
        check(pair["proof"] == pin and name == family and pair["tag"] == tag, "foreign family")
        a,b = (pair["rows"][key] for key in (ctl.CAP, ctl.HOLD))
        vote,delta = evaluate(a,b)
        supported &= vote
        setup[tag] = delta
    supported &= any(p["rows"][ctl.CAP]["status"] == "capacity_failed" for _,p in pairs.values())
    return guard.seal(previous=previous["proof"], history=HISTORY, delta_setup_tns=setup,
                      probes_cpu_s=fsum(p["both_cpu_s"] for _,p in pairs.values()),
                      previous_continuation_cpu_s=previous["cpu"],
                      shared_base_cpu_s=fsum(p["base_cpu_s"] for _,p in pairs.values()),
                      fixed=ctl.CAP, challenge=ctl.HOLD if supported else None,
                      stage="cts", diagnosis="RSZ-0060", platform="asap7",
                      allow_promotion=False, applied=False)
