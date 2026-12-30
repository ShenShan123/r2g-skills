"""Repeat-design cost control. No generalization votes or cross-design blacklist.

After two identical rejected routes *and* a rejected alternative, protect
the signed parent if the entire original probe panel repeats. The exploratory
policy remains available separately to buy a new experiment.
"""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

from . import (harness_counterexample38 as negative, harness_joint as joint,
               harness_pipeline33 as native, harness_review38 as review,
               harness_reuse33 as cache, harness_rsi38 as rsi, rsi_evidence as ev)


def _scope():
    return ev.digest([rsi.scope(), *(sha256(Path(f).read_bytes()).hexdigest()
                                    for f in (__file__,negative.__file__))])


def _panel(parent, receipt):
    chosen = receipt["plan"]["selection"]
    trials = receipt["trials"]
    if (not chosen or not chosen.startswith("path_gate_") or chosen not in trials
            or chosen not in receipt["plan"].get("eligible", {})
            or receipt.get("denied") or not receipt.get("manifest")
            or any(t["rc"] != 0 or t["source"] != cache.digest(receipt["manifest"])
                   or not ev.number(t["seconds"]) or t["seconds"] <= 0 for t in trials.values())):
        return None
    return ev.digest([chosen,{k:negative.key(parent,k,t) for k,t in trials.items()}])


def learn(traces, alternatives):
    """Join two screened routes to an independently executed counterexample."""
    memory = negative.mine(traces)
    found, revoked = {}, set()
    for t in alternatives:
        review._audit(t, t["version"])
        record = t["record"]
        parent = record["physical"]
        event = record["counterexample"]
        receipt = event["control"]
        key, name = event["signature"], event["excluded"]
        branch = record.get("refinement")
        trial = receipt["trials"][name]
        if key not in memory["items"]:
            continue
        ev.check(event["memory"] == ev.digest(memory) and name == receipt["plan"]["selection"]
                 and negative.key(parent,name,trial) == key
                 and _panel(parent,receipt) and receipt["plan"]["eligible"].get(name)
                 and sum(v["seconds"] for v in receipt["trials"].values()) <= t["seconds"]+.02
                 and trial["source"] not in memory["items"][key]
                 and receipt["manifest"] == record["cts_trials"]["manifest"]
                 and {k:v for k,v in receipt["trials"].items() if k != name}
                     == record["cts_trials"]["trials"], "unrelated negative history")
        if not branch:
            continue
        screen = record.get("timing_screen",{})
        if record["timing_outcome"] == "screened":
            ev.check(screen["run"] and all(x["run"] != screen["run"]
                                         for x in memory["items"][key].values()),
                     "reused counterexample")
        if (record["timing_outcome"] != "screened"
                or "setup_violating_endpoints" not in screen["risks"]
                or "setup_violating_endpoints" not in joint.timing_risks(
                    parent["metrics"],screen["observed"])
                or not rsi._hash(screen["sta"]) or not record["seconds"] > 0):
            revoked.add(key)
            continue
        for base in traces:
            if base["version"] != rsi.BASE or base["family"] != t["family"]:
                continue
            prior = base["record"]
            panel = prior.get("cts_trials")
            if not panel or prior.get("refinement") != name:
                continue
            original = panel["trials"][name]
            if (original["source"] in memory["items"][key] and
                    negative.key(prior["physical"], name, original) == key):
                code = _panel(prior["physical"],panel)
                if code:
                    found[code] = dict(signature=key, history=memory["items"][key],
                                       alternate=branch, alternate_receipt=ev.digest(t),
                                       alternate_source=trial["source"])
    return dict(scope=_scope(),items={p:r for p,r in found.items() if r["signature"] not in revoked})


def match(memory, expected, parent, receipt):
    ev.check(ev.digest(memory) == expected and memory["scope"] == _scope(), "stale retry memory")
    code = _panel(parent, receipt)
    entry = memory["items"].get(code) if code else None
    if entry:
        winner = receipt["plan"]["selection"]
        t = receipt["trials"][winner]
        if (t["source"] not in entry["history"] and t["source"] != entry["alternate_source"]
                and negative.key(parent,winner,t) == entry["signature"]):
            return code
    return None


class RetryPipeline(native.ResidualClosurePipeline):
    """Opt-in R37 extension. Always remeasure CTS and keep the unchanged receipt."""

    def __init__(self, store, *, memory, expected_memory, **kwargs):
        ev.check(ev.digest(memory) == expected_memory and memory["scope"] == _scope(),
                 "unverified retry memory")
        self.retry_memory = deepcopy(memory)
        self.expected_memory = expected_memory
        self.worker_policy = "rsi-retry-38-" + expected_memory
        super().__init__(store, **kwargs)

    def _refinement_plan(self, path, parent, receipt, record):
        plan = super()._refinement_plan(path,parent,receipt,record)
        if plan["selection"] != receipt["plan"]["selection"]:
            return plan
        key = match(self.retry_memory,self.expected_memory,parent,receipt)
        if not key:
            return plan
        record["skipped_repeat"] = dict(memory=self.expected_memory,panel=key,control=plan)
        return dict(plan,selection=None,reason="repeated_endpoint_regression")
