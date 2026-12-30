"""Budget-matched adaptation on independently verified early-screen records.

A prior environment may inform *what to test*. It never contributes a vote
to the new profile. Any optional order challenge is tool-free. There are no
network, EDA, or model calls on import, comparison, or stale assessment.
"""
from __future__ import annotations

from copy import deepcopy
from math import fsum
from . import harness_delivery38 as host, harness_model38 as model, rsi_evidence as ev

FIELDS = ("provider", "model", "revision", "host", "settings", "prompt",
          "toolchain", "platform", "rules", "weight_pin")
PHYSICAL = ("platform", "toolchain")
ARMS = ("without", "inherited", "scratch", "continue", "with_history")


def environment(*, provider, model_id, revision, runtime, settings, prompt,
                toolchain, platform, rules, weight_pin=None):
    """Hash identifying inputs. Do not store host settings, paths or credentials."""
    values = [provider, model_id, revision, runtime, settings, prompt, toolchain, platform, rules]
    ev.check(all(type(v) in (dict, str) and v for v in values)
             and all(type(v) is str and v.strip().lower() not in
                     ("latest", "default", "unknown", "auto", "")
                     for v in values[:3]) and type(settings) is dict, "unbound environment")
    ev.check(weight_pin is None or (type(weight_pin) is str and ev.HEX.fullmatch(weight_pin)),
             "unverified revision")
    result = {k: ev.digest(v) for k, v in zip(FIELDS, values)}
    result["weight_pin"] = weight_pin
    return result


def profile_id(env):
    ev.check(set(env) == set(FIELDS) and all((k == "weight_pin" and v is None)
             or isinstance(v, str) and ev.HEX.fullmatch(v) for k, v in env.items()),
             "incomplete environment")
    return ev.digest(["scope44.1", env, model.SCHEMA, model.prompts.keyed([])])


def invalidations(previous, current):
    """Preserve raw records. Only matching downstream assertions may be reused."""
    profile_id(previous)
    profile_id(current)
    changed = sorted(k for k in FIELDS if current[k] != previous[k])
    physical = any(k in changed for k in PHYSICAL)
    return dict(changed=changed, rerun_physical=physical,
                rescore=physical or "rules" in changed,
                reassess_adviser=bool(changed), retain_raw=True,
                same_lineage=all(previous[k] == current[k] for k in
                                 ("provider", "model", "host", "settings", "prompt", *PHYSICAL, "rules")),
                pinned=all(e["weight_pin"] is not None for e in (previous, current)))


def _cost(records):
    def count(k):
        values = [r.get("usage", {}).get(k) for r in records]
        return sum(values) if all(ev.number(x) and x >= 0 for x in values) else None
    return dict(calls=len(records), seconds=fsum(r["seconds"] for r in records),
                **{k: count(k) for k in ("input_tokens", "cached_tokens", "output_tokens", "usd")})


def _select(arms, candidates):
    """See only the target selection split, retaining all probes on doubt."""
    if len(candidates) == 1:
        return candidates[0]
    feasible = [name for name in candidates if not arms[name]["missed"]
                and arms[name]["net_saved_vs_all_s"] > 1]
    if not feasible:
        return "always_try"
    if "bare" in feasible and all(arms["bare"]["net_saved_vs_all_s"] >=
                                  arms[k]["net_saved_vs_all_s"] - 1 for k in feasible):
        return "bare"
    return max(feasible, key=lambda name: arms[name]["net_saved_vs_all_s"])


def _panel(packet, digest):
    ev.check(ev.digest(packet) == digest, "unverified replay")
    result = host.tournament(**packet, historical=True, pinned=False)
    s = result["assessment"]
    ev.check(not any("missing" in x or "invalid" in x or "coverage" in x
                     or "incomplete" in x or "format_changed" in x for x in s["reasons"]),
             "incomplete comparison")
    return result


