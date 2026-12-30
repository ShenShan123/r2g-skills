"""Optional second-slot hook for the development v3.4 controller.

Only chooses among freshly staged *plans*. The existing runner still owns
execution, charging, signoff, ranking, and final delivery. No policy writes.
"""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
from time import monotonic

from .rsi_context import context_plan
from .rsi_evidence import (Arm, Origin, action, check, grade, load_archives, load_veto_archive,
                           make_prefix, number, reserved_source)
from .rsi_policy import decide


def _synth_cells(root):
    path = root/"logs"/"1_synth.json"
    if not path.is_file():
        return None
    fields = json.loads(path.read_bytes())
    cells = fields["synth__design__instance__count"]
    check(type(cells) is int and cells > 0, "invalid synthesis size")
    return cells


def second_slot(prefix, samples, original, plans, *, apply=False, veto=(), deadline=None):
    """Also used by the measured-controller replay."""
    by_action = {action(x["recipes"]): x for x in plans}
    check(len(plans) == len(by_action) == len({p["key"] for p in plans})
          and all(p["parent"] == original["parent"] for p in plans)
          and tuple(by_action) == prefix.offers and by_action.get(prefix.default) == original,
          "stale second-slot menu")
    result = decide(prefix, samples, price=.001, veto=veto)
    state = dict(prefix.m, case=prefix.case, family=prefix.family, platform="asap7",
                 remaining_s=prefix.remaining_s, overlap=prefix.features.get("overlap"))
    result["context_plan"] = context_plan(state, result["examples"])
    # Only live calls have a monotonic deadline. The signed-prefix checks,
    # feature search and planning can consume a marginal budget reserve.
    if (deadline is not None and result["guarded"] not in ("", prefix.default)
            and deadline - monotonic() < 1.5 * result["rule"]["estimated_seconds"]):
        result["guard"]["allow_development"] = False
        result["guard"]["veto"].append("insufficient_headroom_after_planning")
        result["guarded"] = prefix.default
    selected = result["guarded"] if apply else prefix.default
    result.update(requested=prefix.default, dispatched=selected, shadow=not apply)
    return (by_action[selected] if selected else None), result


class DevelopmentController:
    def __init__(self, archives, case, build, cores, *, apply=False, reserved=(), veto_archives=()):
        self.samples, self.ledger = load_archives(archives)
        check(self.samples and not self.ledger["unknown_cost_runs"] and not self.ledger["excluded"],
              "incomplete development archive")
        self.apply, self.cores, self.build = apply, cores, build
        check(case.get("unit") and case["platform"] == "asap7" and case.get("arch_gds"),
              "missing baseline provenance")
        self.family = sha256(case["unit"].encode()).hexdigest()
        self.origin = Origin.from_case(case)
        check(not reserved_source(case, reserved) and
              not any(s.prefix.family in reserved or not s.prefix.origin.folders.isdisjoint(reserved)
                      for s in self.samples),
              "reserved target or donor in development run")
        self.case = case["id"].removeprefix("asap7_")
        self.layout = case["arch_gds"]
        self.veto, info = load_veto_archive(veto_archives, self.samples, reserved, target=self)
        if info:
            self.ledger["veto_only"] = info

    def __call__(self, tools, best, attempt, original, remaining_s):
        deadline = monotonic() + remaining_s
        from evolution_cost import complete, environment
        from run_bare import applied_constraints

        root = tools.root
        first = tools.branches[attempt["run"]]
        check(best.name == attempt["run"] and first["parent"] == original["parent"] == root.name
              and tools.eligible_run(best) and tools.eligible_run(root)
              and first["recipes"] == attempt["recipes"] and first["key"] == attempt["key"],
              "no matching signed first action")
        base, current = (tools._signoff_json(r) for r in (root, best))
        constraints = applied_constraints(root)
        check(complete(base) and complete(current) and environment(base) == environment(current)
              and base["inputs"]["original_gds_sha256"] == self.layout
              and constraints["found"] and constraints == applied_constraints(best), "different evidence")
        state = tools.run_metrics(best)
        score = grade(tools.initial, state)
        check(score is not None and score > 0, "ineligible first repair")
        arm = Arm(best.name, action(first["recipes"]), score, _measured_cost(first), state, {})
        plans = tools.branch_plans(root.name)["plans"]
        periods = constraints["clock_periods"]
        prefix = make_prefix(case=self.case, family=self.family, layout=self.layout,
                             environment=environment(base), build=self.build, cores=self.cores,
                             baseline=tools.initial, first=arm, remaining_s=remaining_s,
                             cells=_synth_cells(root), origin=self.origin,
                             offers=[action(p["recipes"]) for p in plans],
                             default=action(original["recipes"]),
                             period=float(periods[0]) if len(periods) == 1 else None)
        selected, result = second_slot(prefix, self.samples, original, plans, apply=self.apply,
                                       veto=self.veto, deadline=deadline)
        if not self.apply:
            from .harness_workspace import controller_context
            context, advisory = controller_context(prefix, tools.initial, result["context_plan"])
            if advisory is not None:
                result.update(context_plan=context, workflow=advisory)
        return selected, result


def _measured_cost(branch):
    flow, sign = branch["flow_seconds"], branch["signoff_seconds"]
    check(number(flow) and flow > 0 and number(sign) and sign > 0, "incomplete prior cost")
    return flow + sign


