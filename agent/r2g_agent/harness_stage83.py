"""Single-layout, single-session development signoff with itemized retries.

No file path, command, approval or mutable execution flag is obtained from a
receipt. A command which failed (including a reaped auxiliary failure) cannot
supply evidence. Stages share the same retry allowance and deadline.
"""
import re
from . import harness_audit52 as audit, rsi_evidence as ev
from .rsi_evidence import check

VERSION = "full-check-83"
STAGES = ("drc","lvs","rcx","reports")
LIMIT = 2


def seal(**values):
    return dict(values,proof=ev.digest(values))


def command(c):
    """Require resolved processes, including every adopted descendant."""
    adopted = c.get("adopted", [])
    check(type(adopted) is list and type(c["command_id"]) is str
          and re.fullmatch("[a-f0-9]{32}",c["command_id"]), "invalid meter record")
    failures = [q for q in adopted if q["rc"] != 0]
    pids = [c["pid"],*(q["pid"] for q in adopted)]
    check(c["complete"] is True and c["issues"] == [] and type(c["rc"]) is int
          and type(c["root_rc"]) is int and c["root_rc"] == 0
          and all(type(q["rc"]) is int for q in adopted) and type(c["reaped"]) is int
          and c["reaped"] == len(pids) == len(set(pids)) and all(type(p) is int and p > 0 for p in pids)
          and type(c["orphan_failures"]) is int and c["orphan_failures"] == len(failures)
          and all(ev.number(c[k]) and c[k]>=0 for k in ("cpu","wait_cpu","meter_cpu","limit_s"))
          and abs(c["wait_cpu"]-c["cpu"])<=.001
          and all(ev.number(q["cpu"]) and q["cpu"]>=0 for q in adopted)
          and sum(q["cpu"] for q in adopted)<=c["wait_cpu"]+1e-6 and ev.number(c["seconds"])
          and 0<c["seconds"]<=c["limit_s"] and ev.number(c["begin"]) and ev.number(c["end"])
          and c["end"]>c["begin"] and abs(c["end"]-c["begin"]-c["seconds"])<.05
          and ev.HEX.fullmatch(c["sha256"]), "unresolved command")
    if failures:
        check(c["reason"]=="orphan_exit" and c["rc"]==125 and
              all(q["name"]=="salt_mgls_async" and q["rc"]==6 for q in failures),
              "not an approved auxiliary exit")
        return "failed_aux"
    check(c["reason"]=="exit" and c["rc"]==0,"failed or ambiguous command")
    return "completed"


def validate_deck(stage,raw,pins):
    """Check the native reports. Extracted status strings are insufficient."""
    check(stage in STAGES[:2] and raw["checker"]=="calibre_asap7_r1p7"
          and raw["platform"]=="asap7" and raw["run_tag"]==pins["run"] and raw["top"]==pins["top"]
          and raw["gds_sha256"]==pins["files"]["gds"] and raw["deck_sha256"]==pins["kit"][stage]
          and isinstance(raw["calibre_version"],str) and raw["calibre_version"].strip(),
          "unbound native report")
    if stage=="lvs":
        check(raw["tool"]=="calibre" and raw["odb_sha256"]==pins["files"]["odb"]
              and raw["status"]=="clean" and raw["match"] is True and raw["verdict"]=="CORRECT"
              and type(raw["exit_code"]) is int and raw["exit_code"]==0
              and raw["inputs"]["cell_library_sha256"]==pins["kit"]["cells"]
              and ev.HEX.fullmatch(raw["inputs"]["source_cdl_sha256"]), "invalid LVS")
        return
    n = raw["total_violations"]
    groups = raw["groups"]
    skip = raw["slow_check_skipped_after_violations"]
    check(raw["engine"]=="calibre" and raw["drc_mode"]=="full_signoff_flat"
          and type(n) is int and n>=0 and raw["status"]==("violations" if n else "clean")
          and all(type(q["count"]) is int and q["count"]>0 for q in raw["categories"].values())
          and sum(q["count"] for q in raw["categories"].values())==n and type(skip) is bool
          and (not skip or n>0) and set(groups)==({"A"} if skip else {"A","B"})
          and (not skip or "ACTIVE.AUX.3" not in raw["categories"])
          and raw["rules_expected"]==334 and raw["rules_executed"]==(333 if skip else 334)
          and all(g["complete"] is True and type(g["exit"]) is int and g["exit"]==0
              and g["licence_unavailable"] is False and type(g["rules_executed"]) is int
              and g["rules_executed"]==(333 if name=="A" else 1) for name,g in groups.items()),
          "incomplete DRC groups")


def order(pins,entries,calls,*,begin,limit,finished=False):
    """Prefix replay. Only the next expected action can be bought."""
    audit.sealed(pins)
    check(pins["version"]==VERSION and ev.number(begin) and ev.number(limit) and 0<limit<=7200
          and len(entries)==len(calls)<=len(STAGES)+LIMIT, "bad session")
    seen = set()
    point = 0
    left = LIMIT
    cursor = begin
    for n,(e,c) in enumerate(zip(entries,calls)):
        audit.sealed(e)
        state = command(c)
        check(point<len(STAGES) and e["stage"]==STAGES[point] and e["index"]==n
              and e["session"]==pins["proof"] and e["charge"]==ev.digest(c)
              and e["outcome"]==state and c["stage"]=="segment83_"+e["stage"]+"_"+str(n)
              and c["command_id"] not in seen and c["begin"]>=cursor and c["end"]<=begin+limit
              and abs(c["begin"]+c["limit_s"]-(begin+limit))<1
              and e["prefix"]==ev.digest(entries[:n]), "stage replay, input or budget mismatch")
        seen.add(c["command_id"])
        cursor=c["end"]
        if state=="failed_aux":
            check(left>0 and e["stage"] in ("drc","lvs") and e["confirmed"] is None,
                  "retry exhausted or untrusted evidence")
            left-=1
        else:
            check(ev.HEX.fullmatch(e["confirmed"]), "unbound successful stage")
            point+=1
    if finished:
        check(point==len(STAGES),"incomplete path")
    return STAGES[point] if point<len(STAGES) else None
