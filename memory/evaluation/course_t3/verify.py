"""Recheck the frozen RTL pairs and extract pre-repair diagnostics."""
from __future__ import annotations

import csv
import difflib
import hashlib
import io
import json
import platform
import re
import subprocess
import tempfile
from pathlib import Path
from time import perf_counter

from tehm.rtl.verilog_parse import parse_verilog


ROOT = Path(__file__).resolve().parent


def digest(data):
    return hashlib.sha256(data).hexdigest()


def assert_digest(path, expected):
    if digest(path.read_bytes()) != expected:
        raise ValueError(f"input SHA-256 mismatch: {path}")


def save_json(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def run_tool(command, cwd, timeout, logfile):
    start = perf_counter()
    try:
        result = subprocess.run(command, cwd=cwd, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as error:
        logfile.write_bytes((error.stdout or b"") + (error.stderr or b""))
        status, returncode = "TIMEOUT", None
    except OSError as error:
        logfile.write_text(str(error))
        status, returncode = "TOOL_ERROR", None
    else:
        logfile.write_bytes(result.stdout + result.stderr)
        status, returncode = ("OK" if result.returncode == 0 else "EXIT_ERROR"), result.returncode
    return {"status": status, "returncode": returncode,
            "elapsed_ms": round((perf_counter() - start) * 1000, 3)}


def read_csv(data):
    return [[cell.strip().lower() for cell in row]
            for row in csv.reader(io.StringIO(data.decode()))]


def decoder_oracle():
    rows = [["vector", "y"]]
    for vector in range(16):
        expected = 255 ^ (1 << (vector & 7)) if vector & 8 else 255
        rows.append([str(vector), f"{expected:08b}"])
    return rows


def compare_trace(expected, trace, *, allow_extra):
    actual = read_csv(trace)
    if (not actual or len(actual) < len(expected) or
            (len(actual) != len(expected) and not allow_extra) or
            actual[0] != expected[0] or
            any(len(row) != len(expected[0]) for row in actual)):
        return {"status": "TRACE_ERROR", "reason": "trace header or dimensions differ",
                "actual_samples": max(len(actual) - 1, 0)}
    first, mismatch_rows = None, 0
    for index, (oracle, observed) in enumerate(zip(expected[1:], actual[1:]), 1):
        if oracle[0] != observed[0]:
            return {"status": "TRACE_ERROR", "reason": f"sample {index} is misaligned"}
        differences = [{"signal": name, "expected": wanted, "observed": value}
                       for name, wanted, value in zip(expected[0][1:], oracle[1:], observed[1:])
                       if wanted != "x" and wanted != value]
        if differences:
            mismatch_rows += 1
            if first is None:
                first = {"sample": index, "timestamp_or_vector": oracle[0],
                         "differences": differences}
    return {"status": "FUNCTIONAL_FAIL" if mismatch_rows else "PASS",
            "checked_samples": len(expected) - 1, "extra_samples": len(actual) - len(expected),
            "mismatch_rows": mismatch_rows, "first_divergence": first}


def observe(case, source, result):
    """The ranker's coarse check uses only the defective RTL and failing trace."""
    blocks = [block for module in parse_verilog(source) for block in module.always_blocks]
    edge_or_clock = any(block.sensitivity in (["negedge", "clk"], ["clk"])
                        for block in blocks)
    clocked_writes = [
        assignment for block in blocks if block.is_sequential
        for assignment in block.assigns
        if assignment.lhs.replace(" ", "").split("[")[0] not in {"i", "j", "k"}
    ]
    blocking = bool(clocked_writes) and all(write.blocking for write in clocked_writes)
    first = result.get("first_divergence")
    unknown = any(diff["observed"] in {"x", "z"} for diff in (first or {}).get("differences", []))
    if not first:
        check = "UNKNOWN"
    elif unknown:
        check = "uninitialized_output"
    elif edge_or_clock:
        check = "clock_event"
    elif blocking:
        check = "clocked_blocking_write"
    else:
        check = "wrong_output_value"
    uncommented = re.sub(r"//[^\n]*|/\*.*?\*/", "", source, flags=re.S)
    selector_tests = [
        re.sub(r"\s+", "", match)
        for match in re.findall(r"\{[^{}]+\}\s*==\s*\d+'[bBhHdD][0-9a-fA-F_xXzZ]+", uncommented)
    ]
    return {"check": check, "trigger": "frozen_functional_test",
            "first_divergence": first, "bare_or_falling_clk": edge_or_clock,
            "all_clocked_writes_blocking": blocking,
            "clocked_assignments": [{"lhs": write.lhs, "blocking": write.blocking}
                                    for write in clocked_writes],
            "selector_tests": selector_tests,
            "temporal_signature": "clocked" if case["family"] == "clocked_state_update"
            else "combinational", "structural_locus": check}


def simulate(case, source, upstream, evidence, config):
    evidence.mkdir()
    spec = case["test"]
    course_test = spec["type"] == "decoder_truth_table"
    test_root = ROOT if course_test else upstream
    expected = decoder_oracle() if course_test else read_csv((upstream / spec["oracle"]).read_bytes())
    if course_test:
        assert_digest(ROOT / spec["files"][0], spec["testbench_sha256"])
    with tempfile.TemporaryDirectory(prefix="t3-sim-") as temp:
        work = Path(temp)
        compiled = run_tool(["iverilog", "-g2012", "-I", str(source.parent), "-o", "sim",
                             *[str(test_root / test) for test in spec["files"]], str(source)],
                            work, config["compile_timeout_s"], evidence / "compile.log")
        if compiled["status"] != "OK":
            result = {"status": ("COMPILE_FAIL" if compiled["status"] == "EXIT_ERROR"
                                 else compiled["status"])}
            return result, {"compile": compiled}
        simulated = run_tool(["vvp", "sim"], work, config["simulation_timeout_s"],
                             evidence / "simulation.log")
        trace_path = work / spec["trace"]
        if not trace_path.is_file():
            trace = None
        else:
            trace = trace_path.read_bytes()
            (evidence / "trace.csv").write_bytes(trace)
        if simulated["status"] != "OK":
            result = {"status": ("SIMULATION_ERROR" if simulated["status"] == "EXIT_ERROR"
                                 else simulated["status"])}
        elif trace is None:
            result = {"status": "TRACE_ERROR", "reason": "trace file missing"}
        else:
            # The upstream flip-flop oracle is a prefix of its testbench output.
            result = compare_trace(expected, trace, allow_extra=case["design"] == "flip_flop")
            result["trace_sha256"] = digest(trace)
        return result, {"compile": compiled, "simulation": simulated}


def verify(cases, upstream, output, config):
    upstream = upstream.resolve()
    head = subprocess.check_output(["git", "-C", str(upstream), "rev-parse", "HEAD"],
                                   text=True).strip()
    if head != config["upstream_commit"]:
        raise ValueError(f"expected upstream {config['upstream_commit']}, found {head}")
    output.mkdir(parents=True, exist_ok=False)
    versions = {"python": platform.python_version(), "platform": platform.platform(), "git": head}
    for tool in ("iverilog", "vvp"):
        command = subprocess.run([tool, "-V"], capture_output=True, text=True, timeout=10)
        versions[tool] = (command.stdout + command.stderr).splitlines()[0].strip()

    observations, timings = {}, {}
    for case in cases:
        for path, expected in case["upstream_sha256"].items():
            assert_digest(upstream / path, expected)
        folder = output / case["id"]
        folder.mkdir()
        runs, elapsed = {}, {}
        for version in ("buggy", "reference"):
            runs[version], elapsed[version] = simulate(case, upstream / case[version], upstream,
                                                       folder / version, config)
        source = (upstream / case["buggy"]).read_text()
        observations[case["id"]] = {**runs, "diagnostic": observe(case, source, runs["buggy"])}
        if "experience" in case:
            reference = (upstream / case["reference"]).read_text()
            patch = difflib.unified_diff(source.splitlines(keepends=True),
                                         reference.splitlines(keepends=True),
                                         fromfile=case["buggy"], tofile=case["reference"])
            (folder / "reference.diff").write_text("".join(patch))
        timings[case["id"]] = elapsed
        print(case["id"], runs["buggy"]["status"], runs["reference"]["status"])
    save_json(output / "observations.json", observations)
    save_json(output / "verification_report.json", {"tools": versions, "cases": timings})
    return all(row["buggy"]["status"] == "FUNCTIONAL_FAIL" and row["reference"]["status"] == "PASS"
               for row in observations.values())
