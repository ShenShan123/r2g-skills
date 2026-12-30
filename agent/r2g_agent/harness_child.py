"""Independent evidence for two sequential recipe edits on one ASAP7 design.

Unlike sibling archives, these transitions depend on the first layout.
They can teach the workflow, never enter the branch-ranking training pool.
"""
from __future__ import annotations

from hashlib import sha256
import json
from math import fsum
from pathlib import Path
import re
import tempfile

from . import rsi_evidence as ev
from .rsi_runs import _tag

SCHEMA = "r2g-child-1"
RUNS = (ev.ROOT, ev.FIRST, "RUN_003")
PLAN = ("parent", "key", "recipes", "route", "targeted_drc", "candidate", "priority")
PPA = {"area": "design__instance__area__stdcell", "power": "power__total",
       "leakage": "power__leakage__total", "core": "design__core__area", "die": "design__die__area"}
METRICS = {"run", "lvs", "drc_rules", "drc_violations", "time_unit", "setup_wns", "hold_wns",
           "setup_tns", "hold_tns", "setup_violating_endpoints", "hold_violating_endpoints"}
CAPS = ("run_flow", "run_signoff", "wall_seconds")
ERRORS = (ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError, OSError)


def is_child(result):
    b = result.get("branches")
    return (isinstance(b, dict) and set(b) == set(RUNS[1:])
            and all(isinstance(b[r], dict) and b[r].get("parent") == p for p, r in zip(RUNS, RUNS[1:])))


def _check_profile(case, build, result):
    r, base = result, result["harness_baseline"]
    ev.check(is_child(r) and r["case_id"] == case["id"] == base["id"]
             and r["platform"] == case["platform"] == "asap7"
             and r["harness"] == r["arm"] == "v34_auto" and build == r["harness_build"]
             and r["objective"] == "reduce" and r["search_mode"] == "branched"
             and r["timing_weight"] == .55 and r["stop_reason"] == "flow_cap"
             and r["tool_counts"]["run_flow"] == r["tool_counts"]["run_signoff"] == 2
             and type(r["model_calls"]) is int and r["model_calls"] == 0
             and not any(r[k] for k in ("leaf_bound", "terminal_bound", "compose_drc", "policy_hash",
                                         "cost_policy_hash", "cost_policy_skips", "skipped_signoffs",
                                         "disabled", "signoff_incident", "rtl_added", "rtl_changed"))
             and all(r[k] is True for k in ("bound_to_layout", "sdc_unchanged", "platform_unchanged"))
             and r["reduction"]["valid"] is True and r["reduction"]["signed_layout_ok"] is True
             and not r["semantic_review"]["pending"] and r["signoff"]["lvs"]["status"] == "clean"
             and r["delivered_run"] == r["run"] == r["delivery"]["delivered"]
             and base["run"] == ev.ROOT and base["gds_sha256"] == case["arch_gds"]
             and r.get("rsi_development", {"shadow": True}).get("shadow") is True,
             "not an ordinary signed two-slot run")


