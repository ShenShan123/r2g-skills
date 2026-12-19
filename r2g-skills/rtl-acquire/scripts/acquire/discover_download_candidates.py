#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import subprocess
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path


import os
import sys

_SKILL_SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(_SKILL_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SKILL_SCRIPTS_DIR))
from skill_env import (
    data_path,
    default_downloads_root,
    default_out_root,
    out_root_path,
    seed_root_path,
    workspace_path,
)
from common.rtl_risk import ram_macro_risk_tokens
from common import acquire_filters as filters
from skill_env import resolve_str_env

DEFAULT_DOWNLOADS = default_downloads_root()
DEFAULT_OUT = workspace_path("candidates/downloads_discovered_candidates.csv")
DEFAULT_SCAN_STATE = workspace_path("scan_state/downloads_scan_state.json")
ORFS_INDEX = seed_root_path("index.csv")
EXT_INDEX = out_root_path("index.csv")
EXT_ROOT = default_out_root()
EXCLUDE_CSV = workspace_path("failures/failed_candidates_exclude.csv")
DISCOVERY_SCHEMA_VERSION = "2026-05-07-deps-v2"

# RAM/macro keywords are RISK MARKERS now, never hard rejects — the old
# whole-text substring reject threw away pure synthesizable RTL on incidental
# collisions (picorv32 rejected because RISCV_FORMAL_BLACKBOX_* ifdef macro
# names contain "blackbox"). Tokenized matching + downstream arbitration live
# in common/rtl_risk.py; the flags ride the candidate CSV `notes` column and
# the synth attempt is the real check (repair-side classify excludes on the
# same tokens when they appear in the FAILURE evidence).

BAD_TEMPLATE_MARKERS = ("%%",)
TESTBENCH_MARKERS = ("$display", "$monitor", "$dumpfile", "$dumpvars")
SKIP_DIR_PARTS = {
    ".git",
    "__pycache__",
    "sim",
    "simulation",
    "tb",
    "test",
    "tests",
    "testing",
    "bench",
    "benches",
    "example",
    "examples",
    "doc",
    "docs",
    "script",
    "scripts",
    "formal",
    "verification",
}
# Held-out V3 frontend cohort, discovery blind spot 1: `src_v` (a very common
# "verilog sources" layout) was not a preferred RTL directory, so any repo using
# it was invisible below depth 2. Recognise the common suffix/prefix variants
# rather than only the bare words.
PREFERRED_DIR_PARTS = {"rtl", "src", "verilog", "hdl", "core", "cores", "design", "designs", "hw",
                       "src_v", "rtl_v", "src_rtl", "verilog_src", "sources", "srcs",
                       "rtl_src", "hdl_src", "vsrc", "sv"}
GENERATED_DIR_PARTS = {"build", "generated", "gen", "genrtl", "obj_dir", "out"}
BUILD_MARKER_FILES = {".core", "build.sbt", "fusesoc.conf", "CMakeLists.txt", "pyproject.toml"}
LOW_VALUE_NAME_MARKERS = (
    "_tb",
    "tb_",
    "testbench",
    "_test",
    "test_",
    "_bench",
    "bench_",
    "stim",
    "monitor",
    "checker",
    "_helper",
    "_pkg",
    "_defs",
    "tribuf",
)
CONTROL_KEYWORDS = {
    "controller",
    "control",
    "bridge",
    "peripheral",
    "master",
    "slave",
    "uart",
    "spi",
    "i2c",
    "apb",
    "axi",
    "axil",
    "wishbone",
    "wb",
    "dma",
    "cdc",
    "fifo",
    "soc",
    "scope",
}
MODULE_RE = re.compile(r"\bmodule\s+(?:automatic\s+)?([A-Za-z_][A-Za-z0-9_$]*)")
PACKAGE_RE = re.compile(r"\bpackage\s+([A-Za-z_][A-Za-z0-9_$]*)")
PACKAGE_IMPORT_RE = re.compile(r"\bimport\s+([A-Za-z_][A-Za-z0-9_$]*)::")
SEQUENTIAL_RE = re.compile(
    r"(?i)\balways_(?:ff|latch)\b"
    r"|\balways\s*@\s*\([^)]*\b(?:pos|neg)edge\b"
)
INSTANTIATION_RE = re.compile(
    # Covers both scalar instances and instance arrays:
    #   mux #(32) u_mux (...)
    #   mux #(32) u_mux [31:0] (...)
    r"(?ms)^\s*([A-Za-z_][A-Za-z0-9_$]*)\b\s*(?:#\s*\(.*?\)\s*)?"
    r"([A-Za-z_][A-Za-z0-9_$]*)\b\s*(?:\[[^\]]+\]\s*)*\(",
)
VERILOG_KEYWORDS = {
    "if", "else", "case", "for", "while", "always", "assign", "wire", "reg", "input", "output", "inout",
    "generate", "endmodule", "module", "begin", "end", "parameter", "localparam", "function", "task"
}


def norm_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", name.lower())


def canonical_source_identity(path_text: str) -> str:
    text = str(Path(path_text).resolve())
    markers = [
        "hdl-benchmarks-min/",
        "vtr-verilog-to-routing-min/",
    ]
    normalized = text.replace("\\", "/")
    for marker in markers:
        if marker in normalized:
            return normalized.split(marker, 1)[1]
    return normalized


def infer_repo_dest_name(repo_url: str) -> str:
    name = repo_url.rstrip("/").rsplit("/", 1)[-1]
    if name.endswith(".git"):
        name = name[:-4]
    return name


def load_repo_scope(repo_manifest_csv: Path | None) -> set[str]:
    if repo_manifest_csv is None or not repo_manifest_csv.exists():
        return set()
    rows = list(csv.DictReader(repo_manifest_csv.open(newline="", encoding="utf-8")))
    scoped: set[str] = set()
    for row in rows:
        repo_url = (row.get("repo_url") or "").strip()
        dest_name = (row.get("dest_name") or infer_repo_dest_name(repo_url)).strip()
        if dest_name:
            scoped.add(dest_name)
    return scoped


def load_scan_state(path: Path) -> dict[str, dict]:
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    repos = payload.get("repos", {})
    return repos if isinstance(repos, dict) else {}


def write_scan_state(path: Path, repos: dict[str, dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"repos": repos}, indent=2, ensure_ascii=False), encoding="utf-8")


def file_sha1(path: Path) -> str:
    hasher = hashlib.sha1()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest()


def repo_rtl_file_hashes(downloads_root: Path, repo_paths: list[Path]) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for path in sorted(repo_paths):
        rel = str(path.relative_to(downloads_root))
        hashes[rel] = file_sha1(path)
    return hashes


