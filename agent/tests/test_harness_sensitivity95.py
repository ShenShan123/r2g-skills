"""Bounded probe scheduling and the one approved ASAP7 library alias. No EDA."""
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path

import pytest

from r2g_agent import harness_sensitivity95 as h

arc = h.arc
BASE = dict(setup_tns=-20.,setup_wns=-4.,hold_tns=0.,hold_wns=2.)
ALIAS = "lib/NLDM/asap7sc7p5t_SIMPLE_RVT_FF_nldm_211120.lib.gz"
TARGET = "asap7sc7p5t_SIMPLE_RVT_FF_nldm_250407.lib.gz"
PIN = "0c93d44fcc6a30182d71031997771ea3fc0d09235201e9252f71daf48a1c7a38"


def pool(n):
    return [dict(index=i,leaf=f"_{i}_",master="NOR2x1"+arc.SUFFIX,target="NOR2x2"+arc.SUFFIX)
            for i in range(n)]


def row(ids,**measurement):
    return dict(ids=ids,rc=0,error=None,observed=dict(BASE,**measurement))


def test_empty_short_and_long_schedules_cover_distinct_positions_deterministically():
    assert h.plan([],BASE,[])==dict(next_ids=None,selected=None,best_probe=None,reason="insufficient_margin")
    for n in (1,20,32,33,50):
        options = pool(n)
        saved = deepcopy(options)
        singles = h.singles(options)
        assert options==saved and singles==h.singles(options)
        assert singles[:20]==[[i] for i in range(min(20,n))]
        assert len(singles)==len({i for i, in singles})==min(n,32)
        if n>20:
            assert singles[20]==[n-1]
    # Ties in path distance retain input order, not lexical instance order.
    opts = pool(22)
    opts[21]["index"] = opts[20]["index"]
    assert h.singles(opts)[-2:]==[[20],[21]]


@pytest.mark.parametrize("bad",[True,-1,1.0,None])
def test_bad_arc_position_or_repeated_action(bad):
    opts = pool(2)
    opts[-1]["index"] = bad
    with pytest.raises(ValueError):
        h.singles(opts)
    with pytest.raises(ValueError):
        h.singles([opts[0],opts[0]])


def test_positive_hold_and_exact_margin_are_both_required():
    assert h.MARGIN_PS==1.
    opts = pool(4)
    rows = [row([0],setup_tns=0.,setup_wns=.99999),
            row([1],setup_tns=0.,setup_wns=1.,hold_wns=0.),
            row([2],setup_tns=0.,setup_wns=5.,hold_wns=-.1,hold_tns=-.1)]
    assert h.plan(opts,BASE,rows)==dict(next_ids=[3],selected=None,reason="measure")
    rows.append(row([3],setup_tns=0.,setup_wns=1.,hold_wns=.001))
    assert h.plan(opts,BASE,rows)==dict(next_ids=None,selected=3,reason="predicted_margin")
    with pytest.raises(ValueError,match="continued"):
        h.plan(pool(5),BASE,rows+[row([4])])


def test_no_gain_or_unsafe_measurement_never_buys_a_bundle():
    rows = [row([0]),row([1],setup_tns=-10.,setup_wns=-5.),
            row([2],setup_tns=-19.,hold_wns=0.),row([3],setup_tns=-21.)]
    result = h.plan(pool(4),BASE,rows)
    assert result["reason"]=="insufficient_margin"
    assert result["selected"] is result["next_ids"] is None
    with pytest.raises(ValueError):
        h.plan(pool(4),BASE,rows+[row([0,1])])


def test_only_best_variant_of_same_leaf_enters_a_bundle():
    opts = pool(4)
    for i,size in enumerate(("3","4")):
        opts[i] = dict(leaf="input9",index=0,master="BUFx2"+arc.SUFFIX,target="BUFx"+size+arc.SUFFIX)
    rows = [row([0],setup_tns=-10.),row([1],setup_tns=-8.),row([2],setup_tns=-12.),row([3])]
    assert h.plan(opts,BASE,rows)["next_ids"]==[1,2]
    rows[0]["observed"]["setup_tns"] = -8.
    assert h.plan(opts,BASE,rows)["next_ids"]==[0,2]
    with pytest.raises(ValueError):
        h.plan(opts,BASE,rows+[row([0,1,2])])


def test_frozen_additive_spaced_prefix_and_leave_one_out_groups_are_bounded():
    opts = pool(45)
    rows = [row(ids,setup_tns=-10.,setup_wns=-3.) for ids in h.singles(opts)]
    groups = []
    while True:
        plan = h.plan(opts,BASE,rows)
        assert plan["selected"] is None
        ids = plan["next_ids"]
        if ids is None:
            break
        assert len(groups)<12 and ids not in groups and 1<len(ids)<=16 and ids==sorted(set(ids))
        assert arc.validate([opts[i] for i in ids],opts)
        groups.append(ids)
        rows.append(row(ids,setup_tns=-5.,setup_wns=-1.))
    assert groups[:5]==[list(range(16)),list(range(0,16,2)),list(range(8)),list(range(4)),[0,1]]
    assert groups[5]==list(range(15))
    assert len(groups)==12 and len(rows)==44
    assert plan["best_probe"]==32 and plan["reason"]=="insufficient_margin"
    with pytest.raises(ValueError):
        h.plan(opts,BASE,rows+[row([1,2])])
    rows[32] = row(groups[0],setup_tns=0.,setup_wns=1.2)
    assert h.plan(opts,BASE,rows[:33])==dict(next_ids=None,selected=32,reason="predicted_margin")


