"""Offline R50C delivery, concurrent release withdrawal and diagnosis tests.

Temporary files exercise real report readers. No EDA or model service runs.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from hashlib import sha256
import json
import threading
from types import SimpleNamespace

import pytest

from r2g_agent import (harness_admin50 as admin, harness_cycle50 as cycle,
                       harness_runtime50 as runtime, pipeline, subagents)
from r2g_agent.rsi_evidence import digest


def _write(path, data):
    path.parent.mkdir(exist_ok=True, parents=True)
    raw = data if isinstance(data, bytes) else json.dumps(data, sort_keys=True).encode()
    path.write_bytes(raw)
    return sha256(raw).hexdigest()


def _dataset(root, kind, n):
    """Small structural fixtures for the same readers used by the host."""
    gds = digest("selected layout")
    tag = "RUN_selected"
    reports = root/"reports"
    sdc = _write(root/"constraints/constraint.sdc", b"create_clock -period 125 clk")
    docs = {
        "drc.json": dict(status="clean", engine="calibre", gds_sha256=gds, categories={},
                         total_violations=0, rules_expected=334, rules_executed=334),
        "lvs.json": dict(status="clean", tool="calibre", gds_sha256=gds,
                         verdict="CORRECT", mismatch_count=0),
        "timing_check.json": dict(tier="minor", time_unit_ns=.001, tns=-10., wns=-5.,
                                  hold_tns=0., hold_wns=4.),
    }
    manifest = dict(platform="asap7", strict_clean=False, constraint=dict(sdc_sha256=sdc),
                    confirming_run=dict(consensus=True, run_tag=tag, gds_sha256=gds),
                    reports={k: dict(present=True, run_tag=tag, sha256=_write(reports/k, v))
                             for k, v in docs.items()})
    report = _write(reports/"signoff_manifest.json", manifest)
    gate = dict(status="pass_with_caveats", blockers=[], caveats=["setup"],
                checks=dict(artifact_digest=dict(status="bound", actual_gds_sha256=gds)))
    _write(reports/"signoff_gate.json", gate)
    detail = dict(verify=dict(passed=n, total=n), output=kind)
    checks = [dict(name=f"check{i}", ok=True) for i in range(n)]
    if kind == "graph":
        graph = dict(design="core", platform="asap7", status="ok", variants=["b", "d"], signoff_health=gate)
        _write(reports/"graph_dataset.json", graph)
        _write(root/"dataset/graph_manifest.json", graph)
        for key in graph["variants"]:
            _write(root/f"dataset/{key}_graph.pt", b"graph test fixture")
        _write(reports/"verify.json", dict(design="core", passed=n, failed=0, skipped=[], results=checks))
    else:
        run = root/"backend"/tag
        run.mkdir(parents=True)
        _write(reports/"image_dataset.json", dict(status="ok", run_dir=str(run),
               verify=dict(total=n, passed=n, failed_checks=[])))
        _write(root/"images/verify.json", dict(status="ok", total=n, passed=n, results=checks))
        for key in ("features.npz", "labels.npz", "image_meta.json"):
            _write(root/"images"/key, b"image test fixture")
    selected = dict(run=tag, metrics=dict(gds=gds, report=report), sdc=sdc)
    return detail, selected


@pytest.mark.parametrize("kind, count, explicit", [
    ("graph", 1, False), ("graph", 7, False), ("graph", 7, True),
    ("image", 1, True), ("image", 8, True),
])
def test_dataset_verifier_uses_real_gate_and_check_rows(tmp_path, kind, count, explicit):
    detail, selected = _dataset(tmp_path, kind, count)
    if not explicit:
        del detail["output"]
    proof = runtime.verified_dataset(tmp_path, kind, detail, selected)
    assert proof["checks"] == count and proof["output"] == kind
    assert proof["gate"] == "pass_with_caveats" and proof["caveats"] == ["setup"]
    assert proof["manifest"] == sha256((tmp_path/f"reports/{kind}_dataset.json").read_bytes()).hexdigest()


@pytest.mark.parametrize("bad", [
    dict(passed=True), dict(total=True), dict(passed=1.), dict(total=1.),
    dict(passed=0, total=0), dict(passed=-1, total=-1), dict(passed=0),
    dict(passed=2, total=2), dict(total=2), dict(passed="1"), dict(failed_checks=["failed"]),
    dict(failed=1), dict(skipped=["missing"]),
])
def test_failed_or_inconsistent_summary_refused_even_with_good_reports(tmp_path, bad):
    detail, selected = _dataset(tmp_path, "graph", 1)
    detail["verify"].update(bad)
    with pytest.raises(ValueError):
        runtime.verified_dataset(tmp_path, "graph", detail, selected)


@pytest.mark.parametrize("kind, defect", [
    ("graph", "run"), ("graph", "layout"), ("graph", "verify"), ("graph", "linked"),
    ("graph", "missing"), ("graph", "skipped"), ("graph", "split_manifest"),
    ("graph", "report_changed"), ("graph", "output"), ("image", "absent_output"),
    ("image", "wrong_backend"), ("image", "gate"), ("image", "empty"),
    ("image", "summary"), ("image", "verify"),
])
def test_false_delivery_refused_without_mocking_reader(tmp_path, kind, defect):
    detail, selected = _dataset(tmp_path, kind, 2)
    reports = tmp_path/"reports"
    verify = reports/"verify.json" if kind == "graph" else tmp_path/"images/verify.json"
    artifact = tmp_path/"dataset/b_graph.pt"

    def edit(path, **changes):
        _write(path, dict(json.loads(path.read_bytes()), **changes))

    if defect == "run":
        selected["run"] = "RUN_previous"
    elif defect == "layout":
        selected["metrics"]["gds"] = digest("previous layout")
    elif defect == "verify":
        edit(verify, results=[dict(ok=True), dict(ok=1)])
    elif defect == "linked":
        artifact.symlink_to(artifact.rename(tmp_path/"other"))
    elif defect == "missing":
        artifact.unlink()
    elif defect == "skipped":
        edit(verify, skipped=["omitted"])
    elif defect == "split_manifest":
        edit(tmp_path/"dataset/graph_manifest.json", design="other")
    elif defect == "report_changed":
        edit(reports/"timing_check.json", tns=-5.)
    elif defect == "output":
        detail["output"] = "image"
    elif defect == "absent_output":
        del detail["output"]
    elif defect == "wrong_backend":
        edit(reports/"image_dataset.json", run_dir=str(tmp_path/"backend/RUN_previous"))
    elif defect == "gate":
        edit(reports/"signoff_gate.json", blockers=["stale layout"])
    elif defect == "empty":
        _write(tmp_path/"images/features.npz", b"")
    elif defect == "summary":
        edit(reports/"image_dataset.json", verify=dict(total=2, passed=1, failed_checks=["x"]))
    with pytest.raises(ValueError):
        runtime.verified_dataset(tmp_path, kind, detail, selected)


def _parent(i):
    count = 8 if i % 2 else 96
    m = dict(gds=digest(["layout", i]), report=digest(["sign", i]), area=30., power=.05,
             leakage=1.e-5, time_unit="ps", drc_violations=0, drc_rules={}, lvs="clean",
             setup_wns=-20., setup_tns=-10.*count, setup_violating_endpoints=count,
             hold_wns=4., hold_tns=0., hold_violating_endpoints=0)
    return dict(metrics=m, run="RUN_initial", geometry=dict(core=50, die=60),
                sdc=digest("sdc"), applied=digest("applied"), rtl={"core.v": digest(["source", i])},
                diagnosis=dict(mechanism="high_fanout", evidence={}))


def _begin(c, i):
    p = _parent(i)
    ticket, action = c.begin(f"family{i}", list(p["rtl"].values()), p["metrics"],
                             parent=digest(p), job=[f"jid{i}", f"top{i}"], remaining_s=500.)
    return dict(parent=p, ticket=ticket, action=action, role=ticket["role"],
                source=ticket["family"], mode="auto", scope=c.scope, period_ps=125.)


def _finish(c, r, kept=False, delivered=True):
    t = r["ticket"]
    trying = t["role"] != "learn"
    outcome = dict(delivered=delivered, kept=kept, verified=True, accepted=trying,
                   gain=.01 if trying else 0., initial_s=75., charge_s=40. if trying else 0.,
                   reason="", receipt=digest(r), metrics=r["parent"]["metrics"])
    return c.end(t, outcome)["result"]


def _withdraw(c, t):
    return admin.withdraw(root=c.root.parent, scope=c.scope, version=t["version"],
                          generation=t["generation"], reason="bad release")


@pytest.fixture
def active(tmp_path, monkeypatch):
    catalog = tmp_path/"sources.json"
    _write(catalog, {str(i): dict(top=f"top{i}", family=f"family{i}",
                     hashes=list(_parent(i)["rtl"].values())) for i in range(1, 9)})
    for key, value in dict(HOME=tmp_path/"state", MODE="auto", FAMILIES=catalog,
                           BUDGET_S=3000, MODEL_ID="test-model").items():
        monkeypatch.setenv("R2G_RSI_"+key, str(value))
    host = runtime.Runtime()
    c = cycle.Cycle(host.root, scope=runtime.scope_id(125.), budget_s=host.budget)
    for i, expected in enumerate(("recorded", "proposed", "validated", "promoted"), 1):
        r = _begin(c, i)
        assert host.advice(r, job=r["ticket"]["job"]) is None
        if r["role"] != "active":
            with pytest.raises(ValueError):
                c.authorize(r["ticket"], digest("unapproved"))
        assert _finish(c, r) == expected
    return host, c


@pytest.mark.parametrize("order, delivered, expected", [
    ("withdraw_first", True, "stale"),
    ("authorize_first", True, "authorized_before_withdrawal"),
    ("authorize_first", False, "stale"),
])
def test_authorization_order_decides_billing_status_without_teaching(active, order, delivered, expected):
    host, c = active
    r = _begin(c, 5)
    t, layout = r["ticket"], digest("approved sibling")
    baseline = c.snapshot()
    if order == "withdraw_first":
        _withdraw(c, t)
    permit = c.authorize(t, layout)
    if order == "authorize_first":
        assert permit == digest([c.scope, t, layout]) == c.snapshot()["permits"][t["id"]]
        with pytest.raises(ValueError):
            c.authorize(t, digest("another sibling"))
        _withdraw(c, t)
    else:
        assert permit is None
    assert host.advice(r, job=t["job"]) is None
    assert _finish(c, r, kept=bool(permit), delivered=delivered) == expected
    state = c.snapshot()
    assert not state["permits"] and not state["pending"] and not state["active"]
    assert not state["wins"] and state["spent"] == baseline["spent"]+40
    assert state["observations"] == baseline["observations"] and state["prices"] == baseline["prices"]
    assert len(state["blocked"]) == 1 and state["generation"] == baseline["generation"]+1
    with pytest.raises(ValueError):
        c.authorize(t, layout)
    with pytest.raises(ValueError):
        _finish(c, r, kept=bool(permit))
    assert c.snapshot() == state


def test_concurrent_withdrawal_and_authorization_follow_one_serial_order(active):
    _, c = active
    r = _begin(c, 5)
    t = r["ticket"]
    barrier = threading.Barrier(2, timeout=10)

    def run(fn, *args):
        barrier.wait()
        return fn(*args)

    with ThreadPoolExecutor(max_workers=2) as pool:
        take = pool.submit(run, c.authorize, t, digest("route"))
        stop = pool.submit(run, _withdraw, c, t)
        permit = take.result()
        assert stop.result()["result"] == "withdrawn"
    with closing(c.connect()) as db:
        pair = [json.loads(r[0]) for r in db.execute("SELECT body FROM journal ORDER BY seq DESC LIMIT 2")]
    order = [(e["kind"], e["result"]) for e in reversed(pair)]
    if permit:
        assert order == [("authorize", "authorized"), ("withdraw", "withdrawn")]
    else:
        assert order == [("withdraw", "withdrawn"), ("authorize", "superseded")]
    expected = "authorized_before_withdrawal" if permit else "stale"
    assert _finish(c, r, kept=bool(permit)) == expected


def test_permit_refuses_damaged_artifact_and_relabelled_job(active):
    _, c = active
    r = _begin(c, 5)
    t = r["ticket"]
    before = c.snapshot()
    with pytest.raises(ValueError):
        c.authorize(dict(t, job=["other", "top5"]), digest("layout"))
    with pytest.raises(ValueError):
        c.authorize(t, "not a digest")
    (c.root/t["version"]/"SKILL.md").write_text("forged")
    with pytest.raises(ValueError):
        c.authorize(t, digest("layout"))
    assert c.snapshot() == before


def test_expiry_clears_unused_permit(active, monkeypatch):
    _, c = active
    r = _begin(c, 5)
    t = r["ticket"]
    assert c.authorize(t, digest("approved"))
    monkeypatch.setattr(cycle, "time", SimpleNamespace(time=lambda: t["started"] + cycle.LEASE_S + 1))
    _begin(c, 6)
    assert not c.snapshot()["permits"] and c.snapshot()["expired"] == [t["id"]]
    with pytest.raises(ValueError):
        _finish(c, r, kept=True)


def _ordinary_task(host, c, tmp_path, monkeypatch, *, withdraw=None, close=False):
    """Keep the host callbacks, admission, comparison and settlement real."""
    job = ["jid5", "top5"]
    parent = _parent(5)
    candidate = deepcopy(parent)
    candidate["run"] = "RUN_candidate"
    candidate["metrics"].update(gds=digest("candidate"), report=digest("candidate signoff"),
                                setup_tns=0. if close else -12., setup_wns=1. if close else -5.,
                                setup_violating_endpoints=0 if close else 3)
    _write(tmp_path/"reports/drc.json", dict(status="clean", total_violations=0))
    _write(tmp_path/"reports/lvs.json", dict(status="clean", mismatch_count=0))
    detail = dict(acquisition=dict(macro_count=0), top=job[1], signoff=pipeline.signoff_verdict(tmp_path))
    row = dict(name=job[1], status="passed", stage="done", detail=detail)
    store = SimpleNamespace(design=lambda *_: row, event=lambda *_: None,
                            job=lambda *_: dict(spec=dict(params=dict(period_ns=.125))),
                            set_design=lambda *_, **kw: detail.update(deepcopy(kw["detail"])))
    pipe = SimpleNamespace(store=store, _rsi50=host, _stage=lambda *_: None, _check_design_budget=lambda *_: None)
    current = [parent]
    monkeypatch.setattr(runtime.native, "observe", lambda _: current[0])
    monkeypatch.setattr(runtime.branch, "_signed", lambda *_: dict(edges_ps=[0., 125.]))

    def synthetic_route(*args, keep_if_active, keep, **kwargs):
        assert keep and args[4] == parent
        r = detail["rsi50"]
        verdict = runtime.native.decide(parent, parent, candidate)
        assert verdict["accepted"]
        current[0] = candidate
        if withdraw == "before":
            _withdraw(c, r["ticket"])
        permitted = keep_if_active()
        if withdraw == "after":
            _withdraw(c, r["ticket"])
        if not permitted:
            current[0] = parent
        arm = dict(verdict, verified=True, candidate=candidate, kept=permitted, seconds=40.,
                   hook=r["action"]["files"][r["action"]["hook"]], parent=digest(parent))
        return dict(arm, proof=digest(arm))

    monkeypatch.setattr(runtime.branch, "run", synthetic_route)
    with host.observe(pipe, *job, tmp_path, "asap7", "signoff"):
        host.command("flow", 60.)
        host.command("signoff", 20.)
        host.after_signoff()
    assert "transition" in detail["rsi50"]
    return row


@pytest.mark.parametrize("order, expected, kept", [
    (None, "retained", True), ("before", "stale", False),
    ("after", "authorized_before_withdrawal", True),
])
def test_runtime_observes_actual_selected_layout_and_settles_once(active, tmp_path, monkeypatch,
                                                                 order, expected, kept):
    host, c = active
    baseline = c.snapshot()
    row = _ordinary_task(host, c, tmp_path, monkeypatch, withdraw=order)
    r = row["detail"]["rsi50"]
    assert r["transition"]["result"] == expected and r["delivered"]
    assert r["result"]["kept"] is kept
    assert r["selected"] == ("RUN_candidate" if kept else "RUN_initial")
    if kept:
        assert r["permit"] == digest([c.scope, r["ticket"], digest(r["result"]["candidate"])])
    else:
        assert r["permit"] is None
    after = c.snapshot()
    assert after["spent"] == baseline["spent"]+40 and not after["pending"] and not after["permits"]
    assert len(after["prices"]) == int(order is None)
    assert bool(host.advice(r, job=r["ticket"]["job"])) is (order is None)


def test_advice_only_reads_verified_guide_and_bound_reservation(active, monkeypatch):
    host, c = active
    r = _begin(c, 5)
    ticket = r["ticket"]
    job = ticket["job"]
    path = c.root/ticket["version"]/"SKILL.md"
    expected = dict(version=ticket["version"], guide=path.read_text())
    r["action"]["guide"] = "untrusted replacement"
    assert host.advice(r, job=job) == expected
    assert host.advice(r, job=["different", job[1]]) is None
    assert host.advice(r, job=[job[0], "different"]) is None
    for field, value in (("id", "fake"), ("role", "trial"), ("job", ["other", "name"]),
                         ("generation", -1), ("version", digest("other")), ("metrics", digest("other"))):
        assert host.advice(dict(r, ticket=dict(ticket, **{field: value})), job=job) is None
    changed = deepcopy(r)
    changed["parent"]["metrics"]["setup_wns"] += 1.
    assert host.advice(changed, job=job) is None
    changed["ticket"]["parent"] = digest(changed["parent"])
    changed["ticket"]["metrics"] = digest(changed["parent"]["metrics"])
    assert host.advice(changed, job=job) is None
    for record in (None, {}, dict(r, scope=digest("different")), dict(r, period_ps=200.),
                   dict(r, delivered=True)):
        assert host.advice(record, job=job) is None
    with monkeypatch.context() as patch:
        patch.setenv("R2G_RSI_MODEL_ID", "new-model")
        assert host.advice(r, job=job) is None
        patch.setenv("R2G_RSI_MODE", "observe")
        assert runtime.Runtime().advice(r, job=job) is None
    path.write_text("do not trust this")
    assert host.advice(r, job=job) is None


def test_settled_advice_checks_original_receipt_and_journal(active, tmp_path, monkeypatch):
    host, c = active
    record = _ordinary_task(host, c, tmp_path, monkeypatch)["detail"]["rsi50"]
    job = record["ticket"]["job"]
    assert host.advice(record, job=job)["guide"] == record["action"]["guide"]
    changed = deepcopy(record)
    changed["outcome"]["charge_s"] += 1.
    assert host.advice(changed, job=job) is None
    changed = deepcopy(record)
    changed["result"]["candidate"]["metrics"]["setup_tns"] = -1.
    assert host.advice(changed, job=job) is None
    changed["outcome"]["receipt"] = digest({k: v for k, v in changed.items()
                                            if k not in ("outcome", "transition")})
    assert host.advice(changed, job=job) is None
    with closing(c.connect()) as db:
        db.execute("UPDATE journal SET digest='corrupt' WHERE seq=2")
    assert host.advice(record, job=job) is None


def _prepare(host, row, jid="jid5", platform="asap7"):
    def call(name, args):
        if name == "read_log":
            return dict(log_tail="timing report unavailable")
        assert name == "design_detail"
        return dict(design=row["name"], stage="repair", status="failed",
                    detail=dict(row["detail"], failed_stage="repair", reason="timing report unavailable"))

    tools = SimpleNamespace(REGISTRY={}, call=call, RT=SimpleNamespace(pipeline=SimpleNamespace(_rsi50=host)))
    observed = subagents.Observations(tools)
    observed.prepare(jid, row, platform)
    return observed, observed.plans[row["name"]]


def test_native_signoff_shape_delivers_active_guide_as_hint_never_evidence(active, tmp_path, monkeypatch):
    host, c = active
    row = _ordinary_task(host, c, tmp_path, monkeypatch)
    detail = row["detail"]
    assert "timing" not in detail and "setup_tns" not in detail["signoff"]
    record = detail["rsi50"]
    ticket = record["ticket"]
    guide = (c.root/ticket["version"]/"SKILL.md").read_text()
    observations, plan = _prepare(host, row)
    assert plan["route"] == "timing" and plan["release50"] == ticket["version"]
    assert plan["context"].endswith(guide) and plan["chars"] == len(plan["context"]) <= 1600
    payload = json.loads(plan["context"].splitlines()[0])
    assert payload["metrics"]["setup_tns"] == record["result"]["candidate"]["metrics"]["setup_tns"]
    prompts = []

    def stream(messages, specs, system):
        prompts.append(messages[0]["content"])
        answer = dict(stage="repair", cause="unconfirmed", evidence=guide.splitlines()[0], confidence="high")
        yield dict(type="text", delta=json.dumps(answer))
        yield dict(type="done")

    verdict = subagents.diagnose_one(SimpleNamespace(stream=stream), observations, *ticket["job"])
    assert len(prompts) == 1 and prompts[0].count(guide) == 1
    assert "Read-only diagnostic focus" in prompts[0]
    assert verdict["model_calls"] == 1 and not verdict["grounded"] and not verdict.get("_reusable")
    assert verdict["usage"][0]["rsi_route"] == "timing"
    _withdraw(c, ticket)
    assert "release50" not in _prepare(host, row)[1]


def test_diagnosis_never_crosses_jobs_platform_or_non_setup_route(active, tmp_path, monkeypatch):
    host, c = active
    row = _ordinary_task(host, c, tmp_path, monkeypatch)
    assert "release50" not in _prepare(host, row, jid="other")[1]
    assert "release50" not in _prepare(host, row, platform="sky130")[1]
    assert "release50" not in _prepare(host, dict(row, name="other"))[1]
    for patch in (dict(timing=dict(hold_tns=-2.)), dict(signoff=dict(drc="fail", drc_violations=2)),
                  dict(signoff=dict(lvs="fail", drc_violations=0))):
        changed = dict(row, detail=dict(row["detail"], **patch))
        assert "release50" not in _prepare(host, changed)[1]
    normal = subagents.rsi_context.workflow_plan
    for edits in ({"coach_id": "already_coached"}, {"context": "x"*1600}):
        with monkeypatch.context() as patch:
            patch.setattr(subagents.rsi_context, "workflow_plan",
                          lambda *a: dict(normal(*a), **edits))
            assert "release50" not in _prepare(host, row)[1]


def test_resolved_setup_does_not_prompt_another_repair(active, tmp_path, monkeypatch):
    host, c = active
    row = _ordinary_task(host, c, tmp_path, monkeypatch, close=True)
    _, plan = _prepare(host, row)
    assert plan["route"] == "local" and "release50" not in plan
