#!/usr/bin/env python3
"""Rebuild a private R2G overlay from an ordered, operator-approved physical campaign."""
import argparse
import json
import math
from pathlib import Path
import sys

sys.path[:0] = [str(Path(__file__).resolve().parents[1]/"agent"),str(Path(__file__).resolve().parents[1])]
from r2g_agent import (harness_architecture as ha, harness_forge as forge, harness_lab as lab,
                       harness_physical as ph, harness_promotion as hp, rsi_evidence as ev,
                       rsi_runs)
from tools import rsi_eco_probe as pre


def read(path):
    return json.loads(path.read_bytes())


def dump(path,v):
    with path.open("x") as out:
        out.write(lab._json(v))


def physical_summary(row, p, method, control=None):
    before = lab.baseline(p)
    def grade(r):
        return ev.grade(before,r["metrics"]) if r and r["ok"] else None
    return dict(case=p["case"],method=method,seconds=row["seconds"],score=grade(row),
                control_score=grade(control),verified=row["ok"],receipt=row["receipt"],
                closed=row["ok"] and ev.closed(row["metrics"]))


def review(a):
    history = lab.architecture(a.workspace,[a.history],a.split)
    manifest = read(a.manifest)
    raw, out = a.raw, a.output
    index = read(a.previous) if a.previous else None
    inputs = rsi_runs.load_runs(a.history)
    later = rsi_runs.load_runs(a.runs)
    projects = {p["case"]:p for p in inputs+later}
    ev.check(len(projects)==len(inputs+later),"overlapping panels")
    later_cases = {p["case"] for p in later}
    out.mkdir(mode=0o700,parents=True)
    lab.policy_snapshot(out/"architecture",history)
    docs = a.docs.read_text()
    dev = [{k:r[k] for k in ("case","family","origin")} for r in history["sources"]]
    controls, receipts, physical, pairs = {},{},[],[]
    previous, roots, cards, paid, probes = {},{},[],[],{}
    overlay = out/"overlay"
    jobs = [*manifest["controls"],*[x["case"]+"/"+x["id"] for x in manifest["trials"]]]
    keys = {k if "/" in k else k+"/control" for k in jobs}
    ev.check(len(keys)==len(jobs) and keys=={str(p.parent.relative_to(raw))
             for p in raw.glob("*/*/result.json")}, "unaccounted physical jobs")
    for case in manifest["controls"]:
        p = projects[case]
        lab.eligible(p,a.split)
        if case not in later_cases and lab.source(p) not in dev:
            dev.append(lab.source(p))
        ct = ph.verify(raw/case/"control",p,compact=index is not None)
        controls[case] = ct
        receipts[case+"/control"] = ct
        physical.append(physical_summary(ct,p,"control"))
        if not ct["ok"]:
            continue
        item = lab.prepare(history,p,ct,docs,budget=manifest["seconds"],
                           limit=manifest["limit"],remaining=6)
        previous[case] = []
        roots[case] = item
        cards.append(dict(case=case,risk=hp._risk(lab.baseline(p),ct["metrics"]),
                          before=lab.baseline(p),signed_control=ct["metrics"],decision=item))
    # Expose only the declared pre-challenge history and a control to proposers.
    model_index, models = {}, []
    for info in manifest["models"]:
        label = info["name"]
        bundle = read(a.manifest.parent/info["file"])
        ev.check(len(bundle["answers"])==len(info["cases"])==len(bundle["traces"]),"model panel")
        tokens = 0
        for case,reply,trace in zip(info["cases"],bundle["answers"],bundle["traces"]):
            ev.check(case not in later_cases and (case,label) not in model_index and
                     reply["tokens"]==trace["prefill"]+len(trace["generated"])
                     and reply["model"].endswith("@"+ev.digest(bundle["hashes"])),"model trace drift")
            model_index[case,label] = forge.accept(roots[case]["task"],reply)
            tokens += reply["tokens"]
        models.append(dict(model=label,calls=len(info["cases"]),tokens=tokens,
                           accepted=len(info["cases"]),seconds=bundle["seconds"]))
    for item in manifest["trials"]:
        case, arm, method = item["case"],item["id"],item["method"]
        p,ct = projects[case],controls[case]
        key = case+"/"+arm
        row = ph.verify(raw/key,p,control=ct,compact=index is not None)
        receipts[key] = row
        physical.append(physical_summary(row,p,method,ct))
        phase = item["phase"]
        independent_run = case in manifest.get("separate_discovery",[])
        ev.check((case in later_cases and not independent_run) == (phase!="discovery"),
                 "wrong panel")
        if independent_run:
            ev.check(case in later_cases and method=="induced","not an independent discovery")
        root = roots[case]
        decision = root
        if method=="induced":
            decision = lab.prepare(history,p,ct,docs,budget=manifest["seconds"],limit=manifest["limit"],
                                   remaining=6,previous=previous[case])
            expected = decision["automatic"]
        elif method in ("frozen","replication"):
            expected = receipts[item["from"]]["program"]
            source_rule, = [r for r in hp.load(overlay,split=a.split)["recipes"]
                            if r["program"] == expected and r["scope"] == p["scope"]]
            ev.check(phase!="discovery" and item["from"].split("/")[0] not in later_cases
                     and ((method=="replication" and source_rule["status"]=="blocked") or
                          (method=="frozen" and source_rule["status"] in ("trial","active"))),
                     "invalid transfer status")
        else:
            expected = model_index[case,method]
        ev.check(row["program"]==expected and root["task"],"unexplained proposal")
        forge.materialize(out/"programs"/case/arm,expected,decision["task"],method)
        support = dev if not independent_run else [
            {k:r[k] for k in ("case","family","origin")} for r in history["sources"]]+[lab.source(p)]
        record = lab.observation(p,ct,row,phase=phase,development=support)
        diagnosis = lab.analyze(record)
        event, = hp.append(overlay,[record],split=a.split)["added"]
        previous[case].append(dict(event,**diagnosis))
        pairs.append(dict(id=arm,case=case,method=method,decision=event,analysis=diagnosis,
                          candidate=row["metrics"],control=ct["metrics"],task=decision["task"]["request"]))
    if index is not None:
        ev.check(index==receipts,"compact replay differs from full verification")
    ev.check(set(manifest.get("probes",[])) ==
             {str(p.parent.relative_to(a.manifest.parent/"probes")) for p in
              (a.manifest.parent/"probes").glob("*/*/result.json")}, "unaccounted precheck")
    for spec in manifest.get("probes",[]):
        ev.check(spec not in probes,"duplicate precheck")
        case,arm = spec.split("/")
        path = a.manifest.parent/"probes"/case/arm
        probe,req = read(path/"result.json"),read(path/"request.json")
        ev.check(probe["case"]==req["case"]==case and probe["id"]==req["id"]==arm
                 and probe["request"]==pre._digest(req) and not probe["cached"]
                 and probe["signoff"] is False and ev.number(probe["seconds"]) and probe["seconds"]>0,
                 "unbound precheck")
        if probe["ok"]:
            ev.check(probe["eco"] == ph._sha(forge.tcl(req["program"]).encode())
                     and probe["control"] == ph._sha((raw/case/"control/result.json").read_bytes())
                     and probe["checkpoint"]==controls[case]["binding"]["checkpoint"],"probe mismatch")
        hint = pre.hint(probe,probes.values())
        probes[spec] = probe
        paid.append(dict(case=case,arm=arm,hint=hint,seconds=probe["seconds"]))
    workload = dict(name=manifest["name"],physical=physical,models=models)
    bill = dict(physical=math.fsum(s["seconds"] for s in physical),
                probes=math.fsum(s["seconds"] for s in paid),models=math.fsum(s["seconds"] for s in models))
    bill.update(total=math.fsum(bill.values()))
    ev.check(bill["total"]<=manifest["seconds"],"campaign over budget")
    dump(out/"receipts.json",receipts)
    dump(out/"R27.json",workload)
    dump(out/"report.json",dict(cases=cards,trials=pairs,paid=bill,prechecks=paid,
         overlay=hp.load(overlay,split=a.split),diagnoses=lab.dispatch(history,
         [projects[k] for k in controls if k in later_cases],a.split),promotion_authorized=False))
    if a.after:
        post = lab.architecture(a.after,[a.history,a.runs],a.split)
        lab.policy_snapshot(out/"architecture",post,parent=history["revision"])
    print(lab._json(bill))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("history","runs","workspace","split","manifest","docs","output","raw"):
        p.add_argument("--"+name,type=Path,required=True)
    p.add_argument("--after",type=Path)
    p.add_argument("--previous",type=Path,help="Replay compact receipts against a trusted full index")
    review(p.parse_args())
