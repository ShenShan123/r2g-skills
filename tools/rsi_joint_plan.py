"""Offline Round 30 preflight for one development case. Never starts EDA or a model.

The output contains private worker paths. Only the value of model_task may be
sent to a proposal provider. A plan cannot authorize execution or promotion.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))

from r2g_agent import (harness_joint as joint, harness_lab as lab,
                       harness_physical as ph, harness_proposal30 as proposal,
                       rsi_evidence as ev, rsi_runs)


def _local(path):
    path = Path(path).absolute()
    ev.check(".." not in path.parts and all(not p.is_symlink() for p in (path, *path.parents)),
             "unsafe local path")
    return path


def _project(root, case):
    # Cover the archive loader's input files, including its membership glob.
    for name in ("data/fresh.json", "inputs/origins.json", "inputs/split.json", "artifacts/SHA256SUMS"):
        _local(root / name)
    for entry in (root / "artifacts").iterdir():
        _local(entry / "readings.json")
    projects = [p for p in rsi_runs.load_runs(root) if p["case"] == case]
    ev.check(len(projects) == 1, "missing or ambiguous project")
    return projects[0]


def _verify(path, project, *, control=None):
    row = ph.verify(path, project, control=control, compact=False)
    ev.check(row["ok"], "requires successful full physical measurements")
    request = ph._json(ph._read(path / "request.json", row["request"]))
    ev.check(row["seconds"] <= request["limit"], "receipt exceeded its own deadline")
    return row


def restore(path, split, target, limit):
    """Replay local verified purchases, never a user-edited Recipes.json or Tcl."""
    session=joint.Session(split,limit=limit)
    rows=ph._json(ph._read(_local(path)))
    ev.check(isinstance(rows,list) and rows,"empty experience manifest")
    seen_challenge=False
    for item in rows:
        ev.check(isinstance(item,dict) and set(item)=={"case","archive","control","trials","phase"}
                 and item["phase"] in ("discovery","stream") and isinstance(item["trials"],list)
                 and item["trials"],"invalid experience manifest")
        p=_project(_local(item["archive"]),item["case"])
        ev.check(not joint.he.overlaps(lab.source(p),lab.source(target))
                 and p["scope"]==target["scope"],"ineligible donor")
        ctrl=_verify(_local(item["control"]),p)
        trials=[]
        for trial in item["trials"]:
            folder=_local(trial)
            row=ph.verify(folder,p,control=ctrl,compact=False)
            request=ph._json(ph._read(folder/"request.json",row["request"]))
            ev.check(request["limit"]==limit,"different evidence deadline")
            trials.append(row)
        if item["phase"]=="discovery":
            ev.check(not seen_challenge,"cannot seed after validation")
            session.seed(p,ctrl,trials)
        else:
            seen_challenge=True
            session.restore(p,ctrl,trials)
    return session


def preflight(archive, split, case, control, *, prior=(), order="default", limit=240,
              budget=480, experience=None):
    ev.check(type(limit) is int and 1 <= limit <= 600 and type(budget) is int and budget >= 0,
             "invalid planning budget")
    project = _project(_local(archive), case)
    split = _local(split)
    lab.eligible(project, split)
    ctrl = _verify(_local(control), project)
    # The source is on the worker. Never resolve it against the local filesystem
    # or let the caller supply a replacement checkout.
    binding = ctrl["binding"]["source"]
    source = Path(binding)
    ev.check(source.anchor == "/" and ".." not in source.parts and str(source) == binding
             and source.name == case, "noncanonical worker source")
    earlier = [_verify(_local(p), project, control=ctrl) for p in prior]
    ids = {r["id"] for r in earlier}
    ev.check(len(ids) == len(earlier), "duplicate prior id")
    # The new limit applies to future purchases only. Earlier measurements
    # already passed their own (at most 600 s) authenticated deadlines.
    session=restore(experience,split,project,limit) if experience is not None else None
    queue = joint.plan(project, ctrl, split=split, order=order, prior=earlier, limit=limit,
                       prior_limit=600, history=session.history if session else None,
                       memory=session.memory if session else None)
    requests = []
    for job in queue["jobs"]:
        if len(requests) >= min(2, budget // limit):
            break
        if any(job["program"] == r["program"] for r in earlier):
            continue
        ev.check(job["action"] not in ids, "prior id collision")
        req = lab.request(project, source.parent, job["action"], job["program"], limit, split=split)
        ev.check(req["source"] == binding, "worker source drift")
        requests.append(req)
    return dict(schema="r2g-joint-plan-30-v1", dry_run=True, promotion_authorized=False,
                case=case, project=project["receipt"], control=ctrl["receipt"],
                prior=[r["receipt"] for r in earlier], incumbent=queue["incumbent"],
                condition=queue["condition"], revision=queue["revision"], requests=requests, reserved_s=len(requests) * limit,
                model_task=proposal.task(lab.baseline(project), ctrl["metrics"]) if requests else None)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("archive", "split", "control", "output"):
        parser.add_argument("--" + key, required=True, type=Path)
    parser.add_argument("--case", required=True)
    parser.add_argument("--prior", action="append", default=[], type=Path,
                        help="Full earlier ECO export, repeat in chronological order")
    parser.add_argument("--experience", type=Path, help="Ordered JSON manifest of full historical exports")
    parser.add_argument("--order", choices=joint.RECOVERY, default="default")
    parser.add_argument("--limit", type=int, default=240, help="Seconds per future job")
    parser.add_argument("--budget", type=int, default=480, help="Seconds for up to two future jobs")
    args = vars(parser.parse_args(argv))
    output = _local(args.pop("output"))
    data = lab._json(preflight(**args))
    with os.fdopen(os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                   "w", encoding="utf-8") as f:
        f.write(data)


if __name__ == "__main__":
    main()
