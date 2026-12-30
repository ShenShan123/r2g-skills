"""Offline RSI acquisition tests including the real job submit and reserve path."""
from hashlib import sha256
import json

import pytest

from r2g_agent import pipeline, rsi_acquisition as acq, rtl_search, tools
from r2g_agent.jobs import JobStore


def gap(**edits):
    return dict({"kind": "sparse", "context": "UM|setup", "families": ["seen"]}, **edits)


def plan(**features):
    return acq.plan_acquisition([gap(**features)], platform="nangate45")["requests"][0]


def baseline(**edits):
    return dict({"drc_rules": {"M5.S.4": 2, "M6.S.4": 1, "GATE.S.3": 0}, "drc_violations": 3,
                 "setup_tns": -1, "hold_tns": 0, "lvs": "clean"}, **edits)


def test_offline_plan_orders_and_merges_without_losing_exclusions(monkeypatch):
    monkeypatch.setattr(rtl_search, "search", lambda **kw: pytest.fail("unexpected search"))
    monkeypatch.setattr(rtl_search, "macro_catalog", lambda _: pytest.fail("unexpected host query"))
    gaps = [gap(), gap(kind="interaction", families=["i"]), gap(kind="interaction", families=["j"]),
            gap(kind="negative_transfer", cells=1000, rtl_loc=80, has_testbench=False, macro_count=2),
            gap(kind="missing_control", families=["control"])]
    result = acq.plan_acquisition(gaps, platform="asap7", limit=2, exclude_families=["protected"])
    assert [r["kind"] for r in result["requests"]] == ["negative_transfer", "interaction"]
    assert result["deferred"] == 2
    assert result["requests"][0]["families"] == ["control", "i", "j", "protected", "seen"]
    assert result["requests"][0]["search"] == {
        "keyword": "", "platform": "asap7",
        "filters": {"min_cells": 1000, "max_cells": 1250, "min_rtl_loc": 60, "max_rtl_loc": 100,
                    "macros": "required", "min_macros": 2, "max_macros": 2, "testbench": "absent"}}
    assert json.loads(json.dumps(result)) == result
    assert result == acq.plan_acquisition(gaps[::-1], platform="asap7", limit=2,
                                          exclude_families=["protected"])
    assert plan(cells=999)["search"]["filters"]["max_cells"] == 999
    assert plan(has_testbench=None, macro_count=None)["search"]["filters"] == {}


@pytest.mark.parametrize("edits", [{"cells": 0}, {"macro_count": -1}, {"rtl_loc": False},
                                   {"cells": 0.5}, {"has_testbench": 1}, {"families": "seen"},
                                   {"families": [""]}, {"kind": "other"}, {"context": "UM\n"}])
def test_invalid_gap_rejected(edits):
    with pytest.raises(ValueError):
        plan(**edits)


def test_discovery_skips_donors_duplicates_and_skipped_rows(monkeypatch):
    blocked = sha256(b"jt51").hexdigest()
    request = plan(families=["org/RV32", blocked], macro_count=0, cells=250)
    calls = []

    def search(**kwargs):
        calls.append(kwargs)
        return [dict(url="https://github.com/" + repo, skip=repo == "x/broken")
                for repo in ("fork/JT51.git", "test/rv32", "x/broken", "x/new", "y/new", "x/next")]

    monkeypatch.setattr(rtl_search, "search", search)
    monkeypatch.setattr(rtl_search, "fetch", lambda *a, **kw: pytest.fail("unexpected fetch"))
    rows = acq.search_acquisition(request, count=6)
    assert [r["url"] for r in rows] == ["https://github.com/x/new", "https://github.com/x/next"]
    assert calls == [dict(request["search"], count=6)]


