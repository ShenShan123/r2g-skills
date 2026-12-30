"""Offline coverage, unit accounting and leakage checks for the RSI screen."""
from copy import deepcopy
from hashlib import sha256
import json

import pytest

from r2g_agent import rsi_acquisition as acq


def requests(*, platform="asap7", **extra):
    raw = [dict(kind="negative_transfer", context="UM|setup", cells=n, families=[], **extra)
           for n in (190, 250)]
    raw.append(dict(kind="missing_control", context="GATE+UM|setup", cells=660,
                    families=[], **extra))
    return acq.plan_acquisition(raw, platform=platform)["requests"]


def row(i, cells=205, *, mixed=False, **kw):
    rules = {"M5.S.4": 1, "GATE.X": int(mixed)}
    baseline = dict(period=100, setup_tns=-300, setup_wns=-34, hold_wns=5,
                    drc_rules=rules, drc_violations=sum(rules.values()), lvs="clean")
    return dict(dict(case=f"D{i}", family=f"proj{i}", cells=cells, metrics=baseline,
                     platform="asap7", signed=True, eligible=True), **kw)


def queue(rows, *, reqs=None, limit=32, **options):
    return acq.screen_queue(reqs or requests(), rows, limit=limit, max_cells=2500, **options)


def test_overlapping_windows_are_covered_once_and_do_not_spend_an_extra_slot(monkeypatch):
    def forbidden(*a, **kw):
        pytest.fail("offline preview accessed a host or repository")
    for name in ("macro_catalog", "search", "fetch"):
        monkeypatch.setattr(acq.rtl_search, name, forbidden)
    rows = [row(1, 144), row(2, 660, mixed=True), row(3, 205), row(4, 312)]
    q = queue(rows, limit=2)
    assert [r["case"] for r in q["selected"]] == ["D3", "D2"]
    assert q["covered_request_indices"] == [0, 1, 2]
    assert q["selected"][0]["in_range"] == [0, 1] and q["unselected_rows"] == 2
    assert q["votes"] == 0 and q["needs_baseline_verification"] and not q["promotion_authorized"]
    assert all(v["hold_wns_only"] for v in q["selected"])
    # Neither order nor an outcome column is available to a priority decision.
    assert q == queue([dict(r, score=100, after={"setup_tns": 0}) for r in rows[::-1]], limit=2)
    assert q == json.loads(json.dumps(q))
    assert not acq.matches_acquisition(requests()[0], family="proj3", platform="asap7",
                                       metrics=rows[2]["metrics"], cells=205)


def test_cross_request_exclusions_forks_aliases_and_duplicate_ids():
    req = requests()
    req[-1]["families"] = [sha256(b"proj1").hexdigest()]
    selected = [row(1), row(2, family="org/SEEN.git"), row(3, family="https://github.com/fork/New"),
                row(4, family="another/NEW.git"), row(5, family=sha256(b"new").hexdigest())]
    q = queue(selected, reqs=req, exclude_families=["vendor/seen"])
    assert len(q["selected"]) == 1
    assert q["rejected"] == dict(excluded_family=2, same_family=2)
    assert len(q["selected"]) + sum(q["rejected"].values()) + q["unselected_rows"] == q["rows"]
    with pytest.raises(ValueError, match="duplicate"):
        queue(selected + [row(1)])


def test_size_transfer_is_opt_in_balanced_and_never_relaxes_other_dimensions():
    req = requests(rtl_loc=120, macro_count=0, has_testbench=False)
    rows = [dict(row(i, n), rtl_loc=110, macro_count=0, has_testbench=False)
            for i, n in enumerate([195, 205, 510, 621, 1200, 1300])]
    rows += [dict(rows[-1], case=f"x{i}", family=f"x{i}", **edits) for i, edits in enumerate(
        [dict(rtl_loc=None), dict(macro_count=None), dict(has_testbench=None), dict(has_testbench=True),
         dict(macro_count=1), dict(rtl_loc=40), dict(macro_count=False), dict(has_testbench=0)])]
    strict = queue(rows, reqs=req)
    assert {v["cells"] for v in strict["selected"]} == {195, 205}
    expanded = queue(rows, reqs=req, allow_size_shift=True)
    assert len(expanded["selected"]) == 6
    first = expanded["selected"][:3]
    assert first[0]["in_range"] == [0, 1]
    assert {v["size_tier"] for v in first[1:]} == {1, 2}
    assert all(v["size_shift"] == [0, 1] for v in first[1:])
    outside = queue(rows[2:], reqs=req, allow_size_shift=True)
    assert len(outside["selected"]) == 4 and not outside["covered_request_indices"]
    assert all(not v["in_range"] for v in outside["selected"])


