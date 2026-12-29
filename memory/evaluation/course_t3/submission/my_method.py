"""Stateless Top-1 precondition check. No file or network access."""
import json
import os
import sys
from collections import Counter

def decide(payload, mode="full"):
    if mode == "off":
        return True, "direct_top1"
    t = payload.get("target") or {}
    e = payload.get("experience") or {}
    d = t.get("diagnostic") or {}
    if not d.get("check") or d["check"] == "UNKNOWN":
        return False, "insufficient diagnostic"
    m = e.get("mechanism")
    if mode == "family":
        return (t.get("family") == e.get("design_family") and bool(e.get("design_family")),
                "compare design families only")
    if m == "duplicate_selection_key":
        predicates = d.get("selector_tests") or []
        # Keep the operand and comparison together: equal RHS is insufficient.
        keys = ["".join(x.split()) for x in predicates
                if isinstance(x, str) and "==" in x and all(y.strip() for y in x.split("=="))]
        for k, n in Counter(keys).items():
            if n > 1:
                return True, "repeated predicate: " + k
        return False, "distinct predicates" if keys else "no selector evidence"
    if m == "clock_edge":
        if d.get("check") == "clock_event" and d.get("bare_or_falling_clk") is True:
            return True, "clock event and unexpected sensitivity"
        return False, "clock evidence incomplete"
    if m == "clocked_nonblocking":
        ok = d.get("all_clocked_writes_blocking") is True and bool(d.get("clocked_assignments"))
        return ok, "blocking writes observed" if ok else "no consistent blocking evidence"
    if m == "reset_polarity":
        return False, "unproven reset polarity; check assignment and contract"
    return False, "no supported precondition"

if __name__ == "__main__":
    ok, why = decide(json.load(sys.stdin), os.getenv("T3_MODE","full"))
    print(json.dumps(dict(provide=ok,reason=why)))
