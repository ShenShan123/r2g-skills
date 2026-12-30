"""Reproduce R32 from compact paired measurements. Never execute a model or EDA."""
from __future__ import annotations

import json
from math import fsum
from pathlib import Path
import re

from . import (harness_evolution as he, harness_lab as lab, harness_physical as ph,
               harness_prompt32 as prompt, harness_source31 as screen,
               harness_stage32 as stages, harness_study31 as prior,
               harness_timing32 as policy, rsi_evidence as ev)
from .harness_study29 import write

PANEL="845ed3548311a50328735ec815aa5351710390a9904d888331317554001d174f"
SCREEN="802e79bfab33a8384028d8adf9fd07ea9d8db0e259c71d0b96098f205c6fccce"
FINISH="14d0883cf162530112d8353bbf426489750e50f7a0d29385dd8fb128eab1a013"
ARCHIVE_ENV="734dbfcc697ea369597b35a98ec362d05505299735fca46a76362ceb4ce53bda"
RESIGN="2b197b8dc21e195903c3dbd88f044b48d4eddf3ff0184adf8cf042a9eb41a44c"
FACTOR="4a38aa7b5865b4d8afa9b0705f2c27298f995133ab1bbb42a13ba63141b7f150"
FACTOR_ARMS={"area_base":("area",False),"speed_base":("speed",False),"area_um":("area",True)}
REAL="4646cdc2861fc7c7d515b4ce3ef30d4aaf8118dbeda947918243a950427ea343"
REAL_REF="4d8cf1274affd1cc07a98e3a83ff7a16093f809ab93652db16b801e7fd3f5c06"
EVIDENCE="e55b3d2e3426d86939e0d7043281f728e623ceefd9b28db0ddbd3f0b60accb1c"


def cohort(root):
    panel=ph._json(ph._read(root/"panel.json",PANEL))
    old,split=prior.cohort(root/"R31")
    reserved=ev.reserved_families(split,include_train=True)
    previous=prior.history.cohort(root/"R31/R30",root/"R31/seed.json")+list(old.values())
    sources=[lab.source(p) for p in previous]
    ev.check(len(panel)==32 and len(previous)==49,"unexpected coverage")
    for i,t in enumerate(panel):
        x=t["item"]
        origin=ev.Origin.from_case(dict(top=t["top"],source_sha256=t["files"]))
        source=dict(case=x["id"],family=ph._sha(x["family"].encode()),origin=origin.as_record())
        ev.check(x["eligible"] and x["signed"] and origin.top and origin.files
                 and not ev.reserved_source(dict(unit=x["family"],top=t["top"],source_sha256=t["files"]),reserved)
                 and not any(he.overlaps(source,s) for s in sources)
                 and bool(policy.context(t)["drc"])==bool(i%2),"overlapping or ineligible development input")
        sources.append(source)
    ev.check(len({x["gds"] for x in panel})==len(panel),"duplicate GDS")
    return panel


def evidence(root):
    early=ph._json(ph._read(root/"early.json"))
    models={p.stem:ph._json(ph._read(p)) for p in (root/"models").glob("*.json")}
    final={str(p.parent.relative_to(root/"full")):ph._json(ph._read(p)) for p in (root/"full").glob("*/*/result.json")}
    return early,models,final


def pairs(panel,receipts):
    ev.check(set(receipts)=={t["item"]["id"]+"/"+a for t in panel for a in ("area","speed")},
             "missing or unexpected purchase")
    table={}
    for t in panel:
        c=t["item"]["id"]
        a,s=[receipts[c+"/"+k] for k in ("area","speed")]
        for r in (a,s):
            ev.check(r["worker"]==SCREEN and r["case"]==c,"different worker or case")
            if r["ok"]:
                ev.check(r["src"]==t["config"] and type(r["cells"]) is int and r["cells"]>0
                         and set(r["files"])=={"1_synth.json","2_1_floorplan.json"}
                         and all(ev.HEX.fullmatch(r[k]) for k in ("config","canonical","sdc","synth_sdc","mapped","log"))
                         and all(ev.HEX.fullmatch(d) for d in r["files"].values()),"wrong synthesis record")
        table[c]=policy.early_pair(a,s)
    return table


