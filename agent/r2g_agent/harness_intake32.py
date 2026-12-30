"""Development acquisition through dataset verification, without changing the live service.

plan() and study() are offline. DatasetPipeline is an opt-in isolated worker for
a single authorized repository. The first signed result, including an initial
DRC failure, is captured before the ordinary pipeline can overwrite the reports.
A delivery receipt never certifies an independent family or grants an RSI vote.
"""
from __future__ import annotations

import csv
import os
from copy import deepcopy
from hashlib import sha256
from io import StringIO
from pathlib import Path
import socket

from . import (collection, harness_physical as ph, pipeline, profile, project,
               rsi_acquisition as acq, rsi_evidence as ev, rtl_search)
from .rsi_evidence import check

ARCHIVE = {
    "blur.json": "2261fedd42c1fe9f620bb50ef88265ccdea05e289a5b7f0ec61ea8b1483da295",
    "original-digests.json": "3820a6166b0f690010848addbfd9831e9817743229d19b601041d8e27e5ff466",
    "verify-checks.csv": "0e590b088f7420718dee62e0dbb28580f8bcb3e0f649a0464fda7e5127390f27",
}


def _seal(data):
    return dict(data, receipt=ev.digest(data))


def _filters(existing, requested):
    """Intersect exact user filters with the RSI neighborhood, never widen either."""
    check(requested is None or isinstance(requested, dict), "invalid RTL filters")
    result = dict(existing)
    for key, value in rtl_search.filter_spec(requested).to_dict(drop_defaults=True).items():
        if key in result:
            if key.startswith("min_"):
                value = max(value, result[key])
            elif key.startswith("max_"):
                value = min(value, result[key])
            else:
                check(value == result[key], "incompatible "+key)
        result[key] = value
    return rtl_search.filter_spec(result).to_dict(drop_defaults=True)


def plan(request, *, repository, split, output="graph", params=None, filters=None, max_attempts=3, minutes=20):
    """Create one family-targeted collection. A caller must supply the URL separately."""
    search, blocked = acq._check(request, live=False)
    check(output in ("graph", "image"), "a dataset output is required")
    check(params is None or isinstance(params, dict), "invalid profile overrides")
    profile.merge(search["platform"], params)
    budget = dict(target=1, max_attempts=max_attempts, minutes_per_design=minutes,
                  repositories=[repository], history=False)
    urls = collection.validate(budget)["repositories"]
    blocked.update(ev.reserved_families(split, include_train=True))
    check(not blocked.intersection(acq._identities(urls[0])), "known or reserved family")
    budget["repositories"] = urls
    job = dict(platform=search["platform"], output=output, filters=_filters(search["filters"], filters),
               params=params or {}, collection=budget)
    return _seal(deepcopy(dict(request=request, job=job, promotion_authorized=False)))


def _snapshot(path, platform):
    """Read the manifest's own run and reports. Never guess a baseline from the newest layout."""
    reports = path / "reports"
    raw = ph._read(reports / "signoff_manifest.json")
    man = ph._json(raw)
    run = man["confirming_run"]
    gds = run["gds_sha256"]
    sdc = man["constraint"]["sdc_sha256"]
    check(ev.HEX.fullmatch(sdc) and ph._read(path/"constraints/constraint.sdc",sdc), "missing constraints")
    check(man["platform"] == platform and run.get("consensus") is True
          and run["run_tag"].startswith("RUN_") and ev.HEX.fullmatch(gds), "unbound signoff run")

    def report(name):
        info = man["reports"][name]
        check(info["present"] is True and info.get("run_tag", run["run_tag"]) == run["run_tag"]
              and ev.HEX.fullmatch(info["sha256"]), "unbound "+name)
        return ph._json(ph._read(reports/name, info["sha256"]))

    drc, lvs, timing = map(report, ("drc.json", "lvs.json", "timing_check.json"))
    check(all((doc.get("gds_sha256") or doc.get("provenance",{}).get("gds_sha256")) == gds
              for doc in (drc,lvs)) and lvs["status"] == "clean"
          and type(lvs["mismatch_count"]) is int and lvs["mismatch_count"] == 0,
          "inconsistent layout or LVS")
    n = drc["total_violations"]
    check(type(n) is int and n >= 0 and drc["status"] == ("fail" if n else "clean"), "invalid DRC")
    if platform == "asap7":
        check(drc["engine"] == lvs["tool"] == "calibre" and lvs["verdict"] == "CORRECT"
              and drc["rules_expected"] == 334 and (drc["rules_executed"] == 334 or
              (n > 0 and drc["rules_executed"] == 333 and drc.get("slow_check_skipped_after_violations") is True)),
              "incomplete ASAP7 checks")
    metrics = dict(drc_violations=n, drc_rules={k:v["count"] for k,v in drc["categories"].items()},
                   lvs="clean", setup_tns=timing["tns"], hold_tns=timing["hold_tns"])
    context = acq.measured_context(metrics)
    check(timing["tier"] in ("clean", "minor", "moderate", "severe") and ev.number(timing["time_unit_ns"])
          and timing["time_unit_ns"] > 0, "missing timing constraints")
    for k, w in (("setup_tns","wns"),("hold_tns","hold_wns")):
        check(ev.number(timing[w]) and (timing[w] < 0) == (metrics[k] < 0), "inconsistent slack")
    return dict(run=run["run_tag"], platform=platform, gds=gds, sdc=sdc, manifest=sha256(raw).hexdigest(),
                context=context, metrics=metrics, time_unit_ns=timing["time_unit_ns"],
                strict_clean=man["strict_clean"] is True)


