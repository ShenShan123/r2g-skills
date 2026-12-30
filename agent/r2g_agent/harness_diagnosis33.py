"""Read an OpenSTA setup/hold report and suggest one bounded timing experiment.

All delay fields use the report's units. The ratios and counts below are
diagnostic heuristics, never acceptance criteria. No tool is called here.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import re

_NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
_SLACK = re.compile(rf"^\s*({_NUMBER})\s+slack\s+\((MET|VIOLATED)\)\s*$", re.M)
_PIN = re.compile(
    rf"^\s*(?:(\d+)\s+({_NUMBER})\s+)?({_NUMBER})\s+({_NUMBER})\s+({_NUMBER})\s+"
    r"[v^]\s+(\S+)\s+\(([^()]+)\)\s*$"
)
_EDGE = re.compile(rf"({_NUMBER})\s+clock\s+(\S+)\s+\((rise|fall) edge\)")
_CLOCK_PIN = re.compile(r"/(?:CK|CLK|CP|CLK_[A-Z]+)$", re.I)
_SMALL = re.compile(r"(?:x(?:p\d+|1)(?:_|$)|_1$)", re.I)
_ACTIONS = {
    "hold_risk": (None, "先处理保持时间违例，复查最短路径后再试建立时间修复。"),
    "clock_skew": ("cts", "检查该路径两端的时钟树延迟，试验局部时钟树调整并复查保持时间。"),
    "high_fanout": ("light", "检查标出的数据驱动引脚，优先试验缓冲或负载拆分。"),
    "interconnect": ("place", "检查高延迟连线两端的位置和绕线，试验时序感知放置。"),
    "weak_drive": ("light", "核对标出单元的负载与转换时间，试验局部增大驱动能力。"),
    "logic_depth": ("speed", "试验速度优先映射，核对功能等价和完整签核。"),
    "unknown": (None, "证据不足以区分原因，保留原计划并核对完整时序报告。"),
    "clean": (None, "所报建立及保持路径均满足约束，另查全设计违例统计。"),
}


@dataclass(frozen=True)
class _Pin:
    fanout: int | None
    slew: float
    delay: float
    time: float
    name: str
    cell: str

    @property
    def owner(self):
        return self.name.rpartition("/")[0]


def _pins(text):
    pins = []
    for line in text.splitlines():
        m = _PIN.fullmatch(line)
        if m:
            fan, _, slew, delay, time, name, cell = m.groups()
            if fan and len(fan) > 12:
                raise ValueError("invalid fanout")
            pins.append(_Pin(int(fan) if fan else None, float(slew), float(delay), float(time), name, cell))
        elif re.search(r"\s[v^]\s+\S+.*\([^()]+\)\s*$", line):
            raise ValueError("incomplete pin row")
    return pins


def _paths(text):
    # A register-only table omits I/O paths and can conceal a hold failure.
    # The unconstrained table often repeats the previous setup path.
    parts = re.split(r"(?m)^=+[ \t]*$", text)
    sectioned = re.search(r"(?m)^.*?\breport_checks\b", text)
    result = {"min": [], "max": []}
    labels = set()
    invalid = False
    for part in parts:
        section = re.search(r"(?m)^.*?\breport_checks\s+-path_delay\s+(max|min)[ \t]*$", part)
        if sectioned and not section:
            continue
        if section:
            labels.add(section[0].split("report_checks")[0].strip())
            if len(labels) > 1 or part.count("report_checks") > 1 or "Startpoint:" not in part:
                invalid = True
        for path in re.split(r"(?m)^\s*Startpoint:\s*", part)[1:]:
            kind = re.search(r"(?m)^Path Type:\s*(min|max)\s*$", path)
            end = re.search(r"(?m)^Endpoint:\s*(\S+)", path)
            group = re.search(r"(?m)^Path Group:\s*(\S+)", path)
            slack = _SLACK.search(path)
            if (not kind or not end or not group or not slack or not path.strip()
                    or (section and section[1] != kind[1])):
                invalid = True
                continue
            value = float(slack[1])
            bad = slack[2] == "VIOLATED"
            if not math.isfinite(value) or (value and (value < 0) != bad):
                invalid = True
                continue
            result[kind[1]].append(dict(slack=value, violated=bad, startpoint=path.split()[0],
                                        endpoint=end[1], clock_group=group[1], text=path[:slack.start()]))
    return {k: min(v, key=lambda r: (r["slack"], not r["violated"]), default=None)
            for k, v in result.items()}, invalid


def _clock_skew(start, endpoint, launch, capture):
    # Setup skew is positive here when launch latency exceeds capture latency.
    # Compare physical pin latencies relative to their own edges, allowing CRPR.
    a, b = _EDGE.search(launch), _EDGE.search(capture)
    sinks = _pins(capture)
    if (not start or not sinks or not a or not b or a.groups()[1:] != b.groups()[1:]
            or "virtual" in a[2].lower() or "(ideal)" in launch + capture
            or not _CLOCK_PIN.search(start.name) or not _CLOCK_PIN.search(sinks[-1].name)
            or sinks[-1].owner != endpoint):
        return None
    credit = re.search(rf"({_NUMBER})\s+{_NUMBER}\s+clock reconvergence pessimism", capture)
    return (start.time - float(a[1])) - (sinks[-1].time - float(b[1])) - (float(credit[1]) if credit else 0.)


def _data(path):
    launch, sep, capture = path["text"].partition("data arrival time")
    if not sep or "data required time" not in capture or not re.search(r"Fanout\s+Cap\s+Slew\s+Delay\s+Time\s+Description", launch):
        return {}
    rows = _pins(launch)
    start, end = path["startpoint"], path["endpoint"]
    i = next((j for j, p in enumerate(rows) if p.fanout is not None
              and (p.owner == start or (p.cell == "in" and p.name == start))), None)
    if i is None or rows[-1].fanout is not None or not (
            rows[-1].owner == end or (rows[-1].cell == "out" and rows[-1].name == end)):
        return {}
    anchor = rows[i - 1] if i and rows[i - 1].owner == start and rows[i].cell != "in" else None
    pins = rows[i:]
    if not (anchor or rows[i].cell == "in"):
        return {}
    # In full-clock-expanded STA rows, increments at loads measure wires.
    # Output increments measure cell arcs, including clock-to-Q at launch.
    if any(p.delay < 0 or not all(math.isfinite(x) for x in (p.time, p.delay, p.slew))
           for p in pins):
        return {}
    # The native table prints two decimals. A missing pin must not turn a
    # truncated interconnect into an apparent cell-only path.
    if any(abs(b.time - a.time - b.delay) > .021 for a, b in zip(pins, pins[1:])):
        return {}
    drivers = [p for p in pins if p.fanout is not None]
    loads = [p for p in pins if p.fanout is None]
    cells = [p for p in drivers if p.cell != "in"]
    comb = [p for p in cells if p.owner != start]
    logic = {p.owner for p in comb if not re.match(r"^(?:CLK)?BUF", p.cell, re.I)}
    hot = max(comb, key=lambda p: p.delay, default=None)
    fan = max(drivers, key=lambda p: p.fanout)
    sink = max(loads, key=lambda p: p.delay)
    net = math.fsum(p.delay for p in loads)
    cell = math.fsum(p.delay for p in cells)
    total = net + cell
    skew = _clock_skew(anchor, end, launch, capture)
    if not total or not math.isfinite(total) or (skew is not None and not math.isfinite(skew)):
        return {}
    return dict(logic_depth=len(logic), cell_delay=round(cell, 6), net_delay=round(net, 6),
                wire_fraction=round(net / total, 6), max_fanout=fan.fanout, max_fanout_pin=fan.name,
                max_wire_sink=sink.name, max_wire_delay=sink.delay,
                largest_arc_pin=hot.name if hot else None, largest_arc_cell=hot.cell if hot else None,
                largest_arc_delay=hot.delay if hot else None, largest_arc_slew=hot.slew if hot else None,
                local_skew=round(skew, 6) if skew is not None else None)


def _classify(e):
    if e.get("logic_depth") is None or e["setup_slack"] == 0:
        return "unknown"
    if e["local_skew"] is not None and e["local_skew"] >= -e["setup_slack"] * .5 and e["local_skew"] > 0:
        return "clock_skew"
    if e["max_fanout"] >= 16:
        return "high_fanout"
    if e["wire_fraction"] >= .45:
        return "interconnect"
    total = e["net_delay"] + e["cell_delay"]
    if (_SMALL.search(e["largest_arc_cell"] or "") and e["largest_arc_delay"] >= .35 * total
            and e["largest_arc_slew"] >= .25 * total):
        return "weak_drive"
    if e["logic_depth"] >= 8 and e["wire_fraction"] <= .25:
        return "logic_depth"
    return "unknown"


def _complete_hold(path):
    text = path["text"]
    return "data arrival time" in text and "data required time" in text


def diagnose(text):
    """Return one advisory hypothesis for a single ORFS report in its native units."""
    if not isinstance(text, str):
        raise ValueError("expected STA text")
    paths, invalid = _paths(text.replace("\r\n", "\n"))
    a, b = paths["max"], paths["min"]
    e = dict(setup_slack=a and a["slack"], hold_slack=b and b["slack"],
             startpoint=a and a["startpoint"], endpoint=a and a["endpoint"],
             clock_group=a and a["clock_group"], hold_startpoint=b and b["startpoint"],
             hold_endpoint=b and b["endpoint"], invalid=invalid, local_skew=None,
             logic_depth=None, max_fanout=None, net_delay=None, cell_delay=None)
    if a:
        for value in re.findall(rf"(?m)^\s*worst slack max\s+({_NUMBER})\s*$", text):
            if abs(float(value) - a["slack"]) > .021:
                e["invalid"] = True
    if a and not e["invalid"]:
        try:
            e.update(_data(a))
        except (ValueError, OverflowError):
            e["invalid"] = True
    hold = re.search(r"(?m)^\s*hold violation count\s+[1-9]\d*\s*$", text)
    setup = re.search(r"(?m)^\s*setup violation count\s+[1-9]\d*\s*$", text)
    setup_debt = any(float(v) < 0 for v in re.findall(
        rf"(?m)^\s*(?:tns|wns) max\s+({_NUMBER})\s*$", text))
    if hold or (b and b["violated"]):
        mechanism = "hold_risk"
    elif e["invalid"] or not a or not b or not _complete_hold(b):
        mechanism = "unknown"
    elif a["violated"]:
        mechanism = _classify(e)
    elif setup or setup_debt or e["logic_depth"] is None:
        mechanism = "unknown"
    else:
        mechanism = "clean"
    action, advice = _ACTIONS[mechanism]
    return dict(mechanism=mechanism, evidence=e,
                recommendation=dict(action=action, advice=advice, allow_auto_apply=False))