def _extract(tools, case, build, result, menu):
    from branch_policy import digest as cfg_digest
    from evolution_cost import complete, environment
    from run_bare import applied_constraints, sha
    from .rsi_controller import _synth_cells

    _check_profile(case, build, result)
    base = result["harness_baseline"]
    ev.check(tools.root.name == ev.ROOT and result["branches"] == tools.branches
             and len(result["writes"]) == 2 and case["unit"], "different controller state")
    applied = applied_constraints(tools.root)
    ev.check(applied["found"] and applied == base["applied"], "missing applied constraints")
    ledger, previous = {}, ""
    for i, rid in enumerate(RUNS):
        run = tools.root.parent/rid
        path = tools.project/"signoff_runs"/rid/"signoff.json"
        sign = json.loads(path.read_bytes())
        gds = sha(run/"results/6_final.gds")
        ev.check(tools.eligible_run(run) and complete(sign) and sign == tools._signoff_json(run)
                 and sign["inputs"]["original_gds_sha256"] == gds
                 and sign["inputs"]["pex_library_sha256"] == base["pex"]
                 and sign["top"] == case["top"] and applied_constraints(run) == applied,
                 "unverified physical run")
        report, = run.rglob("6_report.json")
        raw = json.loads(report.read_bytes())
        m = tools.run_metrics(run)
        ev.check(set(m) == METRICS and m["run"] == rid and m["time_unit"] == "ps"
                 and m["drc_violations"] == sign["drc_results"] and m["lvs"] == "clean"
                 and m["drc_rules"] == {k:n for k,n in sign["drc_violations"].items() if n},
                 "wrong physical metrics")
        for phase in ("setup", "hold"):
            ev.check(m[phase+"_tns"] == raw[f"finish__timing__{phase}__tns"]
                     and m[phase+"_wns"] == raw[f"finish__timing__{phase}__ws"]
                     and m[phase+"_violating_endpoints"] == raw[f"finish__timing__drv__{phase}_violation_count"],
                     "mismatched STA")
        ppa = {k:raw["finish__"+field] for k,field in PPA.items()}
        cfg = (run/"config.mk").read_text()
        row = ledger[rid] = dict(gds=gds, sdc=applied["sha256"], environment=environment(sign),
                                report=sha(path), sta=sha(report), config_hash=cfg_digest(cfg),
                                signoff_wall_s=sign["wall_s"], metrics=m, ppa=ppa)
        if not i:
            ev.check(gds == case["arch_gds"] and m == tools.initial == base["state"]
                     and all(ppa[k] == base[k] for k in ("core","die")), "unbound baseline")
        else:
            b, w = tools.branches[rid], result["writes"][i-1]
            prefix = previous.rstrip("\n")+"\n"
            suffix = cfg[len(prefix):]
            ev.check(w["path"] == "constraints/config.mk" and w["rtl"] is False
                     and all(b[k] == w["branch"][k] for k in (*PLAN, "config_hash"))
                     and row["config_hash"] == b["config_hash"] and cfg.startswith(prefix)
                     and re.findall(r"^# >>> r2g recipe (\S+)$", suffix, re.M) == b["recipes"]
                     and re.findall(r"^# <<< r2g recipe (\S+)$", suffix, re.M) == b["recipes"],
                     "broken staged configuration")
            parent = ledger[b["parent"]]
            row.update(parent_gds=parent["gds"], parent_config=parent["config_hash"])
        previous = cfg
    return dict(case=case["id"].removeprefix("asap7_"), family_hash=sha256(case["unit"].encode()).hexdigest(),
                ledger=ledger, origin=ev.Origin.from_case(case).as_record(), build=build,
                cells=_synth_cells(tools.root), periods=applied["clock_periods"], cores=result["cores"],
                receipt=ev.digest(result), caps={k: result["caps"][k] for k in CAPS},
                scores=result["delivery"]["scores"],
                agent_eda_seconds=result["agent_eda_seconds"], verification_eda_seconds=result["verification_eda_seconds"],
                delivered_run=result["delivered_run"], delivered_gds=result["gds_sha256"],
                first_plan={k:menu[0][k] for k in PLAN},
                branches={rid:{k:b[k] for k in (*PLAN,"config_hash","flow_seconds","signoff_seconds")}
                          for rid,b in result["branches"].items()})


