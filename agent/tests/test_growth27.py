"""Small, offline fixtures for the standalone growth report."""
import hashlib
import json
import xml.etree.ElementTree as ET

import pytest

from tools import rsi_growth as growth


def write(path, obj):
    path.write_text(json.dumps(obj), encoding="utf-8")
    return path


@pytest.fixture
def sample(tmp_path):
    source = tmp_path / "measured"
    source.mkdir()
    matrix = dict(prompts={"q": "question"}, choices="SDHNG")
    write(source / "matrix.json", matrix)
    roles, predictions, executions, metrics = {}, {"a": {}, "b": {}}, {}, {}
    for role in growth.ROLES:
        (source / role).mkdir()
        config = dict(name=role)
        roles[role] = role + "@" + growth.digest(config)
        pick = "setup" if role == "small" else "drc"
        result = dict(model=roles[role], answers=dict(q=dict(pick=pick, tokens=10)),
                      request=growth.digest(matrix))
        write(source / role / "results.json", result)
        write(source / role / "audit.json", dict(response=growth.digest(result), config=config,
              logits=dict(q=[int(x == pick) for x in growth.LABELS]), calls=1, new_tokens=10,
              reused=0, load_seconds=2.2, inference_seconds=0.5))
        for case, guesses in predictions.items():
            guesses["always_setup"], guesses["always_drc"] = "setup", "drc"
            for mode in growth.MODES:
                guesses[f"{role}/{mode}"] = "setup" if mode == "contrast" else pick
        executions[role] = dict(tokens=10, calls=1, rehearsal_calls=2, rehearsal_tokens=12,
                                forecasts=dict(a=pick, b=pick),
                                routes={c: dict(route="model", prompt="q") for c in predictions})
    for m in predictions["a"]:
        change = m in ("always_drc", "large/contrast")
        metrics[m] = dict(n=2, hits=1, won=["a" if m == "large/contrast" else "b"] if change else [],
                          lost=["b" if m == "large/contrast" else "a"] if change else [])
    truth = dict(a=dict(labels=["setup", "hold"], receipt="x"), b=dict(labels=["drc"], receipt="y"))
    guess = dict(predictions=predictions, questions=2, supported=1, metrics=metrics, execution=executions)
    steps = {"10": guess, "0": guess, "2": guess}
    comp = dict(enrolled=3, matched=2, truth=truth, steps=steps, excluded={"c": ["duplicate"]})
    write(source / "comparison.json", dict(promotion_authorized=False, request=growth.digest(matrix),
                                           roles=roles, panels={"A & B": comp}))
    summary = dict(seconds=10, score=0.5, closed=0, improved=1, covered=1, projects=2)
    diff = dict(ahead=[], behind=[], lost=[], lost_drc=[], lost_hold=[], lost_setup=[], gain=0)
    stat = dict(summary=summary, vs_serial=diff, vs_fixed=diff, vs_best_control=0,
                opportunity=dict(status="saturated"))
    budget = dict(seconds=15, controls=dict(serial=summary, fixed=summary), exploratory=False,
                  history={n: stat for n in steps})
    panel = dict(history=list(map(str, range(10))), enrolled=["a", "b", "c"], eligible=["a", "b"],
                 omitted=comp["excluded"], full=summary, ordinary_seconds=10,
                 enrolled_paid_seconds=dict(baseline=1, ordinary=11, control=5, total=17),
                 budgets={"15": budget})
    write(source / "scheduling.json", dict(development_only=True, promotion_authorized=False, model_calls=0,
                                           **{"A & B": panel}))
    return source


