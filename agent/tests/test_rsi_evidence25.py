"""Regression probes for archived decisions. All test data are synthetic."""
import json

import pytest

from r2g_agent import rsi_challenge as ch, rsi_evidence as ev, rsi_timeline as timeline
from test_rsi_challenge import _make_panel, run
from test_rsi_develop import h, measured, save
from test_rsi_evidence import reading


@pytest.mark.parametrize("field", ["report", "gds", "sta", "recheck"])
def test_one_proof_cannot_attest_contradictory_siblings(tmp_path, field):
    d = measured(42)
    old, new = (d["ledger"][k] for k in ("RUN_001", "RUN_004"))
    if field == "recheck":
        d["rechecks"] = {"RUN_004": dict(original=old["report"], new=new["report"], seconds=3)}
    else:
        new[field] = old[field]
    rows, ledger = ev.load_archives([save(tmp_path, [d])])
    assert not rows and len(ledger["excluded"]) == 1
    assert ledger["measured_branch_seconds"] == 33
    assert ledger["supplemental_signoff_seconds"] == (3 if field == "recheck" else 0)


def test_identical_sta_can_coexist_with_distinct_layouts_only_if_sta_values_match():
    d = reading()
    x, y = (d["ledger"][k] for k in ("RUN_002", "RUN_003"))
    y["sta"] = x["sta"]
    for key in x["metrics"]:
        if key.startswith(("setup_", "hold_")):
            y["metrics"][key] = x["metrics"][key]
    d.pop("scores")
    assert ev.parse(d)
    d["physical"]["RUN_003"]["power"] *= 2
    with pytest.raises(ValueError, match="STA"):
        ev.parse(d)


@pytest.mark.parametrize("bad_name", ["https://host/owner/secret.git", "org/SECRET", " secret ", "org/D10.git"])
def test_family_reservations_include_project_aliases(run, bad_name):
    rows = ch._read(run.cohort)
    rows[-1][2] = bad_name
    run.cohort.write_text(json.dumps(rows))
    with pytest.raises(ValueError, match="target"):
        ch.freeze(run.store.parent, run.plan["candidate"], [run.train], run.cohort,
                  run.protocol, run.split)


def test_train_split_is_never_fresh_when_historical_archive_is_unavailable(run, monkeypatch):
    split = dict(ch._read(run.split), train=["D10"])
    run.split.write_text(json.dumps(split))
    monkeypatch.setattr(ev, "ASAP7_SPLIT", ch._file_id(run.split))
    with pytest.raises(ValueError, match="target"):
        ch.freeze(run.store.parent, run.plan["candidate"], [run.train], run.cohort,
                  run.protocol, run.split)


def test_external_source_manifest_must_agree_with_known_inline_fingerprints(run):
    d = measured(10)
    d["origin"] = ev.Origin.from_case(dict(top="D1", source_sha256={"D1.v": h("D1")})).as_record()
    _make_panel(run.root, [d])
    with pytest.raises(ValueError, match="source"):
        ch.evaluate(run.plan, run.root, run.store, origins=run.origins)


def test_training_artifacts_outside_declared_enrollment_are_charged_and_excluded(run):
    _make_panel(run.root, [measured(10), measured(18)])
    rows, ledger = ev.load_archives([run.root])
    assert [s.prefix.case for s in rows] == ["D10"]
    assert ledger["measured_branch_seconds"] == 66
    assert ledger["excluded"][0]["reason"] == "case outside declared enrollment"


def test_overlap_filter_handles_mixed_case_and_windows_source_paths():
    old = dict(top="a", family="LegacyIP", case="a", files={"ip.v": h("a")})
    alt = dict(top="b", family="owner/legacyip.git", case="b", files={"new.v": h("b")})
    bundled = dict(top="c", family="bundle", case="c", files={r"rtl\LegacyIP\v.v": h("c")})
    assert ev.source_flags([old], [alt]) == {"b": ["shared_family/a"]}
    assert ev.source_flags([old], [bundled]) == {"c": ["shared_folder/a"]}
    assert h("legacyip") in ev.Origin.from_case(dict(source_sha256=bundled["files"])).folders


def test_supplementary_signoff_cost_included_in_payback_only(run):
    data = [measured(i, i < 16) for i in range(10, 18)]
    d = data[0]
    d["rechecks"] = {"RUN_004": dict(original=h("earlier"), new=d["ledger"]["RUN_004"]["report"],
                                      seconds=300)}
    _make_panel(run.root, data)
    result = ch.evaluate(run.plan, run.root, run.store, origins=run.origins)
    assert result["summary"]["frozen"]["seconds"] == 176
    assert result["additional_measured_probe_seconds"] == 88
    assert result["ledger"]["supplemental_signoff_seconds"] == 300
    assert result["break_even_future_designs_if_repeated"] == 3


def test_closed_first_is_a_stop_even_if_extra_branches_were_measured(run):
    d = measured(10)
    d["ledger"]["RUN_002"]["metrics"].update(setup_wns=0, setup_tns=0, setup_violating_endpoints=0)
    d["delivered_run"] = "RUN_002"
    _make_panel(run.root, [d])
    report = ch.evaluate(run.plan, run.root, run.store)
    first = report["rows"][0]
    assert first["reason"] == "closed_after_first"
    assert not any(first["choices"].values())
    assert report["summary"]["default"]["seconds"] == 11
    assert report["ledger"]["measured_branch_seconds"] == 33
    assert report["additional_measured_probe_seconds"] == 22


def test_timeline_requires_consistent_registration_across_panels(run, tmp_path):
    roots = []
    for i in (10, 11):
        root = tmp_path / f"panel{i}"
        (root/"data").mkdir(parents=True)
        cohort = root/"data/fresh.json"
        cohort.write_text(json.dumps([ch._read(run.cohort)[i-10]]))
        protocol = root/"data/protocol.md"
        protocol.write_bytes(run.protocol.read_bytes())
        plan = ch.freeze(run.store.parent, run.plan["candidate"], [run.train], cohort, protocol, run.split)
        if i == 11:
            plan["rule"]["estimated_seconds"] *= 2
            plan["digest"] = ev.digest({k: v for k, v in plan.items() if k != "digest"})
        (root/"plan.json").write_text(json.dumps(plan))
        src = ch._read(run.origins)
        src["fresh"] = [src["fresh"][i-10]]
        (root/"origins.json").write_text(json.dumps(src))
        _make_panel(root, [measured(i)])
        roots.append(root)
    with pytest.raises(ValueError, match="inconsistent training"):
        timeline.timeline([run.train], roots, run.store)