def aggregate_inventory_signature(file_hashes: dict[str, str]) -> str:
    hasher = hashlib.sha1()
    for rel, digest in sorted(file_hashes.items()):
        hasher.update(rel.encode("utf-8"))
        hasher.update(b"\0")
        hasher.update(digest.encode("utf-8"))
        hasher.update(b"\n")
    return hasher.hexdigest()


def changed_inventory_files(previous: dict[str, str], current: dict[str, str]) -> list[str]:
    changed: list[str] = []
    all_keys = sorted(set(previous) | set(current))
    for rel in all_keys:
        if previous.get(rel) != current.get(rel):
            changed.append(rel)
    return changed


def should_skip_reject(state: dict, signature: str, *, cooldown_days: int = 30) -> bool:
    if state.get("repo_decision") != "reject":
        return False
    reject_at = state.get("reject_at")
    if reject_at:
        try:
            reject_ts = datetime.fromisoformat(reject_at)
        except Exception:
            reject_ts = None
    else:
        reject_ts = None
    if reject_ts:
        delta = datetime.now(timezone.utc).astimezone() - reject_ts
        if delta.days < cooldown_days:
            if signature and signature != state.get("signature"):
                return False
            return True
    return False


def repo_signature(repo_dir: Path) -> str:
    git_dir = repo_dir / ".git"
    if git_dir.exists():
        try:
            head = subprocess.run(
                ["git", "-C", str(repo_dir), "rev-parse", "HEAD"],
                check=False,
                text=True,
                capture_output=True,
            )
            if head.returncode == 0:
                return f"git:{head.stdout.strip()}"
        except Exception:
            pass
    stat = repo_dir.stat()
    return f"mtime_ns:{stat.st_mtime_ns}"


def git_clean(repo_dir: Path) -> bool:
    result = subprocess.run(
        ["git", "-C", str(repo_dir), "status", "--porcelain"],
        check=False,
        text=True,
        capture_output=True,
    )
    return result.returncode == 0 and result.stdout.strip() == ""


def git_upstream(repo_dir: Path) -> str | None:
    result = subprocess.run(
        ["git", "-C", str(repo_dir), "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"],
        check=False,
        text=True,
        capture_output=True,
    )
    if result.returncode != 0:
        return None
    return result.stdout.strip()


def git_head(repo_dir: Path, rev: str) -> str | None:
    result = subprocess.run(
        ["git", "-C", str(repo_dir), "rev-parse", rev],
        check=False,
        text=True,
        capture_output=True,
    )
    if result.returncode != 0:
        return None
    return result.stdout.strip()


def git_pull_ff(repo_dir: Path) -> tuple[bool, list[str]]:
    upstream = git_upstream(repo_dir)
    if not upstream:
        return False, []
    before = git_head(repo_dir, "HEAD")
    subprocess.run(["git", "-C", str(repo_dir), "fetch"], check=False, text=True)
    result = subprocess.run(["git", "-C", str(repo_dir), "pull", "--ff-only"], check=False, text=True, capture_output=True)
    after = git_head(repo_dir, "HEAD")
    changed_files: list[str] = []
    if before and after and before != after:
        diff = subprocess.run(
            ["git", "-C", str(repo_dir), "diff", "--name-only", f"{before}..{after}"],
            check=False,
            text=True,
            capture_output=True,
        )
        if diff.returncode == 0:
            changed_files = [line.strip() for line in diff.stdout.splitlines() if line.strip()]
    return result.returncode == 0, changed_files


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def load_existing_names_and_paths() -> tuple[set[str], set[str], set[str]]:
    existing: set[str] = set()
    existing_paths: set[str] = set()
    excluded_paths: set[str] = set()
    # (30pt base-dataset dedup retired 2026-07-09 — the corpus indexes below
    # are the only prior-art surface; netlist signatures dedup at expand time.)
    for path in (ORFS_INDEX, EXT_INDEX):
        if not path.exists():
            continue
        for row in csv.DictReader(path.open()):
            if row.get("status", "success") == "success":
                existing.add(norm_name(row["design"]))
                source_path = (row.get("source_path", "") or "").strip()
                if source_path:
                    existing_paths.add(canonical_source_identity(source_path))
    if EXT_ROOT.exists():
        for ddir in EXT_ROOT.iterdir():
            if not ddir.is_dir() or ddir.name.startswith("_"):
                continue
            existing.add(norm_name(ddir.name))
            meta_path = ddir / "design_meta.json"
            if not meta_path.exists():
                continue
            try:
                meta = json.loads(meta_path.read_text())
            except Exception:
                continue
            rtl_files = meta.get("rtl_files", [])
            if isinstance(rtl_files, list):
                for source_path in rtl_files:
                    if source_path:
                        existing_paths.add(canonical_source_identity(source_path))
    if EXCLUDE_CSV.exists():
        for row in csv.DictReader(EXCLUDE_CSV.open()):
            source_path = (row.get("source_path", "") or "").strip()
            if source_path:
                excluded_paths.add(canonical_source_identity(source_path))
    return existing, existing_paths, excluded_paths


def choose_priority(rel: Path, *, rtl_text: str, non_empty_line_count: int) -> str:
    text = str(rel)
    lower_text = f"{text.lower()} {rtl_text.lower()}"
    family = rel.parts[0] if rel.parts else ""
    if family in {
        "verilog-ethernet",
        "verilog-axis",
        "verilog-axi",
        "verilog-i2c",
        "verilog-wishbone",
        "wb2axip",
        "qspiflash",
        "core_usb",
        "core_usb_host",
        "usbcorev",
        "ultraembedded-cores",
        "ultraembedded-riscv",
        "picorv32",
        "sha256",
        "aes",
        "sha1",
        "prince",
        "cmac",
        "poly1305",
        "R8051",
        "serv",
        "blake2s",
        "wbuart32",
        "wbuart",
        "sdspi",
        "wbi2c",
    }:
        return "high"
    if "iccad-2015" in text or "iccad-2017" in text:
        return "high"
    if "iscas85" in text or "iscas89" in text:
        return "high"
    if "vtr_flow/benchmarks/verilog" in text or "odin_ii/regression_test/benchmark/verilog" in text:
        return "medium"
    if family in {"openmsp430", "darkriscv", "riscv-simple-sv", "mor1kx", "biriscv", "zipcpu", "riscv-soc-integration", "i2c-eeprom", "i2c-master"}:
        return "medium"
    control_hits = sum(1 for keyword in CONTROL_KEYWORDS if keyword in lower_text)
    if non_empty_line_count >= 400 and control_hits >= 1:
        return "high"
    if non_empty_line_count >= 120 or control_hits >= 2:
        return "medium"
    return "low"


