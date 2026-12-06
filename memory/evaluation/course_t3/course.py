"""Fixed Top-1 replay and evaluation for the TEHM RTL repair course."""
from __future__ import annotations

import argparse
import csv
import json
import platform
import subprocess
import sys
import tempfile
from collections import Counter
from contextlib import closing
from pathlib import Path
from time import perf_counter_ns

from contracts import MemoryQuery
import tehm
from tehm.artifact_store import ArtifactStore
from tehm.canonical.capture import ExecutionRecord, capture
from tehm.db import connect, ensure_schema
from tehm.retrieval.index import RuleIndex
from tehm.retrieval.recall import RECALL_VERSION, high_recall

from verify import ROOT, assert_digest, digest, save_json, verify


SCORABLE = {"APPLICABLE", "INAPPLICABLE", "UNKNOWN"}
RELATIONS = ("same_family_cross_design", "cross_family", "unknown_family")


def load(path):
    return json.loads(path.read_text())


def runtime_version():
    memory_dir = Path(tehm.__file__).resolve().parents[1]
    marker = memory_dir / "tehm_release_commit.txt"
    if marker.is_file():
        return marker.read_text().strip()
    git = subprocess.run(["git", "-C", str(memory_dir), "rev-parse", "HEAD"],
                         capture_output=True, text=True)
    return git.stdout.strip() if git.returncode == 0 else "UNKNOWN"


def frozen(directory, *, include_labels=False):
    for line in (directory / "frozen_inputs.sha256").read_text().splitlines():
        hash_value, name = line.split("  ", maxsplit=1)
        if name != "labels.csv" or include_labels:
            assert_digest(directory / name, hash_value)


def source_link(config, path):
    repository = config["upstream_url"].removesuffix(".git")
    return f"{repository}/blob/{config['upstream_commit']}/{path}"


def capture_source(conn, store, case, observation, config):
    case_id = case["id"]
    before, after = observation["buggy"], observation["reference"]
    if (before["status"], after["status"]) != ("FUNCTIONAL_FAIL", "PASS"):
        raise ValueError(f"{case_id} has no confirmed failing/passing source pair")
    evidence = store.put_json("report", observation, producer=config["version"])
    patch = store.put_file("diff", ROOT / f"teacher/patches/{case_id}.diff",
                           producer=config["version"])
    action = {
        "experience_id": case_id, "design_family": case["family"], **case["experience"],
        "source_version": config["upstream_commit"],
        "buggy_source": source_link(config, case["buggy"]),
        "reference_source": source_link(config, case["reference"]),
        "buggy_sha256": case["upstream_sha256"][case["buggy"]],
        "reference_sha256": case["upstream_sha256"][case["reference"]],
        "test_config": source_link(config, case["project"]),
        "verification_method": case["test"]["type"],
        "evidence_locations": {
            "observation": f"observations.json#{case_id}",
            "patch": f"teacher/patches/{case_id}.diff",
        },
        "patch_ref": patch, "evidence_ref": evidence,
    }
    record = ExecutionRecord(
        record_id=f"{config['version']}:{case_id}", domain="rtl", project_id="course-t3",
        design_id=case["design"], lineage_id=case["lineage"],
        repository_ref=config["upstream_commit"],
        before={"config": {"case_id": case_id, "rtl_sha256": action["buggy_sha256"]},
                "failure_signature": observation["diagnostic"],
                "reports": {"rtl": {"status": "violations"}},
                "artifacts": {"simulation_report": evidence}},
        after={"config": {"case_id": case_id, "rtl_sha256": action["reference_sha256"]},
               "reports": {"rtl": {"status": "clean"}},
               "artifacts": {"simulation_report": evidence, "reference_diff": patch}},
        action={"domain": "rtl.COURSE_REFERENCE_RESTORE",
                "transformation_family": action["mechanism"], "payload": action},
        observation_delta={"experiment_kind": "REPAIR", "original_failure": "REMOVED",
                           "first_divergence": {"before": before["first_divergence"], "after": None},
                           "failing_tests": {"before": 1, "after": 0}},
        verification={"verdict": "PASS", "oracle_type": "TARGET_TEST", "confidence_tier": "T",
                      "scope": "course:frozen_functional_trace",
                      "obligation_coverage": 1.0, "oracle_complete": True,
                      "tool_versions": {"iverilog": config["teacher_iverilog"]},
                      "evidence_refs": [evidence["digest"], patch["digest"]]},
        episode={"episode_id": f"{config['version']}:{case_id}", "lineage_id": case["lineage"],
                 "mechanism_family": action["mechanism"], "step_index": 0,
                 "terminal_status": "VERIFIED_REPAIR"},
    )
    receipt = capture(
        conn, store, record, dataset_campaign_id=config["version"], dataset_split="training",
        frozen_snapshot_digest=digest((ROOT / "frozen_inputs.sha256").read_bytes()))
    return {"experience_id": case_id, **receipt.to_dict()}


