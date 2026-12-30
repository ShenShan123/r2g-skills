#!/usr/bin/env python3
"""Offline ASAP7 design queue from a sealed screening manifest and RSI requests.

Use --allow-size-shift only to plan a separate transfer probe. No simulation,
downloading, trial submission or access to outcomes of the queued cases.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
from r2g_agent.rsi_acquisition import screen_queue
from r2g_agent.rsi_evidence import ASAP7_SPLIT, check, digest, reserved_families
from r2g_agent.rsi_history import HISTORY_SHA256

DEVSET = "b8c1b19a1d4eea1622e2fef94e762ad2428349c1a2de152975c07f5e37eb5851"


def preview(report, devset, split, *, exclude_family=(), exclude_queue=(), **limits):
    reserved = reserved_families(split)
    train = json.loads(split.read_bytes())["train"]
    data = devset.read_bytes()
    check(sha256(data).hexdigest() == DEVSET, "changed developer screen")
    screen = json.loads(data)
    r = json.loads(report.read_bytes())
    key = r.pop("digest")
    check(key == digest(r) and r["schema"] == "r2g-rsi-development-1"
          and r["acquisition"]["platform"] == "asap7"
          and r["history"]["sha256"] == HISTORY_SHA256, "invalid development report")
    blocked = (reserved | set(train) | set(screen["excluded_families"])
               | set(r["history"]["known_families"]) | {v["family"] for v in r["evidence"]})
    # Carry reservations forward even if a scheduled design later failed
    # before signoff. Do not use outcomes for eligibility or substitutions.
    parents = set()
    inherited = set(exclude_family)
    for path in exclude_queue:
        previous = json.loads(path.read_bytes())
        parent = previous.pop("digest")
        check(parent == digest(previous) and previous["platform"] == "asap7"
              and previous["source"]["devset"] == DEVSET and previous["source"]["split"] == ASAP7_SPLIT,
              "invalid previous queue")
        parents.add(parent)
        inherited.update(previous["options"]["exclude_family"])
        inherited.update(v["family"] for v in previous["selected"])
    blocked.update(inherited)

    def rows():
        for d in screen["designs"]:
            baseline = d.get("baseline_metrics") or {}
            yield dict(case=d["id"], family=d["family"], platform="asap7", signed=d.get("signed"),
                       eligible=d["eligible"], cells=d.get("synth_cells"),
                       metrics=dict(baseline, lvs="clean" if baseline.get("lvs") == "CORRECT" else None))

    result = screen_queue(r["acquisition"]["requests"], rows(), exclude_families=sorted(blocked), **limits)
    result["source"] = dict(report=key, devset=DEVSET, split=ASAP7_SPLIT)
    result["options"] = dict(limits, exclude_family=sorted(inherited))
    if parents:
        result["parent_queues"] = sorted(parents)
    result["digest"] = digest(result)
    return result


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    for arg in ("report", "devset", "split"):
        ap.add_argument("--" + arg, type=Path, required=True)
    ap.add_argument("--limit", type=int, required=True)
    ap.add_argument("--max-cells", type=int, required=True)
    ap.add_argument("--context", help="one requested baseline symptom, e.g. 'UM|setup'")
    ap.add_argument("--min-setup-ratio", type=float, help="require -Setup WNS / period strictly above this value")
    ap.add_argument("--allow-size-shift", action="store_true")
    ap.add_argument("--exclude-family", action="append", default=[], help="already selected family or digest")
    ap.add_argument("--exclude-queue", type=Path, action="append", default=[],
                    help="previous preview JSON. Excludes all its selections and earlier reservations")
    try:
        result = preview(**vars(ap.parse_args()))
    except (OSError, KeyError, TypeError, ValueError, AttributeError, OverflowError) as exc:
        ap.error(str(exc))
    print(json.dumps(result, indent=2, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