def boost_priority(priority: str) -> str:
    if priority == "low":
        return "medium"
    if priority == "medium":
        return "high"
    return priority


def infer_design_name(downloads_root: Path, path: Path) -> str:
    rel = path.relative_to(downloads_root)
    rel_text = str(rel)
    if rel_text.startswith("hdl-benchmarks-min/iccad-2015/"):
        parts = rel.parts
        unit = parts[2]
        stem = path.stem.replace("in_", "in")
        return f"iccad2015_{unit}_{stem}"
    if rel_text.startswith("hdl-benchmarks-min/iccad-2017/"):
        parts = rel.parts
        unit = parts[2]
        return f"iccad2017_{unit}_{path.stem}"
    if rel_text.startswith("hdl-benchmarks-min/iscas85/"):
        return f"iscas85_{path.stem}"
    if rel_text.startswith("hdl-benchmarks-min/iscas89/"):
        return f"iscas89_{path.stem}"
    if rel_text.startswith("vtr-verilog-to-routing-min/vtr_flow/benchmarks/verilog/"):
        parts = rel.parts
        if "koios" in parts:
            return f"koios_{path.stem}"
        return path.stem
    if rel_text.startswith("vtr-verilog-to-routing-min/odin_ii/regression_test/benchmark/verilog/full/"):
        parts = rel.parts
        if "koios" in parts:
            return f"koios_{path.stem}"
        return path.stem
    parts = list(rel.parts[:-1])
    stem = path.stem
    family = parts[0] if parts else "misc"
    chunks = [family] + [p.replace("-", "_") for p in parts[1:]] + [stem]
    name = "_".join(filter(None, chunks))
    name = re.sub(r"[^A-Za-z0-9_]+", "_", name)
    return name.strip("_")


def path_is_likely_rtl_source(downloads_root: Path, path: Path) -> bool:
    rel = path.relative_to(downloads_root)
    lower_parts = [part.lower() for part in rel.parts[:-1]]
    if any(part in SKIP_DIR_PARTS for part in lower_parts):
        return False
    if rel.parts and rel.parts[0] in {"hdl-benchmarks-min", "vtr-verilog-to-routing-min"}:
        return True
    if len(rel.parts) <= 2:
        return True
    if any(part in GENERATED_DIR_PARTS for part in lower_parts):
        return True
    return any(part in PREFERRED_DIR_PARTS for part in lower_parts)


def repo_build_markers(repo_dir: Path) -> list[str]:
    markers: list[str] = []
    for marker in BUILD_MARKER_FILES:
        if marker.startswith("."):
            if any(repo_dir.rglob(f"*{marker}")):
                markers.append(marker)
        else:
            if any(repo_dir.rglob(marker)):
                markers.append(marker)
    return sorted(set(markers))


# Held-out V3 frontend cohort, discovery blind spot 2: ANY `$display` rejected a
# file as a testbench, even when the call sits inside a synthesis-safe guard.
# Real cores do this constantly — picorv32's debug tracing is wrapped in
# `` `ifdef DEBUG ``, and the ubiquitous `// synopsys translate_off` /
# `` `ifndef SYNTHESIS `` idioms exist precisely so simulation-only code can live
# beside synthesizable RTL. Rejecting on the bare token discards good cores.
#
# The rule is now: a marker only counts when it is reachable in a SYNTHESIS
# elaboration — i.e. not inside a guarded region. This is deliberately a
# conservative textual scan, not a preprocessor: it removes obviously-guarded
# regions and judges what is left. A marker outside every guard still rejects.
_SYNTH_OFF_OPEN = re.compile(
    r"(?im)^\s*(?://\s*(?:synopsys|synthesis|pragma)\s+translate_off"
    r"|/\*\s*(?:synopsys|synthesis|pragma)\s+translate_off\s*\*/"
    r"|`ifdef\s+(?:DEBUG|SIMULATION|SIM|VERBOSE|DEBUGNETS|DEBUGREGS|DEBUGASM|FORMAL)\w*"
    r"|`ifndef\s+SYNTHESIS\w*)\s*$")
_SYNTH_OFF_CLOSE = re.compile(
    r"(?im)^\s*(?://\s*(?:synopsys|synthesis|pragma)\s+translate_on"
    r"|/\*\s*(?:synopsys|synthesis|pragma)\s+translate_on\s*\*/"
    r"|`endif|`else)\s*")


def strip_synthesis_off_regions(rtl_text: str) -> str:
    """Drop regions a synthesis frontend would not elaborate.

    Nesting-aware only to the depth that matters: once inside a guarded region we
    stay there until the matching `endif`/translate_on, counting nested `ifdef`s
    so an inner conditional does not close the outer guard early.
    """
    out, depth, guard_depth = [], 0, None
    for line in rtl_text.splitlines():
        stripped = line.strip()
        opens_cond = bool(re.match(r"(?i)^\s*`if(?:def|ndef|)\b", stripped))
        if guard_depth is None:
            if _SYNTH_OFF_OPEN.match(line):
                guard_depth = depth
                if opens_cond:
                    depth += 1
                continue
            if opens_cond:
                depth += 1
            elif re.match(r"(?i)^\s*`endif\b", stripped):
                depth = max(0, depth - 1)
            out.append(line)
            continue
        # inside a guarded region
        if opens_cond:
            depth += 1
        elif re.match(r"(?i)^\s*`endif\b", stripped):
            depth = max(0, depth - 1)
            if depth <= guard_depth:
                guard_depth = None
        elif _SYNTH_OFF_CLOSE.match(line) and depth <= guard_depth:
            guard_depth = None
    return "\n".join(out)


def unguarded_testbench_marker(rtl_text: str) -> bool:
    """True iff a simulation-only system task is reachable in synthesis."""
    if not any(marker in rtl_text for marker in TESTBENCH_MARKERS):
        return False
    visible = strip_synthesis_off_regions(rtl_text)
    return any(marker in visible for marker in TESTBENCH_MARKERS)