def make_index(sources, observations, config, work):
    """Project canonical diagnostic/procedural views into a lenient recall index."""
    store = ArtifactStore(work / "artifacts")
    with closing(connect(work / "memory.sqlite")) as conn:
        ensure_schema(conn)
        receipts = [capture_source(conn, store, case, observations[case["id"]], config)
                    for case in sources]
        rows = conn.execute(
            """SELECT t.transition_id, t.action_json, s.design_id, s.lineage_id,
                      d.payload_json AS diagnostic_json, p.payload_json AS procedural_json
               FROM tehm_dataset_membership AS m
               JOIN tehm_transitions AS t ON t.transition_id = m.transition_id
               JOIN tehm_states AS s ON s.state_id = t.source_state_id
               JOIN tehm_views AS d ON d.owner_type = 'state'
                    AND d.owner_id = s.state_id AND d.view_type = 'diagnostic'
               JOIN tehm_views AS p ON p.owner_type = 'transition'
                    AND p.owner_id = t.transition_id AND p.view_type = 'procedural'
               WHERE m.campaign_id = ? AND m.split = 'training' AND m.learner_eligible = 1
                    AND t.outcome = 'PASS'""",
            (config["version"],)).fetchall()
        rule_count = conn.execute("SELECT COUNT(*) FROM tehm_rules").fetchone()[0]
    index = RuleIndex()
    records = {}
    for row in rows:
        card = json.loads(row["action_json"])["payload"]
        check = json.loads(row["diagnostic_json"])["failure_signature"]["structural_locus"]
        procedure = json.loads(row["procedural_json"])
        experience_id = card["experience_id"]
        records[experience_id] = {
            **card, "design": row["design_id"], "lineage": row["lineage_id"],
            "source_transition": row["transition_id"], "observed_check": check,
        }
        index.rules[experience_id] = {
            "rule_id": experience_id, "before_pattern": {"target_check": check},
            "obligations": procedure["obligations"],
        }
    # TEHM high_recall preserves insertion order for ties.
    index.rules = dict(sorted(index.rules.items()))
    if len(records) != config["experience_count"] or rule_count != 0:
        raise ValueError("unexpected training evidence or authority in the course store")
    return index, records, receipts


def queries(manifest, observations, sources):
    lineages = {source["lineage"] for source in sources}
    targets = manifest["targets"]
    if ({case["lineage"] for case in targets} & lineages or len(lineages) < 2 or
            len({case["id"] for case in targets}) != len(targets)):
        raise ValueError("target and source must have independent design lineages and unique case IDs")
    result = [{"id": case["id"], "family": case["family"],
               "diagnostic": observations[case["id"]]["diagnostic"]}
              for case in targets]
    if boundary := manifest.get("boundary"):
        result.append({"id": boundary["id"], "family": "UNKNOWN",
                       "diagnostic": {"check": "UNKNOWN", "description": boundary["description"]}})
    return result


