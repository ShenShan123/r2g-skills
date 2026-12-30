"""Bounded RVT substitutions on a verified setup path, including a port-to-port path.

No tool, score or deployment here. The caller checks validate(edits, pool)
against its signed input, authenticates logic() and verifies the final netlist
digest, then reapplies all ordinary timing, PPA, DRC/LVS and budget checks.
"""
from __future__ import annotations

import gzip
from pathlib import Path
import re

from . import (harness_diagnosis33 as diag, harness_physical as ph,
               harness_probe36 as probe, rsi_evidence as ev)
from .rsi_evidence import check

MAX_EDITS = 16
SUFFIX = "_ASAP7_75t_R"
# Exact library groups and signal inputs, in increasing drive order. Neither
# AOI21 nor OAI21 has an x2 in this kit. Pin and logic identity are rechecked.
_FAMILIES = {
    "AO21": ("AO", ("A1","A2","B"), ("1","2")),
    "AOI21": ("AO", ("A1","A2","B"), ("p5","1")),
    "OAI21": ("OA", ("A1","A2","B"), ("p5","1")),
    "NAND2": ("SIMPLE", ("A","B"), ("1","2")),
    "NOR2": ("SIMPLE", ("A","B"), ("1","2")),
    "NOR3": ("SIMPLE", ("A","B","C"), ("1","2")),
    "XOR2": ("SIMPLE", ("A","B"), ("1","2")),
    "XNOR2": ("SIMPLE", ("A","B"), ("1","2")),
    "INV": ("INVBUF", ("A",), ("1","2","3","4")),
    "BUF": ("INVBUF", ("A",), ("2","3","4","5")),
}
_PAIRS = {}
for _family, (_, _, _sizes) in _FAMILIES.items():
    _masters = [_family+"x"+s+SUFFIX for s in _sizes]
    for _i, _name in enumerate(_masters):
        _aims = {}
        if _i:
            _aims[_masters[_i-1]] = "down"
        for _next in _masters[_i+1:_i+(3 if _family=="BUF" else 2)]:
            _aims[_next] = "up"
        _PAIRS[_name] = _aims


def eligible(m):
    ev.metrics(m)
    return (m.get("time_unit")=="ps" and m["drc_violations"]==0
            and m["hold_wns"]>0 and m["hold_tns"]==0 and m["setup_wns"]<0
            and 1<=m["setup_violating_endpoints"]<=2)


def _legal(leaf,master):
    pattern = r"(?:input|output|place|rebuffer)[0-9]{1,16}" if master.startswith("BUF") else r"_[0-9]{1,16}_"
    return master in _PAIRS and re.fullmatch(pattern,leaf) is not None


def _change(item):
    check(type(item) is dict and all(type(item.get(k)) is str for k in ("leaf","master","target")),
          "missing data arc")
    leaf,old,new = item["leaf"],item["master"],item["target"]
    check(_legal(leaf,old) and new in _PAIRS[old],"unapproved RVT resize")
    return leaf,old,new


def _changes(edits):
    check(type(edits) in (tuple,list) and 0<len(edits)<=MAX_EDITS,"invalid edit count")
    result = [_change(e) for e in edits]
    check(len({x[0] for x in result})==len(result),"multiple edits on one instance")
    return result


def validate(edits,pool):
    """Bind every proposed substitution to the original candidate record."""
    allowed = {_change(e):ev.digest(e) for e in pool}
    check(len(allowed)==len(pool) and all(allowed.get(key)==ev.digest(item)
          for key,item in zip(_changes(edits),edits)), "different or repeated path arc")
    return True