def _source(ticket, detail, first):
    observed = detail.get("acquisition") or {}
    cells = detail["sizing"]["cells"]
    check(type(cells) is int and cells > 0 and observed.get("cells", cells) == cells,
          "missing or inconsistent synthesis measurement")
    raw = dict(cells=cells, **{k:observed.get(k) for k in ("rtl_loc", "macro_count", "has_testbench")})
    job = ticket["job"]
    F = rtl_search.filters_mod()
    spec = rtl_search.filter_spec(job["filters"])
    basic = F.FilterSpec(min_rtl_loc=spec.min_rtl_loc, max_rtl_loc=spec.max_rtl_loc, testbench=spec.testbench)
    check((not spec.loc_active or type(raw["rtl_loc"]) is int and raw["rtl_loc"] >= 0)
          and (not spec.testbench_active or type(raw["has_testbench"]) is bool)
          and (not spec.macros_active or type(raw["macro_count"]) is int and raw["macro_count"] >= 0)
          and F.static_verdict(basic, raw)["verdict"] == F.PASS
          and F.post_synth_verdict(spec,cells,raw["macro_count"],masters=observed.get("masters"),
                                   physical=observed.get("physical"))["verdict"] == F.PASS,
          "missing or out-of-range measurement")
    family, = job["collection"]["repositories"]
    check(acq.matches_acquisition(ticket["request"], family=family, platform=job["platform"],
                                  metrics=first["metrics"], **raw), "baseline or measured filters did not match")
    check(ev.HEX.fullmatch(detail["acquisition_key"]) and detail["top"] == detail["requested_top"],
          "unbound source")
    return dict(raw, fingerprint=detail["acquisition_key"], top=detail["top"], repository=family)


def _verified(path, output, final):
    def present(f):
        return f.is_file() and not f.is_symlink() and f.stat().st_size > 0

    reports = path/"reports"
    gate = ph._json(ph._read(reports/"signoff_gate.json"))
    artifact = gate["checks"]["artifact_digest"]
    check(not final["metrics"]["drc_violations"] and gate["status"] in ("pass", "pass_with_caveats")
          and artifact["status"] == "bound" and artifact["actual_gds_sha256"] == final["gds"]
          and gate["blockers"] == [], "failed dataset signoff gate")
    raw = ph._read(reports/(output+"_dataset.json"))
    man = ph._json(raw)
    check(man["status"] == "ok", "invalid dataset")
    if output == "graph":
        check(raw == ph._read(path/"dataset/graph_manifest.json") and man["platform"] == final["platform"]
              and man["signoff_health"] == gate and man["variants"]
              and set(man["variants"]) <= set("bcdef")
              and all(present(path/"dataset"/(v+"_graph.pt")) for v in man["variants"]),
              "wrong graph manifest or missing graph")
        verify = ph._json(ph._read(reports/"verify.json"))
        check(verify["design"] == man["design"] and verify["failed"] == 0
              and verify["skipped"] == [], "failed or skipped graph check")
    else:
        check(output == "image" and Path(man["run_dir"]).resolve() == (path/"backend"/final["run"]).resolve()
              and all(present(path/"images"/f) for f in ("features.npz","labels.npz","image_meta.json")),
              "unbound image")
        verify = ph._json(ph._read(path/"images/verify.json"))
        check(verify["status"] == "ok" and verify["total"] == man["verify"]["total"] ==
              man["verify"]["passed"] == verify["passed"] and not man["verify"]["failed_checks"],
              "image verifier disagreement")
    rows = verify["results"]
    check(isinstance(rows, list) and rows and type(verify["passed"]) is int and verify["passed"] == len(rows)
          and all(row["ok"] is True for row in rows), "missing or failed check")
    return dict(output=output, checks=len(rows), manifest=sha256(raw).hexdigest(),
                verify=ev.digest(verify), gate=gate["status"], caveats=gate.get("caveats", []))


