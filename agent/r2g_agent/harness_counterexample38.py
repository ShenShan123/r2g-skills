"""Scoped negative memory for repeated, misleading physical predictions.

Repeated runs are never independent promotion votes. They can, however,
identify a concrete route we should not buy again on an unchanged design.
Re-derive the *same* effect from a fresh cheap measurement before abstaining.
"""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
from pathlib import Path

from . import (harness_joint as joint, harness_pipeline33 as native, harness_rsi38 as rsi,
               harness_review38 as review, harness_timing36 as timing, rsi_evidence as ev)


def key(parent, name, trial):
    m = {k:v for k,v in parent["metrics"].items() if k not in ("report","gds")}
    return ev.digest([rsi.scope(), parent["rtl"], parent["applied"], parent["sdc"],
                      parent["geometry"], parent["path_report"], parent["sta"], m, name,
                      trial["program"], trial["before"], trial["after"]])


def mine(traces):
    """Require two independent executions, not duplicates of one failed receipt."""
    observed, contradicted = {}, set()
    for trace in traces:
        review._audit(trace, trace["version"])
        r = trace["record"]
        name = r.get("refinement")
        # Never suppress the light control, a hold companion or a generic family.
        if not name or not name.startswith("path_gate_"):
            continue
        trial = r["cts_trials"]["trials"][name]
        parent = r["physical"]
        k = key(parent, name, trial)
        if r["timing_outcome"] != "screened":
            contradicted.add(k)
            continue
        screen = r["timing_screen"]
        risks = joint.timing_risks(parent["metrics"], screen["observed"])
        if ("setup_violating_endpoints" not in risks or "setup_violating_endpoints" not in screen["risks"]
                or not rsi._hash(screen["sta"]) or not r.get("seconds") or r["seconds"] <= 0):
            continue
        runs = observed.setdefault(k, {})
        runs[trial["source"]] = dict(trial=ev.digest(trace), run=screen["run"], cost=r["seconds"],
                                     risks=risks, sta=screen["sta"])
    items = {k:v for k,v in observed.items() if k not in contradicted and len(v) >= 2
             and len({event["run"] for event in v.values()}) >= 2}
    return dict(scope=rsi.scope(), policy=sha256(Path(__file__).read_bytes()).hexdigest(), items=items)


def exclude(project, parent, receipt, card, memory):
    """An exploration-only arm. Keep the full original receipt for re-verification."""
    original = timing.recheck(project, parent, receipt, evolution=card)
    name = original["selection"]
    if not name or not name.startswith("path_gate_"):
        return None
    trial = receipt["trials"][name]
    signature = key(parent, name, trial)
    if signature not in memory["items"]:
        return None
    if trial["source"] in memory["items"][signature]:
        return None
    filtered = deepcopy(receipt)
    del filtered["trials"][name]
    targets = rsi.recheck(project, parent, filtered, card)
    filtered["plan"] = timing.choose(parent["metrics"], {
        k:v for k,v in filtered["trials"].items() if v["rc"]==0},
        incumbent=timing.incumbent(project), targets=targets)
    timing.recheck(project, parent, filtered, evolution=card)
    return dict(excluded=name, signature=signature, control=deepcopy(receipt), receipt=filtered)


class LearningPipeline(native.EvolvingTimingPipeline):
    """Explicit development option for a reencountered failure. Never on by default."""

    def __init__(self, store, *, memory, expected_memory, **kwargs):
        ev.check(ev.digest(memory) == expected_memory and memory["scope"] == rsi.scope()
                 and memory["policy"] == sha256(Path(__file__).read_bytes()).hexdigest(),
                 "stale counterexamples")
        self.memory = deepcopy(memory)
        self.memory_id = expected_memory
        super().__init__(store, **kwargs)
        self.worker_policy += "-neg-" + expected_memory

    def _refinement_plan(self, path, parent, receipt, record):
        ev.check(ev.digest(self.memory) == self.memory_id, "mutated counterexamples")
        change = exclude(path, parent, receipt, self.evolution, self.memory)
        if not change:
            return super()._refinement_plan(path, parent, receipt, record)
        filtered = change.pop("receipt")
        record["counterexample"] = dict(change, memory=self.memory_id)
        record["cts_trials"] = filtered
        plan = filtered["plan"]
        # Do not convert abstention into an unconditional expensive rescue.
        return dict(plan,reason="avoid_repeated_endpoint_loss")
