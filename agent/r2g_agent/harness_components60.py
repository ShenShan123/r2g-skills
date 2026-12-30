"""Development-only, one-component trials over a verified setup release.

An experiment can vary five host-compiled artifacts. It cannot own an
executor, a ticket, a price, an approval or a deployment. A plan never buys
EDA. dispatch() spends only explicitly granted read-only diagnosis calls.
"""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json
from math import ceil
import re
from statistics import median

from . import (harness_forge as forge, harness_guidance43 as guidance,
               harness_learning51 as learning, harness_release50 as release,
               rsi_context, rsi_evidence as ev, subagents)
from .rsi_evidence import check

SLOTS = ("guide", "recipe", "script", "context", "expert")
SCHEMA = "r2g-components-60.1"
# The source release is scoped externally by R50. These overlays are only
# defined for the fixed 125 ps, no-macro development cohort used by R51.
SCOPE = dict(platform="asap7", period_ps=125, macro_count=0, clock="fixed", corner="RVT_FF")
HOOK = "critical.tcl"


def _sha(s):
    return sha256(s.encode()).hexdigest()


def _artifact(slot, data):
    info = dict(slot=slot, data=data)
    return dict(info, revision=ev.digest(info))


def _guides(card):
    # Separate explanatory text from machine routing and percentages. Stale
    # directions from the source guide must not survive a recipe or Tcl swap.
    intro, _, body = card["files"]["SKILL.md"].partition("\n\nApplicability ")
    text = body.split("\n\n", 1)[1]
    left, marker, right = text.partition("With at least ")
    _, end, tail = right.partition("Recheck setup")
    check(marker and end, "unsupported release guide")
    floor = release.controls(card)["hold_floor"]
    return (intro + "\n\n" + left + end + tail,
            f"{intro}\n\nFixed 125 ps clock. Require clean DRC/LVS, setup debt and "
            f"hold slack >= {floor:g} ps. Before global routing try one setup ECO. "
            "Recheck setup TNS, WNS, endpoint count, hold, PPA, DRC and LVS. "
            "Keep the signed parent on regression.\n")


def _programs(card):
    variants = json.loads(card["files"]["recipe.json"])["variants"].values()
    return {r["script"]: forge.validate(r["program"]) for r in variants}


def _options(card):
    controls = release.controls(card)
    threshold = controls["threshold"]
    n = [e["metrics"]["setup_violating_endpoints"] for e in card["evidence"]]
    empirical = max(1, min(64, ceil(median(n))))
    # R59's frozen controls prevent buying a longer deadline with a script.
    # Borrow ONLY the changed critical-path template. Never issue its card.
    support = [{k: v for k, v in e.items() if k != "conflict"} for e in card["evidence"]]
    source = _programs(card)[HOOK]
    for iteration in (1, 2, 0):
        alt = release.propose(support, iteration=iteration, challenge_of=controls)
        candidate = _programs(alt)[HOOK]
        if candidate != source:
            break
    check(candidate != source, "no distinct critical-path challenger")
    scripts = [dict(hook=HOOK, program=p, tcl=forge.tcl(p)) for p in (source, candidate)]
    return dict(guide=_guides(card),
                recipe=[dict(id="setup_after_cts", focus_at_endpoints=k)
                        for k in (threshold, empirical)],
                script=scripts, context=["metrics", "nearest_setup_shape"],
                expert=["fifo", "largest_setup_debt"])


def _shape(metrics):
    return learning.shape(dict(metrics=metrics, diagnosis=dict(mechanism="unknown")))


def _context(card, metrics, mode, text, version):
    plan = rsi_context.context_plan(dict(metrics, platform="asap7"), ())
    check(plan["route"] == "timing", "wrong diagnostic scope")
    fragment = plan["context"]
    examples = []
    if mode == "nearest_setup_shape":
        target = _shape(metrics)
        neighbors = sorted((learning.distance(target, _shape(row["metrics"])), row["receipt"],
                            row["metrics"]) for row in card["evidence"])
        # Keep unsupported matches out. A failed parent is NOT a positive
        # outcome. No names, paths, free text or future trial labels enter.
        distance, receipt, prior = neighbors[0]
        if distance <= 3:
            summary = dict(case=receipt[:12], setup_wns_ps=prior["setup_wns"],
                           setup_tns_ps=prior["setup_tns"],
                           endpoints=prior["setup_violating_endpoints"])
            examples.append(summary)
            fragment += "\nSimilar prior setup deficit, outcome unknown " + json.dumps(
                summary, sort_keys=True, allow_nan=False, separators=(",", ":"))
    fragment += "\n" + text
    check(len(fragment) <= 1600, "component context overflow")
    return dict(plan, context=fragment, chars=len(fragment), examples=examples,
                release50=card["version"], workflow_version=version)