def ranked_targets(index, records, targets):
    for target in targets:
        diagnostic = target["diagnostic"]
        query = MemoryQuery(query_plan={"check": diagnostic["check"]})
        start = perf_counter_ns()
        match, = high_recall(index, query, limit=1)
        retrieval_ns = perf_counter_ns() - start
        card = records[match.rule_id]
        if target["family"] == "UNKNOWN":
            relation = "unknown_family"
        elif target["family"] == card["design_family"]:
            relation = "same_family_cross_design"
        else:
            relation = "cross_family"
        yield target, card, {
            "case_id": target["id"], "experience_id": match.rule_id, "relation": relation,
            "similarity": match.similarity, "matched_keys": match.matched_keys,
            "retrieval_ns": retrieval_ns, "target_check": diagnostic["check"],
            "experience_check": card["observed_check"], "source_transition": card["source_transition"],
        }


def decision(impl, target, card, config):
    if impl is None:
        return {"provided": True, "reason": "direct_top1", "status": "OK", "filter_ns": 0}
    start = perf_counter_ns()
    try:
        payload = {"target": {"diagnostic": target["diagnostic"], "family": target["family"]},
                   "experience": card}
        proc = subprocess.run([sys.executable, str(impl)], input=json.dumps(payload),
                              text=True, capture_output=True, timeout=config["filter_timeout_s"])
        if proc.returncode:
            status = {"provided": False, "reason": f"plugin exit {proc.returncode}: {proc.stderr[:200]}",
                      "status": "ERROR"}
        else:
            value = json.loads(proc.stdout)
            if (not isinstance(value, dict) or type(value.get("provide")) is not bool or
                    not isinstance(value.get("reason"), str) or not value["reason"].strip()):
                raise ValueError("expected JSON with boolean provide and nonempty reason")
            status = {"provided": value["provide"], "reason": value["reason"], "status": "OK"}
    except subprocess.TimeoutExpired:
        status = {"provided": False, "reason": "plugin timeout", "status": "TIMEOUT"}
    except (OSError, ValueError) as error:
        status = {"provided": False, "reason": str(error), "status": "ERROR"}
    return {**status, "filter_ns": perf_counter_ns() - start}


def predict(index, records, targets, config, *, impl=None):
    return [{**ranked, **decision(impl, target, card, config)}
            for target, card, ranked in ranked_targets(index, records, targets)]


def load_labels(directory, cases, experience_ids):
    with (directory / "labels.csv").open(newline="") as handle:
        rows = list(csv.DictReader(handle))
    labels = {(row["case_id"], row["experience_id"]): row for row in rows}
    expected = {(case["id"], eid) for case in cases for eid in experience_ids}
    if (len(labels) != len(rows) or expected != set(labels) or
            any(row["label"] not in SCORABLE or not row["reason"].strip() for row in rows)):
        raise ValueError("expected exactly one reasoned label for each frozen case/experience pair")
    return labels


def score(predictions, baseline, labels):
    if [row["case_id"] for row in predictions] != [row["case_id"] for row in baseline]:
        raise ValueError("predictions must cover exactly the frozen targets in order")
    result = []
    for row, expected in zip(predictions, baseline):
        if row["experience_id"] != expected["experience_id"]:
            raise ValueError(f"{row['case_id']} changed the frozen Top-1 candidate")
        if (type(row.get("provided")) is not bool or row.get("status") not in {"OK", "ERROR", "TIMEOUT"}
                or not isinstance(row.get("reason"), str) or not row["reason"].strip()
                or any(type(row.get(key)) is not int or row[key] < 0
                       for key in ("filter_ns", "retrieval_ns"))):
            raise ValueError(f"{row['case_id']} has an invalid filter decision")
        label = labels[(row["case_id"], expected["experience_id"])]
        result.append({
            **expected, "filter_ns": row["filter_ns"], "retrieval_ns": row["retrieval_ns"],
            "status": row["status"],
            "provided": row["provided"] and row["status"] == "OK", "reason": row["reason"],
            "label": label["label"], "label_reason": label["reason"],
        })
    return result


