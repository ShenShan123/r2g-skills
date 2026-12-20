#!/usr/bin/env python3
"""Expand screened RTL candidates into netlist graphs — the converged backend.

Replaces the source skill's bundled `expand_external_benchmark_dataset.py`
(30pt era). The acquire front-end (RTL sanitization, helper-module injection,
top detection, sv2v/vhd2vl fallbacks, LEC-lite, signature dedup) and the
bookkeeping contract (`_design_status/`, `index.csv`, `design_meta.json`) are
ported intact; the two backends are converged onto sibling r2g sub-skills:

  * synthesis  -> signoff-loop scripts/flow/run_orfs.sh with ORFS_STAGES=synth.
    Each candidate becomes a mini project dir (constraints/config.mk +
    constraint.sdc) under <workspace>/synth_projects/<design>/, so the r2g Hard
    Rules hold by construction: FLOW_VARIANT = the candidate's unique design id
    (derived from the project dir basename), one config per DESIGN_NAME+variant.
  * graph      -> def-graph scripts/extract/graph/netlist_graph.py producing
    netlist_graph.pt (the shared pre-layout netlist graph format — the 30pt
    converter is retired, see rtl-acquire-ingestion-2026-07-09.md amendment).
    Needs $R2G_GRAPH_PYTHON (torch venv); SKIPs with a HINT when absent — the
    design is then recorded as graph_skipped, NEVER success. A configured one
    that cannot start refuses the whole round (exit 2) before any design.
  * learning   -> every candidate whose flow RAN (pass or fail) is ingested into
    signoff-loop knowledge.sqlite via knowledge/ingest_run.py (honesty
    invariant: ingest after EVERY flow). config.mk carries
    `export R2G_FLOW_SCOPE = synth_only` so a synth-only pass ingests as a pass
    within its declared scope instead of a misleading 'partial'.

Env knobs (all optional; resolution via skill_env -> shared _env.sh):
  R2G_ACQUIRE_PLATFORM       target ORFS platform (default nangate45)
  R2G_ACQUIRE_SYNTH_TIMEOUT  per-candidate synth timeout seconds (default 3600)
  R2G_ACQUIRE_NUM_CORES      cap ORFS NUM_CORES per flow (Hard Rule: flows x cores ~ machine)
  R2G_ACQUIRE_SKIP_INGEST    "1" disables the knowledge ingest (unit tests)
  R2G_GRAPH_PYTHON           torch venv python for the graph stage
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
SCRIPTS_DIR = SCRIPT_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from skill_env import (  # noqa: E402
    REPO_ROOT,
    default_flow_dir,
    default_out_root,
    default_workspace_root,
    default_yosys,
    graph_python,
    graph_python_start_error,
    knowledge_dir,
    netlist_graph_script,
    resolve_platform_paths_script,
    resolve_str_env,
    run_orfs_script,
)
from skill_env import default_downloads_root  # noqa: E402
from common.frontend_capability import (  # noqa: E402
    _yosys_exe,
    capability_record,
    frontend_available,
    select_frontend,
)
from common import acquire_filters as filters  # noqa: E402
from common.rtl_readiness import (  # noqa: E402
    assess as assess_rtl_readiness,
    find_status_root,
)
from acquire.import_expander_snapshot import (  # noqa: E402
    SnapshotError as ExpanderSnapshotError,
    verified_candidate_provenance,
)

GRAPH_FORMAT = "netlist_graph_v1"


def _upstream_repo_dir(source_path: Path) -> Path | None:
    """The project root a candidate came from — where its own status declaration
    lives. The clone directly under the downloads root when there is one, else
    the nearest ancestor carrying a status file (a local_tree candidate has no
    downloads-root ancestor)."""
    try:
        p = Path(source_path).resolve()
    except OSError:
        return None
    try:
        droot = default_downloads_root().resolve()
        repo = next((anc for anc in p.parents if anc.parent == droot), None)
        if repo is not None:
            return repo
    except Exception:
        pass
    return find_status_root(p)


def _read_text_or_none(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="ignore") if path.is_file() else None
    except OSError:
        return None


def source_provenance(source_path: Path) -> dict[str, str]:
    """Source origin stamps for a candidate (2026-07-16 full-pipeline issue 2):
    resolved upstream commit + license classification, read from the CLONED REPO
    the candidate came from (an ancestor directly under the downloads root), or
    best-effort from the local tree itself. The publish gate fails closed on
    anything but license 'allow' (+ a resolved commit for cloned repos)."""
    try:
        from acquire.clone_repo_manifest import classify_license, resolved_commit
    except Exception:
        return {"source_kind": "unknown", "source_commit": "",
                "license_status": "unknown", "license_evidence": "classifier_unavailable"}
    try:
        droot = default_downloads_root().resolve()
        p = Path(source_path).resolve()
    except OSError:
        return {"source_kind": "unknown", "source_commit": "",
                "license_status": "unknown", "license_evidence": "unresolvable_path"}
    repo_root = next((anc for anc in [p, *p.parents] if anc.parent == droot), None)
    if repo_root is not None:
        st, ev = classify_license(repo_root)
        return {"source_kind": "cloned_repo",
                "source_commit": resolved_commit(repo_root),
                "license_status": st, "license_evidence": ev}
    base = p if p.is_dir() else p.parent
    st, ev = classify_license(base)
    return {"source_kind": "local_tree", "source_commit": "",
            "license_status": st, "license_evidence": ev}
INDEX_FIELDS = [
    "design",
    "top",
    "synth_variant",
    "status",
    "cells",
    "comb_cells",
    "seq_cells",
    "nets",
    "source_path",
    "graph_format",
    "duplicate_reason",
    "notes",
    # Acquisition metrics (common/acquire_filters.py). Blank on rows written
    # before 2026-12-18 and on rows that never reached the measuring stage:
    # blank means NOT MEASURED, never 0.
    "rtl_loc",
    "macro_count",
    "has_testbench",
]

# Corpus knowledge from the source skill: designs whose RTL infers memories
# beyond the yosys default limit. Candidates may also set synth_memory_max_bits.
MEMORY_LIMIT_DESIGNS_64K = {
    "arm_core", "core_audio_top", "zipcpu_wbdmac", "zipcpu_zipdma",
    "wbscope_wishbone", "wbscope_axil", "wbscope_avalon", "wbscope_wb_compressed",
    "verilog_ethernet_arp", "verilog_ethernet_ip_complete",
    "verilog_ethernet_ip_complete_64", "verilog_ethernet_udp_core",
    "verilog_ethernet_udp_complete", "verilog_ethernet_udp_complete_64",
    "verilog_ethernet_udp64_core", "verilog_ethernet_udp_64",
    "verilog_ethernet_eth_mac_1g_fifo", "verilog_ethernet_eth_mac_1g_gmii_fifo",
    "verilog_ethernet_eth_mac_1g_rgmii_fifo", "verilog_ethernet_eth_mac_mii_fifo",
    "verilog_axis_frame_length_adjust_fifo",
    "verilog_axis_axis_frame_length_adjust_fifo", "verilog_axis_axis_async_fifo",
    "verilog_axis_axis_fifo", "verilog_axis_axis_fifo_adapter",
    "verilog_axis_axis_async_fifo_adapter", "wb2axip_axisgdma", "wb2axip_axidma",
    "wb2axip_aximm2s", "wb2axip_axis2mm", "wb2axip_axivfifo",
    "wb2axip_axivdisplay", "wb2axip_axivcamera",
}
MEMORY_LIMIT_DESIGNS_128K = {"verilog_axis_axis_ram_switch"}


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def normalize_netlist_text(text: str) -> str:
    text = re.sub(r"//.*", "", text)
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def run(
    cmd: list[str],
    cwd: Path | None = None,
    capture: bool = False,
    extra_env: dict[str, str] | None = None,
    timeout: int | None = None,
    drop_env: tuple[str, ...] = (),
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    for name in drop_env:
        env.pop(name, None)
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        check=False,
        text=True,
        capture_output=capture,
        env=env,
        timeout=timeout,
    )


# --- bookkeeping (contract unchanged from the source skill) -----------------

def design_status_paths(out_root: Path, design: str) -> tuple[Path, Path]:
    status_root = out_root / "_design_status"
    status_root.mkdir(parents=True, exist_ok=True)
    return status_root / f"{design}.json", status_root / f"{design}.jsonl"


def write_design_status(out_root: Path, design: str, *, stage: str, state: str,
                        details: dict | None = None) -> None:
    status_path, _ = design_status_paths(out_root, design)
    payload = {"design": design, "stage": stage, "state": state, "updated_at": now_iso()}
    if details:
        payload.update(details)
    status_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


def append_design_stage(out_root: Path, design: str, *, stage: str, state: str,
                        details: dict | None = None) -> None:
    _, stage_log = design_status_paths(out_root, design)
    event = {"design": design, "stage": stage, "state": state, "timestamp": now_iso()}
    if details:
        event.update(details)
    with stage_log.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(event, ensure_ascii=False) + "\n")


# A non-'none' risk_flags marker in `notes` (written by discover_download_candidates
# via common/rtl_risk) OR an explicit resource_tier=high flags a candidate for
# low-priority DEFERRAL to the tail of the round (codex #1). Never a rejection.
_RISK_FLAGS_RE = re.compile(r"risk_flags=(?!none\b)([^\s;,|]+)")


def _candidate_is_risky(row: dict) -> bool:
    if _RISK_FLAGS_RE.search(row.get("notes") or ""):
        return True
    return (row.get("resource_tier") or "").strip().lower() == "high"


def write_index(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=INDEX_FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def load_existing_index(path: Path) -> dict[str, dict]:
    if not path.exists():
        return {}
    with path.open("r", newline="", encoding="utf-8") as fh:
        return {row["design"]: row for row in csv.DictReader(fh)}


def restore_rows_from_output_root(out_root: Path) -> dict[str, dict]:
    rows: dict[str, dict] = {}
    for meta_path in sorted(out_root.glob("*/design_meta.json")):
        design = meta_path.parent.name
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        stats_path = meta_path.parent / "cell_stats.json"
        stats = {}
        if stats_path.exists():
            try:
                stats = json.loads(stats_path.read_text(encoding="utf-8"))
            except Exception:
                stats = {}
        rows[design] = {
            "design": design,
            "top": str(meta.get("top", "")),
            "synth_variant": str(meta.get("synth_variant", "")),
            "status": str(meta.get("status", "")),
            "cells": str(stats.get("cells", "")),
            "comb_cells": str(stats.get("comb_cells", "")),
            "seq_cells": str(stats.get("seq_cells", "")),
            "nets": str(stats.get("nets", "")),
            "source_path": str(meta.get("rtl_files", [""])[0] if meta.get("rtl_files") else ""),
            "graph_format": str(meta.get("graph_schema_version") or GRAPH_FORMAT),
            "duplicate_reason": str(meta.get("duplicate_reason", "")),
            "notes": str(meta.get("notes", "")),
            **_metric_columns(meta.get("acquisition_metrics") or {}),
        }
    return rows


def _metric_columns(metrics: dict) -> dict[str, str]:
    """Index columns for the acquisition metrics; a value that was not measured
    stays blank (blank is "unknown", never 0 / "no")."""
    tb = metrics.get("has_testbench")
    return {
        "rtl_loc": "" if metrics.get("rtl_loc") is None else str(metrics["rtl_loc"]),
        "macro_count": "" if metrics.get("macro_count") is None else str(metrics["macro_count"]),
        "has_testbench": {True: "yes", False: "no"}.get(tb, ""),
    }


# --- acquisition filters (common/acquire_filters.py) -------------------------
#
# A filtered-out design is NOT a failure and must never look like one: half the
# repair/report scripts treat every non-success index row as a failure to
# diagnose, score against its repository, or retry. So filtered designs never
# enter index.csv and never leave a per-design directory behind (the index
# rebuilder would read a bare directory as synth_failed). They go to a ledger of
# their own, <out_root>/_filtered/filtered.csv, with the stage, the basis and
# the numbers; the rebuilder skips `_`-prefixed directories.
FILTER_LEDGER_FIELDS = ["design", "top", "stage", "basis", "criterion", "reason", "rtl_loc",
                        "cells", "macro_count", "has_testbench", "source_path", "measurement_key", "filters", "at"]
# design -> {macro name: {lef, lib}} bound for its synthesis (see write_project)
_BOUND_MACROS: dict[str, dict[str, dict]] = {}


def filtered_dir(out_root: Path) -> Path:
    return out_root / "_filtered"


def load_filter_ledger(out_root: Path) -> dict[str, dict]:
    path = filtered_dir(out_root) / "filtered.csv"
    if not path.exists():
        return {}
    with path.open("r", newline="", encoding="utf-8") as fh:
        return {row["design"]: row for row in csv.DictReader(fh)}


def write_filter_ledger(out_root: Path, ledger: dict[str, dict]) -> None:
    path = filtered_dir(out_root) / "filtered.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".csv.tmp")
    with tmp.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=FILTER_LEDGER_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(ledger[d] for d in sorted(ledger))
    tmp.replace(path)


def _int_or_none(value) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _instantiated_macros(source_paths: list[Path], catalog: dict) -> list[str]:
    """Platform macros the bundle instantiates (acquire_filters.bundle_macro_refs:
    the one rule the binder and the filters share)."""
    return filters.bundle_macro_refs(source_paths, catalog)


def _testbench_scan_root(source_path: Path) -> Path | None:
    """Where to look for a testbench: the cloned repository; for a local tree
    the enclosing git checkout, else the directory above the source's own (the
    usual rtl/ + tb/ layout). Never the filesystem root or $HOME."""
    repo = _upstream_repo_dir(source_path)
    if repo is not None:
        return repo
    source_path = source_path.resolve()
    checkout = filters.enclosing_checkout(source_path.parent)
    if checkout is not None:
        return checkout
    parent = source_path.parent.parent
    if parent in (Path(parent.anchor), Path.home()) or len(parent.parts) < 3:
        return source_path.parent
    return parent


def candidate_metrics(candidate: dict, source_paths: list[Path], top: str, catalog: dict,
                      tb_cache: dict, *, need_testbench: bool) -> dict:
    """The pre-synthesis metrics of one candidate: taken from its CSV row when
    discovery measured them, measured here otherwise (a hand-written CSV)."""
    # The source may have changed since discovery, including in-place edits.
    rtl_loc = filters.bundle_rtl_loc(source_paths)
    has_tb = {"yes": True, "no": False}.get((candidate.get("has_testbench") or "").strip().lower())
    if need_testbench:
        has_tb = None
        repo = _testbench_scan_root(source_paths[0])
        if repo is not None:
            index = tb_cache.get(repo)
            if index is None:
                index = tb_cache[repo] = filters.TestbenchIndex(repo)
            has_tb = index.for_top(top, source_paths)["has_testbench"]
    refs = _instantiated_macros(source_paths, catalog) if catalog else None
    closure = {"yes": True, "no": False}.get((candidate.get("closure_complete") or "").strip().lower())
    return {"rtl_loc": rtl_loc, "has_testbench": has_tb, "macro_refs": refs,
            "macro_layouts": [m for m in refs or () if catalog[m].get("gds")],
            "closure_complete": closure}


def _calibration_pairs(rows_by_design: dict, ledger: dict) -> list[tuple[int, int]]:
    pairs = []
    for row in list(rows_by_design.values()) + list(ledger.values()):
        loc, cells = _int_or_none(row.get("rtl_loc")), _int_or_none(row.get("cells"))
        if loc and cells and row.get("status", "success") == "success":
            pairs.append((loc, cells))
    return pairs


# --- RTL front-end (ported intact from the source skill) --------------------

def make_minimal_sdc(out_path: Path, extra_candidates: list[str] | None = None) -> None:
    """Synth-only SDC: probe the standard clock-port names at synth time, with any
    RTL-inferred event-control candidates PREPENDED (2026-07-16 issue 5 — the fixed
    list missed non-standard clocks like ethmac's `Clk`; common/clock_infer scans
    the top body's posedge/negedge inputs). Virtual clock remains the last resort
    (synth-only is pre-layout; the promotion gate, not this SDC, decides whether a
    sequential design may keep it)."""
    names = []
    for n in (extra_candidates or []):
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", n or "") and n not in names:
            names.append(n)
    names += [n for n in ("clk clock i_clk i_clock clock_i clk_i wb_clk_i wb_clk "
                          "clock_in core_clk CK").split() if n not in names]
    text = f"""set candidates [get_ports -quiet {{{' '.join(names)}}}]
if {{[llength $candidates] > 0}} {{
  create_clock -name core_clk -period 10 [lindex $candidates 0]
}} else {{
  create_clock -name virtual_clk -period 10
}}
"""
    out_path.write_text(text, encoding="utf-8")


def extract_module_names(source_text: str) -> list[str]:
    return re.findall(r"(?m)^\s*module\s+([A-Za-z_][A-Za-z0-9_$]*)\b", source_text)


def choose_top_name(source_paths: list[Path], expected_top: str) -> str:
    module_names: list[str] = []
    for source_path in source_paths:
        text = source_path.read_text(encoding="utf-8", errors="ignore")
        module_names.extend(extract_module_names(text))
    if expected_top in module_names:
        return expected_top
    if len(module_names) == 1:
        return module_names[0]
    for name in module_names:
        if name != "dff":
            return name
    return expected_top


def rewrite_iscas89_legacy_dff(source_text: str) -> str:
    pattern = re.compile(r"module\s+dff\b.*?endmodule", flags=re.S)
    match = pattern.search(source_text)
    if not match:
        return source_text
    dff_block = match.group(0)
    if "trireg" not in dff_block and "nmos" not in dff_block:
        return source_text
    replacement = """module dff (CK,Q,D);
input CK,D;
output reg Q;
always @ (posedge CK)
  Q <= D;
endmodule"""
    return source_text[: match.start()] + replacement + source_text[match.end():]


def _strip_control_chars(text: str) -> tuple[str, bool]:
    cleaned = []
    changed = False
    for ch in text:
        code = ord(ch)
        if code == 0:
            changed = True
            continue
        if code < 32 and ch not in ("\n", "\r", "\t"):
            changed = True
            continue
        cleaned.append(ch)
    return "".join(cleaned), changed


def read_and_sanitize_rtl(path: Path) -> tuple[str, bool]:
    data = path.read_bytes()
    changed = False
    text: str | None = None
    if data.startswith(b"\xff\xfe") or data.startswith(b"\xfe\xff"):
        try:
            text = data.decode("utf-16")
            changed = True
        except Exception:
            text = None
    if text is None:
        try:
            text = data.decode("utf-8-sig")
            if data.startswith(b"\xef\xbb\xbf"):
                changed = True
        except Exception:
            try:
                text = data.decode("utf-8", errors="replace")
                changed = True
            except Exception:
                text = data.decode("latin-1", errors="replace")
                changed = True
    text, stripped = _strip_control_chars(text)
    return text, changed or stripped


def sv2v_path() -> str | None:
    configured = resolve_str_env("R2G_ACQUIRE_SV2V_BIN", "")
    if configured and Path(configured).expanduser().exists():
        return str(Path(configured).expanduser())
    return shutil.which("sv2v")


def vhd2vl_path() -> str | None:
    configured = resolve_str_env("R2G_ACQUIRE_VHD2VL_BIN", "")
    if configured and Path(configured).expanduser().exists():
        return str(Path(configured).expanduser())
    return shutil.which("vhd2vl")


def run_sv2v(out_root: Path, design: str, source_files: list[Path],
             include_dirs: list[Path], top: str | None) -> Path | None:
    exe = sv2v_path()
    if not exe:
        return None
    temp_dir = out_root / "_tmp_cfg"
    temp_dir.mkdir(parents=True, exist_ok=True)
    out_path = temp_dir / f"{design}_sv2v.v"
    cmd = [exe]
    for inc in include_dirs:
        cmd.append(f"-I{inc}")
    if top:
        cmd.append(f"--top={top}")
    cmd.extend(str(path) for path in source_files)
    result = run(cmd, cwd=out_root, capture=True)
    if result.returncode != 0:
        out_path.write_text(f"// sv2v failed: {result.stdout}\n// {result.stderr}\n", encoding="utf-8")
        return None
    out_path.write_text(result.stdout, encoding="utf-8")
    return out_path


def run_vhd2vl(out_root: Path, design: str, source_files: list[Path]) -> Path | None:
    exe = vhd2vl_path()
    if not exe:
        return None
    temp_dir = out_root / "_tmp_cfg"
    temp_dir.mkdir(parents=True, exist_ok=True)
    outputs: list[Path] = []
    for idx, path in enumerate(source_files):
        if path.suffix.lower() not in {".vhd", ".vhdl"}:
            continue
        out_path = temp_dir / f"{design}_vhd2vl_{idx}.v"
        result = run([exe, str(path), str(out_path)], cwd=out_root, capture=True)
        if result.returncode != 0 or not out_path.exists():
            return None
        outputs.append(out_path)
    if not outputs:
        return None
    combined = temp_dir / f"{design}_vhd2vl.v"
    combined.write_text(
        "\n".join(p.read_text(encoding="utf-8", errors="ignore") for p in outputs) + "\n",
        encoding="utf-8",
    )
    return combined


# GHDL flag sets tried in order. ITC'99-style VHDL that `use`s the non-standard
# IEEE.std_logic_arith needs -fsynopsys (E9 probe: 3 of 22).
GHDL_FLAG_SETS: tuple[tuple[str, ...], ...] = ((), ("-fsynopsys",))


def run_ghdl(out_root: Path, design: str, source_files: list[Path],
             top: str) -> tuple[Path | None, list[str]]:
    """Elaborate the VHDL files with the Yosys GHDL plugin and write Verilog.

    Returns (converted_file, ghdl_argv) or (None, []) when GHDL is not loadable
    or no flag set elaborates `top`. ORFS reads only Verilog/RTLIL, so this is a
    conversion step, like vhd2vl, not a SYNTH_HDL_FRONTEND setting.
    """
    vhdl = [p for p in source_files if p.suffix.lower() in {".vhd", ".vhdl"}]
    if not vhdl or not frontend_available("ghdl"):
        return None, []
    temp_dir = out_root / "_tmp_cfg"
    temp_dir.mkdir(parents=True, exist_ok=True)
    out_path = temp_dir / f"{design}_ghdl.v"
    for flags in GHDL_FLAG_SETS:
        argv = [*flags, *(str(p) for p in vhdl), "-e", top]
        script = f"ghdl {' '.join(argv)}; write_verilog -noattr {out_path}"
        out_path.unlink(missing_ok=True)
        result = run([_yosys_exe(), "-m", "ghdl", "-q", "-p", script],
                     cwd=out_root, capture=True)
        if result.returncode == 0 and out_path.is_file():
            return out_path, argv
    return None, []


def looks_like_frontend_failure(text: str) -> bool:
    lower = (text or "").lower()
    keywords = ["syntax error", "parse error", "parser", "unexpected", "front-end",
                "frontend", "sv", "systemverilog", "error: found"]
    return any(key in lower for key in keywords)


def looks_like_vhdl_failure(text: str) -> bool:
    lower = (text or "").lower()
    return any(key in lower for key in ("vhdl", "entity", "architecture", "library ieee"))


def run_lec_lite(out_root: Path, design: str, original_files: list[Path],
                 converted_file: Path, top: str, *, max_cells: int) -> tuple[str, str]:
    if not original_files:
        return "skipped", "no_original_files"
    if max_cells > 20000:
        return "skipped", "too_large_for_lec_lite"
    temp_dir = out_root / "_tmp_cfg"
    temp_dir.mkdir(parents=True, exist_ok=True)
    script = temp_dir / f"{design}_lec_lite.ys"
    gold = temp_dir / f"{design}_lec_gold.v"
    gate = temp_dir / f"{design}_lec_gate.v"
    script.write_text(
        "\n".join(
            [
                "read_verilog -sv " + " ".join(str(p) for p in original_files),
                f"prep -top {top} -flatten",
                f"rename {top} gold",
                f"write_verilog {gold}",
                "design -reset",
                f"read_verilog -sv {converted_file}",
                f"prep -top {top} -flatten",
                f"rename {top} gate",
                f"write_verilog {gate}",
                "design -reset",
                f"read_verilog {gold}",
                f"read_verilog {gate}",
                "equiv_make gold gate equiv",
                "equiv_simple",
                "equiv_status -assert",
            ]
        ),
        encoding="utf-8",
    )
    result = run([default_yosys(), "-q", "-s", str(script)], cwd=out_root, capture=True)
    if result.returncode == 0:
        return "pass", ""
    return "fail", (result.stdout + "\n" + result.stderr).strip()[:2000]


# helper-module injection (iscas89 dff, delta, add_add_module, RAM stubs, altpll)

def needs_external_dff_helper(source_path: Path) -> bool:
    if "hdl-benchmarks-min/iscas89/verilog" not in str(source_path):
        return False
    text = source_path.read_text(encoding="utf-8", errors="ignore")
    return "dff " in text and "module dff" not in text


def _write_helper(out_root: Path, name: str, body: str) -> Path:
    temp_dir = out_root / "_tmp_cfg"
    temp_dir.mkdir(parents=True, exist_ok=True)
    helper_path = temp_dir / name
    helper_path.write_text(body, encoding="utf-8")
    return helper_path


HELPERS: list[tuple[str, str, str]] = [
    # (trigger substring, module name, verilog body)
    (" delta ", "delta", "module delta (D, Q);\ninput D;\noutput Q;\nassign Q = D;\nendmodule\n"),
    ("altpll", "altpll",
     "module altpll (inclk, clk, locked);\ninput [1:0] inclk;\noutput [4:0] clk;\noutput locked;\n"
     "assign clk = {5{inclk[0]}};\nassign locked = 1'b1;\nendmodule\n"),
    ("single_port_ram", "single_port_ram",
     "module single_port_ram (clk, we, data, out, addr);\n"
     "parameter ADDR_WIDTH = 8;\nparameter DATA_WIDTH = 32;\n"
     "input clk;\ninput we;\ninput [DATA_WIDTH-1:0] data;\ninput [ADDR_WIDTH-1:0] addr;\n"
     "output [DATA_WIDTH-1:0] out;\n"
     "reg [DATA_WIDTH-1:0] mem [0:(1<<ADDR_WIDTH)-1];\nreg [DATA_WIDTH-1:0] out_reg;\n"
     "assign out = out_reg;\nalways @(posedge clk) begin\n  if (we)\n    mem[addr] <= data;\n"
     "  out_reg <= mem[addr];\nend\nendmodule\n"),
    ("dual_port_ram", "dual_port_ram",
     "module dual_port_ram (clk, we1, we2, data1, data2, out1, out2, addr1, addr2);\n"
     "parameter ADDR_WIDTH = 8;\nparameter DATA_WIDTH = 32;\n"
     "input clk;\ninput we1, we2;\ninput [DATA_WIDTH-1:0] data1, data2;\n"
     "input [ADDR_WIDTH-1:0] addr1, addr2;\noutput [DATA_WIDTH-1:0] out1, out2;\n"
     "reg [DATA_WIDTH-1:0] mem [0:(1<<ADDR_WIDTH)-1];\n"
     "reg [DATA_WIDTH-1:0] out1_reg, out2_reg;\nassign out1 = out1_reg;\nassign out2 = out2_reg;\n"
     "always @(posedge clk) begin\n  if (we1)\n    mem[addr1] <= data1;\n"
     "  if (we2)\n    mem[addr2] <= data2;\n  out1_reg <= mem[addr1];\n  out2_reg <= mem[addr2];\n"
     "end\nendmodule\n"),
]

DFF_HELPER_BODY = (
    "module dff (CK,Q,D);\ninput CK,D;\noutput Q;\nreg Q;\n"
    "always @ (posedge CK)\n  Q <= D;\nendmodule\n"
)
ADD_ADD_MODULE_BODY = (
    "module add_add_module (x_top, y_top, q_top);\ninput [1:0] x_top;\ninput [1:0] y_top;\n"
    "output [1:0] q_top;\nadd_module impl (.x_add2(x_top), .y_add2(y_top), .q_add2(q_top));\nendmodule\n"
)


def build_source_files(out_root: Path, design: str, source_paths: list[Path]) -> list[Path]:
    source_files: list[Path] = []
    combined_source_texts: list[str] = []
    for idx, source_path in enumerate(source_paths):
        source_text, sanitized = read_and_sanitize_rtl(source_path)
        combined_source_texts.append(source_text)
        rewritten_text = rewrite_iscas89_legacy_dff(source_text)
        if rewritten_text != source_text or sanitized:
            sanitized_path = _write_helper(out_root, f"{design}_sanitized_{idx}.v", rewritten_text)
            source_files.append(sanitized_path)
        else:
            source_files.append(source_path)
    combined = "\n".join(combined_source_texts)
    if any(needs_external_dff_helper(p) for p in source_paths):
        source_files.append(_write_helper(out_root, f"{design}_dff_helper.v", DFF_HELPER_BODY))
    if ("add_add_module" in combined and "module add_add_module" not in combined
            and "module add_module" in combined):
        source_files.append(_write_helper(out_root, f"{design}_add_add_module_helper.v",
                                          ADD_ADD_MODULE_BODY))
    for trigger, module, body in HELPERS:
        if trigger in combined and f"module {module}" not in combined:
            source_files.append(_write_helper(out_root, f"{design}_{module}_helper.v", body))
    return source_files


def _normalize_candidate_path(raw: str, base_dirs: list[Path]) -> Path:
    """CWD-proof candidate path resolution (candidate_csv_schema.md "Paths").

    Discovery emits absolute paths, but hand-authored CSVs legitimately use
    $HOME/~ (the schema doc's own Good Example) or paths relative to the CSV
    or repo — Path() expands NEITHER, so those silently landed as
    unsupported/missing_source_file. Resolution: expand ~ and $VARs; an
    absolute path wins; a relative path binds to the first base dir (CSV dir,
    then repo root) where it exists, else to the CSV dir — deterministic and
    independent of whatever CWD ORFS or a later stage happens to run under."""
    expanded = Path(os.path.expandvars(os.path.expanduser(raw)))
    if expanded.is_absolute():
        return expanded
    for base in base_dirs:
        if (base / expanded).exists():
            return base / expanded
    return (base_dirs[0] / expanded) if base_dirs else expanded


def parse_candidate_source_paths(candidate: dict[str, str],
                                 base_dirs: list[Path] | None = None) -> list[Path]:
    base_dirs = base_dirs or []
    rtl_files_raw = (candidate.get("rtl_files") or "").strip()
    if rtl_files_raw:
        raw_parts = re.split(r"[;|]", rtl_files_raw)
        ordered: list[Path] = []
        primary = (candidate.get("source_path") or "").strip()
        if primary:
            ordered.append(_normalize_candidate_path(primary, base_dirs))
        for part in raw_parts:
            part = part.strip()
            if part:
                p = _normalize_candidate_path(part, base_dirs)
                if p not in ordered:
                    ordered.append(p)
        return ordered
    return [_normalize_candidate_path(candidate["source_path"], base_dirs)]


def parse_candidate_include_dirs(candidate: dict[str, str],
                                 base_dirs: list[Path] | None = None) -> list[Path]:
    raw = (candidate.get("include_dirs") or "").strip()
    if not raw:
        return []
    return [_normalize_candidate_path(p.strip(), base_dirs or [])
            for p in re.split(r"[;|]", raw) if p.strip()]


# --- converged synthesis: per-candidate project + run_orfs.sh ---------------

def write_project(
    projects_root: Path,
    design: str,
    top: str,
    synth_variant: str,
    source_files: list[Path],
    source_dir: Path,
    extra_include_dirs: list[Path],
    notes: str,
    synth_memory_max_bits: str | None,
    synth_frontend: str | None,
    top_parameters: dict[str, str] | None,
) -> Path:
    """Write <projects_root>/<design>/constraints/{config.mk,constraint.sdc}."""
    project = projects_root / design
    constraints = project / "constraints"
    constraints.mkdir(parents=True, exist_ok=True)
    (project / "reports").mkdir(parents=True, exist_ok=True)
    sdc_path = constraints / "constraint.sdc"
    try:
        from common.clock_infer import infer_clock_ports
        _inferred = infer_clock_ports(
            top, [p.read_text(encoding="utf-8", errors="ignore")
                  for p in source_files if p.is_file()])
    except Exception:
        _inferred = []
    make_minimal_sdc(sdc_path, extra_candidates=_inferred)

    variant = (synth_variant or "yosys_abc_area0").strip()
    abc_area = 1 if variant in {"area", "abc_area1", "yosys_abc_area1"} else 0
    lines = [
        f"export DESIGN_NAME = {top}",
        f"export PLATFORM = {acquire_platform()}",
        f"export SDC_FILE = {sdc_path}",
        f"export ABC_AREA = {abc_area}",
        f"export SYNTH_VARIANT = {variant}",
        # Scope marker: ingest_run.py derives pass/fail against synth only
        # (a synth-only pass must not ingest as a misleading 'partial').
        "export R2G_FLOW_SCOPE = synth_only",
    ]
    base_design = design.split("__", 1)[0]
    if synth_memory_max_bits:
        lines.append(f"export SYNTH_MEMORY_MAX_BITS = {synth_memory_max_bits}")
    elif base_design in MEMORY_LIMIT_DESIGNS_64K:
        lines.append("export SYNTH_MEMORY_MAX_BITS = 65536")
    elif base_design in MEMORY_LIMIT_DESIGNS_128K:
        lines.append("export SYNTH_MEMORY_MAX_BITS = 131072")
    # RMD-HO-P1-03: a frontend is selected only when an installed-capability
    # canary proves this Yosys can load it. Selecting a missing slang plugin
    # guaranteed a synth failure that the terminal taxonomy then blamed on the
    # RTL. An unavailable frontend falls back to the default Yosys frontend and
    # leaves a `frontend_tool_unavailable` marker for the classifier.
    needs_sv = (any(path.suffix.lower() == ".sv" for path in source_files)
                or bool(notes and "flattened systemverilog design" in notes))
    chosen_frontend, _fe_record = select_frontend(synth_frontend, needs_sv=needs_sv)
    if chosen_frontend:
        lines.append(f"export SYNTH_HDL_FRONTEND = {chosen_frontend}")
    if top_parameters:
        ordered = " ".join(f"{k} {v}" for k, v in top_parameters.items())
        lines.append(f"export VERILOG_TOP_PARAMS = {{{ordered}}}")
    # The bundle's own simulation models of the macros it is bound to stay out of
    # synthesis (acquire_filters.without_macro_models); the sources are not ours,
    # so a file that loses a module is compiled from a copy under the project.
    bound_macros = _BOUND_MACROS.get(design) or {}
    synth_files = list(source_files)
    if bound_macros:
        synth_files, _cut = filters.without_macro_models(
            source_files, bound_macros, list(bound_macros), project / "rtl_without_macro_models")
    lines.append("export VERILOG_FILES = " + " ".join(str(p) for p in synth_files))
    include_dirs = sorted(
        {str(p.parent.resolve()) for p in source_files}
        | {str(source_dir.resolve())}
        | {str(p.resolve()) for p in extra_include_dirs}
    )
    lines.append("export VERILOG_INCLUDE_DIRS = " + " ".join(include_dirs))
    # Platform hard macros the RTL instantiates (fakeram45_*, sky130_sram_*):
    # bound as liberty blackboxes so the design synthesizes with its macros in
    # place instead of failing on an undefined module. Their instances are what
    # the hard-macro filter counts.
    bound = _BOUND_MACROS.get(design) or {}
    if bound:
        lines.append("export ADDITIONAL_LEFS = " + " ".join(bound[m]["lef"] for m in sorted(bound)))
        lines.append("export ADDITIONAL_LIBS = " + " ".join(bound[m]["lib"] for m in sorted(bound)))
    (constraints / "config.mk").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return project


def acquire_platform() -> str:
    return resolve_str_env("R2G_ACQUIRE_PLATFORM", "nangate45")


def synthesize(project: Path, design: str, top: str) -> tuple[int, Path | None, Path | None]:
    """Run synth-only ORFS via signoff-loop run_orfs.sh.

    Returns (rc, netlist_path_or_None, backend_run_dir_or_None).

    Success requires rc==0 AND a FRESH netlist (2026-07-16 full-pipeline issue 3):
    the shared ORFS results dir can still hold a stale 1_2_yosys.v from a PRIOR
    run, so "a netlist path exists" used to reconstruct success out of a failed
    rerun — the caller decided purely on `netlist is None` and never read rc.
    A netlist older than this invocation, or any netlist under a nonzero rc,
    returns None (honest failure).
    """
    import time
    platform = acquire_platform()
    extra_env = {
        "ORFS_STAGES": "synth",
        "ORFS_TIMEOUT": resolve_str_env("R2G_ACQUIRE_SYNTH_TIMEOUT", "3600"),
    }
    num_cores = resolve_str_env("R2G_ACQUIRE_NUM_CORES", "")
    if num_cores:
        extra_env["NUM_CORES"] = num_cores
    started = time.time() - 2.0          # 2s slack for coarse FS timestamps
    result = run(
        ["bash", str(run_orfs_script()), str(project), platform, design],
        capture=True,
        extra_env=extra_env,
    )
    # Newest backend run dir holds flow.log + stage_log.jsonl (+ collected results).
    backend = project / "backend"
    run_dirs = sorted(
        (d for d in backend.iterdir() if d.is_dir() and d.name.startswith("RUN_")),
        key=lambda d: d.stat().st_mtime,
        reverse=True,
    ) if backend.is_dir() else []
    run_dir = run_dirs[0] if run_dirs else None

    # Current ORFS emits the canonicalized mapped netlist as 1_2_yosys.v; older
    # checkouts used 1_1_yosys.v. Prefer the flow results dir, fall back to the
    # copy run_orfs.sh collected into backend/RUN_*/results/. Only a netlist
    # WRITTEN BY THIS RUN counts (run_orfs clean_all rebuilds synth every time,
    # so a legitimate netlist is always fresh; a stale one is a prior run's).
    results_dir = default_flow_dir() / "results" / platform / top / design
    search_dirs = [results_dir] + ([run_dir / "results"] if run_dir is not None else [])
    netlist: Path | None = None
    for d in search_dirs:
        for name in ("1_2_yosys.v", "1_1_yosys.v"):
            candidate = d / name
            if candidate.exists():
                if candidate.stat().st_mtime < started:
                    print(f"[rtl-acquire] design={design} ignoring STALE netlist "
                          f"{candidate} (predates this synth invocation)", flush=True)
                    continue
                netlist = candidate
                break
        if netlist is not None:
            break
    if result.returncode != 0 and netlist is not None:
        # rc!=0 with a fresh-looking netlist: the flow aborted after emitting it
        # (e.g. a later synth sub-step failed). Never call that success.
        print(f"[rtl-acquire] design={design} synth rc={result.returncode} — "
              f"discarding netlist candidate {netlist}", flush=True)
        netlist = None
    return result.returncode, netlist, run_dir


def _quarantine_stale_success_artifacts(design_out_files: list[Path]) -> list[str]:
    """Delete a design's prior-generation success artifacts after a FAILED rerun
    (2026-07-16 full-pipeline issue 3): surviving mapped_netlist.v/netlist_graph.pt
    let rebuild_external_index_from_dirs reconstruct 'success' out of a rerun that
    design_meta.json records as failed. Returns the deleted names (for the log)."""
    removed = []
    for p in design_out_files:
        try:
            if p.exists():
                p.unlink()
                removed.append(p.name)
        except OSError:
            pass
    return removed


def _source_manifest(paths: list[Path]) -> list[dict]:
    """Per-file CONTENT provenance for the RTL that actually synthesized
    (2026-07-16 full-pipeline issue 1): rtl_signature hashes only the top +
    sorted path STRINGS (a dedup key, kept unchanged), so nothing bound the
    promoted bytes to the synth-proven bytes. promote_candidates re-digests
    each file against this manifest before vendoring."""
    out = []
    for p in paths:
        try:
            data = Path(p).read_bytes()
        except OSError:
            out.append({"path": str(p), "size": None, "sha256": None})
            continue
        out.append({"path": str(p), "size": len(data),
                    "sha256": hashlib.sha256(data).hexdigest()})
    return out


_INCLUDE_RE = re.compile(r'^\s*`include\s+"([^"]+)"', re.MULTILINE)
_READMEM_CALL_RE = re.compile(r"\$(?:readmemh|readmemb)\s*\((.*?)\)", re.DOTALL)
_READMEM_LITERAL_RE = re.compile(r'^\s*"([^"]+)"')


def _resolve_collateral_path(reference: str, consumer: Path,
                             repo_dir: Path | None) -> Path | None:
    """Resolve a literal file-backed synthesis input without depending on CWD."""
    raw = Path(os.path.expandvars(os.path.expanduser(reference)))
    candidates = [raw] if raw.is_absolute() else [consumer.parent / raw]
    if repo_dir is not None and not raw.is_absolute():
        candidates.append(repo_dir / raw)
        stripped = list(raw.parts)
        while stripped and stripped[0] == "..":
            stripped.pop(0)
        if stripped:
            candidates.append(repo_dir.joinpath(*stripped))
    for candidate in candidates:
        try:
            if candidate.is_file():
                return candidate.resolve()
        except OSError:
            continue
    if repo_dir is not None:
        try:
            matches = [p.resolve() for p in repo_dir.rglob(raw.name) if p.is_file()]
        except OSError:
            matches = []
        if len(matches) == 1:
            return matches[0]
    return None


def _compile_collateral(source_files: list[Path],
                        repo_dir: Path | None) -> tuple[list[dict], list[dict]]:
    """Digest literal $readmemh/$readmemb payloads used by the compile closure.

    Dynamic paths cannot be frozen reproducibly and are returned as unresolved.
    Multiple source literals resolving to the same payload retain their separate
    references but share the same content digest.
    """
    resolved: list[dict] = []
    unresolved: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for consumer in source_files:
        try:
            text = consumer.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for call in _READMEM_CALL_RE.findall(text):
            literal = _READMEM_LITERAL_RE.match(call)
            if not literal:
                unresolved.append({
                    "consumer": str(consumer),
                    "reference": call.strip()[:160],
                    "reason": "dynamic_readmem_path",
                })
                continue
            reference = literal.group(1)
            path = _resolve_collateral_path(reference, consumer, repo_dir)
            if path is None:
                unresolved.append({
                    "consumer": str(consumer),
                    "reference": reference,
                    "reason": "missing_readmem_payload",
                })
                continue
            key = (str(consumer), reference, str(path))
            if key in seen:
                continue
            seen.add(key)
            data = path.read_bytes()
            resolved.append({
                "consumer": str(consumer),
                "reference": reference,
                "path": str(path),
                "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            })
    return resolved, unresolved


def _tool_identity(path: str | None) -> dict:
    if not path:
        return {"path": None, "sha256": None, "version": None}
    p = Path(path)
    try:
        digest = hashlib.sha256(p.read_bytes()).hexdigest()
    except OSError:
        digest = None
    version = None
    try:
        probe = subprocess.run([str(p), "--version"], capture_output=True, text=True,
                               timeout=15, check=False)
        version = (probe.stdout or probe.stderr).strip().splitlines()[0][:300]
    except Exception:
        pass
    return {"path": str(p), "sha256": digest, "version": version}


def _transformation_manifest(original_files: list[Path], compiled_files: list[Path],
                             fallback_used: str | None, include_dirs: list[Path],
                             top: str, ghdl_argv: list[str] | None = None) -> dict:
    """Bind original inputs to the exact generated inputs that synthesized."""
    original = _source_manifest(original_files)
    compiled = _source_manifest(compiled_files)
    changed = (
        [str(p) for p in original_files] != [str(p) for p in compiled_files]
        or [e.get("sha256") for e in original] != [e.get("sha256") for e in compiled]
    )
    if fallback_used == "sv2v":
        tool = _tool_identity(sv2v_path())
        argv = [f"-I{d}" for d in include_dirs] + [f"--top={top}"] + [
            str(p) for p in original_files
        ]
    elif fallback_used == "vhd2vl":
        tool = _tool_identity(vhd2vl_path())
        argv = [str(p) for p in original_files]
    elif fallback_used == "ghdl":
        tool = _tool_identity(_yosys_exe())
        argv = ["-m", "ghdl", *(ghdl_argv or [])]
    else:
        tool = {"path": "rtl-acquire:build_source_files", "sha256": None,
                "version": "builtin"}
        argv = []
    payload = {
        "required": changed,
        "kind": fallback_used or ("acquisition_preprocess" if changed else "identity"),
        "tool": tool,
        "argv": argv,
        "original_manifest": original,
        "compiled_manifest": compiled,
    }
    payload["lineage_digest"] = sha256_text(json.dumps(payload, sort_keys=True))
    return payload


def _header_closure(source_files: list[Path], include_dirs: list[Path],
                    max_depth: int = 8) -> list[Path]:
    """Every `include`d header the frontend reaches, transitively.

    P0-R5 (failure-patterns.md #52): `source_manifest` covered `source_files`
    only, and `vendor_rtl` copied only those, so headers resolved through
    VERILOG_INCLUDE_DIRS were neither digested nor vendored. Four of eight
    successful 2026-07-16 candidates depended on such headers (ethmac_defines.v,
    timescale.v). A header could therefore change after the synth-only proof and
    make ORFS elaborate a different circuit than the one that was qualified,
    while promotion still reported source_bytes_verified=true.

    Deliberately a lexical scan, not a preprocessor: it over-approximates
    (includes inside `ifdef` branches that never fire are still captured), which
    is the safe direction — digesting and vendoring a header we did not strictly
    need costs a few KB, missing one we did need is the defect.
    """
    search = [Path(d) for d in include_dirs]
    for f in source_files:
        search.append(Path(f).parent)
    seen: dict[str, Path] = {}
    queue = list(source_files)
    depth = 0
    while queue and depth < max_depth:
        nxt: list[Path] = []
        for f in queue:
            try:
                text = Path(f).read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for name in _INCLUDE_RE.findall(text):
                for d in search:
                    cand = (d / name)
                    try:
                        if not cand.is_file():
                            continue
                    except OSError:      # unreadable mount — not a candidate
                        continue
                    key = str(cand.resolve())
                    if key not in seen and cand.resolve() not in {
                            Path(s).resolve() for s in source_files}:
                        seen[key] = cand
                        nxt.append(cand)
                    break
        queue = nxt
        depth += 1
    return [seen[k] for k in sorted(seen)]


def _compile_manifest(source_files: list[Path], include_dirs: list[Path],
                      *, top: str, top_parameters, synth_frontend,
                      synth_memory_max_bits, synth_variant, defines=None,
                      repo_dir: Path | None = None) -> dict:
    """The FROZEN compilation inputs that produced the synth-only proof.

    P0-N2 (failure-patterns.md #52): promotion re-parsed the synth project's
    MUTABLE config.mk to recover top parameters, frontend, memory settings and
    include dirs. The audit synth-qualified a design at `WIDTH 8`, edited the
    config.mk to `WIDTH 16` without touching a single RTL byte, and promotion
    reported source_bytes_verified=true while carrying WIDTH=16 into the full
    flow — a different circuit, positively claiming verification.

    RTL bytes were never the whole compilation input. This freezes the rest at
    synth time so promotion reads a record instead of re-reading mutable state,
    and `config_digest` lets promotion detect any drift in one comparison.
    """
    headers = _header_closure(source_files, include_dirs)
    params = dict(top_parameters or {})
    collateral, unresolved_collateral = _compile_collateral(source_files, repo_dir)
    man = {
        "top": top,
        # Ordered: include search order is semantically significant (first match
        # wins), so a set would lose real information.
        "include_dirs": [str(Path(d)) for d in include_dirs],
        "top_parameters": params,
        "defines": dict(defines or {}),
        "synth_frontend": synth_frontend or None,
        "synth_memory_max_bits": synth_memory_max_bits or None,
        "synth_variant": synth_variant or None,
        "header_manifest": _source_manifest(headers),
        "collateral_manifest": collateral,
        "unresolved_collateral": unresolved_collateral,
    }
    # One digest over the NORMALIZED inputs — the single value promotion compares.
    man["config_digest"] = sha256_text(json.dumps(
        {k: man[k] for k in ("top", "top_parameters", "defines", "synth_frontend",
                             "synth_memory_max_bits", "synth_variant",
                             "header_manifest", "collateral_manifest",
                             "unresolved_collateral")},
        sort_keys=True))
    return man


# --- authoritative synthesis-failure evidence (RMD-HO-P1-01, held-out V3) ----
#
# ORFS emits SEVERAL logs per synth run. The old FIRST-EXISTING order
# (1_1_yosys.log -> 1_1_yosys_canonicalize.log -> flow.log) copied whichever
# filename appeared first, which is the SUCCESSFUL canonicalize log whenever the
# later mapping step is the one that failed. The terminal exception (e.g.
# "Synthesized memory size 25856 exceeds SYNTH_MEMORY_MAX_BITS 4096") therefore
# never reached synth.log; `summarize_synth_failure` tailed a clean log, and
# classify_failed_candidates fell through to a PERMANENT low_value_failure
# exclusion for a recoverable memory-limit failure. Mor1kx / JPEG / audio were
# all excluded this way while being provably synthesizable at a raised cap
# (held-out V3 P1-HO-01). Selection is now by STAGE OUTCOME: the log carrying
# the terminal error wins, latest synthesis step first.
_SYNTH_LOG_GLOB = "1_*yosys*.log"
# Anchored / specific enough not to fire on ordinary yosys chatter (the word
# "error" appears in benign context strings), broad enough to catch the ORFS
# make abort and every terminal frontend exception we classify on.
_TERMINAL_ERROR_RE = re.compile(
    r"(?im)^\s*(?:ERROR|Error)[: ]"
    r"|exceeds\s+SYNTH_MEMORY_MAX_BITS"
    r"|syntax error"
    r"|is not part of the design"
    r"|^make(?:\[\d+\])?:\s+\*\*\*"
    r"|Command failed"
)
# Yosys' memory-guard abort, e.g.
#   ERROR: Synthesized memory size 25856 exceeds SYNTH_MEMORY_MAX_BITS 4096.
# Both numbers are captured so the record names the OBSERVED value and the CAP
# separately (RMD-HO-P1-01 part B) instead of a single opaque string.
_MEMORY_LIMIT_RE = re.compile(
    r"(?i)synthesized memory size\s+(\d+)\s+exceeds\s+SYNTH_MEMORY_MAX_BITS\s*(\d+)?")
# Documented cap tiers — a bounded next cap, never an unbounded "whatever fits".
MEMORY_CAP_TIERS = (4096, 8192, 16384, 32768, 65536, 131072, 262144)


def _stage_rank(path: Path) -> int:
    """Later synthesis step -> higher rank. flow.log is the aggregate fallback."""
    name = path.name
    if name == "flow.log":
        return 0
    if "canonicalize" in name:
        return 1
    m = re.match(r"1_(\d+)_", name)
    return 2 + (int(m.group(1)) if m else 0)


def _log_candidates(run_dir: Path) -> list[Path]:
    out: list[Path] = []
    logs = run_dir / "logs"
    if logs.is_dir():
        out.extend(sorted(p for p in logs.glob(_SYNTH_LOG_GLOB) if p.is_file()))
    flow = run_dir / "flow.log"
    if flow.is_file():
        out.append(flow)
    return out


def _has_terminal_error(path: Path) -> bool:
    try:
        return bool(_TERMINAL_ERROR_RE.search(path.read_text(encoding="utf-8", errors="ignore")))
    except OSError:
        return False


def _error_tail(path: Path, lines: int = 40) -> str:
    """The tail from the FIRST terminal-error line onward (bounded)."""
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""
    m = _TERMINAL_ERROR_RE.search(text)
    if not m:
        return ""
    return "\n".join(text[m.start():].splitlines()[:lines])


def _sha256_file(path: Path) -> str | None:
    try:
        h = hashlib.sha256()
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def select_synth_failure_log(run_dir: Path | None) -> tuple[Path | None, dict]:
    """(chosen_log, evidence) — the log that carries the TERMINAL synth failure.

    Rank: carries a terminal error > later synthesis stage > newer mtime. When NO
    candidate carries an error the failure evidence is incomplete: the caller
    must classify `diagnostic_incomplete` and retry/escalate, never permanently
    exclude the source as low value (RMD-HO-P1-01 part A).
    """
    evidence: dict = {
        "failure_stage": None, "log_path": None, "log_sha256": None,
        "has_terminal_error": False, "considered": [], "diagnostic": "no_run_dir",
    }
    if run_dir is None:
        return None, evidence
    cands = _log_candidates(run_dir)
    evidence["considered"] = [p.name for p in cands]
    if not cands:
        evidence["diagnostic"] = "no_logs"
        return None, evidence

    def _key(p: Path) -> tuple[int, int, float]:
        try:
            mtime = p.stat().st_mtime
        except OSError:
            mtime = 0.0
        return (1 if _has_terminal_error(p) else 0, _stage_rank(p), mtime)

    chosen = max(cands, key=_key)
    has_err = _has_terminal_error(chosen)
    evidence.update({
        "failure_stage": "synth",
        "log_path": str(chosen),
        "log_sha256": _sha256_file(chosen),
        "has_terminal_error": has_err,
        "diagnostic": "ok" if has_err else "diagnostic_incomplete",
    })
    return chosen, evidence


def memory_limit_evidence(text: str) -> dict | None:
    """Observed inferred-memory bits vs the configured cap, plus the bounded next
    cap tier. None when the text carries no memory-guard abort.

    An "impossible" summary (observed == 0 while the guard fired) is reported as
    such rather than silently trusted — the upstream ORFS mem report has been
    seen claiming zero total bits beside nonzero instances (LIM-FE-02).
    """
    m = _MEMORY_LIMIT_RE.search(text or "")
    if not m:
        return None
    observed = int(m.group(1))
    cap = int(m.group(2)) if m.group(2) else None
    next_cap = None
    for tier in MEMORY_CAP_TIERS:
        if tier > observed and (cap is None or tier > cap):
            next_cap = tier
            break
    return {
        "observed_bits": observed,
        "configured_cap_bits": cap,
        "next_cap_bits": next_cap,
        "implausible": observed <= 0,
    }


def synth_log_from(run_dir: Path | None, dest: Path) -> dict:
    """Copy the authoritative failure log to `dest` and return its evidence.

    When the winner is `flow.log` — the aggregate whose "error" is often just the
    make abort — the newest stage log's tail is APPENDED under a marker, so the
    yosys-side context is never lost even if its exception text is one our
    terminal-error regex does not yet recognise. dest is the failure-evidence
    bundle, and losing the only copy of the real exception is exactly the defect
    being fixed here.
    """
    chosen, evidence = select_synth_failure_log(run_dir)
    if chosen is None:
        dest.write_text("", encoding="utf-8")
        return evidence
    shutil.copyfile(chosen, dest)
    if chosen.name == "flow.log":
        stage_logs = [p for p in _log_candidates(run_dir)      # type: ignore[arg-type]
                      if p.name != "flow.log"]
        if stage_logs:
            newest = max(stage_logs, key=lambda p: (_stage_rank(p), p.stat().st_mtime))
            tail = _error_tail(newest) or "\n".join(
                newest.read_text(encoding="utf-8", errors="ignore").splitlines()[-40:])
            if tail:
                with dest.open("a", encoding="utf-8") as fh:
                    fh.write(f"\n=== r2g: stage-log context from {newest.name} ===\n")
                    fh.write(tail + "\n")
                evidence["stage_context_from"] = newest.name
    try:
        evidence["memory"] = memory_limit_evidence(
            dest.read_text(encoding="utf-8", errors="ignore"))
    except OSError:
        evidence["memory"] = None
    return evidence


def summarize_synth_failure(synth_log_path: Path) -> str:
    if not synth_log_path.exists():
        return "synthesis_failed"
    text = synth_log_path.read_text(encoding="utf-8", errors="ignore")
    lines = text.splitlines()
    # Prefer the terminal-error region over the raw tail: a yosys log can end
    # with dozens of benign statistics lines AFTER the abort, which pushed the
    # actual exception out of an 8-line tail and left the classifier guessing.
    m = _TERMINAL_ERROR_RE.search(text)
    if m:
        err_lines = text[m.start():].splitlines()[:8]
        tail = " | ".join(err_lines).strip()
    else:
        tail = " | ".join(lines[-8:]).strip()
    return tail[:1000] if tail else "synthesis_failed"


def cleanup_orfs_design_artifacts(design: str, top: str) -> None:
    # The canonical corpus artifacts are copied under out_root; ORFS work dirs
    # are reproducible and accumulate many GB over closed-loop rounds.
    flow_dir = default_flow_dir()
    platform = acquire_platform()
    for subdir in ("results", "logs", "reports", "objects"):
        path = flow_dir / subdir / platform / top / design
        if path.exists():
            shutil.rmtree(path, ignore_errors=True)
    cfg = flow_dir / "designs" / platform / top / design
    if cfg.exists():
        shutil.rmtree(cfg, ignore_errors=True)


# --- converged graph stage: def-graph netlist_graph.py ----------------------

def _resolve_lib_env(config_mk: Path) -> dict[str, str]:
    """LIB env for netlist_graph.py — the same R2G_LIB_FILES / R2G_SC_LIB_FILES
    split def-graph's run_graphs.sh exports (std-cell vocabulary keyed on the
    std-only subset; full liberty for the lib_db)."""
    platform = acquire_platform()
    result = run(
        ["bash", str(resolve_platform_paths_script()), str(config_mk), platform],
        capture=True,
    )
    lib_files, additional = "", ""
    for line in (result.stdout or "").splitlines():
        if line.startswith("LIB_FILES="):
            lib_files = line[len("LIB_FILES="):]
        elif line.startswith("ADDITIONAL_LIBS="):
            additional = line[len("ADDITIONAL_LIBS="):]
    additional_set = set(additional.split())
    sc_lib = " ".join(t for t in lib_files.split() if t not in additional_set)
    return {
        "R2G_PLATFORM": platform,
        "R2G_LIB_FILES": (lib_files + " " + additional).strip(),
        "R2G_SC_LIB_FILES": sc_lib,
    }


# The graph interpreter is a separate venv. Variables that bind the PARENT
# interpreter must not reach it: the oss-cad-suite `python3` wrapper exports
# PYTHONHOME, and a venv child inheriting it dies with "No module named
# 'encodings'" (wave-3 E9: 69/69 graph_failed on this alone).
GRAPH_PYTHON_DROP_ENV = ("PYTHONHOME", "PYTHONEXECUTABLE", "PYTHONNOUSERSITE")


def graph_convert(netlist: Path, out_pt: Path, design: str, config_mk: Path,
                  cell_stats_json: Path) -> tuple[str, str]:
    """Returns (state, log): state in {ok, skipped, failed}."""
    gpython = graph_python()
    if not gpython:
        return "skipped", (
            "HINT: R2G_GRAPH_PYTHON is not set — netlist_graph.pt needs the torch venv. "
            "Provision with eda-install (bootstrap.sh) or point R2G_GRAPH_PYTHON at a "
            "python with torch+torch_geometric. The design is recorded as graph_skipped."
        )
    # A SET-but-bogus R2G_GRAPH_PYTHON (missing / non-executable path) is a TOOLCHAIN
    # gap, not an RTL/design failure (P0-9, 2026-07-15). Without this guard the exec of
    # a non-existent interpreter raised an unstructured FileNotFoundError that escaped
    # graph_convert and was misclassified upstream as synth_failed — polluting the
    # RTL-failure learning signal with a phantom synth failure. Treat it exactly like
    # the unset case: a clean structured 'skipped' (-> graph_skipped), same as the
    # def-graph shell path, so it never routes into RTL/design repair learning.
    # main() now refuses to start a round with such an interpreter (fail loud); this
    # guard remains for one that vanishes mid-round.
    if shutil.which(gpython) is None:
        return "skipped", (
            f"HINT: R2G_GRAPH_PYTHON={gpython!r} is not a usable executable "
            "(toolchain_graph_python_missing) — provision the torch venv with eda-install "
            "or fix the path. The design is recorded as graph_skipped, NOT a design failure."
        )
    lib_env = _resolve_lib_env(config_mk)
    # Belt-and-suspenders: even past the which() check, an exec can still fail (race,
    # permissions, corrupt interpreter). Catch OSError so it becomes a structured
    # toolchain skip rather than an unstructured exception mislabeled as synth_failed.
    try:
        result = run(
            [gpython, str(netlist_graph_script()), str(netlist), str(out_pt), design],
            capture=True,
            extra_env=lib_env,
            drop_env=GRAPH_PYTHON_DROP_ENV,
        )
        if result.returncode != 0 or not out_pt.exists():
            return "failed", (result.stdout + "\n" + result.stderr).strip()[-2000:]
        stats_result = run(
            [gpython, str(SCRIPT_DIR / "graph_stats.py"), "--pt", str(out_pt),
             "--netlist", str(netlist), "--out", str(cell_stats_json)],
            capture=True,
            extra_env=lib_env,
            drop_env=GRAPH_PYTHON_DROP_ENV,
        )
    except OSError as exc:
        return "skipped", (
            f"HINT: graph python {gpython!r} failed to execute "
            f"(toolchain_graph_python_missing: {type(exc).__name__}: {exc}). "
            "The design is recorded as graph_skipped, NOT a design failure."
        )
    if stats_result.returncode != 0 or not cell_stats_json.exists():
        return "failed", ("graph_stats failed: "
                          + (stats_result.stdout + "\n" + stats_result.stderr).strip()[-1500:])
    return "ok", ""


# --- converged learning: ingest every flow into knowledge.sqlite ------------

def ingest_project(project: Path) -> str:
    """Honesty invariant: ingest after EVERY flow (pass or fail). Non-fatal."""
    if resolve_str_env("R2G_ACQUIRE_SKIP_INGEST", "") == "1":
        return "skipped_by_env"
    ingest = knowledge_dir() / "ingest_run.py"
    if not ingest.exists():
        return f"missing_ingest_script:{ingest}"
    db = resolve_str_env("R2G_KNOWLEDGE_DB", "")
    cmd = [sys.executable, str(ingest), str(project)]
    if db:
        cmd += ["--db", db]
    result = run(cmd, capture=True)
    if result.returncode != 0:
        return "failed: " + (result.stderr or result.stdout or "").strip()[-500:]
    return "ok"


def load_cell_stats(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def parse_candidate_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Synthesize screened RTL candidates (ORFS synth-only) and "
                    "convert to netlist_graph.pt corpus entries.")
    parser.add_argument("--candidate-csv", type=Path, required=True)
    parser.add_argument("--out-root", type=Path, default=None)
    parser.add_argument("--projects-root", type=Path, default=None,
                        help="Where per-candidate ORFS project dirs are staged "
                             "(default <workspace>/synth_projects)")
    parser.add_argument("--priorities", nargs="*", default=["high"])
    parser.add_argument("--candidate-names", nargs="*")
    parser.add_argument("--allow-signature-duplicates", action="store_true")
    parser.add_argument("--force", action="store_true",
                        help="re-run candidates even when the corpus index already "
                             "records status==success (regeneration after an "
                             "extractor/synth fix); failed candidates always retry "
                             "by default and need no flag")
    parser.add_argument("--no-defer-risky", action="store_true",
                        help="disable the default low-priority deferral (codex #1) "
                             "that pushes risk-flagged / resource_tier=high "
                             "candidates to the tail of the round; run in CSV "
                             "order instead. Ignored when --candidate-names is given.")
    parser.add_argument("--target-accepted", type=int, default=0,
                        help="stop the round once this many designs were synthesized AND "
                             "accepted by the filters. Candidates run best-fit first, so the "
                             "target is reached with the fewest synthesis runs; the rest stay "
                             "untouched for a later round. 0 = run everything.")
    parser.add_argument("--no-bind-platform-macros", action="store_true",
                        help="do not bind platform hard macros the RTL instantiates (such a "
                             "design then fails synthesis on the undefined module, as before "
                             "2026-12-18)")
    filters.add_cli_args(parser)
    args = parser.parse_args()
    try:
        spec = filters.FilterSpec.from_args(args)
    except ValueError as exc:
        print(f"bad filter: {exc}", file=sys.stderr)
        return 2

    # A configured graph interpreter that cannot start would fail every design's
    # graph stage; stop the round here instead (unset still SKIPs per design).
    gpython = graph_python()
    if gpython:
        start_error = graph_python_start_error(gpython, GRAPH_PYTHON_DROP_ENV)
        if start_error:
            print(start_error, file=sys.stderr, flush=True)
            return 2

    out_root = args.out_root or default_out_root()
    projects_root = args.projects_root or (default_workspace_root() / "synth_projects")
    out_root.mkdir(parents=True, exist_ok=True)
    projects_root.mkdir(parents=True, exist_ok=True)

    candidates = parse_candidate_csv(args.candidate_csv)
    if args.priorities:
        allowed = set(args.priorities)
        candidates = [row for row in candidates if row.get("priority") in allowed]
    if args.candidate_names:
        order = {name: idx for idx, name in enumerate(args.candidate_names)}
        candidates = [row for row in candidates if row.get("design") in order]
        candidates.sort(key=lambda row: order[row["design"]])
    elif not args.no_defer_risky:
        # Low-priority queue for risk-flagged candidates (codex #1): a STABLE
        # deferral sort pushes risk-flagged / high-resource candidates to the
        # TAIL of the round so a memory-heavy design that will likely burn its
        # full synth timeout runs AFTER the clean ones instead of blocking them
        # in CSV order. Risk is only DEFERRED, never dropped — the synth attempt
        # is still the arbiter. Stable => CSV order is preserved within each
        # group. Explicit --candidate-names ordering is honored as-is above.
        deferred = [row["design"] for row in candidates if _candidate_is_risky(row)]
        if deferred:
            candidates.sort(key=lambda row: 1 if _candidate_is_risky(row) else 0)
            print(f"[rtl-acquire] deferred {len(deferred)} risk-flagged candidate(s) "
                  f"to end of round: {', '.join(deferred)}", flush=True)

    index_path = out_root / "index.csv"
    rows_by_design = restore_rows_from_output_root(out_root)
    rows_by_design.update(load_existing_index(index_path))
    seen_rtl_sigs: dict[str, str] = {}
    seen_netlist_sigs: dict[str, str] = {}
    candidate_order = {row["design"]: idx
                       for idx, row in enumerate(parse_candidate_csv(args.candidate_csv))}

    def flush_index() -> None:
        ordered = sorted(rows_by_design,
                         key=lambda d: (candidate_order.get(d, 10**9), d))
        write_index(index_path, [rows_by_design[d] for d in ordered])

    # ---- plan: decide, before anything runs, what is worth synthesizing ------
    # Every check here is a file read. A candidate the filters rule out costs no
    # synthesis and leaves no design directory; the survivors are ordered so the
    # likeliest to pass run first.
    macro_catalog = ({} if args.no_bind_platform_macros
                     else filters.load_macro_catalog(acquire_platform(),
                                                     resolve_str_env("ORFS_ROOT", "")))
    ledger = load_filter_ledger(out_root)
    predictor = filters.CellPredictor.calibrate(_calibration_pairs(rows_by_design, ledger))
    csv_base_dirs = [args.candidate_csv.resolve().parent, REPO_ROOT]
    plan_metrics: dict[str, dict] = {}
    counts = {"candidates": len(candidates), "skipped_exact": 0, "skipped_predicted": 0,
              "skipped_unverified": 0, "skipped_cached": 0, "synthesized": 0, "accepted": 0, "rejected_after_synthesis": 0,
              "unverified_after_synthesis": 0, "not_run_target_reached": 0}
    filter_text = json.dumps(spec.to_dict(drop_defaults=True), sort_keys=True)

    measurement_keys = {}
    def library_identity(path):
        if not path:
            return None
        try:
            st = Path(path).stat()
            return (str(path), st.st_size, st.st_mtime_ns)
        except OSError:
            return (str(path), None)

    catalog_identity = {k: {field: library_identity(v.get(field)) for field in ("lef", "lib", "gds")}
                        for k, v in macro_catalog.items()}

    def ledger_row(design: str, top: str, stage: str, basis: str, reasons: list[dict],
                   metrics: dict, source_path: str, cells=None, macro_count=None) -> None:
        ledger[design] = {
            "design": design, "top": top, "stage": stage, "basis": basis,
            "criterion": "+".join(sorted({r["criterion"] for r in reasons})),
            "reason": filters.reason_text({"reasons": reasons}, (filters.REJECT, filters.UNKNOWN)),
            "cells": "" if cells is None else str(cells),
            "source_path": source_path, "measurement_key": measurement_keys.get(design, ""), "filters": filter_text, "at": now_iso(),
            **_metric_columns({**metrics, "macro_count": macro_count}),
        }
        write_filter_ledger(out_root, ledger)

    tb_cache: dict = {}
    planned: list[dict] = []
    for candidate in candidates:
        design = candidate["design"]
        try:
            paths = parse_candidate_source_paths(candidate, csv_base_dirs)
        except Exception:  # noqa: BLE001 - the main loop reports a bad row properly
            paths = []
        if not paths or any(not p.exists() for p in paths):
            planned.append(candidate)          # the main loop records missing sources
            continue
        top_guess = choose_top_name(paths, candidate.get("expected_top", ""))
        metrics = candidate_metrics(candidate, paths, top_guess, macro_catalog, tb_cache,
                                    need_testbench=spec.testbench_active)
        plan_metrics[design] = metrics
        if metrics["macro_refs"]:
            _BOUND_MACROS[design] = {m: macro_catalog[m] for m in metrics["macro_refs"]}
        if not spec.active:
            planned.append(candidate)
            continue
        if (rows_by_design.get(design) or {}).get("status") == "success" and not args.force:
            planned.append(candidate)          # already in the corpus; the loop skips it
            continue
        # An earlier round already synthesized and measured this design: its
        # exact numbers decide now, with no second synthesis.
        prior = ledger.get(design) or {}
        # Do not reuse an old rejection merely because a path was reused.
        # A hidden include or memory file cannot be identified by these paths.
        key = hashlib.sha256(json.dumps([acquire_platform(), top_guess, candidate, catalog_identity],
                                        sort_keys=True, default=str).encode())
        for file in paths:
            data = file.read_bytes()
            if b"`include" in data or b"$readmem" in data:
                break
            key.update(hashlib.sha256(data).digest())
        else:
            measurement_keys[design] = key.hexdigest()
        if (not args.force and prior.get("stage") == "post_synth" and prior.get("top") == top_guess
                and prior.get("source_path") == str(paths[0]) and prior.get("measurement_key")
                and prior["measurement_key"] == measurement_keys.get(design)):
            exact = filters.post_synth_verdict(spec, _int_or_none(prior.get("cells")),
                                               _int_or_none(prior.get("macro_count")))
            if exact["verdict"] == filters.REJECT:
                counts["skipped_cached"] += 1
                ledger_row(design, top_guess, "post_synth", "cached",
                           [r for r in exact["reasons"] if r["verdict"] == filters.REJECT],
                           metrics, str(paths[0]), _int_or_none(prior.get("cells")),
                           _int_or_none(prior.get("macro_count")))
                print(f"[rtl-acquire] design={design} stage=filter status=skipped basis=cached "
                      f"reason={ledger[design]['reason']}", flush=True)
                continue
        decision = filters.presynth_decision(spec, metrics, predictor,
                                             verify_predicted=args.filter_verify_predicted)
        if decision["action"] == "skip":
            counts["skipped_" + decision["basis"]] += 1
            ledger_row(design, top_guess, "pre_synth", decision["basis"], decision["reasons"],
                       metrics, str(paths[0]))
            print(f"[rtl-acquire] design={design} stage=filter status=skipped "
                  f"basis={decision['basis']} reason={ledger[design]['reason']}", flush=True)
            continue
        ledger.pop(design, None)
        planned.append(candidate)
    if spec.active:
        write_filter_ledger(out_root, ledger)
        if not args.candidate_names:
            # Stable for equivalent fit and source cost.
            planned.sort(key=lambda row: filters.priority(
                spec, plan_metrics.get(row["design"], {}), predictor))
        print(f"[rtl-acquire] filters: {spec.describe()} | cells predictor {predictor.source} "
              f"(n={predictor.samples}, {predictor.low:.3g}..{predictor.high:.3g} cells/line) | "
              f"{len(candidates)} candidate(s): {len(planned)} to run, "
              f"{counts['skipped_exact']} skipped (exact), "
              f"{counts['skipped_predicted']} skipped (predicted), "
              f"{counts['skipped_unverified']} skipped (could not be measured), "
              f"{counts['skipped_cached']} skipped (measured earlier)", flush=True)
    candidates = planned

    for position, candidate in enumerate(candidates):
        design = candidate["design"]
        if args.target_accepted and counts["accepted"] >= args.target_accepted:
            counts["not_run_target_reached"] = len(candidates) - position
            print(f"[rtl-acquire] target of {args.target_accepted} accepted design(s) reached; "
                  f"{counts['not_run_target_reached']} candidate(s) left for a later round",
                  flush=True)
            break
        relocate_filtered = False
        print(f"[rtl-acquire] design={design} stage=queued", flush=True)
        write_design_status(out_root, design, stage="queued", state="running",
                            details={"graph_format": GRAPH_FORMAT})
        append_design_stage(out_root, design, stage="queued", state="start",
                            details={"source_path": candidate.get("source_path", "")})
        # Record the low-priority deferral so it is visible in the per-design
        # stage log, not silent (codex #1). The sort above already ran it last.
        if not args.candidate_names and not args.no_defer_risky and _candidate_is_risky(candidate):
            flags = _RISK_FLAGS_RE.search(candidate.get("notes") or "")
            append_design_stage(out_root, design, stage="risk_deferred", state="info",
                                details={"risk_flags": flags.group(1) if flags else "",
                                         "resource_tier": candidate.get("resource_tier", "")})
        synth_variant = (candidate.get("synth_variant") or "yosys_abc_area0").strip()
        synth_memory_max_bits = (candidate.get("synth_memory_max_bits") or "").strip() or None
        synth_frontend = (candidate.get("synth_frontend") or "").strip() or None
        top_params_raw = (candidate.get("top_parameters") or "").strip()
        top_parameters: dict[str, str] = {}
        for part in re.split(r"[;,|]", top_params_raw):
            part = part.strip()
            if part and "=" in part:
                key, value = part.split("=", 1)
                if key.strip():
                    top_parameters[key.strip()] = value.strip()

        existing_row = rows_by_design.get(design)
        if existing_row and existing_row.get("status") == "success":
            if args.force:
                write_design_status(out_root, design, stage="force_rerun",
                                    state="running", details={"prior_status": "success"})
                append_design_stage(out_root, design, stage="force_rerun", state="start")
            else:
                write_design_status(out_root, design, stage="skip_existing_success",
                                    state="completed", details={"status": "success"})
                append_design_stage(out_root, design, stage="skip_existing_success", state="completed")
                continue

        # Base dirs make relative / $HOME candidate paths deterministic (CWD-proof):
        # the CSV's own directory first, then the repo root.
        csv_base_dirs = [args.candidate_csv.resolve().parent, REPO_ROOT]
        source_paths = parse_candidate_source_paths(candidate, csv_base_dirs)
        include_dirs = parse_candidate_include_dirs(candidate, csv_base_dirs)
        source_path = source_paths[0]
        notes = candidate.get("notes", "")
        if any(not path.exists() for path in source_paths):
            write_design_status(out_root, design, stage="source_check", state="failed",
                                details={"status": "unsupported", "notes": "missing_source_file"})
            append_design_stage(out_root, design, stage="source_check", state="failed",
                                details={"notes": "missing_source_file"})
            rows_by_design[design] = {
                "design": design, "top": candidate.get("expected_top", ""),
                "synth_variant": synth_variant, "status": "unsupported",
                "cells": "", "comb_cells": "", "seq_cells": "", "nets": "",
                "source_path": str(source_path), "graph_format": GRAPH_FORMAT,
                "duplicate_reason": "", "notes": "missing_source_file",
            }
            flush_index()
            continue

        # A row imported from rtl-expander carries a digest-bound bridge back to
        # its CERTIFIED release.  Recheck it immediately before any source
        # transformation or ORFS execution.  Never silently downgrade a broken
        # bridge to ordinary local-tree provenance: that would retain the bytes
        # while losing the release/commit/license evidence that admitted them.
        try:
            expander_provenance = verified_candidate_provenance(
                candidate, source_paths, include_dirs)
        except (OSError, ExpanderSnapshotError) as exc:
            failure_note = f"expander_provenance_invalid:{exc}"
            write_design_status(out_root, design, stage="source_check", state="failed",
                                details={"status": "unsupported", "notes": failure_note})
            append_design_stage(out_root, design, stage="source_check", state="failed",
                                details={"notes": failure_note})
            rows_by_design[design] = {
                "design": design, "top": candidate.get("expected_top", ""),
                "synth_variant": synth_variant, "status": "unsupported",
                "cells": "", "comb_cells": "", "seq_cells": "", "nets": "",
                "source_path": str(source_path), "graph_format": GRAPH_FORMAT,
                "duplicate_reason": "", "notes": failure_note,
            }
            flush_index()
            continue

        top = choose_top_name(source_paths, candidate.get("expected_top", ""))
        original_source_files = list(source_paths)
        source_files = build_source_files(out_root, design, source_paths)

        design_out = out_root / design
        design_out.mkdir(parents=True, exist_ok=True)
        meta_path = design_out / "design_meta.json"
        src_manifest = design_out / "src_manifest.txt"
        synth_log_path = design_out / "synth.log"
        cell_stats_json = design_out / "cell_stats.json"
        mapped_netlist = design_out / "mapped_netlist.v"
        out_pt = design_out / "netlist_graph.pt"

        row = {
            "design": design, "top": top, "synth_variant": synth_variant,
            "status": "", "cells": "", "comb_cells": "", "seq_cells": "", "nets": "",
            "source_path": str(source_path), "graph_format": GRAPH_FORMAT,
            "duplicate_reason": "", "notes": notes,
        }
        origin_provenance = expander_provenance or source_provenance(source_path)
        meta: dict[str, object] = {
            "design": design, "top": top, "synth_variant": synth_variant,
            "synth_memory_max_bits": synth_memory_max_bits,
            "synth_frontend": synth_frontend, "top_parameters": top_parameters,
            "platform": acquire_platform(), "graph_schema_version": GRAPH_FORMAT,
            # Origin provenance (issue 2): commit + license ride every meta from
            # birth; the publish gate reads them fail-closed.
            **origin_provenance,
        }
        flow_ran = False
        project: Path | None = None
        try:
            append_design_stage(out_root, design, stage="config", state="start",
                                details={"top": top, "synth_variant": synth_variant})
            project = write_project(
                projects_root, design, top, synth_variant, source_files,
                source_path.parent, include_dirs, notes,
                synth_memory_max_bits, synth_frontend, top_parameters or None,
            )
            rtl_files = [str(p) for p in source_files]
            src_manifest.write_text("\n".join(rtl_files) + "\n", encoding="utf-8")
            meta["design_config"] = str(project / "constraints" / "config.mk")
            meta["rtl_files"] = rtl_files
            write_design_status(out_root, design, stage="config", state="completed",
                                details={"top": top, "rtl_file_count": len(rtl_files),
                                         "synth_variant": synth_variant})
            append_design_stage(out_root, design, stage="config", state="completed",
                                details={"rtl_file_count": len(rtl_files)})

            fallback_used: str | None = None
            fallback_converted: Path | None = None
            # Multi-top repositories (e.g. picorv32) contribute distinct samples
            # from the same RTL bundle; exact same-(top,bundle) candidates dedup.
            rtl_sig = sha256_text(top + "\n" + "\n".join(sorted(rtl_files)))
            meta["rtl_signature"] = rtl_sig
            if not args.allow_signature_duplicates and rtl_sig in seen_rtl_sigs:
                row["status"] = "duplicate"
                row["duplicate_reason"] = f"rtl_signature_matches:{seen_rtl_sigs[rtl_sig]}"
                write_design_status(out_root, design, stage="dedup_rtl_signature",
                                    state="completed",
                                    details={"status": "duplicate",
                                             "duplicate_reason": row["duplicate_reason"]})
                append_design_stage(out_root, design, stage="dedup_rtl_signature",
                                    state="completed",
                                    details={"matched_design": seen_rtl_sigs[rtl_sig]})
                meta.update({"status": "duplicate", "reason": row["duplicate_reason"]})
                meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
                rows_by_design[design] = row
                flush_index()
                continue

            write_design_status(out_root, design, stage="synthesize", state="running",
                                details={"top": top, "synth_variant": synth_variant})
            append_design_stage(out_root, design, stage="synthesize", state="start")
            flow_ran = True
            code, netlist, run_dir = synthesize(project, design, top)
            synth_evidence = synth_log_from(run_dir, synth_log_path)
            synth_evidence["exit_code"] = code
            if netlist is None:
                failure_note = summarize_synth_failure(synth_log_path)
                has_vhdl = any(p.suffix.lower() in {".vhd", ".vhdl"} for p in source_files)
                if has_vhdl:
                    # GHDL first: a standards-aware VHDL frontend. vhd2vl cannot
                    # parse `bit`-typed VHDL (all 22 ITC'99 designs in wave-3 E9).
                    ghdl_out, ghdl_argv = run_ghdl(out_root, design, source_files, top)
                    if ghdl_out:
                        pre_ghdl_files = source_files
                        source_files = [ghdl_out]
                        project = write_project(
                            projects_root, design, top, synth_variant, source_files,
                            source_path.parent, include_dirs,
                            f"{notes}; ghdl_fallback".strip("; "),
                            synth_memory_max_bits, synth_frontend, top_parameters or None)
                        rtl_files = [str(p) for p in source_files]
                        src_manifest.write_text("\n".join(rtl_files) + "\n", encoding="utf-8")
                        code, netlist, run_dir = synthesize(project, design, top)
                        synth_evidence = synth_log_from(run_dir, synth_log_path)
                        synth_evidence["exit_code"] = code
                        if netlist is not None:
                            row["notes"] = f"{notes}; ghdl_fallback".strip("; ")
                            fallback_used = "ghdl"
                            fallback_converted = ghdl_out
                            meta["ghdl_argv"] = ghdl_argv
                            append_design_stage(out_root, design, stage="synthesize",
                                                state="fallback_ghdl_success")
                        else:
                            # Put the project back on the VHDL sources, so a failure
                            # record never names the GHDL output as its RTL.
                            failure_note = (f"{summarize_synth_failure(synth_log_path)}"
                                            " | ghdl_synth_failed")
                            source_files = pre_ghdl_files
                            project = write_project(
                                projects_root, design, top, synth_variant, source_files,
                                source_path.parent, include_dirs, notes,
                                synth_memory_max_bits, synth_frontend,
                                top_parameters or None)
                            rtl_files = [str(p) for p in source_files]
                            src_manifest.write_text("\n".join(rtl_files) + "\n",
                                                    encoding="utf-8")
                    else:
                        failure_note = f"{failure_note} | ghdl_fallback_failed"
                if netlist is None and (has_vhdl or looks_like_vhdl_failure(failure_note)):
                    vhd2vl_out = run_vhd2vl(out_root, design, source_files)
                    if vhd2vl_out:
                        source_files = [vhd2vl_out]
                        project = write_project(
                            projects_root, design, top, synth_variant, source_files,
                            source_path.parent, include_dirs,
                            f"{notes}; vhd2vl_fallback".strip("; "),
                            synth_memory_max_bits, synth_frontend, top_parameters or None)
                        rtl_files = [str(p) for p in source_files]
                        src_manifest.write_text("\n".join(rtl_files) + "\n", encoding="utf-8")
                        code, netlist, run_dir = synthesize(project, design, top)
                        synth_evidence = synth_log_from(run_dir, synth_log_path)
                        synth_evidence["exit_code"] = code
                        if netlist is not None:
                            row["notes"] = f"{notes}; vhd2vl_fallback".strip("; ")
                            fallback_used = "vhd2vl"
                            fallback_converted = vhd2vl_out
                            append_design_stage(out_root, design, stage="synthesize",
                                                state="fallback_vhd2vl_success")
                        else:
                            failure_note = summarize_synth_failure(synth_log_path)
                    else:
                        failure_note = f"{failure_note} | vhd2vl_fallback_failed"

                has_sv = any(p.suffix.lower() == ".sv" for p in source_files)
                if netlist is None and (has_sv or looks_like_frontend_failure(failure_note)):
                    sv2v_out = run_sv2v(out_root, design, source_files, include_dirs, top)
                    if sv2v_out:
                        source_files = [sv2v_out]
                        project = write_project(
                            projects_root, design, top, synth_variant, source_files,
                            source_path.parent, include_dirs,
                            f"{notes}; sv2v_fallback".strip("; "),
                            synth_memory_max_bits, synth_frontend, top_parameters or None)
                        rtl_files = [str(p) for p in source_files]
                        src_manifest.write_text("\n".join(rtl_files) + "\n", encoding="utf-8")
                        code, netlist, run_dir = synthesize(project, design, top)
                        synth_evidence = synth_log_from(run_dir, synth_log_path)
                        synth_evidence["exit_code"] = code
                        if netlist is not None:
                            row["notes"] = f"{notes}; sv2v_fallback".strip("; ")
                            fallback_used = "sv2v"
                            fallback_converted = sv2v_out
                            append_design_stage(out_root, design, stage="synthesize",
                                                state="fallback_sv2v_success")
                        else:
                            failure_note = summarize_synth_failure(synth_log_path)
                    else:
                        failure_note = f"{failure_note} | sv2v_fallback_failed"

                if netlist is None:
                    row["status"] = "synth_failed"
                    # RMD-HO-P1-01: the STRUCTURED failure record rides beside the
                    # note. The note is a bounded tail and can still truncate the
                    # decisive line, so the memory-guard numbers and an incomplete
                    # diagnosis are ALSO appended as explicit markers — the
                    # classifier keys on them instead of guessing from prose.
                    mem_ev = (synth_evidence or {}).get("memory") or {}
                    # A frontend the installed Yosys cannot load is a TOOL gap:
                    # mark it so the terminal class is a capability defer rather
                    # than a source-quality exclusion (RMD-HO-P1-03).
                    _needs_sv = (any(p.suffix.lower() == ".sv" for p in source_files)
                                 or "flattened systemverilog design" in (notes or ""))
                    _chosen, _fe = select_frontend(synth_frontend, needs_sv=_needs_sv)
                    if _chosen is None and _fe.get("frontend") and not _fe.get("available", True):
                        failure_note = (f"{failure_note} | frontend_tool_unavailable="
                                        f"{_fe.get('frontend')}")
                    if mem_ev:
                        failure_note = (
                            f"{failure_note} | memory_limit observed_bits="
                            f"{mem_ev.get('observed_bits')} cap_bits="
                            f"{mem_ev.get('configured_cap_bits')} next_cap_bits="
                            f"{mem_ev.get('next_cap_bits')}")
                    elif not (synth_evidence or {}).get("has_terminal_error", False):
                        failure_note = f"{failure_note} | diagnostic_incomplete"
                    row["notes"] = failure_note
                    meta["frontend_capability"] = capability_record()
                    try:
                        (design_out / "synth_failure.json").write_text(
                            json.dumps(synth_evidence, indent=2), encoding="utf-8")
                    except OSError:
                        pass
                    meta["synth_failure_evidence"] = synth_evidence
                    # A FAILED rerun must invalidate the prior generation's success
                    # artifacts (issue 3): stale mapped_netlist.v/netlist_graph.pt
                    # would let the index rebuilder reconstruct 'success'.
                    _removed = _quarantine_stale_success_artifacts(
                        [mapped_netlist, out_pt, cell_stats_json])
                    if _removed:
                        print(f"[rtl-acquire] design={design} quarantined stale "
                              f"success artifacts after failed rerun: {_removed}",
                              flush=True)
                    print(f"[rtl-acquire] design={design} stage=synthesize status=synth_failed",
                          flush=True)
                    write_design_status(out_root, design, stage="synthesize", state="failed",
                                        details={"status": "synth_failed",
                                                 "notes": row["notes"][:500]})
                    append_design_stage(out_root, design, stage="synthesize", state="failed",
                                        details={"notes": row["notes"][:500]})
                    meta.update({"status": "synth_failed", "notes": row["notes"],
                                 "rtl_files": rtl_files,
                                 "sv2v_fallback_used": "sv2v_fallback" in row.get("notes", ""),
                                 "vhd2vl_fallback_used": "vhd2vl_fallback" in row.get("notes", ""),
                                 "ghdl_fallback_used": bool(re.search(
                                     r"ghdl_fallback(?!_failed)", row.get("notes", "")))})
                    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
                    rows_by_design[design] = row
                    flush_index()
                    continue

            write_design_status(out_root, design, stage="synthesize", state="completed",
                                details={"status": "synth_ok"})
            append_design_stage(out_root, design, stage="synthesize", state="completed")

            shutil.copyfile(netlist, mapped_netlist)
            counts["synthesized"] += 1
            # Stage 3 of the acquisition filters: the EXACT numbers, read off the
            # netlist. Checked before dedup and graph conversion so a design the
            # filters reject costs nothing further.
            acq_metrics = dict(plan_metrics.get(design) or {})
            try:
                census = filters.netlist_census(mapped_netlist, top, _BOUND_MACROS.get(design) or {})
            except (OSError, ValueError) as exc:
                census = {"cells": None, "macro_count": None, "macros": {}, "error": str(exc)}
            acq_metrics.update({"cells_netlist": census["cells"], "macro_count": census["macro_count"],
                                "macros": census["macros"],
                                "physical": [k for k, v in macro_catalog.items() if v.get("gds")]})
            meta["acquisition_metrics"] = acq_metrics
            meta["platform_macros"] = sorted(_BOUND_MACROS.get(design) or {})
            if spec.active:
                exact = filters.post_synth_verdict(spec, census["cells"], census["macro_count"],
                                                   masters=census["macros"], physical=acq_metrics["physical"])
                if exact["verdict"] != filters.PASS:
                    rejected = exact["verdict"] == filters.REJECT
                    counts["rejected_after_synthesis" if rejected
                           else "unverified_after_synthesis"] += 1
                    reasons = [r for r in exact["reasons"] if r["verdict"] != filters.PASS]
                    ledger_row(design, top, "post_synth", "exact" if rejected else "unverified",
                               reasons, acq_metrics, str(source_path), census["cells"],
                               census["macro_count"])
                    print(f"[rtl-acquire] design={design} stage=filter status="
                          f"{'rejected' if rejected else 'unverified'} "
                          f"reason={ledger[design]['reason']}", flush=True)
                    append_design_stage(out_root, design, stage="filter", state="rejected",
                                        details={"reason": ledger[design]["reason"],
                                                 "cells": census["cells"],
                                                 "macro_count": census["macro_count"]})
                    meta.update({"status": "filtered", "filter": ledger[design]})
                    (design_out / "filter_meta.json").write_text(json.dumps(meta, indent=2),
                                                                 encoding="utf-8")
                    rows_by_design.pop(design, None)
                    flush_index()
                    relocate_filtered = True
                    continue
            net_sig = sha256_text(
                normalize_netlist_text(mapped_netlist.read_text(encoding="utf-8", errors="ignore")))
            meta["mapped_netlist_signature"] = net_sig
            if not args.allow_signature_duplicates and net_sig in seen_netlist_sigs:
                row["status"] = "duplicate"
                row["duplicate_reason"] = f"netlist_signature_matches:{seen_netlist_sigs[net_sig]}"
                write_design_status(out_root, design, stage="dedup_netlist_signature",
                                    state="completed",
                                    details={"status": "duplicate",
                                             "duplicate_reason": row["duplicate_reason"]})
                append_design_stage(out_root, design, stage="dedup_netlist_signature",
                                    state="completed",
                                    details={"matched_design": seen_netlist_sigs[net_sig]})
                meta.update({"status": "duplicate", "duplicate_reason": row["duplicate_reason"]})
                meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
                rows_by_design[design] = row
                flush_index()
                continue

            write_design_status(out_root, design, stage="graph_convert", state="running",
                                details={"mapped_netlist": str(mapped_netlist)})
            append_design_stage(out_root, design, stage="graph_convert", state="start")
            config_mk = project / "constraints" / "config.mk"
            graph_state, graph_log = graph_convert(mapped_netlist, out_pt, design,
                                                   config_mk, cell_stats_json)
            if graph_state == "skipped":
                row["status"] = "graph_skipped"
                row["notes"] = graph_log[:500]
                print(f"[rtl-acquire] design={design} stage=graph_convert status=graph_skipped",
                      flush=True)
                print(graph_log, flush=True)
                write_design_status(out_root, design, stage="graph_convert", state="skipped",
                                    details={"status": "graph_skipped", "notes": graph_log[:300]})
                append_design_stage(out_root, design, stage="graph_convert", state="skipped")
                meta.update({"status": "graph_skipped", "notes": graph_log[:500]})
                meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
                rows_by_design[design] = row
                flush_index()
                continue
            if graph_state == "failed":
                row["status"] = "graph_failed"
                row["notes"] = graph_log[-1500:]
                print(f"[rtl-acquire] design={design} stage=graph_convert status=graph_failed",
                      flush=True)
                write_design_status(out_root, design, stage="graph_convert", state="failed",
                                    details={"status": "graph_failed", "notes": row["notes"][:500]})
                append_design_stage(out_root, design, stage="graph_convert", state="failed",
                                    details={"notes": row["notes"][:500]})
                meta.update({"status": "graph_failed", "notes": row["notes"]})
                meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
                rows_by_design[design] = row
                flush_index()
                continue
            write_design_status(out_root, design, stage="graph_convert", state="completed",
                                details={"status": "graph_ok", "graph_format": GRAPH_FORMAT})
            append_design_stage(out_root, design, stage="graph_convert", state="completed",
                                details={"graph_format": GRAPH_FORMAT})

            stats = load_cell_stats(cell_stats_json)
            lec_status, lec_notes = "skipped", ""
            if fallback_used == "sv2v" and fallback_converted:
                lec_files = [p for p in original_source_files
                             if p.suffix.lower() in {".v", ".sv"}]
                lec_status, lec_notes = run_lec_lite(
                    out_root, design, lec_files, fallback_converted, top,
                    max_cells=int(stats.get("cells", 0) or 0))
                stats["lec_lite_status"] = lec_status
                if lec_notes:
                    stats["lec_lite_notes"] = lec_notes[:500]
                if lec_status == "fail":
                    stats["degraded_quality"] = True
                cell_stats_json.write_text(json.dumps(stats, indent=2), encoding="utf-8")

            for key in ("cells", "comb_cells", "seq_cells", "nets"):
                row[key] = str(stats.get(key, ""))
            row.update(_metric_columns(meta.get("acquisition_metrics") or {}))
            row["status"] = "success"
            counts["accepted"] += 1
            _src_manifest = _source_manifest(source_files)
            _transform_manifest = _transformation_manifest(
                original_source_files, source_files, fallback_used, include_dirs, top,
                ghdl_argv=meta.get("ghdl_argv"))
            # Semantic readiness (RMD-HO-P0-01): assessed HERE, where the synth
            # log and the upstream repo are both at hand, and carried on the
            # candidate so promotion and the publish gate read one recorded
            # verdict instead of each re-deriving it. A synth success says the
            # RTL elaborates; it does not say the design is finished.
            _readiness = assess_rtl_readiness(
                repo_dir=_upstream_repo_dir(source_path),
                synth_log=_read_text_or_none(synth_log_path),
                declared_dependencies=set(meta.get("declared_dependencies") or []))
            meta.update({
                "status": "success", "duplicate_reason": "", "notes": notes,
                "rtl_files": rtl_files,
                "rtl_readiness": _readiness["rtl_readiness"],
                "rtl_readiness_evidence": _readiness,
                # Content provenance (issue 1): the EXACT bytes that earned this
                # synth success; promote verifies against it before vendoring.
                "source_manifest": _src_manifest,
                "original_source_manifest": _transform_manifest["original_manifest"],
                "transformation_manifest": _transform_manifest,
                "source_digest": sha256_text(
                    "\n".join(str(e["sha256"]) for e in _src_manifest)),
                # The rest of the compilation input (P0-N2/P0-R5, #52): top
                # parameters, defines, frontend, include ORDER and the header
                # closure. RTL bytes alone never determined the circuit —
                # promotion must read this frozen record, not re-parse the
                # mutable synth config.mk.
                "compile_manifest": _compile_manifest(
                    source_files, [Path(d) for d in (include_dirs or [])],
                    top=top, top_parameters=top_parameters,
                    synth_frontend=synth_frontend,
                    synth_memory_max_bits=synth_memory_max_bits,
                    synth_variant=synth_variant,
                    repo_dir=_upstream_repo_dir(source_path)),
                "sv2v_fallback_used": fallback_used == "sv2v",
                "vhd2vl_fallback_used": fallback_used == "vhd2vl",
                "ghdl_fallback_used": fallback_used == "ghdl",
                "lec_lite_status": lec_status,
                "lec_lite_notes": lec_notes[:500] if lec_notes else "",
                "degraded_quality": bool(stats.get("degraded_quality", False)),
                "graph_file": out_pt.name,
                "graph_quality_metrics": {k: v for k, v in stats.items()
                                          if k.startswith("graph_")},
            })
            meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
            if not args.allow_signature_duplicates:
                seen_rtl_sigs[rtl_sig] = design
                seen_netlist_sigs[net_sig] = design
            rows_by_design[design] = row
            print(f"[rtl-acquire] design={design} stage=finalize status=success "
                  f"cells={stats.get('cells', 0)}", flush=True)
            write_design_status(out_root, design, stage="finalize", state="completed",
                                details={"status": "success", "cells": stats.get("cells", 0),
                                         "graph_format": GRAPH_FORMAT})
            append_design_stage(out_root, design, stage="finalize", state="completed",
                                details={"status": "success", "cells": stats.get("cells", 0)})
            flush_index()
        except Exception as exc:  # noqa: BLE001
            row["status"] = "synth_failed"
            row["notes"] = f"{type(exc).__name__}: {exc}"
            print(f"[rtl-acquire] design={design} stage=exception status=synth_failed "
                  f"error={type(exc).__name__}", flush=True)
            write_design_status(out_root, design, stage="exception", state="failed",
                                details={"status": "synth_failed", "notes": row["notes"][:500]})
            append_design_stage(out_root, design, stage="exception", state="failed",
                                details={"notes": row["notes"][:500]})
            meta.update({"status": "synth_failed", "notes": row["notes"]})
            meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
            rows_by_design[design] = row
            flush_index()
        finally:
            if flow_ran and project is not None:
                ingest_state = ingest_project(project)
                append_design_stage(out_root, design, stage="knowledge_ingest",
                                    state="completed" if ingest_state == "ok" else "degraded",
                                    details={"ingest": ingest_state[:300]})
                if ingest_state not in ("ok", "skipped_by_env"):
                    print(f"[rtl-acquire] design={design} stage=knowledge_ingest "
                          f"WARNING: {ingest_state}", flush=True)
            cleanup_orfs_design_artifacts(design, top)
            if relocate_filtered:
                # out of the corpus tree: a directory left here would be rebuilt
                # into the index as a failure (see the note at FILTER_LEDGER_FIELDS)
                dest = filtered_dir(out_root) / design
                shutil.rmtree(dest, ignore_errors=True)
                dest.parent.mkdir(parents=True, exist_ok=True)
                if (out_root / design).is_dir():
                    shutil.move(str(out_root / design), str(dest))

    if spec.active or args.target_accepted:
        summary = {"filters": spec.to_dict(drop_defaults=True), "at": now_iso(),
                   "cells_predictor": {"source": predictor.source, "samples": predictor.samples,
                                       "cells_per_line": [predictor.low, predictor.typical,
                                                          predictor.high]},
                   **counts}
        summary["synthesis_runs_avoided"] = (counts["skipped_exact"] + counts["skipped_predicted"]
                                             + counts["skipped_unverified"]
                                             + counts["skipped_cached"]
                                             + counts["not_run_target_reached"])
        filtered_dir(out_root).mkdir(parents=True, exist_ok=True)
        (filtered_dir(out_root) / "filter_summary.json").write_text(
            json.dumps(summary, indent=2), encoding="utf-8")
        print("[rtl-acquire] filter summary: "
              + " ".join(f"{k}={v}" for k, v in counts.items())
              + f" synthesis_runs_avoided={summary['synthesis_runs_avoided']}", flush=True)
    print(index_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
