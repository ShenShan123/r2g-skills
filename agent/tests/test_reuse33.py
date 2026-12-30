"""Checkpoint copies use tiny fabricated files. No EDA invocation or model."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import os
from pathlib import Path

import pytest

from r2g_agent import harness_reuse33 as reuse


def spec(**updates):
    fields = dict(stage="4_cts", top="cpu_top", sources={"rtl/a.v": "a"*64},
                  sdc="b"*64, tools={"orfs": "c"*64, "openroad": "d"*64},
                  options={"tech_lef": "1"*64, "ABC_AREA": "1", "cores": 4})
    return reuse.context(**dict(fields, **updates))


@pytest.fixture
def sealed(tmp_path):
    src, dst = tmp_path/"result", tmp_path/"out"/"results"
    src.mkdir()
    (src/"4_1_cts.odb").write_bytes(b"database")
    (src/"4_cts.odb").symlink_to("4_1_cts.odb")
    (src/"4_cts.sdc").write_bytes(b"constraints")
    (src/"6_final.gds").write_bytes(b"not part of this stage")
    manifest = reuse.seal(src, spec())
    return src, dst, manifest, reuse.digest(manifest)


def test_copy_is_independent(sealed):
    src, dst, manifest, key = sealed
    result = reuse.restore(src, dst, spec(), json.loads(json.dumps(manifest)), expected=key)
    assert result["hit"] and result["seconds"] >= 0
    assert result["files"] == {p.name: reuse.file_digest(p) for p in dst.iterdir()}
    assert set(result["files"]) == {"4_cts.sdc", "4_cts.odb"}
    assert not (dst/"4_cts.odb").is_symlink()
    (dst/"4_cts.odb").write_bytes(b"mutated")
    assert (src/"4_1_cts.odb").read_bytes() == b"database"


@pytest.mark.parametrize("change", [
    {"top":"other"}, {"stage":"3_place"}, {"sources":{"rtl/a.v":"4"*64}},
    {"sources":{"b.v":"a"*64}}, {"sdc":"e"*64}, {"tools":{"openroad":"d"*64}},
    {"options":{"tech_lef":"2"*64,"ABC_AREA":"1","cores":4}},
    {"options":{"tech_lef":"1"*64,"ABC_AREA":"0","cores":4}},
    {"options":{"tech_lef":"1"*64,"ABC_AREA":"1","cores":4.0}},
])
def test_upstream_changes_are_misses(sealed,change):
    src, dst, manifest, key = sealed
    assert not reuse.restore(src,dst,spec(**change),manifest,expected=key)["hit"]
    assert not dst.exists()


@pytest.mark.parametrize("change", [
    {"top":"a b"}, {"stage":"other"}, {"sources":{}}, {"sdc":False}, {"tools":{}},
    {"options":{}}, {"options":{"key":float("nan")}}, {"options":{1:"one"}},
])
def test_invalid_context(change):
    with pytest.raises(ValueError):
        spec(**change)


def test_options_are_copied():
    options={"seed":1,"libs":["foo"]}
    p=spec(options=options)
    options["libs"].append("bar")
    assert p["options"] == {"seed":1,"libs":["foo"]}


@pytest.mark.parametrize("change", ["remove", "empty", "different", "forge", "manifest",
                                    "outside", "chain", "link_dir", "fifo"])
def test_modified_artifacts_never_leave_a_partial_result(sealed, change):
    src, dst, manifest, key = sealed
    f = src/"4_cts.sdc"
    f.unlink()
    if change == "different":
        f.write_bytes(b"changed")
    elif change == "empty":
        f.touch()
    elif change == "forge":
        f.write_bytes(b"changed")
        manifest["files"][f.name] = reuse.file_digest(f)
    elif change == "manifest":
        f.write_bytes(b"constraints")
        del manifest["files"][f.name]
        key = reuse.digest(manifest)
    elif change in ("outside", "chain"):
        other=src.parent/"other"
        other.write_bytes(b"constraints")
        if change=="chain":
            link=src/"link"
            link.symlink_to(other)
            f.symlink_to(link.name)
        else:
            f.symlink_to(other)
    elif change == "link_dir":
        f.write_bytes(b"constraints")
        link=src.parent/"link"
        link.symlink_to(src)
        src=link
    elif change == "fifo":
        os.mkfifo(f)
    result = reuse.restore(src,dst,spec(),manifest,expected=key)
    assert not result["hit"] and result["files"]=={} and not dst.exists()
    assert not list(dst.parent.glob(".restore-*"))


@pytest.mark.parametrize("extra",[["../x"],[".hidden"],["4_cts.sdc"],["/tmp/file"],"wrong"])
def test_extra_names(sealed,extra):
    with pytest.raises(ValueError):
        reuse.seal(sealed[0],spec(),extra=extra)


def test_matching_extra_required(sealed):
    src,dst,_,_=sealed
    (src/"netlist.v").write_bytes(b"source")
    extra=["netlist.v"]
    m=reuse.seal(src,spec(),extra=extra)
    assert not reuse.restore(src,dst,spec(),m,expected=reuse.digest(m))["hit"]
    assert reuse.restore(src,dst,spec(),m,expected=reuse.digest(m),extra=extra)["hit"]
    assert (dst/"netlist.v").read_bytes()==b"source"


def test_no_existing_output_or_writes_in_source(sealed):
    src,dst,m,key=sealed
    dst.mkdir(parents=True)
    for path in (dst,src/"new"):
        assert not reuse.restore(src,path,spec(),m,expected=key)["hit"]
    assert list(dst.iterdir())==[] and not (src/"new").exists()


def test_exclusive_restore(sealed):
    src,dst,m,key=sealed
    with ThreadPoolExecutor(4) as pool:
        hits=list(pool.map(lambda _:reuse.restore(src,dst,spec(),m,expected=key)["hit"],range(4)))
    assert hits.count(True)==1 and reuse.seal(dst,spec())==m


def test_copy_error_cleanup(monkeypatch,sealed):
    src,dst,m,key=sealed
    orig=Path.rename
    def fail(self,other):
        if self.name=="4_cts.sdc":
            raise OSError("failure during publish")
        return orig(self,other)
    monkeypatch.setattr(Path,"rename",fail)
    assert not reuse.restore(src,dst,spec(),m,expected=key)["hit"]
    assert not dst.exists()


def test_deduplicate_and_charge_even_overrun():
    budget=reuse.Budget(60)
    with ThreadPoolExecutor(5) as pool:
        records=list(pool.map(lambda _:budget.reserve("place",40),range(5)))
    assert records.count(True)==1
    assert not budget.reserve("cts",21) and budget.remaining==20
    budget.finish("place",10)
    assert not budget.reserve("place",30)
    assert budget.reserve("cts",50)
    budget.finish("cts",55)
    assert budget.remaining==0 and budget.summary()["charged_s"]==65
    with pytest.raises(ValueError):
        budget.finish("cts",1)
    assert not budget.reserve("other",1)


@pytest.mark.parametrize("invalid", [True,-1,float("nan"),float("inf"),"2"])
def test_no_bad_charges(invalid):
    with pytest.raises(ValueError):
        reuse.Budget(invalid)
    b=reuse.Budget(10)
    with pytest.raises(ValueError):
        b.reserve("a",invalid)
    assert b.reserve("a",1)
    with pytest.raises(ValueError):
        b.finish("a",invalid)
    assert b.remaining==9


def test_partial_archive_rejected(tmp_path):
    (tmp_path/"early.json").write_text("{}")
    with pytest.raises(ValueError):
        reuse.study(tmp_path)
