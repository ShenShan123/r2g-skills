"""Optional R53.5 ideal-wire power preflight for a proposed remapping.

Run only if the previous chooser selected a netlist change. The whole
diagnostic is charged, even measurements for alternatives. No probe may
authorize delivery or change the acceptance threshold for final PPA.
"""
from . import harness_experience53 as xp
from .rsi_evidence import check

FIELDS = ("power", "leakage")


def risk(q, sample, remap, cutoff):
    action=remap["action"].removeprefix("map")
    check(action in xp.MAPPING and remap["action"]=="map"+action, "mapping required")
    preview=xp.preview(q,remap,cutoff)
    stages=xp.settled(q,sample,cutoff)
    values=sample["estimates"]
    check(sample["action"]=="watts" and sample["status"]=="estimated" and
          sample["begin"]>=remap["end"] and sample["origins"][action]==preview["ref"]
          and stages==["parent",*sorted(sample["origins"])] and set(stages)==set(values),
          "unrelated power record")
    for key in ("parent",action):
        v=values[key]
        x=v["values"]
        check(v["inputs"]==remap["maps"]["parent" if key=="parent" else "trial"]["inputs"]
              and set(x)=={"power","leakage","internal","switching"}
              and all(xp.ev.number(n) and n>=0 for n in x.values())
              and x["leakage"]>0 and x["power"]>0 and
              abs(x["internal"]+x["switching"]+x["leakage"]-x["power"])<=x["power"]*.005,
              "mismatched power vector")
    ratios={k:values[action]["values"][k]/values["parent"]["values"][k] for k in FIELDS}
    return xp.seal(dict(tag=q["tag"],mapping=remap["proof"],measurement=sample["proof"],
                  action=action,ratio=ratios,warning=any(v>1.05 for v in ratios.values()),
                  cpu=sample["cpu"],wall=sample["wall"]))


def redirect(q, choice, sample, remap, cutoff):
    """Return one prospective trial only. Use the physical anchor as a fallback."""
    xp.audit.sealed(choice)
    warning=risk(q,sample,remap,cutoff)
    check(choice["version"]==xp.VERSION and choice["side"] in ("local","experience")
          and choice["context"]==xp.context(q) and choice["action"]==warning["action"]
          and xp.preview(q,remap,choice["cutoff"])["proof"] in choice["previews"],
          "unrelated proposal")
    remaining=max(0,int(choice["remaining"]-warning["wall"]))
    action="anchor" if warning["warning"] else choice["action"]
    return xp.seal(dict(parent=choice["proof"],warning=warning,action=action if remaining else None,
                        remaining=remaining,preview_cpu=choice["preview_cpu"]+warning["cpu"]))