def shortlist(panel,table,*,real_after=None):
    picks={}
    for t in panel:
        x=t["item"]
        c=x["id"]
        group="mixed" if x["baseline_metrics"]["drc_violations"] else "timing"
        if real_after is not None and (c in real_after or t["clock"]!="real" or not t["nets"]):
            continue
        if x["synth_cells"]<=600 and table[c]["eligible"]:
            picks.setdefault(group,c)
    return picks


def extra(root):
    refs={p.parent.parent.name:ph._json(ph._read(p)) for p in (root/"reference").glob("*/baseline/result.json")}
    factor={p.parent.name:ph._json(ph._read(p)) for p in (root/"factor").glob("*/*/result.json")}
    return refs,factor,ph._read(root/"payload.sha256").decode()


def real_trials(root):
    return {str(p.parent.relative_to(root/"real")):ph._json(ph._read(p))
            for p in (root/"real").glob("*/*/result.json")}


def reference(root,t,data,archive):
    c=t["item"]["id"]
    folder=root/"reference"/c/"baseline"
    keys=data["artifacts"]
    ev.check(data["case"]==c and data["id"]=="baseline" and data["top"]==t["top"]
             and data["worker"]==(REAL_REF if c in ("C01092","C01307") else RESIGN)
             and data["kit"]==ph.TOOLS["kit"] and 0<data["signoff_s"]<=120
             and keys["config.mk"]==t["config"] and keys["6_final.gds"]==t["gds"]
             and ev.HEX.fullmatch(keys["6_final.odb"]),"wrong baseline recheck")
    sign=ph._json(ph._read(folder/"proof/signoff.json",keys["proof/signoff.json"]))
    ph._signoff(sign,dict(environment=screen.ENV,case=c),data,t["gds"])
    ev.check(all(sign[k]==archive[k] for k in ("drc_violations","drc_results","lvs","deck_drc_sha256","deck_lvs_sha256"))
             and ph._json(ph._read(folder/"signoff.log",keys["signoff.log"]))==
             {k:sign[k] for k in ("top","drc","drc_results","lvs","wall_s")},"changed reference verdict")
    return sign


