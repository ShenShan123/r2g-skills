"""Run the RTL-Repair paper subset, then independently verify emitted RTL."""
from __future__ import annotations

import argparse
import platform
import subprocess
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import tomli

from course import frozen, load
from verify import ROOT, assert_digest, run_tool, save_json, simulate


def run_case(case, upstream, output, course, paper):
    for name, expected in case["upstream_sha256"].items():
        assert_digest(upstream / name, expected)
    folder = output / case["id"]
    folder.mkdir()
    test = paper["trace_tests"][case["design"]]
    before, before_timing = simulate(case, upstream / case["buggy"], upstream, folder / "buggy", course)
    command = [
        sys.executable, str(upstream / "rtlrepair.py"), "--project", str(upstream / case["project"]),
        "--bug", case["bug"], "--testbench", test, "--working-dir", str(folder / "solver"),
        "--solver", paper["solver"], "--init", paper["init"],
        "--timeout", str(paper["solver_timeout_s"]),
    ]
    if paper["incremental"]:
        command.append("--incremental")
    process = run_tool(command, folder, paper["process_timeout_s"], folder / "solver.log")
    result = {"case_id": case["id"], "design": case["design"], "bug": case["bug"],
              "trace_test": test, "before": before, "before_timing": before_timing,
              "process": process, "tool_result": process["status"], "patches": [],
              "final_verification": "NO_PATCH"}
    result_path = folder / "solver/result.toml"
    if process["status"] == "OK" and not result_path.exists():
        result["tool_result"] = "MISSING_RESULT"
    if process["status"] == "OK" and result_path.exists():
        try:
            receipt = tomli.loads(result_path.read_text())
        except tomli.TOMLDecodeError:
            result["tool_result"] = "INVALID_RESULT"
            return result
        result["tool_result"] = receipt.get("custom", {}).get("status", "UNKNOWN")
        for i, patch in enumerate(receipt.get("repairs", []), 1):
            filename = patch["name"]
            path = (result_path.parent / filename).resolve()
            if not path.is_file() or not path.is_relative_to(result_path.parent):
                verification, timing = {"status": "MISSING_PATCH"}, {}
            else:
                verification, timing = simulate(
                    case, path, upstream, folder / f"patch-{i}", course)
            result["patches"].append({"path": f"solver/{filename}", "verification": verification,
                                      "verification_timing": timing, "metadata": patch})
        if result["patches"]:
            result["final_verification"] = result["patches"][0]["verification"]["status"]
    print(result["case_id"], before["status"], result["tool_result"], result["final_verification"],
          flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upstream", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--case", action="append", help="one case ID for smoke, repeat for subsets")
    parser.add_argument("--jobs", type=int, default=1)
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    course, paper = load(ROOT / "config.json"), load(ROOT / "paper/config.json")
    frozen(ROOT)
    data = load(ROOT / "cases.json")
    cases = {case["id"]: case for case in data["targets"] + data["sources"]}
    selected = args.case or paper["cases"]
    if set(selected) - set(paper["cases"]) or len(selected) != len(set(selected)):
        parser.error("--case must select unique IDs from paper/config.json")
    upstream, output = args.upstream.resolve(), args.out.resolve()
    if subprocess.check_output(["git", "-C", str(upstream), "rev-parse", "HEAD"],
                               text=True).strip() != course["upstream_commit"]:
        parser.error("wrong RTL-Repair checkout")
    if subprocess.run(["git", "-C", str(upstream), "diff", "--quiet", "HEAD", "--",
                       "rtlrepair.py", "rtlrepair", "synth", "benchmarks", "pyverilog"]).returncode:
        parser.error("tracked RTL-Repair sources or benchmark data differ from the pinned commit")
    if not (upstream / "synth/target/release/synth").is_file():
        parser.error("build the RTL-Repair Rust synthesizer first")
    tool_versions = {"python": platform.python_version(), "platform": platform.platform()}
    for tool, flag in (("verilator", "--version"), ("bitwuzla", "--version"), ("yosys", "-V"),
                       ("iverilog", "-V"), ("vvp", "-V")):
        probe = subprocess.run([tool, flag], capture_output=True, text=True, timeout=10, check=True)
        tool_versions[tool] = (probe.stdout + probe.stderr).splitlines()[0].strip()
    if not tool_versions["verilator"].startswith("Verilator 4."):
        parser.error("the paper adapter requires Verilator 4")
    output.mkdir(parents=True, exist_ok=False)
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        tasks = [pool.submit(run_case, cases[key], upstream, output, course, paper)
                 for key in selected]
        rows = [job.result() for job in tasks]
    save_json(output / "report.json", {
        "upstream": course["upstream_commit"], "configuration": paper, "tools": tool_versions,
        "cases": rows, "denominator": len(rows), "design_count": len({row["design"] for row in rows}),
        "triggered_bugs": sum(row["before"]["status"] == "FUNCTIONAL_FAIL" for row in rows),
        "tool_statuses": Counter(row["tool_result"] for row in rows),
        "first_patch_verification": Counter(row["final_verification"] for row in rows),
    })


if __name__ == "__main__":
    main()
