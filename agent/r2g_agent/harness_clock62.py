"""One physical ASAP7 clock for structural trials only. Never evaluate SDC as Tcl."""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path
import re

from . import harness_physical as ph, rsi_evidence as ev
from .harness_checkpoint52 import applied_period
from .rsi_evidence import check


def _applied(data, ps, top):
    # Keep the existing write_sdc precision bound. The printed timing edges
    # have only two decimals and cannot themselves establish the period.
    applied_period(data, ps)
    text = data.decode("ascii")
    check("\\" not in text and "\r" not in text and "\0" not in text, "unsupported SDC")
    lines = [s for s in text.split("\n") if s and not s.startswith("#")]
    check(re.fullmatch(r"[a-zA-Z_]\w*", top, re.ASCII) and len(lines) >= 3
          and lines[0] == "current_design " + top, "wrong applied design")
    clock = re.fullmatch(r"create_clock -name core_clk -period [0-9]+\.[0-9]{4} "
                         r"\[get_ports \{([a-zA-Z_]\w*)\}\]", lines[1])
    prop = "set_propagated_clock [get_clocks {core_clk}]"
    check(clock and lines.count(prop) == 1 and all(s == prop or re.fullmatch(
        r"set_clock_uncertainty -(?:setup|hold) [0-9]+\.[0-9]{4} core_clk|"
        r"set_(?:input|output)_delay [0-9]+\.[0-9]{4} -clock \[get_clocks \{core_clk\}\] "
        r"-add_delay \[get_ports \{[a-zA-Z_]\w*(?:\[[0-9]+\])*\}\]", s)
        for s in lines[2:]), "expected a single propagated physical clock")
    return clock[1]


def _paths(data, proof, ps, port, applied):
    # Evaluate complete paths, never pair a launch from one with a capture
    # from another. Mixed-polarity paths need their own clock model.
    paths = []
    kind = None
    previous = ""
    reset = None
    setup = False
    for line in data.decode("ascii").splitlines():
        s = line.strip()
        if s.startswith("Path Group:"):
            # STA groups reset recovery/removal separately even when both
            # edges refer to the same physical core_clk. A group label on
            # its own cannot authorize an exception or a second clock.
            reset = None
            if s == "Path Group: asynchronous":
                # OpenSTA wraps long endpoint names onto two lines. A short
                # endpoint keeps the same check annotation on the first line.
                reset = re.fullmatch(
                    r"(?:Endpoint: [^()\s]+[ \t]+)?"
                    r"\((recovery|removal) check against rising-edge clock core_clk\)", previous)
                check(reset, "unbound asynchronous check")
            else:
                check(s == "Path Group: core_clk", "foreign path group")
            paths.append([None, []])
        elif s.startswith("Path Type:"):
            check(paths and not paths[-1][0] and s in ("Path Type: max", "Path Type: min"),
                  "ambiguous clock path")
            paths[-1][0] = s[-3:]
            if reset:
                check(paths[-1][0] == ("max" if reset[1] == "recovery" else "min"),
                      "wrong reset check type")
            elif paths[-1][0] == "max":
                setup = True
        elif re.search(r"\bclock\s+.*\([^()]*\bedge\)", s):
            e = re.fullmatch(r"([0-9]+\.[0-9]{2})\s+\1\s+clock core_clk \((rise|fall) edge\)", s)
            check(e and paths and paths[-1][0] and kind in (None, e[2])
                  and (not reset or e[2]=="rise"), "ambiguous clock edge")
            kind = e[2]
            paths[-1][1].append(Decimal(e[1]))
        previous = s
    period = Decimal(str(ps))
    start = period / 2 if kind == "fall" else Decimal(0)
    tolerance = Decimal(".005") if kind == "fall" else Decimal(0)
    check(setup and all(
        k and len(pair) == 2 and abs(pair[0] - start) <= tolerance
        and abs(pair[1] - (start + period if k == "max" else start)) <= tolerance
        for k, pair in paths), "timing paths disagree with applied clock")
    observed = sorted({float(t) for _, pair in paths for t in pair})
    edges = proof.get("edges_ps")
    check(edges == [0., ps] and all(ev.number(e) for e in edges), "invalid rise grid")
    if kind == "fall":
        check(proof.get("fall_edges_ps") == observed and proof.get("clock_port") == port
              and proof.get("applied") == applied, "wrong falling clock")
    else:
        check(edges == observed and "fall_edges_ps" not in proof, "wrong rising clock")
    return len(paths)


def _check(run, sdc, snap, proof, ps, top):
    check(run.name == proof["run"] == snap["run"] and run.resolve() == run
          and sdc.resolve() == sdc and ev.HEX.fullmatch(snap["applied"])
          and ev.HEX.fullmatch(snap["path_report"]), "unbound structural clock")
    port = _applied(ph._read(sdc, snap["applied"]), ps, top)
    rpt = run / "reports_orfs/6_finish.rpt"
    check(rpt.resolve() == rpt, "linked clock report")
    count = _paths(ph._read(rpt, snap["path_report"]), proof, ps, port, snap["applied"])
    return dict(run=run.name, clock_port=port, period_ps=ps, paths=count)


def validate(run, snap, proof, ps, top):
    """Check both the physical parent and any candidate after branch50._signed."""
    return _check(run, run / "results/6_final.sdc", snap, proof, ps, top)


def verify_ordinary(root):
    """Repeat the clock checks on the two isolated ordinary-job exports."""
    root = Path(root).resolve()
    rows = []
    for group, tag in (("main", "X10004"), ("joint", "C03551")):
        folder = root / "ordinary" / group / tag
        obj = ph._json(ph._read(folder / "result.json"))
        check(obj["proof"] == ev.digest({k:v for k,v in obj.items() if k != "proof"})
              and obj["tag"] == tag and obj["group"] == group, "wrong ordinary receipt")
        detail = obj["design"]["detail"]
        a, top, job = detail["structural55"], detail["top"], obj["job"]
        check(re.fullmatch(r"[A-Za-z0-9_-]+", job) and re.fullmatch(r"[a-zA-Z_]\w*", top)
              and a["applied"] and a["signed"] == obj["signed"]
              and a["period"] / 1000 == obj["config"]["params"]["period_ns"], "wrong clock job")
        for label, proof in (("initial", a["before"]), ("kept", a["signed"])):
            check(re.fullmatch(r"RUN_[A-Za-z0-9_.-]+", proof["run"]), "invalid clock run")
            run = root / "clock62" / job / (top + "__" + job) / "backend" / proof["run"]
            sdc = folder / "evidence" / label / "6_final.sdc"
            snap = obj["final"]
            supplemental = group == "main" and label == "initial"
            if supplemental:
                # This one job exported the original edges and the common
                # applied SDC, but the original report itself was fetched later.
                snap = dict(run=run.name, applied=snap["applied"],
                            path_report="1dc73f763a96742ddd597aea356b3712f50e694a872643a42fda7fd6a397a77b")
            elif label == "initial":
                snap = detail["review50"]["original"]
            rows.append(dict(tag=tag, label=label, supplemental_digest=supplemental,
                             **_check(run, sdc, snap, proof, a["period"], top)))
    return rows