def full(root,panel,table,receipts,final,*,factor=False,real=False):
    main=shortlist(panel,table)
    additional=shortlist(panel,table,real_after=set(main.values()))
    expected=additional if real else main
    ev.check(not (real and factor),"overlapping trial subsets")
    refs,extra_trials,manifest=extra(root)
    lookup={k:h for h,k in (line.split() for line in manifest.splitlines())}
    ev.check(set(refs)==set(main.values())|set(additional.values()),"missing recheck")
    jobs=[("real" if real else "full",c,"speed","speed",group=="mixed",group) for group,c in expected.items()]
    ev.check(set(final)=={c+"/speed" for c in expected.values()},"missing or extra confirmation")
    if factor:
        ev.check(expected["mixed"]=="C02182" and set(extra_trials)==set(FACTOR_ARMS),"unknown secondary trial")
        jobs=[("factor",expected["mixed"],name,arm,um,"mixed") for name,(arm,um) in FACTOR_ARMS.items()]
    results={}
    for subset,c,name,arm,um,group in jobs:
        key=c+"/"+name
        target=name if factor else c
        t=next(t for t in panel if t["item"]["id"]==c)
        folder=root/subset/key
        data=extra_trials[name] if factor else final[key]
        pair=receipts[c+"/"+arm]
        ev.check(data["worker"]=={"full":FINISH,"factor":FACTOR,"real":REAL}[subset] and data["case"]==c
                 and ((data["arm"],data["um"])==(arm,um) if factor else data["group"]==group)
                 and data["top"]==t["top"] and data["id"]==name and type(data["ok"]) is bool
                 and ev.number(data["seconds"]) and data["seconds"]>0,"bad confirmation")
        if not data["ok"]:
            results[target]=dict(ok=False,seconds=data["seconds"],error=data["error"],accepted=False)
            continue
        parent=ph._sha((json.dumps(pair,sort_keys=True,indent=2)+"\n").encode())
        ev.check(parent==data["parent"]==lookup["early/"+c+"/"+arm+"/receipt.json"]
                 and all(data["artifacts"][k]==lookup[subset+"/"+key+"/"+k] for k in ("6_final.v","6_final.gds")),
                 "different on-site proof or early trial")
        ev.check(all(pair[k]==data[k] for k in ("canonical","mapped","sdc","synth_sdc"))
                 and data["binary"]==ph.TOOLS["binary"] and data["kit"]==ph.TOOLS["kit"]
                 and data["flow_s"]>0 and data["signoff_s"]>0
                 and data["flow_s"]+data["signoff_s"]<=data["seconds"],"different synthesis or tools")
        cfg=ph._read(folder/"config.mk",data["config"])
        if um:
            prefix,sep,suffix=cfg.rpartition(b"override export TECH_LEF = ")
            ev.check(sep and re.fullmatch(rb"/tmp/yangao-rsi32\.[a-zA-Z0-9]+/kit/asap7_tech_um_skip\.lef\n",suffix)
                     and ph._sha(prefix)==pair["config"],"missing metal intervention")
        else:
            ev.check(ph._sha(cfg)==pair["config"],"extra configuration change")
        hashes=data["artifacts"]
        keys={"original/6_final.sdc","original/sta.json","original/signoff.json","sta.json","6_final.sdc",
              "flow.log","signoff.log","proof/signoff.json","6_final.gds","6_final.v"}
        ev.check(set(hashes)==keys and all(ev.HEX.fullmatch(x) for x in hashes.values()),"incomplete archive")
        files={k:ph._read(folder/k,hashes[k]) for k in keys-{"6_final.gds","6_final.v"}}
        log=files["flow.log"].decode(errors="replace")
        ev.check(set(re.findall(r"Using ABC (area|speed) script\.",log))=={arm}
                 and re.findall(r"^abc -script \S+/abc_(\w+)\.script ",log,re.M)==[arm]
                 and re.search(r"^read_liberty ",log,re.M) and not re.search(r"^read_liberty (?!.*_RVT_FF_)",log,re.M),"wrong mapping or corner")
        ev.check(hashes["original/sta.json"]==t["stages"]["finish"]["sha"]
                 and hashes["original/signoff.json"]==t["signoff"]
                 and files["original/6_final.sdc"]==files["6_final.sdc"],
                 "clock, source or report drift")
        original=ph._json(files["original/signoff.json"])
        ph._signoff(original,dict(environment=ARCHIVE_ENV,case="runs"),dict(top=t["top"],
            id=Path(t["item"]["run"]).name,signoff_s=original["wall_s"]),t["gds"])
        original=reference(root,t,refs[c],original)
        sign=ph._json(files["proof/signoff.json"])
        ph._signoff(sign,dict(environment=screen.ENV,case=c),data,hashes["6_final.gds"])
        ev.check(ph._json(files["signoff.log"])=={k:sign[k] for k in ("top","drc","drc_results","lvs","wall_s")},
                 "changed signoff summary")
        before=ph._json(files["original/sta.json"],sta=True)
        baseline=dict(ppa={k:before["finish__design__"+k+"__area"] for k in ("core","die")})
        base=ph._metrics(before,original,{"6_final.gds":t["gds"],"proof/signoff.json":refs[c]["artifacts"]["proof/signoff.json"]},baseline)
        end=ph._metrics(ph._json(files["sta.json"],sta=True),sign,hashes,baseline)
        ev.check(all(base[k]==t["item"]["baseline_metrics"][k] for k in
                     ("setup_tns","setup_wns","drc_violations","drc_rules")),"wrong baseline")
        decision=policy.retain(base,base,measured=end,seconds=data["seconds"])
        results[target]=dict(ok=True,group=group,original=base,candidate=end,decision=decision,
                        seconds=data["seconds"],accepted=decision["accepted"],
                        selected=end if decision["accepted"] else base)
    return results