def file_is_candidate(path: Path) -> tuple[bool, str]:
    if path.suffix not in {".v", ".sv", ".vhd", ".vhdl"}:
        return False, "non_rtl_suffix"
    text = path.read_text(errors="ignore")
    lower = text.lower()
    stem = path.stem.lower()
    if any(marker in stem for marker in LOW_VALUE_NAME_MARKERS):
        return False, "low_value_name"
    if re.search(r"(^|[^a-z0-9])(tb|test)([^a-z0-9]|$)", stem):
        return False, "testbench_like_name"
    if path.suffix.lower() in {".vhd", ".vhdl"}:
        if "entity" not in lower:
            return False, "no_entity"
    else:
        if not re.search(r"\bmodule\b", lower):
            return False, "no_module"
    if unguarded_testbench_marker(text):
        return False, "testbench_marker"
    if any(marker in text for marker in BAD_TEMPLATE_MARKERS):
        return False, "template_placeholder"
    # RAM/macro keywords intentionally NOT rejected here — risk-flagged at the
    # candidate-row level instead (common/rtl_risk.py; picorv32 false positive).
    if "`include" in text and text.count("`include") > 8:
        return False, "too_many_includes"
    non_empty_lines = [line for line in text.splitlines() if line.strip()]
    if len(non_empty_lines) < 20:
        return False, "too_small"
    return True, ""


MODULE_RE = re.compile(r"\bmodule\s+(?:automatic\s+)?([A-Za-z_][A-Za-z0-9_$]*)")


def infer_expected_top(path: Path, rtl_text: str) -> str:
    modules = MODULE_RE.findall(rtl_text)
    if not modules:
        return path.stem
    stem_norm = norm_name(path.stem)
    for module in modules:
        if norm_name(module) == stem_norm:
            return module
    if len(modules) == 1:
        return modules[0]
    return modules[0]


def strip_verilog_comments(rtl_text: str) -> str:
    rtl_text = re.sub(r"/\*.*?\*/", "", rtl_text, flags=re.S)
    rtl_text = re.sub(r"//.*?$", "", rtl_text, flags=re.M)
    return rtl_text


def extract_module_defs(rtl_text: str) -> list[str]:
    return MODULE_RE.findall(strip_verilog_comments(rtl_text))


def duplicate_module_defs(module_defs: list[str]) -> list[str]:
    counts = Counter(module_defs)
    return sorted(name for name, count in counts.items() if count > 1)


def extract_instantiated_modules(rtl_text: str) -> set[str]:
    refs: set[str] = set()
    for match in INSTANTIATION_RE.finditer(strip_verilog_comments(rtl_text)):
        token = match.group(1)
        # Keywords are case-sensitive: `Reg` is a legal module name (wave-3 E5L).
        if token in VERILOG_KEYWORDS:
            continue
        refs.add(token)
    return refs


# --- macro-indirect dependencies (RMD-FE-P1-01, reserved validation cohort) ---
#
# P1-FE-VAL-01: ZipCPU's `zipcore` selects its implementations through the
# preprocessor —
#
#     `DIVIDE_MODULE thedivide(i_clk, ...);
#     `MPYOP        thempy(...);
#
# — with `` `define DIVIDE_MODULE div`` in a companion header. The source-regex
# traversal resolves neither the macro substitution nor the dependency chain it
# implies, so autonomous closure omitted div.v, mpyop.v and slowmpy.v and the
# bundle only synthesized when the authoritative file list was supplied by hand.
#
# This is a BOUNDED textual resolution, not a preprocessor: collect `define`s
# across the repo (headers included), and treat a macro in instantiation position
# as a dependency only when it resolves to a module the repo actually defines.
# An unresolvable macro is recorded, never guessed — the honest outcome is
# `closure_incomplete`, which classify already routes to retry rather than to a
# permanent low-value exclusion.
DEFINE_RE = re.compile(
    r"(?m)^[ \t]*`define[ \t]+([A-Za-z_][A-Za-z0-9_$]*)[ \t]+([^\n]+?)[ \t]*(?://.*)?$")
# Same shape as INSTANTIATION_RE but the module name is a macro reference.
MACRO_INSTANTIATION_RE = re.compile(
    r"(?ms)^\s*`([A-Za-z_][A-Za-z0-9_$]*)\b\s*(?:#\s*\(.*?\)\s*)?"
    r"([A-Za-z_][A-Za-z0-9_$]*)\b\s*(?:\[[^\]]+\]\s*)*\(")
# Preprocessor directives that can never name a module.
_DIRECTIVE_NAMES = {
    "define", "undef", "ifdef", "ifndef", "elsif", "else", "endif", "include",
    "timescale", "default_nettype", "resetall", "line", "celldefine",
    "endcelldefine", "unconnected_drive", "nounconnected_drive", "begin_keywords",
    "end_keywords", "pragma", "assert", "assume", "cover", "restrict",
}

DEFINE_SUFFIXES = (".vh", ".svh", ".h", ".inc")


def collect_defines(paths) -> dict[str, str]:
    """`name -> first token of its replacement text`, across a whole repo.

    First definition wins (matching the common "header defines it, guarded
    redefinition later" layout). Only the first token is kept: a module
    instantiation substitutes a module NAME, and keeping the tail would turn a
    parameterized define into an unusable key.
    """
    defines: dict[str, str] = {}
    for path in paths:
        try:
            text = path.read_text(errors="ignore")
        except OSError:
            continue
        for name, value in DEFINE_RE.findall(text):
            if name in defines:
                continue
            token = value.strip().split()[0] if value.strip() else ""
            if token:
                defines[name] = token
    return defines


def resolve_macro(name: str, defines: dict[str, str], *, max_depth: int = 4) -> str | None:
    """Follow `` `define A `B `` chains to a concrete identifier. None when the
    macro is undefined or the chain does not terminate in one."""
    seen: set[str] = set()
    cur = name
    for _ in range(max_depth):
        if cur in seen:
            return None
        seen.add(cur)
        value = defines.get(cur)
        if value is None:
            return None
        value = value.strip()
        if value.startswith("`"):
            cur = value[1:]
            continue
        return value if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", value) else None
    return None


def extract_macro_instantiations(rtl_text: str) -> set[str]:
    """Macro names used where a module name belongs."""
    out: set[str] = set()
    for match in MACRO_INSTANTIATION_RE.finditer(strip_verilog_comments(rtl_text)):
        macro, inst = match.group(1), match.group(2)
        if macro.lower() in _DIRECTIVE_NAMES or inst in VERILOG_KEYWORDS:
            continue
        out.add(macro)
    return out


def resolve_macro_refs(macros: set[str], defines: dict[str, str],
                       module_to_path: dict[str, Path]) -> tuple[set[str], list[str]]:
    """(resolved module names, unresolved macro names).

    A macro that resolves to a module this repo defines becomes a real dependency.
    A macro that is DEFINED but resolves to something the repo does not define is
    an honest closure gap. A macro never defined anywhere in the repo is ignored:
    it is far more likely a vendor/assertion macro than a module selector, and
    guessing would flood every bundle with false gaps.
    """
    resolved: set[str] = set()
    unresolved: list[str] = []
    for macro in sorted(macros):
        target = resolve_macro(macro, defines)
        if target and target in module_to_path:
            resolved.add(target)
        elif macro in defines:
            unresolved.append(macro)
    return resolved, unresolved


