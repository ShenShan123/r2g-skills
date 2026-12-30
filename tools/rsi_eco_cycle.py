#!/usr/bin/env python3
"""R2G development laboratory for signed ASAP7 cases. Dry run unless --execute.

Run on the pinned development host, not against a service. The operator supplies
trusted archives and local paths. An optional provider supplies JSON only.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

sys.path[:0] = [str(Path(__file__).resolve().parents[1]/"agent"),str(Path(__file__).resolve().parents[1])]
from r2g_agent import (harness_architecture as ha, harness_evolution as he,
                       harness_forge as forge, harness_lab as lab, harness_physical as ph,
                       harness_promotion as hp, rsi_evidence as ev, rsi_runs)


def write(path,data):
    with path.open("x") as f:
        f.write(lab._json(data))


def run_site(root, spec):
    path = root/(spec["case"]+"-"+spec["id"]+".json")
    write(path,spec)
    result = subprocess.run([sys.executable,"-EBs",str(root/"rsi_eco_worker.py"),str(path)],
                            cwd=root,env={"PATH":"/usr/bin:/bin","LANG":"C.UTF-8"},
                            stdin=subprocess.DEVNULL,check=False)
    dest = root/spec["case"]/spec["id"]
    ev.check((dest/"result.json").is_file() and
             (result.returncode == 0) == json.loads((dest/"result.json").read_bytes())["ok"],
             "missing worker receipt, further spending stopped")
    return dest


def select(policy, first, later, split):
    """Disjoint challenges chosen from predeclared source identities, not their ECO scores."""
    ev.check(first and len({p["case"] for p in first+later}) == len(first+later),
             "duplicate or missing discovery sources")
    prior = list(policy["sources"])
    for p in first+later:
        lab.eligible(p,split)
        src = lab.source(p)
        if p in later:
            ev.check(not any(he.overlaps(src,r) for r in prior),"related challenge")
        prior.append(src)
    return ha.order(policy,first), ha.order(policy,later)


class Cycle:
    """Sequential admission ensures an in-flight job cannot borrow another job's budget."""
    def __init__(self, root, policy, split, *, seconds, limit, executor=run_site,
                 adapter=None, clock=time.monotonic, probe=None):
        ev.check(type(seconds) is type(limit) is int and seconds >= 0 and 1 <= limit <= 600,
                 "bad cycle budget")
        self.root, self.policy, self.split = Path(root),policy,split
        self.limit, self.seconds, self.executor = limit,seconds,executor
        self.adapter, self.clock, self.probe = adapter,clock,probe
        self.start, self.paid, self.calls, self.tokens = clock(),0,0,0
        self.overlay = self.root/"memory"
        self.events = []
        self.support = [{k:r[k] for k in ("case","family","origin")} for r in policy["sources"]]

    def log(self,kind,**fields):
        row = dict(kind=kind, paid=self.paid, remaining=self.left(), **fields)
        self.events.append(row)
        with (self.root/"journal.jsonl").open("a") as f:
            print(json.dumps(row,sort_keys=True,allow_nan=False),file=f,flush=True)
            os.fsync(f.fileno())

    def left(self):
        return max(0,int(self.seconds-max(self.paid,self.clock()-self.start)))

    def purchase(self,p,source,arm,program=None,control=None):
        if self.left() < self.limit:
            self.log("budget",case=p["case"],arm=arm)
            return None
        req = lab.request(p,source,arm,program,self.limit,split=self.split)
        self.log("reserve",request=req)
        try:
            path = self.executor(self.root,req)
            row = ph.verify(path,p,control=control)
            ev.check(json.loads((path/"request.json").read_bytes())==req, "worker changed request")
        except Exception:
            self.paid += self.limit
            self.log("unverified",case=p["case"],arm=arm,charge="full reservation")
            raise
        self.paid += row["seconds"]
        self.log("receipt",receipt=row)
        return row

    def propose(self,item,case):
        task = item["task"]
        if not task:
            return None
        if self.adapter and item["gate"]["mode"] == "deep" and self.tokens <= 4096 and self.calls < 2:
            self.calls += 1
            try:
                answer = self.adapter(json.loads(lab._json(task)))
                program = forge.accept(task,answer)
            except (KeyError, ValueError, TypeError, OSError, RuntimeError):
                self.tokens += 4096
                self.log("rejected_response",case=case,reserved_tokens=4096)
            else:
                self.tokens += answer["tokens"]
                self.log("answer",case=case,answer=answer)
                return program
        return item["automatic"]

    def run(self,discovery,challenge,help_text):
        """Each panel contains (trusted project, trusted source root) pairs."""
        first, later = select(self.policy,[p for p,_ in discovery],[p for p,_ in challenge],self.split)
        lookup = {p["case"]:(p,src) for p,src in discovery+challenge}
        self.log("schedule",discovery=first,challenge=later,policy=self.policy["revision"])
        frozen = None
        for i, case in enumerate(first+later):
            p,src = lookup[case]
            testing = case in later
            if testing and not frozen:
                break
            if not testing:
                if frozen:
                    continue
                if lab.source(p) not in self.support:
                    self.support.append(lab.source(p))
            if self.left() < 2*self.limit:
                self.log("budget",case=case)
                break
            ct = self.purchase(p,src,"control")
            if not ct or not ct["ok"]:
                continue
            if hp._risk(lab.baseline(p), ct["metrics"]):
                self.log("unsafe_control",case=case)
                continue
            prior, probes = [], []
            cap = 1
            for j in range(6):
                if j >= cap or self.left() < self.limit:
                    break
                item = lab.prepare(self.policy,p,ct,help_text,budget=self.left(),limit=self.limit,
                                   remaining=len(lookup)-i,previous=prior)
                self.log("decision",case=case,item=item)
                if not item["task"]:
                    break
                if j == 0 and not testing:
                    cap = item["gate"]["attempts"]
                program = frozen if testing else self.propose(item,case)
                if not program:
                    break
                if not testing and any(r["program"]==program for r in hp.load(
                        self.overlay,split=self.split)["recipes"]):
                    self.log("duplicate",case=case,program=program)
                    prior.append(dict(program=program,reason="duplicate"))
                    continue
                arm = "eco"+str(j+1)
                forge.materialize(self.root/"programs"/case/arm,program,item["task"],
                                  "frozen" if testing else "proposal")
                probe = None
                if self.probe and not testing and self.left() >= self.limit+45:
                    probe, hint = self.probe(self.root,lab.request(p,src,arm,program,self.limit,
                                                    split=self.split),probes)
                    self.paid += 0 if probe.get("cached") else probe["seconds"]
                    self.log("probe",case=case,probe=probe,hint=hint)
                    if hint == "duplicate":
                        prior.append(dict(program=program,reason=hint))
                        continue
                candidate = self.purchase(p,src,arm,program,ct)
                if candidate is None:
                    break
                if probe and probe["ok"] and candidate["ok"]:
                    probes.append(probe)
                record = lab.observation(p,ct,candidate,phase="challenge" if testing else "discovery",
                                         development=self.support)
                event, = hp.append(self.overlay,[record],split=self.split)["added"]
                diagnosis = lab.analyze(record)
                self.log("feedback",event=event,diagnosis=diagnosis)
                prior.append(dict(event,**diagnosis))
                if event["decision"] == "discover":
                    frozen = program
                    break
                if testing and event["status"] == "blocked":
                    frozen = None
                    break
        summary = dict(paid=self.paid, calls=self.calls,tokens=self.tokens,
                       memory=hp.load(self.overlay,split=self.split), promotion_authorized=False)
        write(self.root/"cycle.json",summary)
        return summary


