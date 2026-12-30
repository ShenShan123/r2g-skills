"""Authenticated screen baseline for a first metal-only repair.

A menu is a staged config, not a measured UM+LVT sibling. There are no
purchased slots until the site returns from the actual RVT job. Like R30,
file hashes require a trusted operator-supplied measurement index.
"""
from __future__ import annotations

from pathlib import Path
import re
from . import harness_physical as ph, rsi_evidence as ev, harness_promotion as hp

SCHEMA="signed-screen31"
BUILD="2026-12-25.v3.4-cost9"
ENV="338e0452f1a12a12740afdab6b897455792dc271875cbd0fadd986152c2646be"


def staged_hash(project):
    ev.check(project["source_protocol"]==SCHEMA and not project["slots"] and
             project["receipt"]==ev.digest({k:v for k,v in project.items() if k!="receipt"}) and
             project["environment"]==ENV and project["build"]==BUILD
             and ev.HEX.fullmatch(project["staged_config"]),"unbound staged source")
    return project["staged_config"]


def screen(path, row, *, manifest_sha):
    ev.check(type(manifest_sha) is str and ev.HEX.fullmatch(manifest_sha),"unsealed manifest")
    path=Path(path)
    cells,case,family,kinds,design=row
    ev.check(path.name==case and not path.is_symlink() and re.fullmatch(r"C[0-9]{5}",case)
             and kinds==["UM"] and type(cells) is int and cells>0,"bad source selection")
    m=ph._json(ph._read(path/"manifest.json",manifest_sha))
    project=Path(m["source"])
    ev.check(project.is_absolute() and ".." not in project.parts and project.name==case
             and str(project)==m["source"] and (m["cells"],m["case"],m["family"],m["design"])==
             (cells,case,family,design) and design.startswith(case+"__"+m["top"]+"__")
             and all(type(v) is str and ev.HEX.fullmatch(v) for v in m["artifacts"].values())
             and set(m["artifacts"])=={"config.mk","menu.mk","6_final.sdc","sta.json","signoff.json"},
             "different source manifest")
    files={k:ph._read(path/k,v) for k,v in m["artifacts"].items()}
    clocks=[line.split("#",1)[0].strip() for line in files["6_final.sdc"].decode().splitlines()
            if re.match(r"^\s*create_clock\s",line)]
    periods=[v for line in clocks for v in re.findall(r"(?:^|\s)-period\s+(\S+)",line)]
    ev.check(len(clocks)==len(periods)==1 and re.fullmatch(r"\d+(?:\.\d*)?",periods[0])
             and ev.number(float(periods[0])) and float(periods[0])>0,"missing clock")
    sign=ph._json(files["signoff.json"])
    directory=Path(sign["design_dir"])
    ev.check(directory.parent.parts[-2:]==("screen1","runs") and directory.name==design+"__asap7__p1000",
             "wrong source layout")
    ph._signoff(sign,dict(case="runs",environment=ENV),
                dict(top=m["top"],id=directory.name,signoff_s=sign["wall_s"]),m["gds"])
    sta=ph._json(files["sta.json"],sta=True)
    geometry={k:sta[f"finish__design__{k}__area"] for k in ("die","core")}
    ev.check(all(ev.number(n) and n>0 for n in geometry.values()),"missing geometry")
    values=ph._metrics(sta,sign,{"6_final.gds":m["gds"],"proof/signoff.json":m["artifacts"]["signoff.json"]},
                       dict(ppa=geometry))
    hp._proof(values)
    origin=ev.Origin.from_case(dict(top=m["top"],source_sha256=m["files"]))
    kit=project.parent/"repo/r2g-skills/signoff-loop/assets/platforms/asap7"
    config=files["config.mk"].decode()
    menu=files["menu.mk"].decode()
    expected=config+f"""# >>> r2g recipe asap7_upper_metal_skip
override export TECH_LEF = {kit}/recipes/asap7_tech_um_skip.lef
# <<< r2g recipe asap7_upper_metal_skip
# >>> r2g recipe asap7_vt_swap_lvt
export ASAP7_USE_VT = $(if $(filter do-yosys%,$(MAKECMDGOALS)),RVT,RVT LVT)
override export ADDITIONAL_LEFS = {kit}/asap7sc7p5t_L_side_safe_pin_window.lef
# <<< r2g recipe asap7_vt_swap_lvt
"""
    ev.check(menu==expected and config.startswith("export DESIGN_NAME = "+m["top"]+"\nexport PLATFORM = asap7\n")
             and "ASAP7_USE_VT" not in config and "PRE_GLOBAL_ROUTE_TCL" not in config
             and origin.files and origin.top,"unexpected staged menu")
    base=dict(run=ev.ROOT,config_hash=ev.digest(config),gds=values.pop("gds"),report=values.pop("report"),
              sdc=ph._applied(files["6_final.sdc"].decode()),passed=True,
              ppa=dict(geometry,**{k:values.pop(k) for k in hp.PPA}),metrics=values)
    p=dict(case=case,family=family,family_hash=ph._sha(family.encode()),cells=cells,
           baseline=base,source_protocol=SCHEMA,source=m["source"],manifest=manifest_sha,origin=origin.as_record(),rtl=ev.digest(m["files"]),
           staged_config=ev.digest(menu),cores=4,scope=ev.digest(["asap7",ENV,BUILD,4,.55]),tag="UM",
           build=BUILD,environment=ENV,baseline_signoff_s=sign["wall_s"],aliases=[],abnormal=[],
           slots=[],promotion_authorized=False)
    return dict(p,receipt=ev.digest(p))