@pytest.mark.parametrize("edit",[dict(ids=[False]),dict(ids=[1]),dict(ids=[]),dict(rc=False),
    dict(rc=124),dict(error="late"),dict(observed=None),dict(observed={})])
def test_unpaid_malformed_or_out_of_order_probe_never_votes(edit):
    with pytest.raises(ValueError):
        h.plan(pool(2),BASE,[dict(row([0]),**edit)])


@pytest.mark.parametrize("edit",[dict(setup_tns=1.),dict(setup_wns=0.),dict(hold_wns=-1.),
    dict(hold_tns=-2.),dict(setup_tns=True),dict(hold_wns=float("inf")),
    dict(setup_wns=float("nan")),dict(hold_wns=1e30),dict(setup_wns=-21.),dict(unexpected=3)])
def test_invalid_timing_never_enters_a_decision(edit):
    with pytest.raises(ValueError):
        h.plan(pool(1),dict(BASE,**edit),[])
    with pytest.raises(ValueError):
        h.plan(pool(1),BASE,[row([0],**edit)])


def test_clean_or_hold_limited_base_is_not_a_setup_only_case():
    for edit in (dict(setup_wns=0.,setup_tns=0.),dict(hold_wns=0.),dict(hold_wns=-.1,hold_tns=-1.)):
        with pytest.raises(ValueError):
            h.plan(pool(1),dict(BASE,**edit),[])


@pytest.fixture
def alias(tmp_path):
    source = tmp_path/ALIAS
    target = source.with_name(TARGET)
    source.parent.mkdir(parents=True)
    target.write_bytes(b"synthetic content, not the pinned library")
    source.symlink_to(TARGET)
    return tmp_path,source,target


def test_one_allowed_alias_still_uses_the_original_digest(alias,monkeypatch):
    kit,_,target = alias
    # First verify the *real* digest guard, then inspect which path it receives.
    with pytest.raises(ValueError,match="artifact mismatch"):
        arc._liberty(kit,ALIAS,PIN)
    seen = []
    def observe(path,sha):
        seen.append((path,sha))
        return b"checked"
    monkeypatch.setattr(arc.ph,"_read",observe)
    assert arc._liberty(kit,ALIAS,PIN)==b"checked"
    assert seen==[(target,PIN)]


def test_direct_regular_file_keeps_normal_integrity_check(alias):
    kit,source,target = alias
    source.unlink()
    target.rename(source)
    digest = sha256(source.read_bytes()).hexdigest()
    assert arc._liberty(kit,ALIAS,digest)==source.read_bytes()
    with pytest.raises(ValueError,match="artifact mismatch"):
        arc._liberty(kit,ALIAS,PIN)


@pytest.mark.parametrize("fault",["name","digest","absolute","other","chained","linked_parent"])
def test_other_aliases_are_rejected_before_reading_bytes(alias,monkeypatch,fault):
    kit,source,target = alias
    name,digest = ALIAS,PIN
    if fault=="name":
        name = ALIAS.replace("SIMPLE","OTHER")
        source.rename(kit/name)
    elif fault=="digest":
        digest = sha256(target.read_bytes()).hexdigest()
    elif fault in ("absolute","other"):
        source.unlink()
        source.symlink_to(target if fault=="absolute" else "other.lib.gz")
    elif fault=="chained":
        sibling = target.with_name("second.lib.gz")
        target.rename(sibling)
        target.symlink_to(sibling.name)
    else:
        link = kit/"redirect"
        link.symlink_to(kit,target_is_directory=True)
        kit = link
    monkeypatch.setattr(arc.ph,"_read",lambda *args:pytest.fail("unapproved alias reached reader"))
    with pytest.raises(ValueError):
        arc._liberty(kit,name,digest)


@pytest.mark.skipif(not os.environ.get("R2G_ARC95_KIT") or not os.environ.get("R2G_ARC95_PORTABLE"),
                    reason="optional Q00015 and pinned RVT Liberty checks")
def test_replay_q00015_and_full_library_preflight():
    kit = Path(os.environ["R2G_ARC95_KIT"])
    data = arc._liberty(kit,ALIAS,PIN)
    assert sha256(data).hexdigest()==PIN
    folder = Path(os.environ["R2G_ARC95_PORTABLE"])/"readings/Q00015/initial"
    src = json.loads((folder/"result.json").read_bytes())["structural"]
    opts = arc.candidates(src["candidate"],(folder/"6_finish.rpt").read_bytes())
    assert len(arc.library(kit,opts))==len(opts)==41
    assert h.singles(opts)==[[i] for i in [*range(20),26,27,32,36,20,21,22,23,24,25,28,29]]
    assert h.plan(opts,src["audit"]["observed"],[])["next_ids"]==[0]
