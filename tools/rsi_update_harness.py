"""One local, append-only learning cycle after a verified R2G development batch.

No EDA, shell-generated code, network, or production writes. A cycle keeps its
own view of accepted history. A later cycle consumes its workspace and only
requests predictions missing from the previous model's cache.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import tempfile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"agent"))
from r2g_agent import harness_coach as hc, harness_evolution as he, harness_models as hm
from r2g_agent import harness_workspace as ws, rsi_evidence as ev, rsi_runs


def _slice(req, scores):
    return dict(schema=hc.VERSION,request=ev.digest(req),model=scores["model"],
                answers={k:scores["answers"][k] for k in req["prompts"]})


def update(workspace, runs, split, output, execute):
    """execute(request, out_dir) saves the responses and returns an hc answer file."""
    output=Path(output)
    ev.check(not output.exists() and not output.is_symlink(),"existing cycle")
    old,revision=ws.load(workspace,audit=True)
    reserved=ev.reserved_families(split,include_train=True)
    original=hc.requests(old,revision,reserved)
    panel=rsi_runs.load_runs(runs)
    excluded={p["case"]:p["aliases"]+p["abnormal"] for p in panel if p["aliases"] or p["abnormal"]}
    fresh=[p for p in panel if p["case"] not in excluded]
    hm._independent_panel(old,fresh,split)
    new=[]
    for p in fresh:
        row=he.episode(p,review_probe=True)
        if row is None:
            excluded[p["case"]]=["no_first"]
        else:
            new.append(row)
    ev.check(new,"no new verified episodes")
    output.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        root=Path(temp)/"cycle"
        path=root/"workspace"
        ws.append(path,old.rows,split=split)
        changes=ws.append(path,new,split=split)
        newobj,current=ws.load(path,audit=True)
        ev.check(changes["previous"]==revision and changes["current"]==current,"non-continuous history")
        request=hc.requests(newobj,current,reserved)
        ev.check(original["prompts"].items()<=request["prompts"].items(),"earlier questions changed")
        scores=execute(request,root/"model")
        hc.read_answers(request,scores)
        prior=hc.adapt(old,revision,reserved,_slice(original,scores))
        files=hc.bundle(newobj,current,reserved,scores)
        after=json.loads(files["history.json"])
        n=len(prior["edits"])
        ev.check(after["edits"][:n]==prior["edits"],"future data changed an earlier decision")
        hc.publish(root/"profile",files)
        checked=hc.load_profile(root/"profile",newobj,current,reserved,scores["model"])
        (root/"diagnosis-status.json").write_text(ws._json(checked["health"]),encoding="utf-8")
        report=dict(previous=revision,current=current,added=[r["case"] for r in new],excluded=excluded,
                    model=scores["model"],old_prompts=len(original["prompts"]),
                    new_prompts=len(request["prompts"])-len(original["prompts"]),
                    before=prior["policies"],after=after["policies"],changes=after["edits"][n:],
                    physical_updates=changes["added"],profile=ev.digest(files),promotion_authorized=False)
        (root/"cycle.json").write_text(ws._json(report),encoding="utf-8")
        root.rename(output)
    return report


def main():
    from rsi_local_diagnosis import run
    p=argparse.ArgumentParser(description=__doc__)
    for arg in ("workspace","runs","split","output","weights","reuse"):
        p.add_argument("--"+arg,type=Path,required=arg!="reuse")
    p.add_argument("--model",required=True)
    p.add_argument("--device",choices=("cuda","cpu"),default="cpu")
    p.add_argument("--batch",type=int,default=4)
    p.add_argument("--limit",type=int,default=1024)
    args=p.parse_args()
    def execute(request,folder):
        path=folder.parent/"curriculum.json"
        path.write_text(ws._json(request),encoding="utf-8")
        config=argparse.Namespace(**vars(args))
        config.request,config.output=path,folder
        run(config)
        return json.loads((folder/"results.json").read_bytes())
    report=update(args.workspace,args.runs,args.split,args.output,execute)
    print(ws._json({k:report[k] for k in ("previous","current","added","new_prompts","profile")}),end="")


if __name__=="__main__":
    main()