class DatasetPipeline(pipeline.Pipeline):
    """A separate execution worker. No online learning or automatic admission."""

    def __init__(self, store, *, ticket, split):
        host = socket.gethostname().lower()
        check(host.split(".", 1)[0] == "memlab-gpu",
              "physical task requires 203, controller 208 is disabled")
        job = ticket["job"]
        budget = job["collection"]
        repository, = budget["repositories"]
        self._reserved = ev.reserved_families(split, include_train=True)
        self._ticket = plan(ticket["request"], repository=repository, split=split, filters=job["filters"],
                            output=job["output"], params=job["params"],
                            max_attempts=budget["max_attempts"], minutes=budget["minutes_per_design"])
        check(self._ticket == ticket, "changed handoff")
        super().__init__(store, workers=1, cores_per_design=4, ingest=False, keep_intermediate=True)

    def start(self):
        acq._check(self._ticket["request"])
        job = self._ticket["job"]
        if job["filters"].get("macros") == "required":
            check(rtl_search.macro_catalog(job["platform"]), "no hard macro catalog")
        return self.submit([], title="RSI development", **deepcopy(self._ticket["job"]))

    def submit(self, sources, *, title="", **options):
        check(sources == [] and options == self._ticket["job"], "wrong intake plan")
        return super().submit(sources, title=title, session_id=self._ticket["receipt"], **options)

    def _check_job(self, spec):
        job = self._ticket["job"]
        check(spec.get("session_id") == self._ticket["receipt"]
              and all(spec.get(k) == job[k] for k in ("platform", "output", "params"))
              and spec.get("filters", {}) == job["filters"]
              and all(spec["collection"].get(k) == v for k,v in job["collection"].items()),
              "wrong recovered job")

    def _replenish(self, jid):
        # Refuse another collection before its first reserve download on recovery.
        job = self.store.job(jid)
        if job:
            self._check_job(job["spec"])
            return super()._replenish(jid)

    def _run_design_inner(self, jid, name, src, top, pdir, platform, output="graph"):
        spec = self.store.job(jid)["spec"]
        self._check_job(spec)
        check(platform == spec["platform"] and output == spec["output"], "wrong recovered target")
        check(collection.fingerprint(src, top) == self.store.design(jid,name)["detail"]["acquisition_key"],
              "source changed after discovery")
        for path in project.find_hdl(src):
            check(all(sha256(part.casefold().encode()).hexdigest() not in self._reserved
                      for part in path.parent.parts), "reserved source folder")
        return super()._run_design_inner(jid, name, src, top, pdir, platform, output)

    def _sh(self, jid, name, stage, cmd, project, env=None, timeout=None):
        if stage == "graph":
            # Both graph and image enter here. User overrides downgrade the
            # application gate to warn, so reject them before costly extraction.
            context = dict(os.environ, **(env or {}))
            check(not any(context.get(k) for k in ("R2G_DEF","R2G_ODB","R2G_SPEF"))
                  and context.get("R2G_SIGNOFF_GATE","enforce") in ("enforce","strict"),
                  "unbound dataset input or weakened gate")
            measurement = _snapshot(Path(project), self._ticket["job"]["platform"])
            check(not measurement["metrics"]["drc_violations"], "unresolved DRC before extraction")
        return super()._sh(jid, name, stage, cmd, project, env=env, timeout=timeout)

    def _ok(self, jid, name, stage, msg, data=None):
        if stage in ("signoff", "verify"):
            self._capture(jid, name, stage)
        return super()._ok(jid, name, stage, msg, data)

    def _fail_soft(self, jid, name, stage, msg, data=None):
        if stage == "signoff":
            self._capture(jid, name, stage)
        return super()._fail_soft(jid, name, stage, msg, data)

    def _capture(self, jid, name, stage):
        design = self.store.design(jid, name)
        data, path = design["detail"], Path(design["project"])
        ticket = self._ticket
        measurement = _snapshot(path, ticket["job"]["platform"])
        if stage == "signoff":
            payload = dict(ticket=ticket["receipt"], job=jid, name=name,
                           source=_source(ticket, data, measurement), baseline=measurement)
            record = {"intake32": _seal(payload)}
        else:
            first = data["intake32"]
            payload = {k:v for k,v in first.items() if k != "receipt"}
            check(first == _seal(payload) and (first["job"],first["name"],first["ticket"]) ==
                  (jid,name,ticket["receipt"]) and first["source"] == _source(ticket,data,first["baseline"]),
                  "unbound baseline")
            check(all(first["baseline"][k] == measurement[k] for k in ("time_unit_ns","sdc")),
                  "constraints changed during repair")
            check(first["baseline"]["gds"] != measurement["gds"]
                  or first["baseline"]["metrics"] == measurement["metrics"],
                  "contradictory signoff on unchanged layout")
            verdict = _verified(path, ticket["job"]["output"], measurement)
            record = {"delivery32": _seal(dict(intake=first["receipt"], final=measurement,
                                               dataset=verdict, promotion_authorized=False))}
        check(self.store.set_design(jid,name,detail=record), "job no longer active")