def ablate(source, target, *, source_pin, target_pin):
    """Compare deployment and adaptation costs separately, without pooling profiles.

    Conditional replay for a matched panel. Scratch recompiles the short rule
    from the common discovery examples. Continuation tests both the inherited
    example block and its shorter rewrite. Historical rejection changes which
    two candidates are tried. All adaptive arms receive the same 2-call limit
    and the exact same feedback panel, including the cost of unused actions.
    No held-out choice influences the search order or the selected arm.
    """
    prior = _panel(source, source_pin)
    new = _panel(target, target_pin)
    ev.check(all(ev.digest(source[k]) == ev.digest(target[k]) for k in
                 ("train", "training", "splits", "tests")) and
             ev.digest(prior["guides"]) == ev.digest(new["guides"]),
             "incompatible discovery or evaluation panels")
    earlier = prior["assessment"]["results"]["selection"]
    scopes = new["assessment"]["results"]
    selection = scopes["selection"]
    inherited_failed = bool(earlier["current"]["missed"])
    jobs = dict(without=["bare"], inherited=["current"], scratch=["bare", "revised"],
                **{"continue": ["current", "revised"]},
                with_history=["bare" if inherited_failed else "current", "revised"])
    chosen = {name: _select(selection, candidates) for name, candidates in jobs.items()}
    panel = selection["always_try"]
    calibration_eda = panel["paired_base_s"] + panel["speed_s"]
    discovery_eda = new["guides"]["training_area_s"] + new["guides"]["training_speed_s"]
    held = scopes["validation"]
    def row(name, selected):
        adapted = len(jobs[name]) == 2
        election = _cost([target["records"]["selection"][a] for a in jobs[name]] if adapted else [])
        deployed = _cost([target["records"]["validation"][selected]] if selected in model.ARMS else [])
        evaluation = held[selected]
        cost = evaluation["speed_s"] + evaluation["paired_base_s"] + deployed["seconds"]
        purchase = calibration_eda if adapted else 0
        return dict(options=jobs[name], chosen=selected, calls_budget=2 if adapted else 0,
                    calibration_eda_s=purchase, calibration_inference=election, deployment_inference=deployed,
                    attempts=evaluation["calls"], eligible=evaluation["eligible"], found=evaluation["found"],
                    missed=evaluation["missed"], held_s=cost, held_speed_s=evaluation["speed_s"],
                    held_base_s=evaluation["paired_base_s"],
                    with_adaptation_s=cost + election["seconds"] + purchase)
    return dict(source=source["profile"], target=target["profile"],
                candidates={k: row(k, v) for k,v in chosen.items()},
                baseline=held["always_try"], source_rejected_on_selection=inherited_failed,
                sunk_discovery_s=discovery_eda,
                selected_feedback=ev.digest(selection), scope="historical_screen_only",
                same_profile=source["profile"] == target["profile"],
                active="always_try", signoff_credit=False, production_authorized=False)


def challenge(train, training, splits, tests, *, env, historical=True,
              invoke=None, call_budget=0, previous=None, expected=None):
    """Optional bounded reassessment. Transport must enforce time and token caps.

    Six matched calls, then two order checks if a prompt won independently.
    The host must attest the new cohort and immutable weight pin; neither can
    be inferred from a model name. No call when the complete budget is absent.
    """
    profile = profile_id(env)
    ev.check(type(call_budget) is int and call_budget >= 0 and type(historical) is bool,
             "invalid reassessment budget")
    work = ev.digest([profile, historical, train, training, splits, tests])
    initial = dict(profile=profile, work=work, reused=False, policy=None,
                   records={}, order_checks={}, costs=_cost([]),
                   active="always_try", production_authorized=False)
    if previous is not None:
        ev.check(expected and ev.digest(previous) == expected, "unverified previous comparison")
        if previous["work"] == work and previous["costs"]["calls"]:
            # Keep the original billing, even for a failed challenge.
            return dict(deepcopy(previous), reused=True)
    if not invoke or call_budget < 8:
        return dict(initial, reason="insufficient_budget_or_transport")
    if historical or env["weight_pin"] is None:
        return dict(initial, reason="fresh_pinned_scope_required")
    refreshed = host.refresh(train, training, splits, tests, profile=profile,
                             call_budget=6, pinned=True, historical=False, invoke=invoke)
    policy = refreshed["policy"]
    paid = [m for group in refreshed["records"].values() for m in group.values()]
    initial.update(policy=policy, records=refreshed["records"], costs=_cost(paid))
    if not policy or policy["active"] == "always_try":
        return dict(initial, reason=refreshed["reason"] if not policy else "insufficient_evidence")
    candidate = policy["active"]
    if candidate == "recipe":
        return dict(initial, active="recipe", reason="use_verified_rule")
    for split in model.SPLITS:
        batch = list(reversed(splits[split]))
        record = model.trial(batch, candidate, profile=profile,
                             guides=policy["guides"], invoke=invoke)
        paid.append(record)
        initial["order_checks"][split] = record
        initial["costs"] = _cost(paid)
        choices = refreshed["records"][split][candidate]["choices"]
        if not record["ok"] or choices != record["choices"][::-1]:
            return dict(initial, reason="unstable_or_invalid_order")
    order_s = fsum(r["seconds"] for r in initial["order_checks"].values())
    if policy["net_after_search_s"] <= order_s:
        return dict(initial, reason="order_cost_not_recovered")
    return dict(initial, active=candidate, reason="on_demand" if candidate == "bare" else "use_guide")


def route(rows, options, *, challenge_record, expected, env, inference_budget_s, invoke):
    """Only an independently sealed, current capability decision can be routed."""
    profile = None
    active = False
    try:
        profile = profile_id(env)
        p = challenge_record["policy"]
        active = (env["weight_pin"] is not None and ev.digest(challenge_record) == expected
                  and profile == challenge_record["profile"] and challenge_record["active"] == p["active"]
                  and p["active"] in (*model.ARMS, "recipe") and
                  (p["active"] == "recipe" or set(challenge_record["order_checks"]) == set(model.SPLITS)))
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
        pass
    return host.route(rows, options, policy=p if active else None,
                      expected=ev.digest(p) if active else None, profile=profile,
                      inference_budget_s=inference_budget_s, invoke=invoke)