def control_probe(tools, attempts, candidate, remaining_s):
    """Optional third, already budgeted control. Never change the first two choices."""
    started = monotonic()
    from evolution_cost import complete
    check(len(attempts) == 2 and len(tools.branches) == 2
          and {x.get("run") for x in attempts} == set(tools.branches), "missing prior comparison")
    check(all(a["parent"] == tools.root.name and all(
              a[k] == tools.branches[a["run"]][k] for k in ("parent", "key", "recipes"))
              for a in attempts), "not independent siblings")
    prior_keys = {a["key"] for a in attempts}
    prior_actions = {action(a["recipes"]) for a in attempts}
    check(len(prior_keys) == len(prior_actions) == 2 and candidate not in prior_actions,
          "duplicate control")
    # The mounted controller's eligible_run already binds decks, extracted
    # layout, PEX, SDC and configuration. Require the complete B check as well.
    for run in [tools.root, *[tools.root.parent/x["run"] for x in attempts]]:
        check(tools.eligible_run(run) and complete(tools._signoff_json(run)), "incomplete prior signoff")
    reserve = 1.5 * max(_measured_cost(a) for a in tools.branches.values())
    check(number(remaining_s) and remaining_s >= reserve, "no room for audit")
    plans = tools.branch_plans(tools.root.name)["plans"]
    matches = [p for p in plans if action(p["recipes"]) == candidate and p["parent"] == tools.root.name]
    check(len(matches) == 1 and matches[0]["key"] not in prior_keys, "candidate unavailable")
    check(remaining_s - (monotonic() - started) >= reserve, "no room for audit after planning")
    return matches[0]


def collect_archive(tools, case, build, result, menu, target):
    """Export small, portable measurements. No RTL, paths, tool logs or prompts.

    Bind the grading record to the archived configs, layout and reports. If
    anything is missing, export a cost-only observation and abstain on learning.
    """
    import tempfile
    from branch_policy import digest as config_digest
    from run_bare import applied_constraints, sha
    from evolution_cost import complete, environment
    from .rsi_evidence import digest, parse

    case_id = case["id"].removeprefix("asap7_")
    check(case_id.isascii() and case_id.replace("-", "").replace("_", "").isalnum(), "invalid case")
    keys = ("model_calls", "agent_eda_seconds", "verification_eda_seconds", "cores", "caps", "branches",
            "delivered_run", "timing_weight", "signoff_incident", "platform", "bound_to_layout",
            "platform_unchanged", "sdc_unchanged")
    d = {k: result.get(k) for k in keys}
    d.update(case=case_id, family=sha256(case["unit"].encode()).hexdigest(), receipt=digest(result),
             harness_build=build, offers=menu, ledger={})
    try:
        d["origin"] = Origin.from_case(case).as_record()
        cells = _synth_cells(tools.root)
        if cells is not None:
            d["synth_cells"] = cells
        check(result["reduction"]["valid"] and not result["rtl_changed"] and not result["rtl_added"]
              and not result["disabled"] and not result.get("skipped_signoffs")
              and result["stop_reason"] != "memory_bound", "unverified baseline or intervention")
        applied = applied_constraints(tools.root)
        check(applied["found"] and applied == result["harness_baseline"]["applied"], "missing SDC")
        if len(applied["clock_periods"]) == 1:
            d["applied_period"] = applied["clock_periods"]
        for rid in [tools.root.name, *sorted(tools.branches)]:
            run = tools.root.parent/rid
            sign = tools._signoff_json(run)
            layout = sha(run/"results"/"6_final.gds")
            check(tools.eligible_run(run) and complete(sign) and applied_constraints(run) == applied
                  and sign["inputs"]["original_gds_sha256"] == layout, "unbound signoff")
            if run == tools.root:
                check(layout == case["arch_gds"], "baseline changed")
            else:
                check(config_digest((run/"config.mk").read_text()) == tools.branches[rid]["config_hash"],
                      "config changed")
            sta, = run.rglob("6_report.json")
            report = tools.project / "signoff_runs" / rid / "signoff.json"
            m = tools.run_metrics(run)
            check(m["time_unit"] == "ps", "wrong units")
            d["ledger"][rid] = dict(gds=layout, sdc=applied["sha256"], environment=environment(sign),
                                    sta=sha(sta), report=sha(report), metrics=m, flow_verified=True, b_complete=True)
        check(result["gds_sha256"] == d["ledger"][result["delivered_run"]]["gds"], "unbound delivery")
        if len(d["branches"]) < 2:
            # A clean first attempt remains a physical observation. There
            # was no second-slot decision and hence no ranking evidence.
            d.pop("offers")
        parse(d)
    except (OSError, KeyError, TypeError, ValueError, OverflowError, AttributeError):
        d.update(ledger={}, signoff_incident="cost_only")
    target = Path(target)
    check(not target.exists() and not target.is_symlink(), "refuse to replace evidence")
    with tempfile.TemporaryDirectory(dir=target.parent) as folder:
        rel = f"artifacts/{case_id}/readings.json"
        path = Path(folder)/rel
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(d, sort_keys=True, indent=2, allow_nan=False))
        (Path(folder)/"SHA256SUMS").write_text(f"{sha(path)}  {rel}" + chr(10))
        Path(folder).rename(target)
    return "cost_only" if d["signoff_incident"] else "recorded"