def _archive(folder, split):
    """Inspect a pinned historical graph export without opening RTL, GDS or tensors."""
    raw = {k:ph._read(folder/k,v) for k,v in ARCHIVE.items()}
    job = ph._json(raw["blur.json"])
    seals = ph._json(raw["original-digests.json"])
    src = job["rtl_source"]
    check(not acq._identities(src["repository"]).intersection(ev.reserved_families(split,include_train=True))
          and job["status"] == "done" and job["design_status"] == "passed" and job["design"] == src["top"],
          "inconsistent development handoff")
    rounds = job["rounds"]
    for i,m in enumerate(rounds):
        check(seals[f'backend/{m["run"]}/results/6_final.gds'] == m["gds_sha256"]
              and sum(m["by_rule"].values()) == m["total_violations"]
              and m["deck_sha256"] == rounds[0]["deck_sha256"], "layout mismatch")
        if i:
            check(m["action"]["before"] == rounds[i-1]["total_violations"]
                  and m["action"]["after"] == m["total_violations"], "inconsistent repair chain")
    last = rounds[-1]
    graph = job["graph"]
    checks = list(csv.DictReader(StringIO(raw["verify-checks.csv"].decode())))
    check(last["status"] == "clean" and last["total_violations"] == 0
          and last["rules_expected"] == last["rules_executed"] == 334
          and last["lvs"]["status"] == "clean" and last["lvs"]["verdict"] == "CORRECT"
          and last["lvs"]["gds_sha256"] == last["gds_sha256"]
          and not job["final_gate"]["blockers"] and graph["status"] == "ok" and checks
          and all(c["ok"] == "True" for c in checks)
          and graph["checks"]["passed"] == len(checks) and not graph["checks"]["failed"]
          and not graph["checks"]["skipped"]
          and seals["dataset/graph_manifest.json"] == seals["reports/graph_dataset.json"],
          "inconsistent graph export")
    return dict(job=job["job_id"], family=src["repository"], source_commit=src["commit"],
                rtl_sha256=job["rtl_sha256"], cells=job["synthesis_cells"], top=src["top"],
                drc=[m["total_violations"] for m in rounds], final_lvs=last["lvs"]["verdict"],
                checks=len(checks), timing=job["final_gate"]["setup"], variants=sorted(graph["variants"]),
                dataset_tier=graph["dataset_tier"], archive_sha256=graph["archive_sha256"],
                source="archived_report_only", tensors_reverified=False, rerun=False)


def study(root, *, previous=None):
    """Recheck development filters against verified R31 roots and a separate historical delivery."""
    from . import harness_study31 as old
    folder = Path(root) if previous is not None else Path(root)/"intake"
    previous = Path(previous) if previous is not None else Path(root)/"R31"
    projects,split = old.cohort(previous)
    records = old.audit(previous,previous/"physical",compact=True)
    summary = {}
    for c,p in projects.items():
        first = old.lab.baseline(p)
        target = dict(kind="sparse", context="UM|setup", cells=p["cells"], families=[])
        request = acq.plan_acquisition([target],platform="asap7")["requests"][0]
        def matches(spec, metrics):
            return acq.matches_acquisition(spec, family=p["family"], platform="asap7",
                                           metrics=metrics, cells=p["cells"])
        ctrl = records[c+"/control"]["metrics"]
        incomplete = {}
        for key,value in (("rtl_loc",1),("has_testbench",False),("macro_count",0)):
            spec = acq.plan_acquisition([dict(target, **{key:value})],platform="asap7")["requests"][0]
            incomplete[key] = matches(spec, first)
        summary[c] = dict(cells=p["cells"], first=acq.measured_context(first),
                          metal=acq.measured_context(ctrl), baseline_match=matches(request,first),
                          substituted_control_match=matches(request,ctrl), missing_feature_match=incomplete)
    return dict(previous=summary, archived_graph=_archive(folder,split), promotion_authorized=False,
                new_measurements=0, live_jobs=0)