def models(panel,table,receipts,records):
    indexes=[i for i in range(len(panel)) if i%4<2]
    held=[i for i in range(len(panel)) if i%4>=2]
    feedback={i:table[panel[i]["item"]["id"]]["eligible"] for i in indexes}
    ev.check(records["feedback"]=={str(k):v for k,v in feedback.items()},"different feedback")
    train=[(panel[i],table[panel[i]["item"]["id"]]) for i in indexes]
    rule=policy.fit(train)
    test=[panel[i] for i in held]
    training=fsum(receipts[t["item"]["id"]+"/speed"]["seconds"] for t,e in train)
    def score(choices,cost=0.,charge=False):
        return policy.challenge(test,receipts,choices,inference_s=cost,training_s=training if charge else 0.)
    arms=dict(all=score([True]*len(test)),none=score([False]*len(test)),
              learned_rule=score([not policy.skip(t,rule) for t in test],charge=True))
    engines=("codex","deepseek")
    modes=("fixed","blind","learned")
    retired={"codex-fixed-original","deepseek-fixed-reject1","deepseek-fixed-reject2"}
    ev.check(set(records)=={"feedback"}|retired|{n+"-"+k for n in engines for k in modes}
             and all(ev.number(v["seconds"]) and v["seconds"]>0 for k,v in records.items() if k!="feedback")
             and all(records[k]["input"]==ph._sha(prompt.prompt(panel).encode()) for k in retired),
             "missing or changed model billing")
    for engine in engines:
        for mode in modes:
            r=records[engine+"-"+mode]
            text=prompt.keyed(test if mode=="blind" else panel,feedback if mode=="learned" else None)
            ev.check(r["engine"]==engine and r["stage"]==mode and r["input"]==ph._sha(text.encode())
                     and r["ok"] is True and ev.number(r["seconds"]) and r["seconds"]>0
                     and re.fullmatch("[KS]{"+str(32 if mode=="fixed" else 16)+"}",r["choices"]),
                     "unverified choices")
            letters=r["choices"]
            if mode=="fixed":
                letters=[letters[i] for i in held]
            arms[engine+"_"+mode]=score([x=="S" for x in letters],r["seconds"],charge=mode=="learned")
    fees=fsum(v["seconds"] for k,v in records.items() if k!="feedback")
    return dict(rule=rule,arms=arms,model_total_s=fees,retired_s=fsum(records[k]["seconds"] for k in sorted(retired)),discovery_speed_s=training,
                development_only=True,promotion_authorized=False,
                net_if_charged={k:a["net_saved_vs_all_s"]-training for k,a in arms.items() if "learned" in k})


def account(root):
    # These are recorded site timestamps after the mutex was acquired. Whole-job
    # elapsed time also included the previous full run and must not be added.
    from datetime import datetime
    times=ph._read(root/"graph/timestamps.txt").decode().splitlines()
    rows={r.split()[0]:r.split() for r in times}
    def stamp(key,idx):
        return datetime.fromisoformat(" ".join(rows["research-1/"+key][idx:idx+3]))
    start=stamp("graph.log",3)
    end=stamp("verifier.log",6)
    span=(end-start).total_seconds()
    elapsed=float(ph._read(root/"graph/elapsed.log").decode().splitlines()[-1].split()[1])
    ev.check(0<span<=elapsed,"invalid extraction times")
    return dict(log_interval_estimate_s=span,elapsed_including_queue_s=elapsed)


def sealed(root):
    bundle=(evidence(root),extra(root),account(root),real_trials(root))
    ev.check(ev.digest(bundle)==EVIDENCE,"incomplete or changed development measurements")
    return bundle


def routes(panel,early,table):
    choices={}
    for t in panel:
        c=t["item"]["id"]
        budget=policy.LIMIT+2*policy.EARLY
        screen={k:early[c+"/"+k] for k in ("area","speed")}
        first=policy.propose(t,budget=budget)
        after=policy.propose(t,budget=budget-table[c]["seconds"],screen=screen)
        choices[c]=dict(before=first,after=after,kind="mixed" if policy.context(t)["drc"] else "timing",
                        cells=t["item"]["synth_cells"],clock=t["clock"],clock_nets=t["nets"],
                        rules=t["item"]["baseline_metrics"]["drc_rules"])
    return choices


