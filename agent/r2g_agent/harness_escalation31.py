"""R31 staged dispatch on sealed R30 development measurements.

Every counterfactual policy has a separate budget and independent trace.
The three model cases are a subset of the nine recovery cases. Never sum
arm totals, count overlaps as new designs, or impute an unmeasured result.
No model, EDA job or persistent policy update is performed here.
"""
from __future__ import annotations

from math import fsum
from pathlib import Path

from . import (harness_joint as joint, harness_route31 as router,
               harness_study30 as r30, rsi_evidence as ev)

INFERENCE_LIMIT = 60
BUDGET = 2*r30.LIMIT + INFERENCE_LIMIT


def _summary(trials, billing):
    """Charge a single model load per cold arm, and none for an unused provider."""
    summary = r30._summary(trials)
    eda_s = summary.pop("seconds")
    # R30 gain/100s excluded inference and is not comparable to the R31 measure.
    del summary["gain_per_100s"]
    total = eda_s + summary["inference_s"]
    bills = [r["bill"] for r in trials.values() if r["bill"]]
    used = {b["model"] for b in bills}
    setup = {v["model"]:v["setup_s"] for v in billing.values()}
    ev.check(used <= setup.keys(), "unrecognized model")
    load = fsum(setup[k] for k in sorted(used))
    return dict(summary, eda_s=eda_s, total_s=total, setup_s=load, cold_total_s=total+load,
                model_calls=len(bills),
                specialist_calls=sum(len(r["specialists"]) for r in trials.values()),
                gain_per_100s=100*summary["gain"]/total if total else None,
                retained_score=fsum(r["score"] for r in trials.values()))


def _normalize(result, budget, size=None):
    # An R30 budget excludes inference; normalize the trace to the same
    # warm per-design limit used by the staged controller.
    bill = result["bill"]
    model_events = [e for e in result["events"] if e["action"] == "model"]
    ev.check(len(model_events)==int(bool(bill)) and (not bill or (
        size in r30.MODELS and model_events[0]["id"]==r30.MODELS[size]
        and bill["seconds"]<=INFERENCE_LIMIT)), "unmatched proposal or deadline")
    paid = [e["receipt"] for e in result["events"]]
    inference = bill["seconds"] if bill else 0.
    total = result["spent"] + inference
    ev.check(total<=budget and len(set(paid))==len(paid)
             and result["spent"]==fsum(e["seconds"] for e in result["events"])
             and result["improvement"]==fsum(e["gain"] for e in result["events"])
             and result["score"]>=result["protected_score"]
             and not result["promotion_authorized"], "cost or retention drift")
    return dict(result, budget=budget, inference_s=inference, total_s=total,
                tokens=bill["tokens"] if bill else 0, remaining=budget-total,
                specialists=result.get("specialists", []))


def _arm(cases, projects, controls, rows, split, answers, billing, budget, policy, size):
    trials = {}
    for case in cases:
        project, ctrl = projects[case], controls[case]
        _, execute = r30._callbacks(project, ctrl, rows)
        opts = dict(split=split, execute=execute, order="light")
        if size:
            # The scheduler can access only the provider identity until it
            # elects to query this exact task. The router checks its binding.
            def provide(payload, c=case):
                answer = answers[size][c]
                ev.check(answer["request"]==payload["request"], "provider request drift")
                return answer
            opts.update(provider=provide, model=billing[size]["model"])
        if policy=="route":
            result = router.run(project, ctrl, budget=budget,
                                inference_limit=INFERENCE_LIMIT, **opts)
        else:
            reserve = INFERENCE_LIMIT if size else 0
            ev.check(budget-reserve>=r30.LIMIT, "insufficient first reservation")
            # R30 model-first buys one model branch. A separate model-light
            # variant gives it the same two possible EDA attempts as R31.
            count = 1 if policy in ("light", "model-first") else 2
            result = joint.run(project, ctrl, budget=budget-reserve, max_jobs=count, **opts)
            ev.check(not size or result["bill"] and result["events"][0]["action"]=="model",
                     "model-first branch omitted")
        trials[case] = _normalize(result, budget, size)
    return trials


def _keep(plan, projects, controls, legacy, split, billing):
    reference = r30._keep(plan, projects, controls, legacy, split)
    trials = {}
    def forbidden(*args):
        raise ValueError("unexpected work on an already protected source")
    for case, previous in reference.items():
        prior = [] if previous["id"]=="control" else [legacy[case+"/"+previous["id"]]]
        result = router.run(projects[case], controls[case], split=split, budget=BUDGET,
                            execute=forbidden, provider=forbidden, model="disabled", prior=prior)
        ev.check(result["selected"]==previous["selected"] and result["score"]==previous["score"]
                 and not result["specialists"] and not result["events"] and result["total_s"]==0,
                 "existing paid control was not preserved")
        trials[case] = _normalize(result,BUDGET)
    return trials, _summary(trials, billing)


def study(root):
    """Audit the R30 bundle and return deterministic JSON-ready trajectory data."""
    root = Path(root)
    plan,split,projects,controls,legacy = r30.cohort(root)
    rows = r30.audit(root,root/"physical",compact=True)
    answers,billing = r30._models(root,plan,projects,controls)
    panels = dict(paired=plan["discovery"]+plan["challenge"],
                  pilot=r30.read(root,"model-pilot")["cases"])
    trajectories = {}
    report = dict(schema="r2g-route-31-v1", replay=True, promotion_authorized=False,
                  panels=panels, budget=BUDGET, limit=r30.LIMIT, inference_limit=INFERENCE_LIMIT,
                  sensitivity={}, trajectories=trajectories)
    for budget in (BUDGET,320):
        block = report if budget==BUDGET else report["sensitivity"].setdefault(str(budget),{})
        logs = trajectories.setdefault(str(budget),{})
        for panel,cases in panels.items():
            arm_logs = logs[panel] = {}
            summaries = block[panel] = {}
            arms = [(name,None) for name in ("light","fallback","route")]
            if panel=="pilot":
                arms.extend((name,n) for n in r30.MODELS
                            for name in ("model-first","model-light","route"))
            for policy,size in arms:
                label = policy+"-"+size if size else policy
                trials = _arm(cases,projects,controls,rows,split,answers,billing,budget,policy,size)
                arm_logs[label] = trials
                summaries[label] = _summary(trials,billing)
    trajectories["protected"],report["protected"] = _keep(
        plan,projects,controls,legacy,split,billing)
    return report