def test_replay_is_paired_offline_and_reproducible(sample, tmp_path):
    out = tmp_path / "out"
    report = growth.generate([sample, sample], [], out)
    assert report == json.loads((out / "growth.json").read_text())
    assert not report["promotion_authorized"]
    first, second = report["archives"]
    assert first["sha256"] == second["sha256"]
    assert first["panels"][0]["plots"] != second["panels"][0]["plots"]
    assert first["measured_matrix"]["small"]["tokens"] == 10
    panel = first["panels"][0]
    assert [r["history"] for r in panel["diagnosis"]] == [0, 2, 10]
    row = panel["diagnosis"][-1]
    assert row["large_vs_small"]["plain"] == dict(won=["b"], lost=["a"], delta=0)
    assert row["metrics"]["large/contrast"]["lost"] == ["b"]
    assert row["routed_replay"]["large"]["first_batch_tokens"] == 22
    assert panel["measured_paid_seconds"]["total"] == 17
    assert panel["full_replay"]["score_per_1k_seconds"] == 50
    assert panel["full_replay"]["closed"] == 0
    charts = list(out.glob("*.svg"))
    assert len(charts) == 6
    for chart in charts:
        assert chart.name in (out / "growth.md").read_text()
        assert ET.parse(chart).getroot().tag.endswith("svg")
    with pytest.raises(ValueError, match="must be new"):
        growth.generate([sample], [], out)
    out2 = tmp_path / "out2"
    growth.generate([sample, sample], [], out2)
    assert all(x.read_bytes() == (out2 / x.name).read_bytes() for x in out.iterdir())


@pytest.mark.parametrize(("file", "keys", "replacement"), [
    ("large/audit.json", "new_tokens", 11),
    ("large/audit.json", "logits q", [1, 0, 0, 0, 0]),
    ("small/results.json", "model", "wrong"),
    ("comparison.json", "panels # steps 2 metrics large/contrast lost", []),
    ("comparison.json", "panels # steps 0 execution small tokens", 0),
    ("comparison.json", "panels # truth a receipt", "y"),
    ("comparison.json", "promotion_authorized", True),
    ("scheduling.json", "# history", ["a", *map(str, range(9))]),
    ("scheduling.json", "# enrolled_paid_seconds total", 10),
    ("scheduling.json", "# budgets 15 controls serial seconds", 20),
    ("scheduling.json", "# budgets 15 history 0 vs_fixed behind", ["unknown"]),
])
def test_inconsistent_reports_fail_before_writing(sample, tmp_path, file, keys, replacement):
    path = sample / file
    data = value = json.loads(path.read_text())
    *parts, last = keys.split()
    for part in parts:
        value = value["A & B" if part == "#" else part]
    value[last] = replacement
    write(path, data)
    with pytest.raises(ValueError):
        growth.generate([sample], [], tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_checksums_apply_to_used_inputs(sample):
    manifest = "".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  ./{p.relative_to(sample)}\n"
                       for p in sample.rglob("*.json"))
    (sample / "SHA256SUMS").write_text(manifest)
    assert growth.archive(sample)["manifest_checked"]
    (sample / "comparison.json").write_text("{}")
    with pytest.raises(ValueError, match="checksum"):
        growth.archive(sample)


def test_failed_branches_stay_in_cost_and_unmeasured_stays_unknown(tmp_path):
    branch = dict(method="new", case="one", verified=True, score=0.7,
                  control_score=0.5, seconds=10, closed=False)
    rows = [branch, dict(branch, case="two", seconds=15, score=-0.1),
            dict(branch, case="three", seconds=75, verified=False, score=None),
            dict(branch, method="other", seconds=0, control_score=None)]
    models = [dict(model="A", accepted=2, calls=3, tokens=400),
              dict(model="B", accepted=None, calls=None, tokens=None)]
    path = write(tmp_path / "batch.json", dict(name="batch", physical=rows, models=models))
    batch = growth.generate([], [path], tmp_path / "out")["extra"][0]
    result = batch["methods"]["new"]
    assert result["attempts"] == 3 and result["comparable"] == 2 and result["closed"] == 0
    assert result["regressions"] == ["two"] and result["unpaired"] == ["three"]
    assert result["delta_per_1k_paid_seconds"] == -4 and batch["paid_seconds"] == 100
    assert batch["methods"]["other"]["net_delta"] is None
    assert batch["models"][0]["accepted_per_1k_tokens"] == 5
    assert batch["models"][1]["accepted_per_call"] is None


@pytest.mark.parametrize("invalid", [dict(accepted=2), dict(calls=True), dict(tokens=-1), dict(tokens=float("nan"))])
def test_proposal_counts_are_not_repairs(tmp_path, invalid):
    row = dict(model="A", calls=1, accepted=1, tokens=200)
    row.update(invalid)
    with pytest.raises(ValueError):
        growth.extra(write(tmp_path / "batch.json", dict(name="batch", models=[row])))