# Byte pins for the 203 export. Worker paths in these receipts are data, never opened.
_EXTERNAL_FILES = (
    "physical/C02463/speed/result.json", "graph/dataset/graph_manifest.json", "graph/graph.log",
    "graph/reports/features_stats.json", "graph/reports/graph_dataset.json",
    "graph/reports/labels_stats.json", "graph/reports/signoff_gate.json", "graph/reports/verify.json",
    "graph/sources.sha256", "graph/tensors.sha256", "graph/verifier.log",
)
_EXTERNAL_PIN = "ef8e7f1f386b77d0731413dc2d8331b1c2d69120462aefaeff5ba92ef05b5036"


def external_graph(root):
    """Audit the blocked C02463 import. A graph export does not confer application signoff."""
    raw = {k: ph._read(Path(root) / k) for k in _EXTERNAL_FILES}
    seal = ev.digest({k: sha256(v).hexdigest() for k, v in raw.items()})
    check(seal == _EXTERNAL_PIN, "changed external graph evidence")

    def checksums(key):
        table = {}
        for row in raw["graph/" + key + ".sha256"].decode().splitlines():
            digest, sep, path = row.partition("  ")
            check(sep and path and path not in table and ev.HEX.fullmatch(digest), "invalid checksum row")
            table[path] = digest
        return table

    source, tensors = checksums("sources"), checksums("tensors")
    run = ph._json(raw["physical/C02463/speed/result.json"])
    gate = ph._json(raw["graph/reports/signoff_gate.json"])
    fp = gate["checks"]["binding"]["def_fingerprint"]
    base = Path(fp["path"]).parent
    names = ["6_final." + ext for ext in ("gds", "odb", "v", "sdc")]
    check(run["case"] == "C02463" and run["id"] == "speed" and run["ok"] is True
          and fp["path"] == str(base/"6_final.def") and source.get(fp["path"]) == fp["sha256"]
          and all(source.get(str(base/name)) == run["artifacts"][name] for name in names),
          "external artifacts disagree with physical result")
    for stage in ("features", "labels"):
        stats = ph._json(raw["graph/reports/" + stage + "_stats.json"])
        check(stats["design"] == run["top"] and stats["platform"] == "asap7"
              and stats["provenance"]["def_fingerprint"] == fp, "external DEF mismatch")
    manifest = raw["graph/dataset/graph_manifest.json"]
    graph = ph._json(manifest)
    variants = graph["variants"]
    check(manifest == raw["graph/reports/graph_dataset.json"] and graph["status"] == "ok"
          and graph["design"] == run["top"] and graph["platform"] == "asap7"
          and graph["dataset_tier"] == "research" and graph["signoff_health"] == gate
          and set(variants) == set("bcdef")
          and set(tensors) == {"dataset/" + k + "_graph.pt" for k in variants}
          and len(set(tensors.values())) == 5
          and all(Path(v["path"]) == base.parents[2]/"dataset"/(k + "_graph.pt")
                  for k, v in variants.items()), "external graph manifests disagree")
    checks = gate["checks"]
    check(gate["mode"] == "warn" and gate["status"] == "dirty"
          and gate["blockers"] == ["drc", "lvs", "orfs"]
          and checks["drc"]["status"] == checks["lvs"]["status"] == "missing"
          and checks["orfs"]["status"] == checks["artifact_digest"]["status"] == "unknown",
          "unexpected external signoff status")
    verify = ph._json(raw["graph/reports/verify.json"])
    rows = verify["results"]
    failures = [r["check"] for r in rows if r["ok"] is False]
    check(verify["design"] == run["top"] and len(rows) == 288 and verify["skipped"] == []
          and verify["failed"] == len(failures) == 1
          and verify["passed"] == sum(r["ok"] is True for r in rows) == 287
          and failures == ["signoff.gate verdict pass (manifest signoff_health)"],
          "unexpected external verification result")
    return dict(case=run["case"], branch=run["id"], top=run["top"], evidence_sha256=seal,
                source="external_graph_export", matched_artifacts=names, variants=sorted(variants),
                tensor_sha256=tensors, tensors_reverified=False, graph_generated=True,
                passed=verify["passed"], failed=verify["failed"], total=len(rows), failures=failures,
                gate=gate["status"], blockers=gate["blockers"], dataset_tier=graph["dataset_tier"],
                verification_passed=False, publishable=False, promotion_authorized=False)
