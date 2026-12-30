"""Bounded setup sensitivity experiments. Only a fresh physical run can pass."""
from . import harness_arc95 as arc, harness_recheck52 as sta, rsi_evidence as ev
from .rsi_evidence import check

SINGLES = 32
GROUPS = 12
MARGIN_PS = 1.


def _verify(m):
    check(type(m) is dict and set(m)==set(sta.FIELDS) and
          all(ev.number(m[k]) and abs(m[k])<1e30 for k in sta.FIELDS)
          and all(m[k+"_tns"]<=min(0,m[k+"_wns"])
                  and (m[k+"_tns"]==0)==(m[k+"_wns"]>=0)
                  for k in ("setup","hold")), "inconsistent sensitivity measurement")


def singles(pool):
    """Mix the ranked prefix with distant positions on the same long path."""
    if not pool:
        return []
    arc.validate([pool[0]],pool)
    check(all(type(x.get("index")) is int and x["index"]>=0 for x in pool), "invalid index")
    taken = list(range(min(20,len(pool))))
    remaining = list(range(len(taken),len(pool)))
    while remaining and len(taken)<SINGLES:
        j=max(remaining,key=lambda i:min(abs(pool[i]["index"]-pool[t]["index"]) for t in taken))
        remaining.remove(j)
        taken.append(j)
    return [[i] for i in taken]


def _edits(pool,index):
    check(type(index) is list and index==sorted(index) and all(
        type(i) is int and 0<=i<len(pool) for i in index), "unbound sensitivity index")
    arc.validate([pool[i] for i in index],pool)


def _combined(pool,base,rows):
    candidates = []
    for row in rows:
        m=row["observed"]
        if (m["setup_tns"]>base["setup_tns"] and
                m["setup_wns"]>=base["setup_wns"] and m["hold_wns"]>0):
            candidates.append((m["setup_tns"],m["setup_wns"],m["hold_wns"],-row["ids"][0]))
    leaves = set()
    picks = []
    for *_,negative in sorted(candidates,reverse=True):
        i=-negative
        if pool[i]["leaf"] not in leaves:
            leaves.add(pool[i]["leaf"])
            picks.append(i)
            if len(picks)==arc.MAX_EDITS:
                break
    groups=[]
    def add(indices):
        key=sorted(indices)
        if len(key)>1 and key not in groups and len(groups)<GROUPS:
            groups.append(key)
    # The whole bundle tests additivity. Avoid adjacent gates in the next
    # proposal, then remove individual edits to detect interaction losses.
    add(picks)
    spaced=[]
    for i in picks:
        if all(abs(pool[i]["index"]-pool[j]["index"])>1 for j in spaced):
            spaced.append(i)
    add(spaced)
    for n in (8,4,2):
        add(picks[:n])
    for i in reversed(picks):
        add([j for j in picks if j!=i])
    return groups


def plan(pool,base,rows):
    """Replay a complete, ordered observation prefix before each dispatch."""
    _verify(base)
    check(base["setup_wns"]<0 and base["hold_wns"]>0,"not a setup-only case")
    schedule=singles(pool)
    stop=len(schedule)
    check(len(rows)<=stop+GROUPS,"too many measurements")
    best=None
    for i,row in enumerate(rows):
        check(i<len(schedule) and row["ids"]==schedule[i] and type(row["rc"]) is int
              and row["rc"]==0 and not row.get("error"),"unexpected or failed measurement")
        _edits(pool,row["ids"])
        m=row["observed"]
        _verify(m)
        if m["hold_wns"]>0 and m["setup_wns"]>=MARGIN_PS:
            check(i+1==len(rows),"continued after prediction")
            return dict(next_ids=None,selected=i,reason="predicted_margin")
        if m["hold_wns"]>0 and (best is None or
                (m["setup_tns"],m["setup_wns"])>(rows[best]["observed"]["setup_tns"],
                                               rows[best]["observed"]["setup_wns"])):
            best=i
        if i+1==stop:
            schedule.extend(_combined(pool,base,rows[:stop]))
    if len(rows)==len(schedule):
        return dict(next_ids=None,selected=None,best_probe=best,reason="insufficient_margin")
    ids=schedule[len(rows)]
    _edits(pool,ids)
    return dict(next_ids=ids,selected=None,reason="measure")

