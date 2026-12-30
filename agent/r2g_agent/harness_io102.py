"""Passive, narrowly scoped ASAP7 IO capacity diagnostic for a disposable layout."""
import re
from decimal import Decimal
from . import rsi_evidence as ev
from .rsi_evidence import check

LAYERS = {"M4":"horizontal","M6":"horizontal","M5":"vertical","M7":"vertical"}
PITCH = {"M4":48,"M5":48,"M6":64,"M7":64}
ARGS = dict(IO_PLACER_H="M4 M6",IO_PLACER_V="M5 M7",
            PLACE_PINS_ARGS="-min_distance 1 -min_distance_in_tracks")
DEFAULT="place_pins -hor_layers M4 -ver_layers M5"
TRIAL="place_pins -hor_layers {M4 M6} -ver_layers {M5 M7} "+ARGS["PLACE_PINS_ARGS"]


def verify_command(lines):
    variants={TRIAL,TRIAL.replace("{","").replace("}",""),
              TRIAL.replace("{",'"').replace("}",'"')}
    check(len(lines)==1 and lines[0] in variants,"pin options not applied")


def trigger(log,*,side):
    check(type(side) is int and 10<=side<=500,"invalid floorplan")
    found=re.findall(r"(?m)^\[ERROR PPL-0024\] Number of IO pins \((\d+)\) exceeds maximum number of available positions \((\d+)\)\. Increase the die perimeter from ([0-9.]+)um to ([0-9.]+)um\.$",log)
    check(len(found)==1 and log.splitlines().count(DEFAULT)==1
          and "Using 2 tracks default min distance between IO pins." in log,
          "not a default pin shortfall")
    required,available,perimeter,goal=found[0]
    required,available=int(required),int(available)
    capacity=sum(2*(side*1000//PITCH[k]) for k in PITCH)
    check(Decimal(perimeter)==4*side and Decimal(goal)>4*side and 0<available<required
          and required<=capacity, "unsupported IO shortage")
    return dict(needed=required,available=available,side=side,ideal_ceiling=capacity)


def verify_pins(text,reason):
    edge=None
    pins=set()
    placed=set()
    counts=dict.fromkeys(LAYERS,0)
    for line in text.splitlines():
        if not line.strip():continue
        if line.startswith("#Edge: "):
            edge=line.split()[-1]
            check(edge in ("LEFT","RIGHT","BOTTOM","TOP"), "unknown edge")
            continue
        m=re.fullmatch(r"place_pin -pin_name (\S+) -layer (M[4567]) -location \{([0-9.]+) ([0-9.]+)\} -force_to_die_boundary",line)
        check(m and edge is not None,"unexpected pin record")
        name,layer,x,y=m.groups()
        x,y=Decimal(x),Decimal(y)
        horizontal=edge in ("LEFT","RIGHT")
        side=Decimal(reason["side"])
        distance=dict(LEFT=x,RIGHT=side-x,BOTTOM=y,TOP=side-y)[edge]
        key=(edge,layer,y if horizontal else x)
        check(name not in pins and key not in placed and 0<=x<=side and 0<=y<=side
              and 0<=distance<1 and horizontal==(LAYERS[layer]=="horizontal"),
              "duplicate or invalid IO location")
        pins.add(name)
        placed.add(key)
        counts[layer]+=1
    check(len(pins)==reason["needed"] and all(counts.values()),"unplaced or unused IO layer")
    return dict(counts=counts,names=ev.digest(sorted(pins)),total=len(pins))

