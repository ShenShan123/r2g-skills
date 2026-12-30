"""Single development intervention queue on the pinned site. No service writes."""
import argparse
import json
import os
from pathlib import Path
import sys

sys.path[:0]=[str(Path(__file__).resolve().parents[1]/"agent"),str(Path(__file__).resolve().parents[1])]
from r2g_agent import harness_ablation as ab, harness_lab as lab, harness_physical as ph, rsi_runs, rsi_evidence as ev
from tools import rsi_eco_cycle as cycle


def run(args):
    os.umask(0o077)
    root=args.site.resolve()
    src=args.inputs
    inputs = {}
    def read(name):
        inputs[name] = json.loads((src/(name+".json")).read_bytes())
        return inputs[name]
    p=read("panel")
    projects={r["case"]:r for r in rsi_runs.load_runs(args.archive)}
    ct={c:ph.verify(root/c/"control",projects[c]) for c in p["targets"]}
    ev.check(ct==read("controls"),"control drift")
    split=args.archive/"inputs/split.json"
    for req in p["requests"]:
        c=req["case"]
        expected=lab.request(projects[c],Path(ct[c]["binding"]["source"]).parent,req["id"],
                             req["program"],p["limit"],split=split)
        ev.check(req==expected and req["id"].isalnum() and req["id"].isascii(),
                 "unexpected job parameters")
        ev.check(not (root/c/req["id"]).exists(),"use a fresh site to avoid overwriting attempts")
    budget=args.seconds
    curr=ans=flags=None
    if args.arm=="single":
        ev.check(not args.stop_on_gain and not args.balanced and not args.fit_tail,
                 "single is the fixed rule reference")
        _,info=ab.default_jobs(p,projects,ct)
    else:
        inputs["help"]=(args.archive.parent/"docs.txt").read_text()
        curr=ab.curriculum(p,projects,ct,read("teaching"),split=split,
                           help_text=inputs["help"],balanced=args.balanced)
        matrices, replies = [read("input")], [read("answers")]
        if (src/"increment.json").exists():
            matrices.append(read("increment"))
            replies.append(read("additional"))
        if args.balanced and not curr[2]["prompts"].keys() <= set().union(
                *(m["prompts"].keys() for m in matrices)):
            matrices.append(read("balanced"))
            replies.append(read("balanced-answers"))
        ans=ab.validated_bank(matrices,replies,p["model"],read("model"))
        ev.check(curr[2]["prompts"].keys()<=ans.keys(),"missing model choices")
        flags=next(a for a in ab.ARMS if a.code==args.arm)
        _,info=ab.dispatch_jobs(projects,ct,curr[3],curr[1],curr[0],ans,flags)
    # Inference keys alone cannot cover votes that only affect post-model ordering.
    # Pin the operator-reviewed dry run, including unselected history and budget.
    pin=ev.digest(dict(inputs=inputs,arm=args.arm,budget=budget,split=ph._sha(split.read_bytes()),
                       balanced=args.balanced,fit_tail=args.fit_tail,stop=args.stop_on_gain,
                       projects={k:projects[k]["receipt"] for k in ct},plan=info))
    print("plan digest",pin,flush=True)
    print(lab._json(info),flush=True)
    if not args.execute:
        return
    ev.check(args.pinned==pin,"input drift or missing --pinned digest from reviewed dry run")
    ev.check(0<budget<=max(p["budgets"]) and not args.output.exists() and
             ph._sha((root/"rsi_eco_worker.py").read_bytes())==ph.TOOLS["worker"] and
             ph._sha((root/"harness_forge.py").read_bytes())==ph._sha(Path(ab.forge.__file__).read_bytes()),
             "untrusted site or output")
    def buy(q,pr,ctrl):
        print("reserve",q["case"],q["id"],q["limit"],flush=True)
        path=cycle.run_site(root,q)
        ev.check(json.loads((path/"request.json").read_bytes())==q, "worker request drift")
        outcome=ph.verify(path,pr,control=ctrl)
        print("paid",outcome["receipt"],outcome["seconds"],flush=True)
        return outcome
    result=ab.run_online(p,projects,ct,curr,ans,flags,budget=budget,execute=buy,
                         fit_tail=args.fit_tail, stop_on_gain=args.stop_on_gain)
    cycle.write(args.output,result)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    for key in ("site","archive","inputs","output"):
        p.add_argument("--"+key,type=Path,required=True)
    p.add_argument("--seconds",type=int,required=True)
    p.add_argument("--arm",choices=["single"]+[a.code for a in ab.ARMS],required=True)
    p.add_argument("--pinned",help="reviewed plan digest, required for an actual purchase")
    p.add_argument("--balanced",action="store_true",help="reserve space for a verified improvement")
    p.add_argument("--execute",action="store_true")
    p.add_argument("--stop-on-gain",action="store_true",help="end exploration once a case safely improves")
    p.add_argument("--fit-tail",action="store_true",help="reduce a late job timeout to fit its paid window")
    run(p.parse_args())