def _arcs(path):
    launch = path["text"].partition("data arrival time")[0]
    rows = diag._pins(launch)
    first,last = path["startpoint"],path["endpoint"]
    if not rows or not diag._data(path):
        return []
    if rows[0].cell=="in" and rows[0].name==first:
        if re.search(r"clk|clock",first,re.I):
            return []
        start = 0
    else:
        # Clock-tree rows may include otherwise permitted buffer names.
        matching = [i for i,p in enumerate(rows) if i and p.owner==first and p.fanout
                    and p.cell.startswith("DFF") and p.name.split("/")[-1] in ("Q","QN")
                    and rows[i-1].owner==first and rows[i-1].cell==p.cell
                    and diag._CLOCK_PIN.search(rows[i-1].name)]
        if len(matching)!=1:
            return []
        start = matching[0]
    end = rows[-1]
    if end.cell=="out":
        if end.name!=last or re.search(r"clk|clock",last,re.I):
            return []
    elif not (end.owner==last and end.cell.startswith("DFF") and end.name.endswith("/D")):
        return []
    data = rows[start+1:-1]
    if not rows[start].fanout or end.fanout is not None or len(data)%2:
        return []
    seen = set()
    arcs = []
    for i,(load,pin) in enumerate(zip(data[::2],data[1::2])):
        leaf,cell = pin.owner,pin.cell
        check(load.fanout is None and pin.fanout and (load.owner,load.cell)==(leaf,cell)
              and leaf and leaf not in seen and leaf not in (first,last)
              and not diag._CLOCK_PIN.search(load.name) and not cell.startswith(("DFF","CLK")),
              "ambiguous data path")
        seen.add(leaf)
        if not _legal(leaf,cell) or pin.delay<=0:
            continue
        family = cell.partition("x")[0]
        input_pin = load.name.split("/")[-1]
        check(input_pin in _FAMILIES[family][1] and pin.name==leaf+"/Y"
              and min(pin.slew,load.slew)>=0,"unknown pin or transition")
        if leaf.startswith("input") and (i!=0 or rows[start].cell!="in"):
            continue
        if leaf.startswith("output") and (i!=len(data)//2-1 or end.cell!="out"):
            continue
        for target,direction in _PAIRS[cell].items():
            if direction=="down" and pin.fanout>2:
                continue
            arcs.append(dict(leaf=leaf,master=cell,target=target,direction=direction,index=i,
                             input_pin=input_pin,input_slew=load.slew,fanout=pin.fanout,
                             delay=pin.delay,slew=pin.slew))
    return arcs


def _rank(item):
    # Prioritize slow outputs for upsizing. For light loads, try relieving a
    # slow upstream driver. Do not treat either estimate as a slack delta.
    load = item["input_slew"]
    slew = item["slew"]
    priority = (slew-.5*load if item["direction"]=="up" else load-.5*slew)
    return (-priority,-item["delay"],item["index"],item["target"])


def candidates(current,report):
    if not eligible(current["metrics"]):
        return []
    check(type(report) is bytes and ph._sha(report)==current["path_report"],"changed timing report")
    text = report.decode("ascii").replace("\r\n","\n")
    paths,invalid = diag._paths(text)
    worst,short = paths["max"],paths["min"]
    diagnosis = diag.diagnose(text)
    check(not invalid and diagnosis==current["diagnosis"] and not diagnosis["evidence"]["invalid"]
          and worst and worst["violated"] and short and not short["violated"]
          and diag._complete_hold(short) and worst["clock_group"]==short["clock_group"]=="core_clk"
          and abs(worst["slack"]-current["metrics"]["setup_wns"])<=.011
          and abs(short["slack"]-current["metrics"]["hold_wns"])<=.011,"unbound path")
    return sorted(_arcs(worst),key=_rank)


def swap(edits):
    """Insert immediately after read_db for timing probes on disposable copies."""
    parts = []
    for leaf,master,target in _changes(edits):
        parts.append(f"""apply {{{{}} {{
set cell [[ord::get_db_block] findInst {leaf}]
set repl [[ord::get_db] findMaster {target}]
if {{$cell eq "NULL" || [$cell isDoNotTouch] || [$cell isFixed] || [[$cell getMaster] getName] ne "{master}"}} {{error "unavailable data instance"}}
if {{$repl eq "NULL" || ![$cell swapMaster $repl] || [[$cell getMaster] getName] ne "{target}"}} {{error "unverified resize"}}
puts {{R2G95_EDIT {leaf} {master} {target}}}
}}}}
""")
    return "".join(parts)


def program(edits):
    return ('puts "R2G_ECO_BEGIN"\nglobal_route -start_incremental\n'+swap(edits)
            +'detailed_placement\ncheck_placement -verbose\nglobal_route -end_incremental\n'
             'puts "R2G_ECO_END"\n')


def verify_edit(text,edits):
    markers = ["R2G95_EDIT "+" ".join(key) for key in _changes(edits)]
    check([line for line in text.splitlines() if "R2G95_EDIT" in line]==markers,
          "missing, extra or reordered substitutions")
    return True


def expected_netlist(data,edits):
    """Return the sole admissible SHA256 of the corresponding ORFS 6_final.v."""
    changes = {leaf.encode():(before.encode(),after.encode()) for leaf,before,after in _changes(edits)}
    check(type(data) is bytes and data and b"\x00" not in data,"invalid final Verilog")
    seen = set()
    def replace(match):
        space,master,gap,leaf = match.groups()
        name = leaf.removeprefix(b"\\")
        if name not in changes:
            return match[0]
        before,after = changes[name]
        check(name not in seen and leaf==name and master==before,"wrong or repeated master")
        seen.add(name)
        return space+after+gap+leaf
    expected = re.sub(rb"(?m)^([ \t]*)(\S+)([ \t]+)(\\?[A-Za-z0-9_$]+)(?=[ \t]*\()",replace,data)
    check(seen==set(changes) and expected!=data,"missing substitution in final netlist")
    return ph._sha(expected)



def _signature(block,family):
    """Read just the pinned kit's flat scalar Liberty cell form."""
    check(not re.search(r"(?m)^\s*(?:ff|latch|statetable|three_state)\b",block),
          "non-combinational cell")
    parts = re.split(r"(?m)^[ \t]+pin \(",block)
    pins = {}
    functions = []
    for field in parts[1:]:
        pin = field.partition(")")[0]
        directions = re.findall(r"(?m)^\s*direction\s*:\s*(\w+)\s*;",field)
        check(pin not in pins and len(directions)==1,"ambiguous Liberty pin")
        pins[pin] = directions[0]
        functions.extend((pin,v.strip()) for v in
                         re.findall(r'(?m)^\s*function\s*:\s*"([^"]+)"\s*;',field))
    expected = dict.fromkeys(_FAMILIES[family][1],"input")
    expected["Y"] = "output"
    check(pins==expected and len(functions)==1 and functions[0][0]=="Y" and functions[0][1],
          "wrong Liberty ports or function")
    return dict(pins=pins,function=functions[0][1])


def _liberty(kit,name,sha):
    """The pinned ASAP7 SIMPLE alias may name one specific sibling on 203."""
    path=Path(kit)/name
    if path.is_symlink():
        check(name=="lib/NLDM/asap7sc7p5t_SIMPLE_RVT_FF_nldm_211120.lib.gz"
              and sha=="0c93d44fcc6a30182d71031997771ea3fc0d09235201e9252f71daf48a1c7a38"
              and path.readlink()==Path("asap7sc7p5t_SIMPLE_RVT_FF_nldm_250407.lib.gz")
              and path.parent.resolve(strict=True)==path.parent,"unrecognized Liberty alias")
        target=path.with_name("asap7sc7p5t_SIMPLE_RVT_FF_nldm_250407.lib.gz")
        check(path.resolve(strict=True)==target,"indirect Liberty target")
        return ph._read(target,sha)
    return ph._read(path,sha)


def library(kit,pool):
    """Preflight a whole pool in one pass per required pinned Liberty file.

    A pool may contain alternatives for the same instance. This verifies their
    logic independently and never licenses simultaneous edits.
    """
    masters = {}
    pairs = [_change(e) for e in pool]
    for _,old,new in pairs:
        family = old.partition("x")[0]
        masters.setdefault(_FAMILIES[family][0],set()).update((old,new))
    signatures = {}
    for group,names in masters.items():
        entry, = (v for v in probe.KIT.splitlines() if "_"+group+"_RVT_" in v)
        sha,name = entry.split("  ")
        body = gzip.decompress(_liberty(kit,name,sha)).decode("ascii")
        for block in re.split(r"(?m)^  cell \(",body)[1:]:
            master,sep,_ = block.partition(") {")
            if master not in names:
                continue
            check(sep and master not in signatures,"duplicate cell in Liberty")
            signatures[master] = dict(_signature(block,master.partition("x")[0]),library_sha256=sha)
        check(names<=signatures.keys(),"missing Liberty master")
    records = []
    for leaf,old,new in pairs:
        check(signatures[old]==signatures[new],"logic-changing drive swap")
        records.append(dict(leaf=leaf,master=old,target=new,**signatures[old]))
    return records


def logic(kit,edits):
    _changes(edits)
    return library(kit,edits)