def _check_tasks(card, tasks):
    check(type(tasks) in (list, tuple) and tasks, "no tasks")
    families = {r["family"] for r in card["evidence"]}
    layouts = {r["metrics"]["gds"] for r in card["evidence"]}
    reports = {r["metrics"]["report"] for r in card["evidence"]}
    tags = set()
    for t in tasks:
        check(type(t) is dict and set(t) == {"tag", "family", "metrics", "scope", "remaining_s"}
              and ev.digest(t["scope"]) == ev.digest(SCOPE)
              and release._in_scope(t["metrics"]) and set(t["metrics"]) == set(release.FIELDS)
              and ev.number(t["remaining_s"])
              and t["remaining_s"] >= 0 and type(t["family"]) is str and type(t["tag"]) is str
              and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", t["tag"]), "unsafe setup task")
        key = "".join(c for c in t["family"].casefold() if c.isalnum())
        m = t["metrics"]
        for seen, x in ((families, key), (layouts, m["gds"]), (reports, m["report"]),
                        (tags, t["tag"].casefold())):
            check(x and x not in seen, "reused task or release anchor")
            seen.add(x)


class Bank:
    """A host-pinned release, with a small finite menu in each slot.

    The expected version comes from a trusted run ledger. The host must
    establish provenance, period, platform and family identities first.
    """
    def __init__(self, card, *, expected):
        check(type(expected) is str and ev.HEX.fullmatch(expected), "pin the source release")
        self._card = deepcopy(release.verify(card, expected=expected))
        self._options = _options(self._card)

    def _build(self, selected):
        components = {k: _artifact(k, deepcopy(self._options[k][int(k in selected)]))
                      for k in SLOTS}
        body = dict(schema=SCHEMA, release=self._card["version"], scope=dict(SCOPE),
                    controls=release.controls(self._card), components=components)
        return dict(body, version=ev.digest(body))

    def baseline(self):
        return self._build(set())

    def _selected(self, version):
        try:
            selected = {k for k in SLOTS if ev.digest(version["components"][k]["data"]) !=
                        ev.digest(self._options[k][0])}
            check(ev.digest(version) == ev.digest(self._build(selected)),
                  "unverified component or changed controls")
            return selected
        except (KeyError, TypeError, RecursionError, ArithmeticError) as exc:
            raise ValueError("invalid component manifest") from exc

    def change(self, version, slot):
        """Produce one bounded alternative. Never churn on an identical rule."""
        selected = self._selected(version)
        check(slot in SLOTS and slot not in selected, "unknown or already changed component")
        candidate = self._build(selected | {slot})
        check(candidate["version"] != version["version"], "no distinct alternative")
        return candidate

    def restore(self, version, slot):
        """Rebuild only this slot from the anchor. Others remain byte-identical."""
        selected = self._selected(version)
        check(slot in selected, "component already at baseline")
        return self._build(selected - {slot})

    def plan(self, version, tasks, *, max_calls):
        """A read-only batch. No deadline extension, evidence or trial votes."""
        self._selected(version)
        _check_tasks(self._card, tasks)
        check(type(max_calls) is int and 0 <= max_calls <= len(tasks), "invalid call grant")
        slots = {k: v["data"] for k, v in version["components"].items()}
        scripts = _programs(self._card)
        scripts[HOOK] = slots["script"]["program"]
        rows, skipped = {}, []
        for task in tasks:
            m, tag = task["metrics"], task["tag"]
            original = release.resolve(self._card, m, remaining_s=task["remaining_s"])
            if original is None:
                skipped.append(tag)
                continue
            focused = m["setup_violating_endpoints"] >= slots["recipe"]["focus_at_endpoints"]
            hook = HOOK if focused else "candidate.tcl"
            prog = forge.validate(scripts[hook])
            check(len(prog["steps"]) == 3 and prog["steps"][0][0] == "setup",
                  "unsupported route intervention")
            diagnostic = _context(self._card, m, slots["context"], slots["guide"], version["version"])
            rows[tag] = dict(plan=diagnostic, hook=hook, limit_s=original["limit_s"],
                             program=deepcopy(prog), tcl_sha256=_sha(forge.tcl(prog)),
                             context_sha256=_sha(diagnostic["context"]))
        order = list(rows)
        if slots["expert"] == "largest_setup_debt":
            debt = {t["tag"]: t["metrics"]["setup_tns"] for t in tasks}
            order.sort(key=debt.get)
        return dict(version=version["version"], batch=ev.digest(tasks), rows=rows, order=order,
                    scheduled=order[:max_calls], skipped=skipped, max_calls=max_calls,
                    promotion_authorized=False)

    def compare(self, before, after, tasks, *, max_calls):
        """Compare observable interventions and revert an unevaluated trial."""
        changed = self._selected(after) - self._selected(before)
        check(len(changed) == 1, "expected a single new intervention")
        slot = next(iter(changed))
        restored = self.restore(after, slot)
        check(restored["version"] == before["version"], "mixed intervention")
        left, right = (self.plan(v, tasks, max_calls=max_calls) for v in (before, after))
        check(left["skipped"] == right["skipped"] and left["batch"] == right["batch"]
              and left["rows"].keys() == right["rows"].keys(), "unpaired batch")
        changes = {}
        for tag in left["rows"]:
            a, b = left["rows"][tag], right["rows"][tag]
            check(a["limit_s"] == b["limit_s"], "altered deadline")
            delta = [key for key in ("hook", "tcl_sha256", "context_sha256") if a[key] != b[key]]
            allowed = dict(guide={"context_sha256"}, context={"context_sha256"},
                           recipe={"hook", "tcl_sha256"}, script={"tcl_sha256"}, expert=set())
            check(set(delta) <= allowed[slot], "cross-component change")
            if delta:
                changes[tag] = delta
        schedule_changed = left["scheduled"] != right["scheduled"]
        check(not schedule_changed or slot == "expert", "cross-component scheduling")
        exposed = list(changes)
        if slot in ("guide", "context"):
            exposed = [tag for tag in left["scheduled"] if tag in changes]
        elif slot == "expert":
            exposed = sorted(set(left["scheduled"]) ^ set(right["scheduled"]))

        def summary(run):
            return dict(version=run["version"], scheduled=run["scheduled"], order=run["order"],
                        context_bytes=sum(len(run["rows"][k]["plan"]["context"].encode())
                                          for k in run["scheduled"]),
                        fingerprint=ev.digest(run))
        return dict(component=slot, before=summary(left), after=summary(right),
                    changed=changes, scheduled_effects=exposed, schedule_changed=schedule_changed,
                    restored=restored["version"], accepted=False, promotion_authorized=False,
                    reason="unmeasured_repair" if exposed else "no_exposure")

    def dispatch(self, version, tasks, *, max_calls, adapter, tools=None):
        """Run the ordinary diagnosis scheduler once under a shared call cap.

        The default tools read numeric snapshots only. A host can supply its
        own read-only tools for matching records. Calls are answer-only and
        use one worker so order, complete input hashes and costs are auditable.
        """
        view = self.plan(version, tasks, max_calls=max_calls)
        meter = _Meter(adapter)
        with guidance.trace_diagnosis():
            obs = subagents.Observations(_Snapshots(tasks) if tools is None else tools)
        obs.plans = {k: r["plan"] for k, r in view["rows"].items()}
        # Pass only the scheduled slice. Each design has exactly one grant,
        # even if some tasks were ineligible or the stream fails.
        names = view["scheduled"]
        results = subagents.diagnose_many(meter, obs, "r60", names, workers=1,
                                          max_model_calls=len(names))
        check([r["design"] for r in results] == names and len(meter.calls) == len(names)
              and all(r["model_calls"] == 1 for r in results), "diagnosis ledger mismatch")
        for r, call in zip(results, meter.calls):
            call["tag"] = r["design"]
        return dict(version=view["version"], batch=view["batch"], plan=ev.digest(view),
                    calls=meter.calls, results=results, promotion_authorized=False)


class _Snapshots:
    REGISTRY = {}

    def __init__(self, tasks):
        self.metrics = {t["tag"]: {k: t["metrics"][k] for k in release.FIELDS
                                   if k not in ("report", "gds")} for t in tasks}

    def call(self, name, args):
        if name == "design_detail":
            m = self.metrics[args["design"]]
            # The ordinary grounding checker searches string values, so
            # retain an exactly quotable line of the observed timing data.
            line = (f"setup_tns={m['setup_tns']} ps, setup_wns={m['setup_wns']} ps, "
                    f"setup_violating_endpoints={m['setup_violating_endpoints']}")
            return dict(stage="timing", detail=dict(reason=line, timing=m))
        # Never manufacture a failed-stage log or expose source material.
        return {"log_tail": ""} if name == "read_log" else {"error": "offline"}


class _Meter:
    def __init__(self, adapter):
        self.adapter, self.calls = adapter, []

    def stream(self, messages, tools, system):
        request = dict(messages=messages, tools=tools, system=system)
        payload = json.dumps(request, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        self.calls.append(dict(sha256=_sha(payload), input_json_bytes=len(payload.encode())))
        return self.adapter.stream(messages, tools, system)