def test_observed_context_rechecks_exclusions_and_filters():
    request = plan(cells=500, macro_count=0, has_testbench=False, rtl_loc=120)
    values = dict(family="org/new", platform="nangate45", metrics=baseline(), cells=500,
                  macro_count=0, has_testbench=False, rtl_loc=105)
    assert acq.matches_acquisition(request, **values)
    for bad in (dict(family="fork/seen"), dict(family=sha256(b"seen").hexdigest()),
                dict(platform="asap7"), dict(cells=6000),
                dict(cells=None), dict(rtl_loc=None), dict(has_testbench=0), dict(has_testbench=True),
                dict(macro_count=None), dict(macro_count=1), dict(macro_count=-1),
                dict(metrics=baseline(hold_tns=-1)), dict(metrics=baseline(drc_violations=0)),
                dict(metrics=baseline(setup_tns=float("nan"))), dict(metrics=baseline(lvs="missing"))):
        assert not acq.matches_acquisition(request, **dict(values, **bad)), bad
    assert acq.measured_context(baseline(drc_rules={"GATE.S.3": 1, "M7.S.5": 2}, hold_tns=-1)) == (
        "GATE+UM|setup|hold")
    assert acq.measured_context(baseline(drc_rules={}, drc_violations=0)) == "timing_only|setup"


def test_macro_request_live_requires_bindable_catalog_but_offline_matching_does_not(monkeypatch):
    request = plan(macro_count=2)
    monkeypatch.setattr(rtl_search, "macro_catalog", lambda _: {})
    with pytest.raises(ValueError, match="catalog"):
        acq.search_acquisition(request)
    assert acq.matches_acquisition(request, platform="nangate45", metrics=baseline(),
                                   family="x", macro_count=2)


def test_submission_refuses_inconsistent_or_unauthorized_inputs(monkeypatch):
    monkeypatch.setattr(tools, "start_job", lambda **kwargs: pytest.fail("unexpected submission"))
    request = plan(cells=400)
    new = ["https://github.com/x/new"]
    for urls in ([], ["file:///tmp/repo"], ["https://github.com/x/seen"], new + ["https://gitlab.com/o/NEW"]):
        with pytest.raises(ValueError):
            acq.start_acquisition(request, repositories=urls)
    with pytest.raises(ValueError):
        acq.start_acquisition(request, repositories=new, max_attempts=0)
    request["search"]["filters"].clear()
    with pytest.raises(ValueError, match="inconsistent"):
        acq.start_acquisition(request, repositories=new)


def test_explicit_source_handoff_reaches_collection_without_other_downloads(tmp_path, monkeypatch):
    request = plan(macro_count=0, has_testbench=False, cells=500)
    p = pipeline.Pipeline(JobStore(), workers=1, min_free_gb=0, ingest=False)
    monkeypatch.setattr(p, "_watch_job", lambda jid: None)
    monkeypatch.setattr(p.pool, "submit", lambda *args, **kwargs: None)
    monkeypatch.setattr(tools.RT, "pipeline", p)
    monkeypatch.setattr(tools, "replay_map", lambda: {})
    monkeypatch.setattr(rtl_search, "macro_catalog", lambda _: {})
    calls = []

    def fetch(url, filters, platform, *, usable_only, max_listed):
        calls.append(url)
        assert filters == request["search"]["filters"] and platform == "nangate45"
        assert usable_only and max_listed is None
        src = tmp_path / "src"
        src.mkdir()
        (src / "rtl.v").write_text("module top(input clk, output y); assign y=clk; endmodule\n")
        return dict(repo="org/fresh", designs=rtl_search.designs_in(src, filters=filters))

    monkeypatch.setattr(rtl_search, "fetch", fetch)
    urls = ["https://github.com/org/fresh", "https://github.com/org/reserve"]
    try:
        result = acq.start_acquisition(request, repositories=urls, max_attempts=2, minutes_per_design=5)
        assert calls == []
        p._replenish(result["job_id"])
        job = p.store.job(result["job_id"])
        assert calls == urls[:1]
        assert len(job["designs"]) == 1
        assert job["spec"]["output"] == "signoff"
        assert job["spec"]["collection"]["minutes_per_design"] == 5
        assert job["spec"]["collection"]["max_attempts"] == 2
    finally:
        p.pool.shutdown()