def summarize(rows):
    labels = Counter(row["label"] for row in rows)
    errors = Counter(row["status"] for row in rows if row["status"] != "OK")
    good = sum(row["provided"] and row["label"] == "APPLICABLE" for row in rows)
    wrong = sum(row["provided"] and row["label"] == "INAPPLICABLE" for row in rows)
    return {"cases": len(rows), "judged_cases": len(rows) - labels["UNKNOWN"],
            "provided": sum(row["provided"] for row in rows),
            "applicable_pairs": labels["APPLICABLE"], "inapplicable_pairs": labels["INAPPLICABLE"],
            "correct_provisions": good, "false_provisions": wrong,
            "missed_applicable": labels["APPLICABLE"] - good,
            "unknown_pairs": labels["UNKNOWN"],
            "unknown_provided": sum(row["provided"] and row["label"] == "UNKNOWN" for row in rows),
            "plugin_errors": errors["ERROR"], "plugin_timeouts": errors["TIMEOUT"],
            "abstentions": sum(not row["provided"] and row["status"] == "OK" for row in rows),
            "retrieval_total_ms": round(sum(row["retrieval_ns"] for row in rows) / 1e6, 6),
            "filter_total_ms": round(sum(row["filter_ns"] for row in rows) / 1e6, 6),
            "filter_max_ms": round(max((row["filter_ns"] for row in rows), default=0) / 1e6, 6)}


def report(rows):
    return {"metrics": summarize(rows),
            "by_family_relation": {name: summarize([row for row in rows if row["relation"] == name])
                                   for name in RELATIONS},
            "cases": rows}


def comparison(direct, method, config):
    before, after = direct["metrics"], method["metrics"]
    lower_false = after["false_provisions"] < before["false_provisions"]
    preserve_correct = after["correct_provisions"] >= before["correct_provisions"]
    within_budget = max(row["filter_ns"] for row in method["cases"]) <= config["filter_budget_ms_per_case"] * 10**6
    completed = after["plugin_errors"] == after["plugin_timeouts"] == 0
    return {"false_provisions_reduced": lower_false, "correct_provisions_preserved": preserve_correct,
            "within_filter_budget": within_budget, "all_cases_completed": completed,
            "retained_correct": [row["case_id"] for row in method["cases"]
                                 if row["label"] == "APPLICABLE" and row["provided"]],
            "removed_false": [row["case_id"] for row in method["cases"]
                              if row["label"] == "INAPPLICABLE" and not row["provided"]
                              and row["status"] == "OK"],
            "lost_correct": [row["case_id"] for row in method["cases"]
                             if row["label"] == "APPLICABLE" and not row["provided"]],
            "passes_benefit_rule": lower_false and preserve_correct and within_budget and completed}