def bundle_closure(
    start_path: Path,
    file_infos: dict[Path, dict],
    module_to_path: dict[str, Path],
    *,
    max_files: int = 256,
) -> tuple[list[Path], list[str]]:
    """(ordered_bundle, unresolved_modules). unresolved is NON-EMPTY when the
    max_files cap truncated the closure (2026-07-16 full-pipeline issue 10: the
    cap used to return silently, sending a predictably-incomplete bundle to
    synthesis where the missing SAME-REPO module failed as 'low_value_failure' —
    corpus recall biased against exactly the larger designs). The emitter records
    a bundle_incomplete marker so expand/classify can see it."""
    ordered: list[Path] = []
    queue = [start_path]
    seen: set[Path] = set()
    while queue and len(ordered) < max_files:
        path = queue.pop(0)
        if path in seen or path not in file_infos:
            continue
        seen.add(path)
        ordered.append(path)
        info = file_infos[path]
        for ref in sorted(info["local_refs"]):
            dep_path = module_to_path.get(ref)
            if dep_path and dep_path not in seen and dep_path not in queue:
                queue.append(dep_path)
    unresolved: list[str] = []
    if queue:                       # cap hit with work remaining: name what was cut
        cut = {p for p in queue if p not in seen}
        unresolved = sorted({m for m, p in module_to_path.items() if p in cut})
    return ordered, unresolved


INCLUDE_RE = re.compile(r'(?m)^\s*`include\s+"([^"]+)"')


def repo_file_index(repo_dir: Path) -> dict[str, list[Path]]:
    """Every file in the repo (outside .git), keyed by basename."""
    index: dict[str, list[Path]] = {}
    for path in sorted(repo_dir.rglob("*")):
        if ".git" in path.relative_to(repo_dir).parts or not path.is_file():
            continue
        index.setdefault(path.name, []).append(path)
    return index


def header_include_dirs(bundle_paths: list[Path], index: dict[str, list[Path]],
                        *, max_files: int = 512) -> list[Path]:
    """Extra include directories for `include targets outside the bundle's dirs.

    Wave-3 E5L: include_dirs were the bundle files' parents only, so a header
    in its own directory (rtl/core/include/defines.v) was never found. A target
    that does not resolve from an existing search dir is looked up in the repo;
    its directory is added only when every match has identical bytes. Divergent
    copies are a real choice and are left unresolved, never guessed.
    """
    search = {p.parent.resolve() for p in bundle_paths}
    extra: list[Path] = []
    queue, seen = list(bundle_paths), set()
    while queue and len(seen) < max_files:
        f = queue.pop(0)
        if f in seen:
            continue
        seen.add(f)
        try:
            text = strip_verilog_comments(f.read_text(errors="ignore"))
        except OSError:
            continue
        for name in INCLUDE_RE.findall(text):
            local = [d / name for d in [f.parent.resolve(), *search] if (d / name).is_file()]
            if local:
                queue.append(local[0])
                continue
            rel = Path(name)
            if rel.is_absolute() or ".." in rel.parts:
                continue
            matches = [p for p in index.get(rel.name, [])
                       if p.parts[-len(rel.parts):] == rel.parts]
            if not matches or len({file_sha1(p) for p in matches}) != 1:
                continue
            inc_dir = matches[0].resolve().parents[len(rel.parts) - 1]
            search.add(inc_dir)
            extra.append(inc_dir)
            queue.append(matches[0])
    return extra


def helper_like_file(info: dict, refcount: Counter[str]) -> bool:
    if info["local_refs"]:
        return False
    exported = info["module_defs"]
    if not exported:
        return False
    referenced_elsewhere = sum(refcount.get(name, 0) for name in exported)
    if referenced_elsewhere == 0:
        return False
    if info["non_empty_line_count"] >= 120:
        return False
    stem = info["path"].stem.lower()
    if any(keyword in stem for keyword in CONTROL_KEYWORDS):
        return False
    return True


def standalone_leaf_low_value(info: dict, refcount: Counter[str]) -> bool:
    if info["local_refs"]:
        return False
    exported = info["module_defs"]
    if not exported:
        return False
    referenced_elsewhere = sum(refcount.get(name, 0) for name in exported)
    if referenced_elsewhere > 0:
        return False
    if info["control_hits"] >= 2:
        return False
    # A compact standalone CPU/peripheral may have an unhelpful filename and no
    # child modules, but multiple edge-triggered processes are strong structural
    # evidence that it is a real stateful design rather than a leaf primitive.
    if info.get("sequential_processes", 0) >= 2:
        return False
    if info["non_empty_line_count"] >= 1200:
        return False
    stem = info["path"].stem.lower()
    if any(token in stem for token in ("top", "soc", "ctrl", "control", "dma", "scope", "master", "slave", "bridge", "peripheral")):
        return False
    return True


def _closure_macros(info: dict, file_infos: dict) -> list[str]:
    """Unresolved instantiation macros over the WHOLE bundle — a gap in a
    dependency is as much a closure gap as one in the top."""
    out: set[str] = set()
    for p in info.get("bundle_paths") or [info["path"]]:
        out.update(file_infos.get(p, {}).get("unresolved_macros") or [])
    return sorted(out)


def rank_candidate(info: dict) -> tuple[int, int, int, int, str]:
    control_hits = info["control_hits"]
    local_ref_count = len(info["local_refs"])
    line_count = info["non_empty_line_count"]
    topness = 1 if local_ref_count > 0 else 0
    return (-topness, -control_hits, -line_count, -len(info["bundle_paths"]), str(info["rel"]))


# Measured once per candidate at discovery and carried on its row (schema:
# references/candidate_csv_schema.md "Acquisition-filter columns").
METRIC_COLUMNS = ["rtl_loc", "has_testbench", "testbench_files", "macro_refs",
                  "closure_complete", "filter_static", "filter_reason", "filter_fit"]


def _calibration_pairs() -> list[tuple[int, int]]:
    """(rtl_loc, cells) of designs this corpus already synthesized: the cells
    predictor narrows on the corpus's own measurements, never on a guess."""
    pairs: list[tuple[int, int]] = []
    if EXT_INDEX.exists():
        try:
            with EXT_INDEX.open(newline="", encoding="utf-8") as fh:
                for row in csv.DictReader(fh):
                    if row.get("status") == "success" and row.get("rtl_loc") and row.get("cells"):
                        try:
                            pairs.append((int(row["rtl_loc"]), int(row["cells"])))
                        except ValueError:
                            continue
        except OSError:
            pass
    return pairs