def test_pending_screen_requires_credible_signs_and_measured_cells():
    rows = [row(i, **edits) for i, edits in enumerate((
        dict(cells=0), dict(cells=3000), dict(cells=None), dict(signed=None), dict(eligible=1),
        dict(platform="nangate45"), dict(cells=True)))]
    for i, bad in enumerate([dict(hold_wns=1e42), dict(hold_wns=None), dict(hold_tns=-4),
                             dict(setup_wns=float("nan")), dict(setup_tns=-9), dict(drc_violations=42),
                             dict(setup_tns=0), dict(lvs="missing"), dict(period=-1)], 11):
        rows.append(row(i, metrics=dict(row(i)["metrics"], **bad)))
    q = queue(rows, allow_size_shift=True)
    assert not q["selected"] and sum(q["rejected"].values()) == len(rows)


def test_r22_boundary_and_signed_hold():
    rows = [row(1, 491), row(2, 522, mixed=True), row(3, 190), row(4, 188)]
    rows[0]["metrics"]["hold_tns"] = 0
    rows[2]["metrics"]["setup_wns"] = -30
    rows[3]["metrics"]["hold_wns"] = -0.01
    q = queue(rows, context="UM|setup", allow_size_shift=True, min_setup_ratio=.30)
    assert [v["case"] for v in q["selected"]] == ["D1"]
    assert not q["selected"][0]["hold_wns_only"]


def test_caps_platform_and_tampered_plan_rejected():
    for invalid in [dict(limit=0), dict(limit=True), dict(allow_size_shift=1), dict(min_setup_ratio=-1),
                    dict(context="unknown"), dict(min_setup_ratio=float("inf"))]:
        with pytest.raises(ValueError):
            queue([row(1)], **invalid)
    req = requests()
    forged = deepcopy(req)
    forged[0]["search"]["filters"]["max_cells"] = 5000
    with pytest.raises(ValueError, match="inconsistent"):
        queue([row(1)], reqs=forged)
    with pytest.raises(ValueError, match="mixed"):
        queue([row(1)], reqs=req + requests(platform="nangate45"))


def test_screening_waves_exclude_all_ancestors_and_keep_frozen_inputs(tmp_path, monkeypatch):
    from r2g_agent import rsi_evidence as ev
    from tools import rsi_pool24 as cli

    def write(name, obj):
        path = tmp_path / name
        path.write_text(json.dumps(obj))
        return path

    rows = []
    for i in range(11):
        rows.append(dict(id=f"D{i}", family=f"proj{i}", signed=True, eligible=True, synth_cells=200,
                         baseline_metrics=dict(row(i)["metrics"], lvs="CORRECT")))
    split = write("split.json", dict(train=["proj1"], validation=["proj2"], protected=["proj3"]))
    devset = write("screen.json", dict(excluded_families=["proj4"], designs=rows))
    monkeypatch.setattr(ev, "ASAP7_SPLIT", sha256(split.read_bytes()).hexdigest())
    monkeypatch.setattr(cli, "ASAP7_SPLIT", ev.ASAP7_SPLIT)
    monkeypatch.setattr(cli, "DEVSET", sha256(devset.read_bytes()).hexdigest())
    data = dict(schema="r2g-rsi-development-1", history=dict(known_families=["proj5"], sha256=cli.HISTORY_SHA256),
                evidence=[dict(family="proj6")], acquisition=dict(platform="asap7", requests=requests()))
    report = write("report.json", dict(data, digest=ev.digest(data)))
    common = dict(devset=devset, split=split, report=report, max_cells=1000)
    a = write("a.json", cli.preview(**common, limit=2, exclude_family=["proj7"]))
    b = write("b.json", cli.preview(**common, limit=1, exclude_queue=[a]))
    c = cli.preview(**common, limit=2, exclude_queue=[b])
    assert len(c["selected"]) == 1
    selected = {v["family"] for group in (json.loads(a.read_text()), json.loads(b.read_text()), c)
                for v in group["selected"]}
    assert selected == {"proj0", "proj8", "proj9", "proj10"}
    old = json.loads(b.read_text())
    old["selected"].clear()
    b.write_text(json.dumps(old))
    with pytest.raises(ValueError, match="previous queue"):
        cli.preview(**common, limit=2, exclude_queue=[b])
    report.write_text(json.dumps(dict(data, digest="changed")))
    with pytest.raises(ValueError, match="invalid development report"):
        cli.preview(**common, limit=2)