def emit(result, out):
    if out:
        save_json(out, result)
    else:
        print(json.dumps(result, indent=2, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("smoke", "baseline", "compare", "verify", "predict", "score"))
    parser.add_argument("--out", type=Path, help="JSON result path, or a fresh directory for verify")
    parser.add_argument("--impl", type=Path, help="Python JSON stdin/stdout filter")
    parser.add_argument("--upstream", type=Path, help="pinned RTL-Repair source checkout for verify")
    parser.add_argument("--teacher-dir", type=Path, help="private case/label directory")
    parser.add_argument("--queries-out", type=Path, help="write sanitized teacher queries")
    parser.add_argument("--queries", type=Path, help="sanitized query JSON for blind predict")
    parser.add_argument("--predictions", type=Path, help="prediction JSON for score")
    parser.add_argument("--memory-out", type=Path, help="persist TEHM SQLite and evidence in a new directory")
    args = parser.parse_args()
    if args.mode == "compare" and args.impl is None:
        parser.error("compare requires --impl")
    if args.impl is not None and (args.mode not in {"compare", "predict"} or not args.impl.is_file()):
        parser.error("--impl must name a file and is used only with compare or predict")
    if args.mode == "predict" and (args.queries is None or args.teacher_dir):
        parser.error("predict requires --queries and runs without --teacher-dir")
    if args.mode == "score" and args.predictions is None:
        parser.error("score requires --predictions")
    if args.mode == "verify" and (args.upstream is None or args.out is None):
        parser.error("verify requires --upstream and --out")
    if args.teacher_dir and args.mode in {"compare", "smoke"}:
        parser.error("use separate predict and score commands for teacher evaluation")
    if args.queries_out and args.mode != "baseline":
        parser.error("--queries-out is available with baseline")

    config = load(ROOT / "config.json")
    is_scoring = args.mode in {"smoke", "baseline", "compare", "score"}
    frozen(ROOT, include_labels=is_scoring and not args.teacher_dir)
    public = load(ROOT / "cases.json")
    sources = public["sources"]
    dataset = args.teacher_dir or ROOT
    if args.teacher_dir:
        frozen(dataset, include_labels=is_scoring)
    manifest = load(dataset / "cases.json")
    if args.mode == "verify":
        cases = manifest["targets"] if args.teacher_dir else sources + manifest["targets"]
        return not verify(cases, args.upstream, args.out, config)

    if (len(sources) != config["experience_count"] or
            len(public["targets"]) != config["public_case_count"]):
        raise ValueError("frozen public case denominator changed")
    source_obs = load(ROOT / "observations.json")
    targets = load(args.queries) if args.mode == "predict" else queries(
        manifest, source_obs if dataset == ROOT else load(dataset / "observations.json"), sources)
    if args.teacher_dir and {case["lineage"] for case in manifest["targets"]} & {
            case["lineage"] for case in public["targets"]}:
        raise ValueError("teacher evaluation must hold out whole design lineages")
    if args.queries_out:
        save_json(args.queries_out, targets)

    with tempfile.TemporaryDirectory(prefix="course-t3-memory-") as tmp:
        work = args.memory_out or Path(tmp)
        if args.memory_out:
            work.mkdir(parents=True, exist_ok=False)
        index, records, receipts = make_index(sources, source_obs, config, work)
        if args.memory_out:
            save_json(work / "receipts.json", receipts)
        if args.mode == "predict":
            emit(predict(index, records, targets, config, impl=args.impl), args.out)
            return 0
        labels = load_labels(dataset, targets, records)
        if args.mode == "smoke":
            targets = [target for target in targets if target["id"] == config["smoke_case"]]
        baseline = predict(index, records, targets, config)
        direct = report(score(baseline, baseline, labels))
        result = {"version": config["version"], "split": "heldout" if args.teacher_dir else "public",
                  "mode": args.mode, "upstream_commit": config["upstream_commit"],
                  "tehm_commit": runtime_version(), "frozen_tehm_commit": config["tehm_commit"],
                  "recall_version": RECALL_VERSION,
                  "runtime_python": platform.python_version(), "source_experiences": len(records),
                  "source_designs": len({source["design"] for source in sources}),
                  "frozen_cases_sha256": digest((dataset / "cases.json").read_bytes()),
                  "frozen_labels_sha256": digest((dataset / "labels.csv").read_bytes()),
                  "frozen_config_sha256": digest((ROOT / "config.json").read_bytes()),
                  "filter_budget_ms_per_case": config["filter_budget_ms_per_case"],
                  "direct_top1": direct}
        if args.mode == "smoke":
            row, = direct["cases"]
            if (row["experience_id"], row["label"], row["provided"]) != ("E01", "APPLICABLE", True):
                raise ValueError("smoke result differs from the expected E01/APPLICABLE/provide")
        if args.mode in {"compare", "score"}:
            predictions = (load(args.predictions) if args.mode == "score" else
                           predict(index, records, targets, config, impl=args.impl))
            method = report(score(predictions, baseline, labels))
            result.update(method=method, comparison=comparison(direct, method, config))
        emit(result, args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