def study(root,dest):
    """Derive all trial decisions, keeping historical costs and replays separate."""
    from . import harness_learning32 as learner, harness_intake32 as intake
    root,dest=Path(root),Path(dest)
    ev.check(not dest.exists() and not dest.is_symlink(),"output must be new")
    panel=cohort(root)
    (early,records,final),(refs,secondary,_),graph_cost,additional=sealed(root)
    table=pairs(panel,early)
    model=models(panel,table,early,records)
    plans=routes(panel,early,table)
    checked=full(root,panel,table,early,final)
    factors=full(root,panel,table,early,final,factor=True)
    real=full(root,panel,table,early,additional,real=True)
    trial=checked["C02182"]
    if trial["ok"]:
        base=trial["original"]
        # Compare the proposed compound against a metal-only incumbent.
        # Neither the raw repeat nor the timing-only diagnostic trains this rule.
        um=factors["area_um"]
        comparison=policy.select(base,base,[
            ("area_um",um.get("candidate"),um["seconds"]),
            ("speed_um",trial["candidate"],trial["seconds"])])
    else:
        comparison=None
    pilot=stages.study(root)
    history=learner.study(root/"R31")
    bridge=intake.study(root)
    graph=intake.external_graph(root)
    seconds=dict(pilot=pilot["seconds"],early=fsum(v["seconds"] for v in early.values()),
                 full=fsum(v["seconds"] for v in final.values()),
                 real_clock=fsum(v["seconds"] for v in additional.values()),
                 reference=fsum(v["signoff_s"] for v in refs.values()),
                 supplemental=fsum(v["seconds"] for v in secondary.values()))
    cost=dict(eda_s=fsum(seconds.values()),parts=seconds,model_s=model["model_total_s"],
              graph=graph_cost,historical_replay_charged=False)
    summary=dict(schema="r2g-readiness-32-v1",development_only=True,promotion_authorized=False,
                 ready_for_formal=False,cost=cost,designs=len(table),early_trials=len(early),
                 early_positive=sum((v["delta_tns_ps"] or 0)>0 for v in table.values()),
                 eligible=[c for c,v in table.items() if v["eligible"]],
                 real_clock_followup=dict(checked=list(real),better=[c for c,v in real.items() if v["accepted"]],
                                          closed=[c for c,v in real.items() if v["accepted"] and v["decision"]["closed"]]),
                 confirmations=list(checked),better=[c for c,v in checked.items() if v["accepted"]],
                 closed=[c for c,v in checked.items() if v["accepted"] and v["decision"]["closed"]],
                 blockers=["small_designs","sparse_full_confirmation","no_independent_policy_gain",
                           "external_graph_gate","no_new_end_to_end_acquisition"])
    dest.mkdir(mode=0o700)
    for name,value in (("timing",table),("routes",plans),("confirmations",checked),
                       ("real-clock",real),("supplemental",dict(trials=factors,comparison=comparison)),("pilots",pilot),
                       ("models",model),("history",history),("intake",bridge),("graph",graph),
                       ("summary",summary)):
        write(dest,name,value)
    return summary


def _run(args):
    print(lab._json(study(args.study,args.output)))
    return 0


def _plan(args):
    row=ph._json(ph._read(args.baseline))
    screen=ph._json(ph._read(args.screen)) if args.screen else None
    ev.check(isinstance(row,dict) and isinstance(row.get("item"),dict)
             and isinstance(row["item"].get("baseline_metrics"),dict)
             and isinstance(row["item"]["baseline_metrics"].get("drc_rules"),dict)
             and isinstance(row.get("stages"),dict),"bad baseline record")
    decision=policy.propose(row,budget=args.seconds,attempted=args.attempted,
                            light_ready=args.light_ready,protected=args.protected,screen=screen)
    print(lab._json(decision))
    return 0


def add_cli(cmds,run):
    p=cmds.add_parser("readiness",help="核验时序升级、配方协作、经验收益和数据集准入")
    p.add_argument("--study",type=Path,required=True)
    p.add_argument("--output",type=Path,required=True)
    p.set_defaults(fn=run,operation=_run)
    plan=cmds.add_parser("timing-plan",help="根据一份开发基线与剩余秒数给出下一步建议，不执行物理任务")
    plan.add_argument("--baseline",type=Path,required=True)
    plan.add_argument("--seconds",type=float,required=True)
    plan.add_argument("--screen",type=Path,help="同源 area 和 speed 早期回执")
    plan.add_argument("--attempted",action="append",choices=tuple(policy.RECIPES),default=[])
    plan.add_argument("--light-ready",action="store_true",help="已有可用的轻量修复起点")
    plan.add_argument("--protected",action="store_true",help="目前的结果需要保留，停止试探")
    plan.set_defaults(fn=run,operation=_plan)
