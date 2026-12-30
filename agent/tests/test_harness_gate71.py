"""Isolated parser, geometry and authorization cases. Never run physical tools."""
import json
import os
from pathlib import Path
import pytest

from r2g_agent import harness_gate71 as g


def simple():
    # A tie truncates three columns. Its left neighbor would be a singleton
    # between the tie and a second overhang; the filler on the right is free.
    txt = """UNITS DISTANCE MICRONS 1000 ;
ROW r0 core 108 270 N DO 12 BY 1 STEP 54 0 ;
ROW r1 core 108 540 FS DO 12 BY 1 STEP 54 0 ;
COMPONENTS 5 ;
    - head OTHER + PLACED ( 108 270 ) N ;
    - spacer FILLERx1 + PLACED ( 216 270 ) N ;
    - tie TIELOx1_ASAP7_75t_R + PLACED ( 270 270 ) N ;
    - other FILLERx1 + PLACED ( 432 270 ) N ;
    - top OTHER + PLACED ( 108 540 ) FS ;
END COMPONENTS
"""
    pairs = [[(135+54*i)*10,[2650 if i not in (0,1,3,4,5) else 2655,8150]]
             for i in range(12)]
    return txt,pairs,[243]


def edit():
    return dict(x=270,y=270,dx=54,inst="tie",master="TIELOx1_ASAP7_75t_R")


def test_match():
    text,pairs,xs = simple()
    steps=g.plan(text,pairs,xs)
    assert len(steps)==1 and abs(steps[0]["dx"])==54 and steps[0]["inst"]=="tie"
    assert not g.faults({1:(2,3),55:(2,3)})
    assert g.faults({1:(2,3),55:(2,5)})==[1,55]


@pytest.mark.parametrize("how",["bad_grid","unexplained","missing","irregular","duplicate","wrong_unit"])
def test_contradiction(how):
    text,pairs,xs=simple()
    if how=="bad_grid":pairs[1][0]+=1
    if how=="unexplained":xs=[135]
    if how=="missing":pairs.pop()
    if how=="irregular":text=text.replace("540 FS DO","541 FS DO")
    if how=="duplicate":pairs.append(pairs[0])
    if how=="wrong_unit":text=text.replace("1000","2000")
    with pytest.raises(ValueError):g.plan(text,pairs,xs)


@pytest.mark.parametrize("change",["other_cell","fixed","name","rotation","all_blocked"])
def test_illegal_moves(change):
    text,pairs,xs=simple()
    if change=="other_cell":text=text.replace("TIELOx1","INVx1")
    if change=="fixed":text=text.replace("PLACED ( 270","FIXED ( 270")
    if change=="name":text=text.replace(" tie "," bad$name ")
    if change=="rotation":text=text.replace("270 270 ) N","270 270 ) S")
    if change=="all_blocked":text=text.replace("FILLERx1","LOCKED")
    assert not g.plan(text,pairs,xs)


def test_hook():
    s=g.program([edit()],"/a/b/gap_close.tcl")
    assert s.startswith("source {/a/b/gap_close.tcl}\n") and s.count("setLocation")==1
    assert "setLocation 324 270" in s and "wrong tie master" in s and "check_placement" in s
    with pytest.raises(ValueError):g.program([edit(),edit()])
    with pytest.raises(ValueError):g.program([edit()],"/a/[x]/gap_close.tcl")


@pytest.mark.parametrize("key,bad", [
    ("x",0),("y",False),("dx",1),("dx",216),("dx",54.),("inst","a;bad"),("master","INV")])
def test_reject_malformed(key,bad):
    with pytest.raises(ValueError):g.program([{**edit(),key:bad}])


MARKER=b"block 10000\nGATE.S.3\n1 1 1 date\nRule File Pathname: run.svrf\np 1 4\n2330 90\n2530 90\n2530 9000\n2330 9000\n"


def test_markers():
    assert g.markers(MARKER,1)==[243]
    for x in (True,0,2,6):
        with pytest.raises(ValueError):g.markers(MARKER,x)
    for x in (MARKER*2,MARKER.replace(b"2530",b"2531"),MARKER.replace(b"10000",b"1000"),
              MARKER.replace(b"9000",b"400"),MARKER.replace(b"p 1",b"e 1")):
        with pytest.raises(ValueError):g.markers(x,1)


@pytest.mark.parametrize("tag,columns,expected",[
    ("X20338",1073,[(59103,54),(59697,-54)]),("N00213",1258,[(58077,54)])])
def test_prior_physical_markers(tag,columns,expected):
    if not os.environ.get("R2G_R71_EDGES"):
        pytest.skip("private archived physical markers not mounted")
    d = Path(os.environ["R2G_R71_EDGES"])
    r = d/"edge"/tag
    pairs=json.loads((d/"portable/logs"/f"pre-{tag}.edges.json").read_bytes())["columns"]
    xs=g.markers((r/"drc_results.db").read_bytes(),len(expected))
    steps=g.plan((r/"6_final.def").read_text(),pairs,xs)
    assert len(pairs)==columns
    assert [(a["marker"],a["dx"]) for a in steps]==expected