def _project(d):
    src = ev.Origin.read(d["origin"])
    caps, cores = d["caps"], d["cores"]
    ev.check(is_child(d) and set(d["ledger"]) == set(RUNS) and src.top and src.files
             and ev.HEX.fullmatch(d["family_hash"]) and ev.HEX.fullmatch(d["receipt"])
             and re.fullmatch(r"C[0-9]{5}", d["case"]) and re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", d["build"])
             and type(cores) is int and cores > 0 and set(caps) == set(CAPS)
             and all(type(caps[k]) is int and caps[k] == 2 for k in CAPS[:2])
             and ev.number(caps["wall_seconds"]) and caps["wall_seconds"] > 0
             and (d["cells"] is None or type(d["cells"]) is int and d["cells"] > 0),
             "invalid child identity or controls")
    ledger, observed, identities = d["ledger"], {}, set()
    base = ledger[ev.ROOT]
    ev.check(len({row["config_hash"] for row in ledger.values()}) == 3
             and len({b["key"] for b in d["branches"].values()}) == 2
             and d["first_plan"] == {k:d["branches"][ev.FIRST][k] for k in PLAN}, "unbound plan")
    effective = []
    for i, rid in enumerate(RUNS):
        row = ledger[rid]
        m, ppa = row["metrics"], row["ppa"]
        ev.metrics(m)
        ev.check(set(m) == METRICS and m["run"] == rid and m["time_unit"] == "ps"
                 and all(ev.HEX.fullmatch(row[k]) for k in ("config_hash","gds","report","sta","sdc","environment"))
                 and all(row[k] == base[k] for k in ("sdc","environment"))
                 and set(ppa) == set(PPA) and all(ev.number(ppa[k]) and ppa[k] > 0 for k in PPA)
                 and all(ppa[k] == base["ppa"][k] for k in ("die","core"))
                 and ev.number(row["signoff_wall_s"]) and row["signoff_wall_s"] > 0,
                 "invalid physical record")
        identities.update((row["gds"],row["report"]))
        b = d["branches"].get(rid, {})
        seconds = 0.
        if i:
            parent = ledger[b["parent"]]
            ev._plan_label(b)
            ev.check(ev.HEX.fullmatch(b["key"]) and row["config_hash"] == b["config_hash"]
                     and row["parent_gds"] == parent["gds"] and row["parent_config"] == parent["config_hash"]
                     and not ev.closed(parent["metrics"]), "broken child transition")
            effective = effective + b["recipes"]
            ev.action(effective)
            seconds = ev._branch_seconds(b)
        score = ev.grade(base["metrics"], m)
        observed[rid] = dict(run=rid, key=b.get("key"), parent=b.get("parent"), recipes=b.get("recipes",[]),
                             route=b.get("route"), action="+".join(b.get("recipes",[])), effective_recipes=effective,
                             passed=True, valid=score is not None, score=score, closed=ev.closed(m), control=False,
                             abnormal=[], regressions=ev.regressions(base["metrics"],m),
                             seconds=seconds, flow_seconds=b.get("flow_seconds",0.),
                             signoff_seconds=b.get("signoff_seconds",0.),
                             ns={k:m[k]/1000 for k in ("setup_tns","setup_wns","hold_tns","hold_wns")}, **row)
    ev._check_proofs(ledger,{rid:r["ppa"] for rid,r in ledger.items()}, {})
    scores = {k:v["score"] for k,v in observed.items() if v["valid"]}
    total = fsum(v["seconds"] for v in observed.values())
    delivered = max(scores, key=scores.get)
    ev.check(scores == d["scores"] and all(ev.number(x) for x in d["scores"].values())
             and delivered == d["delivered_run"] and d["delivered_gds"] == ledger[delivered]["gds"]
             and d["verification_eda_seconds"] == 0 and abs(ev._reported_seconds(d)-total) < 1
             and total <= caps["wall_seconds"]+1, "score, cost or delivery mismatch")
    ev.check(isinstance(d["periods"], list) and all(isinstance(x, str) for x in d["periods"]),
             "invalid applied periods")
    periods = [float(s) for s in d["periods"]]
    ev.check(all(ev.number(p) and p > 0 for p in periods), "invalid applied period")
    env = base["environment"]
    return dict(case=d["case"], origin=d["origin"], family_hash=d["family_hash"], family=d["family_hash"],
                scope=ev.digest(["asap7", env, d["build"], cores, .55]), build=d["build"], environment=env,
                cores=cores, intent=None, cells=d["cells"], aliases=[], receipt=d["receipt"],
                tag=_tag(base["metrics"]), identities=sorted(identities), baseline=observed[ev.ROOT],
                baseline_signoff_s=base["signoff_wall_s"], period_ns=periods[0]/1000 if len(periods)==1 else None,
                slots=[observed[k] for k in RUNS[1:]], control=None, abnormal=[], total_s=total,
                delivered_run=delivered, stop="flow_cap", promotion_authorized=False)


def _dump(data):
    return json.dumps(data, allow_nan=False, sort_keys=True, indent=2)+"\n"


def export_child(tools, case, build, result, menu, target):
    """Write once. Missing or inconsistent physical evidence retains the charge only."""
    target = Path(target)
    ev.check(not target.exists() and not target.is_symlink(), "refuse to replace evidence")
    try:
        data = _extract(tools, case, build, result, menu)
        _project(data)
        status = "recorded"
    except ERRORS:
        paid, known = ev._charge(result)
        data, status = dict(total_s=paid, known=known), "cost_only"
    payload = dict(schema=SCHEMA, status=status, data=data)
    with tempfile.TemporaryDirectory(dir=target.parent) as folder:
        (Path(folder)/"child.json").write_text(_dump(dict(payload, digest=ev.digest(payload))))
        Path(folder).rename(target)
    return status


def read_child(target):
    """Verify and project a serial receipt. A cost-only export cannot teach."""
    root = Path(target)
    file = root/"child.json"
    try:
        ev.check(not root.is_symlink() and not file.is_symlink() and file.is_file()
                 and set(root.iterdir()) == {file}, "invalid child archive")
        raw = file.read_bytes()
        obj = json.loads(raw)
        ev.check(_dump(obj).encode() == raw and set(obj) == {"schema", "status", "data", "digest"}
                 and obj["schema"] == SCHEMA and obj["status"] == "recorded", "invalid child receipt")
        expected = obj.pop("digest")
        ev.check(expected == ev.digest(obj), "changed child receipt")
        return _project(obj["data"])
    except ERRORS as exc:
        raise ValueError("invalid child evidence") from exc
