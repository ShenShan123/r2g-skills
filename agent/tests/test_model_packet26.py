"""The model sees a bounded sample. The compiler still checks all measurements."""
import json

import pytest

from r2g_agent import harness_evolution as he, harness_models as hm, rsi_evidence as ev
from test_harness_evolution import project


def program(group=0, **kwargs):
    return dict(scheduler="serial",rules=[dict(group=group,when=[],focus="drc")],**kwargs)


def test_build_coverage_and_exact_local_maps():
    obj=he.Evolution()
    for scope in range(60):
        for _ in range(20 if scope==0 else 3):
            i=len(obj.rows)
            p=project(i,seconds=i+1)
            p["scope"]=ev.digest(["build",scope])
            obj.observe(he.episode(p))
    data,keys=hm.packet(obj)
    assert hm.packet(obj)==(data,keys)
    raw=json.dumps(data,separators=(",",":"))
    assert len(raw)<=hm._PACKET_CHARS and not any(r["case"] in raw or r["scope"] in raw for r in obj.rows)
    assert 8<len(keys)<60 and data["sampling"]["available_groups"]==60
    assert 4<len(data["entry_groups"])<60 and data["sampling"]["available_scopes"]==60
    # The newest build and the large old one compete independently of hash order.
    for row in [obj.rows[0],obj.rows[-1]]:
        assert row["key"] in keys
    for i,card in enumerate(data["groups"]):
        assert card["group"]==i and len(card["observations"])>=he.DISCOVERY
        assert all(obj.rows[x[-3]-1]["key"]==keys[i] for x in card["observations"])
    for i,card in enumerate(data["entry_groups"]):
        assert card["scope"]==i and len(card["observations"])>=he.DISCOVERY
        first,second=hm.compile_rules(obj,program(i%len(keys),first=dict(scope=i,weights=[1,0,0,0])))
        assert first["entry_scope"]==obj.rows[card["observations"][0][0]-100]["scope"]
        assert second["key"]==keys[i%len(keys)]
    with pytest.raises(ValueError,match="initial priority"):
        hm.compile_rules(obj,program(first=dict(scope=len(data["entry_groups"]),weights=[1,0,0,0])))
    with pytest.raises(ValueError,match="unknown scope"):
        hm.compile_rules(obj,program(len(keys)))


def test_unshown_win_vetoes_a_rule_even_with_visible_support():
    obj=he.Evolution()
    for i in range(403):
        obj.observe(he.episode(project(i,win=i<400,endpoints=1 if i==0 or i>=400 else 30,seconds=i+1)))
    data,_=hm.packet(obj)
    card,=data["groups"]
    assert (card["history_size"],card["improved"])==(403,400)
    shown=card["observations"]
    assert [r[-2] for r in shown if r[2]==1]==[0,0,0]
    assert shown[0][-3]==201  # Typical successful cost, not the slowest branch.
    proposed=program()
    proposed["rules"][0]["when"]=[["setup_endpoints","<=",1]]
    with pytest.raises(ValueError,match="historical counterexample"):
        hm.compile_rules(obj,proposed)


def test_initial_regression_not_lost_in_recent_successes():
    obj=he.Evolution()
    p=project(0)
    first=p["slots"][0]
    first["metrics"]["setup_tns"]=-200
    first.update(score=None,valid=False)
    obj.observe(he.episode(p))
    for i in range(1,301):
        obj.observe(he.episode(project(i)))
    card,=hm.packet(obj)[0]["entry_groups"]
    assert card["history_size"]==301 and card["improved"]==300
    assert any(r[-3] is None and r[-1]==["setup_tns"] for r in card["observations"])


def test_entry_coordinates_cannot_transmit_raw_text():
    obj=he.Evolution()
    for i in range(3):
        obj.observe(he.episode(project(i)))
    obj.rows[0]["initial"]["entry"]["markers"]="not numeric"
    with pytest.raises(ValueError,match="invalid entry feature"):
        hm.packet(obj)