def main(a):
    os.umask(0o077)
    policy = lab.architecture(a.workspace,a.history,a.split)
    def panel(path,source,cases):
        items = {p["case"]:p for p in rsi_runs.load_runs(path)}
        return [(items[c],source) for c in cases]
    first = panel(a.runs,a.source,a.cases)
    later = panel(a.challenge,a.challenge_source,a.targets) if a.targets else []
    schedule = select(policy,[p for p,_ in first],[p for p,_ in later],a.split)
    if not a.execute:
        print(lab._json(dict(schedule=schedule,execute=False,budget=a.seconds)))
        return
    forge.docs(a.docs.read_text())
    worker = Path(__file__).with_name("rsi_eco_worker.py")
    ev.check(worker.is_file(), "physical execution requires the private site worker")
    ev.check(ph._sha(worker.read_bytes()) == ph.TOOLS["worker"],"unrecognized worker")
    root = a.output.resolve()
    root.mkdir(mode=0o700,parents=True)
    shutil.copyfile(worker,root/worker.name)
    shutil.copyfile(forge.__file__,root/"harness_forge.py")
    lab.policy_snapshot(root/"policies",policy)
    # Only the historical first-slot prefix is visible here. Its strategy is
    # scoped to the original UM+LVT arm and never used as the RVT measurement.
    write(root/"prefixes.json",lab.dispatch(policy,[p for p,_ in first+later],a.split))
    replies = {}
    if a.responses:
        for row in json.loads(a.responses.read_bytes())["answers"]:
            ev.check(row["request"] not in replies,"duplicate adapter reply")
            replies[row["request"]] = row
    adapter = (lambda task:replies[task["request"]]) if replies else None
    probe = None
    if a.probe:
        import rsi_eco_probe as pre
        from r2g_agent.harness_scheduler28 import probe_skip
        def probe(root,spec,previous):
            result = pre.probe(root,spec,limit=45)
            return result,("duplicate" if probe_skip(result,previous,enabled=True) else "continue")
    cycle = Cycle(root,policy,a.split,seconds=a.seconds,limit=a.limit,adapter=adapter,probe=probe)
    print(lab._json(cycle.run(first,later,a.docs.read_text())))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for key in ("workspace","runs","split","docs","source","output"):
        p.add_argument("--"+key,type=Path,required=True)
    p.add_argument("--history",action="append",default=[],type=Path)
    p.add_argument("--cases",nargs="+",required=True)
    p.add_argument("--targets",nargs="+",default=[])
    p.add_argument("--challenge",type=Path)
    p.add_argument("--challenge-source",type=Path)
    p.add_argument("--responses",type=Path)
    p.add_argument("--seconds",type=int,required=True)
    p.add_argument("--limit",type=int,default=240)
    p.add_argument("--execute",action="store_true")
    p.add_argument("--probe",action="store_true")
    opts = p.parse_args()
    if opts.targets and not (opts.challenge and opts.challenge_source):
        p.error("challenge archive and source required")
    main(opts)