def main() -> None:
    parser = argparse.ArgumentParser(description="Discover likely suitable nangate45 graph-expansion candidates from local downloads.")
    parser.add_argument("--downloads-root", type=Path, default=DEFAULT_DOWNLOADS)
    parser.add_argument("--out-csv", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--repo-manifest-csv", type=Path, default=None)
    parser.add_argument("--scan-state-json", type=Path, default=DEFAULT_SCAN_STATE)
    parser.add_argument("--force-rescan", action="store_true")
    parser.add_argument("--sync-upstream", action="store_true", default=True, help="If repo is clean, attempt git pull --ff-only before scanning.")
    parser.add_argument("--no-sync-upstream", action="store_false", dest="sync_upstream", help="Disable git pull sync before scanning.")
    parser.add_argument("--include-rejected", action="store_true")
    parser.add_argument("--retry-excluded", action="store_true",
                        help="re-emit candidates listed in failed_candidates_exclude.csv "
                             "(a past failure written to the index/exclude list must not "
                             "permanently block a retry after a fix)")
    parser.add_argument("--max-candidates-per-repo", type=int, default=8)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--filtered-out-csv", type=Path, default=None,
                        help="where candidates the filters rule out before synthesis are listed "
                             "with the reason (default: <out-csv stem>_filtered.csv)")
    filters.add_cli_args(parser)
    args = parser.parse_args()
    try:
        spec = filters.FilterSpec.from_args(args)
    except ValueError as exc:
        raise SystemExit(f"bad filter: {exc}")
    # A repository scanned under one filter set must be re-scanned under another:
    # the candidates the first one ruled out were never emitted, and an
    # "unchanged, skip" would lose them for good.
    filter_signature = json.dumps(spec.to_dict(drop_defaults=True), sort_keys=True)
    macro_catalog = filters.load_macro_catalog(
        resolve_str_env("R2G_ACQUIRE_PLATFORM", "nangate45"), resolve_str_env("ORFS_ROOT", ""))
    predictor = filters.CellPredictor.calibrate(_calibration_pairs())
    filtered_rows: list[dict[str, str]] = []

    existing, existing_paths, excluded_paths = load_existing_names_and_paths()
    if args.retry_excluded:
        print(f"--retry-excluded: ignoring {len(excluded_paths)} excluded path(s)")
        excluded_paths = set()
    repo_scope = load_repo_scope(args.repo_manifest_csv)
    scan_state = load_scan_state(args.scan_state_json)
    rows: list[dict[str, str]] = []
    skipped_repo_dirs: set[str] = set()
    processed_repo_dirs: set[str] = set()
    scanned_repo_count = 0
    skipped_repo_count = 0
    skipped_rejected_repo_count = 0
    repo_candidate_counts: dict[str, int] = {}

    seen_designs: set[str] = set()
    seen_paths: set[str] = set()
    repo_to_paths: dict[str, list[Path]] = {}
    all_paths = sorted(
        list(args.downloads_root.rglob("*.v"))
        + list(args.downloads_root.rglob("*.sv"))
        + list(args.downloads_root.rglob("*.vhd"))
        + list(args.downloads_root.rglob("*.vhdl"))
    )
    containment_skipped = 0
    for path in all_paths:
        rel = path.relative_to(args.downloads_root)
        if repo_scope and (not rel.parts or rel.parts[0] not in repo_scope):
            continue
        if not rel.parts:
            continue
        repo_name = rel.parts[0]
        # Filesystem containment (2026-07-16 full-pipeline issue 8): a symlink
        # inside a cloned repo can point at ANY host file; following it would
        # make the pipeline read/synthesize/vendor bytes outside the repo (a
        # host-safety and provenance violation). Every candidate path must
        # RESOLVE inside its own repo root; escapes are counted, never silent.
        try:
            resolved = path.resolve()
            repo_root = (args.downloads_root / repo_name).resolve()
        except OSError:
            containment_skipped += 1
            continue
        if resolved != repo_root and not str(resolved).startswith(str(repo_root) + os.sep):
            containment_skipped += 1
            print(f"WARNING: skipping candidate escaping its repo root "
                  f"(symlink?): {path} -> {resolved}", file=sys.stderr)
            continue
        if path_is_likely_rtl_source(args.downloads_root, path):
            repo_to_paths.setdefault(repo_name, []).append(path)
    if containment_skipped:
        print(f"NOTE: containment check skipped {containment_skipped} path(s) "
              f"resolving outside their repo root", file=sys.stderr)

    for repo_name in sorted(repo_to_paths):
        repo_dir = args.downloads_root / repo_name
        state = dict(scan_state.get(repo_name, {}))
        signature = repo_signature(repo_dir)
        if args.sync_upstream and (repo_dir / ".git").exists() and git_clean(repo_dir):
            ok, changed = git_pull_ff(repo_dir)
            state["last_sync_at"] = now_iso()
            state["last_sync_status"] = "ok" if ok else "failed"
            if changed:
                state["last_sync_changed_files"] = changed[:200]
            signature = repo_signature(repo_dir)
        if not args.include_rejected and should_skip_reject(state, signature) and not args.force_rescan:
            skipped_repo_dirs.add(repo_name)
            skipped_rejected_repo_count += 1
            state["skip_reject_count"] = int(state.get("skip_reject_count", 0)) + 1
            scan_state[repo_name] = state
            continue
        if not args.include_rejected and state.get("repo_decision") == "reject":
            skipped_repo_dirs.add(repo_name)
            skipped_rejected_repo_count += 1
            continue

        rtl_file_hashes = repo_rtl_file_hashes(args.downloads_root, repo_to_paths[repo_name])
        inventory_signature = aggregate_inventory_signature(rtl_file_hashes)
        previous_hashes = state.get("rtl_file_hashes", {})
        if not isinstance(previous_hashes, dict):
            previous_hashes = {}
        inventory_changed = changed_inventory_files(
            {str(k): str(v) for k, v in previous_hashes.items()},
            rtl_file_hashes,
        )
        if (
            not args.force_rescan
            and state.get("signature") == signature
            and state.get("rtl_inventory_signature") == inventory_signature
            and state.get("discovery_schema_version") == DISCOVERY_SCHEMA_VERSION
            and state.get("status") == "scanned"
            and state.get("filter_signature", "{}") == filter_signature
        ):
            skipped_repo_count += 1
            skipped_repo_dirs.add(repo_name)
            state["skip_unchanged_count"] = int(state.get("skip_unchanged_count", 0)) + 1
            state["last_skipped_at"] = now_iso()
            state["rtl_file_count"] = len(rtl_file_hashes)
            state["rtl_inventory_signature"] = inventory_signature
            state["discovery_schema_version"] = DISCOVERY_SCHEMA_VERSION
            state["rtl_last_changed_files"] = []
            scan_state[repo_name] = state
            continue

        state["signature"] = signature
        state["filter_signature"] = filter_signature
        state["status"] = "scanning"
        state["rtl_file_count"] = len(rtl_file_hashes)
        state["rtl_inventory_signature"] = inventory_signature
        state["discovery_schema_version"] = DISCOVERY_SCHEMA_VERSION
        state["rtl_last_changed_files"] = inventory_changed[:200]
        state["rtl_file_hashes"] = rtl_file_hashes
        scan_state[repo_name] = state
        repo_candidate_counts.setdefault(repo_name, 0)
        scanned_repo_count += 1
        processed_repo_dirs.add(repo_name)
        build_markers = repo_build_markers(repo_dir)
        file_infos: dict[Path, dict] = {}
        module_to_path: dict[str, Path] = {}
        refcount: Counter[str] = Counter()
        # RMD-FE-P1-01: the macro table is REPO-wide and includes headers, which
        # the RTL rglob never collects — `define DIVIDE_MODULE div` typically
        # lives in a companion cpudefs/config header, not in the module file.
        define_paths = list(repo_to_paths[repo_name])
        for _suffix in DEFINE_SUFFIXES:
            define_paths.extend(sorted(repo_dir.rglob(f"*{_suffix}")))
        repo_defines = collect_defines(define_paths)
        for path in repo_to_paths[repo_name]:
            ok, reason = file_is_candidate(path)
            rtl_text = path.read_text(errors="ignore")
            module_defs = extract_module_defs(rtl_text)
            package_defs = set(PACKAGE_RE.findall(strip_verilog_comments(rtl_text)))
            package_imports = set(PACKAGE_IMPORT_RE.findall(
                strip_verilog_comments(rtl_text)))
            duplicate_modules = duplicate_module_defs(module_defs)
            if duplicate_modules:
                ok = False
                reason = "duplicate_module_defs"
            instantiated = extract_instantiated_modules(rtl_text)
            # A package-only file is rejected as a candidate (`no_module`) but must
            # still register its packages, or `import pkg::*` never resolves and
            # the importer loses the package from its closure (wave-3 E5L).
            if not ok and not module_defs and not package_defs:
                continue
            rel = path.relative_to(args.downloads_root)
            info = {
                "path": path,
                "rel": rel,
                "rtl_text": rtl_text,
                "module_defs": module_defs,
                "package_defs": package_defs,
                "package_imports": package_imports,
                "duplicate_module_defs": duplicate_modules,
                "instantiated": instantiated,
                "macro_instantiations": extract_macro_instantiations(rtl_text),
                "candidate_ok": ok,
                "candidate_reason": reason,
                "risk_flags": ram_macro_risk_tokens(rtl_text),
                "non_empty_line_count": sum(1 for line in rtl_text.splitlines() if line.strip()),
                "control_hits": sum(1 for keyword in CONTROL_KEYWORDS if keyword in f"{str(rel).lower()} {rtl_text.lower()}"),
                "sequential_processes": len(
                    SEQUENTIAL_RE.findall(strip_verilog_comments(rtl_text))),
            }
            file_infos[path] = info
            if duplicate_modules:
                continue
            for module_name in module_defs:
                module_to_path.setdefault(module_name, path)
            for package_name in package_defs:
                module_to_path.setdefault(package_name, path)

        for info in file_infos.values():
            local_refs = {
                name for name in (set(info["instantiated"])
                                  | set(info.get("package_imports") or []))
                if name in module_to_path and module_to_path[name] != info["path"]
            }
            # Macro-indirect dependencies join the SAME ref set, so the existing
            # closure walk, refcount and helper/leaf heuristics all see them
            # without any of those needing to know a macro was involved.
            macro_refs, unresolved_macros = resolve_macro_refs(
                info.get("macro_instantiations") or set(), repo_defines, module_to_path)
            local_refs |= {n for n in macro_refs if module_to_path[n] != info["path"]}
            info["local_refs"] = local_refs
            info["unresolved_macros"] = unresolved_macros
            for ref in local_refs:
                refcount[ref] += 1

        candidates: list[dict] = []
        for path, info in file_infos.items():
            if not info["candidate_ok"]:
                continue
            if helper_like_file(info, refcount):
                continue
            if standalone_leaf_low_value(info, refcount):
                continue
            bundle_paths, unresolved_mods = bundle_closure(path, file_infos, module_to_path)
            if len(bundle_paths) == 1 and info["non_empty_line_count"] < 40:
                continue
            info["bundle_paths"] = bundle_paths
            info["bundle_unresolved"] = unresolved_mods
            candidates.append(info)

        candidates.sort(key=rank_candidate)
        kept_for_repo = 0
        repo_index: dict[str, list[Path]] | None = None
        tb_index: filters.TestbenchIndex | None = None
        for info in candidates:
            if args.max_candidates_per_repo > 0 and kept_for_repo >= args.max_candidates_per_repo:
                break
            path = info["path"]
            rel = info["rel"]
            path_key = canonical_source_identity(str(path))
            if path_key in existing_paths or path_key in excluded_paths or path_key in seen_paths:
                continue
            design = infer_design_name(args.downloads_root, path)
            design_norm = norm_name(design)
            if design_norm in existing or design_norm in seen_designs:
                continue
            bundle_paths = info["bundle_paths"]
            expected_top = infer_expected_top(path, info["rtl_text"])
            # Stage 2 of the acquisition filters: everything the SOURCE can tell,
            # measured once here and carried on the candidate row, so no later
            # step re-derives it and a candidate that cannot pass never reaches
            # synthesis (see common/acquire_filters.py).
            external = sorted({
                name for p in bundle_paths
                for name in file_infos.get(p, {}).get("instantiated", ())
                if name not in module_to_path})
            tb_index = tb_index or filters.TestbenchIndex(repo_dir)     # one pass per repository
            tb = tb_index.for_top(expected_top, bundle_paths)
            bound = filters.bundle_macro_refs(bundle_paths, macro_catalog) if macro_catalog else None
            # a platform hard macro is bound at synthesis: it is not a missing module
            external = [name for name in external if name not in (bound or ())]
            metrics = {
                "rtl_loc": filters.bundle_rtl_loc(bundle_paths),
                "has_testbench": tb["has_testbench"],
                "macro_refs": bound,
                "closure_complete": not external and not info.get("bundle_unresolved")
                and not _closure_macros(info, file_infos),
            }
            static = filters.static_verdict(spec, metrics, predictor)
            decision = filters.presynth_decision(
                spec, metrics, predictor, verify_predicted=args.filter_verify_predicted)
            metric_cols = {
                "rtl_loc": str(metrics["rtl_loc"]),
                "has_testbench": {True: "yes", False: "no", None: "unknown"}[metrics["has_testbench"]],
                "testbench_files": ";".join(tb["files"][:5]),
                "macro_refs": "unknown" if metrics["macro_refs"] is None
                else ("+".join(metrics["macro_refs"]) or "none"),
                "closure_complete": "yes" if metrics["closure_complete"] else "no",
                "filter_static": static["verdict"] if spec.active else "",
                "filter_reason": filters.reason_text(static) if spec.active else "",
                "filter_fit": f"{filters.fit_rank(spec, metrics, predictor):.3f}" if spec.active else "",
            }
            if decision["action"] == "skip":
                # Ruled out before synthesis: listed with the reason, not kept,
                # and NOT counted against this repository's candidate cap -- the
                # cap is for candidates worth running.
                filtered_rows.append({
                    "design": design, "expected_top": expected_top, "source_path": str(path),
                    "basis": decision["basis"], **metric_cols,
                    "filter_static": filters.REJECT,
                    "filter_reason": filters.reason_text({"reasons": decision["reasons"]}),
                })
                continue
            seen_designs.add(design_norm)
            seen_paths.add(path_key)
            if repo_index is None:
                repo_index = repo_file_index(repo_dir)
            include_dirs = sorted({str(p.parent.resolve()) for p in bundle_paths}
                                  | {str(d) for d in header_include_dirs(bundle_paths,
                                                                          repo_index)})
            base_priority = choose_priority(rel, rtl_text=info["rtl_text"], non_empty_line_count=info["non_empty_line_count"])
            generated_hit = any(part in GENERATED_DIR_PARTS for part in (p.lower() for p in rel.parts))
            priority = boost_priority(base_priority) if (build_markers and generated_hit) else base_priority
            # Risk flags are the UNION over the bundle (a dependency pulling in a
            # hard-memory stub is as risky as the top itself). Marker, not reject.
            bundle_risk = sorted({
                t for p in bundle_paths
                for t in file_infos.get(p, {}).get("risk_flags", [])
            })
            rows.append(
                {
                    "source": "downloads",
                    "design": design,
                    "priority": priority,
                    "expected_top": expected_top,
                    "source_path": str(path),
                    **metric_cols,
                    "rtl_files": ";".join(str(p) for p in bundle_paths),
                    "include_dirs": ";".join(include_dirs),
                    "notes": (
                        f"auto-discovered from _downloads; bundle_aware candidate from {repo_name}; "
                        f"non_empty_lines={info['non_empty_line_count']}; bundle_files={len(bundle_paths)}; local_refs={len(info['local_refs'])}; "
                        f"build_markers={'+'.join(build_markers) if build_markers else 'none'}; "
                        f"generated_rtl={'yes' if generated_hit else 'no'}; "
                        f"risk_flags={'+'.join(bundle_risk) if bundle_risk else 'none'}"
                        # bundle_incomplete marker (issue 10): the classifier turns a
                        # missing-module failure on a truncated bundle into a RETRY
                        # (missing_local_module), never a low_value exclusion.
                        + (f"; bundle_incomplete={len(info.get('bundle_unresolved') or [])}; "
                           f"unresolved={'+'.join((info.get('bundle_unresolved') or [])[:8])}"
                           if info.get("bundle_unresolved") else "")
                        # closure_incomplete (RMD-FE-P1-01): a `define'd macro sits
                        # in instantiation position but does not resolve to a module
                        # this repo defines. The closure is honestly incomplete —
                        # say so rather than shipping a bundle that looks whole.
                        + (f"; closure_incomplete=macro; "
                           f"unresolved_macros={'+'.join(_closure_macros(info, file_infos)[:8])}"
                           if _closure_macros(info, file_infos) else "")
                    ),
                }
            )
            repo_candidate_counts[repo_name] = repo_candidate_counts.get(repo_name, 0) + 1
            kept_for_repo += 1
            if args.limit and len(rows) >= args.limit:
                break
        if args.limit and len(rows) >= args.limit:
            break

    timestamp = now_iso()
    for repo_name in sorted(processed_repo_dirs):
        state = dict(scan_state.get(repo_name, {}))
        state["status"] = "scanned"
        state["last_scanned_at"] = timestamp
        state["scan_count"] = int(state.get("scan_count", 0)) + 1
        state["last_discovered_candidate_count"] = int(repo_candidate_counts.get(repo_name, 0))
        scan_state[repo_name] = state

    args.out_csv.parent.mkdir(parents=True, exist_ok=True)
    with args.out_csv.open("w", newline="") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=["source", "design", "priority", "expected_top", "source_path", "rtl_files",
                        "include_dirs", "notes", *METRIC_COLUMNS],
        )
        writer.writeheader()
        writer.writerows(rows)
    write_scan_state(args.scan_state_json, scan_state)
    if spec.active:
        filtered_csv = args.filtered_out_csv or args.out_csv.with_name(
            args.out_csv.stem + "_filtered.csv")
        with filtered_csv.open("w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=["design", "expected_top", "source_path", "basis",
                                                   *METRIC_COLUMNS])
            writer.writeheader()
            writer.writerows(filtered_rows)
        by_criterion = Counter(r["filter_reason"].split(":", 1)[0] for r in filtered_rows)
        print(f"filters {spec.describe()}")
        print(f"cells_predictor {predictor.source} samples={predictor.samples} "
              f"cells_per_line={predictor.low:.3g}..{predictor.high:.3g}")
        print(f"filtered_before_synthesis {len(filtered_rows)} "
              + " ".join(f"{k}={v}" for k, v in sorted(by_criterion.items())))
        print(f"wrote {filtered_csv}")

    print(f"wrote {args.out_csv}")
    print(f"candidate_count {len(rows)}")
    print(f"scanned_repo_count {scanned_repo_count}")
    print(f"skipped_unchanged_repo_count {skipped_repo_count}")
    print(f"skipped_rejected_repo_count {skipped_rejected_repo_count}")


if __name__ == "__main__":
    main()
