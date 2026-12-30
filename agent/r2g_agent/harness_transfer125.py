"""Read one signed hold-recovery example and check eligibility for a shadow trial."""
from . import harness_compose88 as compose, harness_relocation90 as relocation
from . import harness_stage83 as guard, harness_portfolio52 as port
from .rsi_evidence import check

PRIOR = "02b9dfcb6dcddb19c09266a8d2459370b6de3ae89b4702b6e9f9b877b0c3edd4"
OUTCOME = "4694d44edb6358ffc6bc66a9e9d2be0fa6f1ed075636d049db84dade39207026"


def suggest(prior, result, current):
    for row in (prior, result, current):
        guard.audit.sealed(row)
        guard.audit.signed(row["snapshot"],row["signed"],row["audit"],period_ps=row["clock"])
    check(prior["proof"]==PRIOR==result["original"] and result["proof"]==OUTCOME
          and prior["tag"]==result["tag"]!=current["tag"] and current["key"]=="holdcells"
          and current["status"]=="verified" and current["applied"] is False
          and current["group"]=="recover124holdcells"
          and not set(prior["snapshot"]["rtl"].values()).intersection(current["snapshot"]["rtl"].values()),
          "unregistered transfer")
    a,b=prior["snapshot"],result["snapshot"]
    before,after=a["metrics"],b["metrics"]
    check(result["decision"]==port.compare(a,a,b) and result["decision"]["accepted"] is True
          and after["drc_violations"]==0 and after["setup_tns"]>=before["setup_tns"]
          and after["hold_tns"]==0 and after["lvs"]=="clean" and result["signed"]["rules"]==334,
          "source did not support a challenge")
    plan=compose.intent(before)
    m=current["snapshot"]["metrics"]
    eligible=m["hold_tns"]==0 and m["hold_wns"]>=0 and compose.intent(m)==plan
    return guard.seal(source=prior["proof"],example=result["proof"],target=current["proof"],
                      plan=plan if eligible else None,reason="compatible" if eligible else "open_hold",
                      promotion=False, applied=False)


def witness(old,new,moves):
    """All pairs are issued by the controller from registered, verified files."""
    check(moves and type(old) is type(new) is bytes,"missing relocation")
    used=[]
    for old_path,new_path in moves:
        src,dst=old_path.encode(),new_path.encode()
        check(src not in new and dst not in old and old.count(src)==new.count(dst),"mixed source roots")
        if src in old:used.append((old_path,new_path))
    result=relocation.witness(old,new,used)
    check(result["counts"]==[old.count(a.encode()) for a,b in used],"unbound changes")
    return result
