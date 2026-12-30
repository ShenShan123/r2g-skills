"""Learn a size warning only. A prediction cannot certify a design or supply PPA."""
from . import rsi_evidence as ev
from .rsi_evidence import check

KEY="fa_none0_map9_b1_c"
VERSION="asap7-size-103"
LIMITS=(1000,50000)


def fit(history):
    check(history["schema"]=="r101-development-calibration-v1","unknown training ledger")
    eligible=True
    count=hits=0
    evidence=set()
    for row in history["rows"]:
        check(ev.HEX.fullmatch(row["proof"]) and row["proof"] not in evidence,"duplicate example")
        evidence.add(row["proof"])
        if row.get("after_delta") is None:
            continue
        cells=row["first_cells"]
        check(type(cells) is int and cells>0 and type(row["outside"]) is bool
              and type(row["net_changed"]) is bool and type(row["after_delta"]["cells"]) is int,
              "malformed size comparison")
        count+=1
        warn=cells<500 or cells>100000
        if row["net_changed"] or row["after_delta"]["cells"]!=0 or (warn and not row["outside"]):
            eligible=False
        if warn and row["outside"]:
            hits+=1
    check(count==history["total"]["paired"] and len(evidence)==history["total"]["total"],
          "size ledger disagrees")
    return dict(version=VERSION,prefix=ev.digest(history),support=count,hits=hits,
                enabled=bool(eligible and count>=32 and hits>=4))


def advise(model,first,*,scale,platform="asap7",limits=LIMITS):
    check(model["version"]==VERSION and type(model["enabled"]) is bool
          and ev.HEX.fullmatch(model["prefix"]),"invalid model")
    if platform!="asap7" or tuple(limits)!=LIMITS or not model["enabled"]:
        return "keep"
    check(first["status"]=="ok" and first["period"]==125. and first["key"]==KEY
          and ev.HEX.fullmatch(first["net"]) and ev.number(scale) and scale in (.7,.9,1.05),
          "unrecognized synthesis")
    a=first["after"]
    check(type(a["cells"]) is int and a["cells"]>0 and ev.number(a["wns"]),"missing first measurement")
    ps=round(scale*(125.-a["wns"]),2)
    if not 100<=ps<=3000:
        return "clock_scope"
    return "audit_extreme" if a["cells"]<500 or a["cells"]>100000 else "keep"

