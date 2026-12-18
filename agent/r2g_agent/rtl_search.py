"""Find RTL for the user: search public repositories, fetch one, list its designs.

search()   rtl-acquire's discover_repo_manifest_candidates.py (GitHub search with
           its quality scoring) -> candidate repositories.
fetch()    shallow clone into R2G_HOME/rtl_sources, then one candidate design per
           directory holding HDL: its uninstantiated modules (top candidates)
           and the modules it instantiates but does not define. A directory
           with none missing is self-contained and can be submitted as a job
           path as it is; one with missing modules would fail synthesis, so it
           is reported, not hidden. The licence is read from the repository's
           own LICENSE file and shown; it is the user's call whether it fits.

Nothing is run here: the model shows the candidates and the user picks.

Filters (optional, the same FilterSpec rtl-acquire uses -- one definition, in
r2g-skills/rtl-acquire/scripts/common/acquire_filters.py) make the search
targeted instead of a list to wade through:

search()   the query carries the size qualifiers, and the best repositories are
           screened on their FILE LISTING (one API call, no clone): one that
           cannot hold a matching design is marked `skip` with the reason.
fetch()    every design gets its exact RTL lines, whether a testbench drives
           it, the platform hard macros it instantiates and a predicted cell
           range, plus a verdict per filter. Cells and hard-macro instances are
           exact only after synthesis; a job started with `filters` checks them
           there and stops a non-matching design before place-and-route.
"""
from __future__ import annotations

import csv
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import importlib.util
from functools import lru_cache

from . import project
from .paths import r2g_home, skills_dir


@lru_cache(maxsize=1)
def filters_mod():
    """rtl-acquire's acquire_filters, loaded by path: the agent and the corpus
    pipeline must judge a design by the SAME code, and that module is
    stdlib-only so it can be loaded on its own."""
    path = skills_dir() / "rtl-acquire" / "scripts" / "common" / "acquire_filters.py"
    spec = importlib.util.spec_from_file_location("r2g_acquire_filters", path)
    mod = importlib.util.module_from_spec(spec)
    import sys
    sys.modules[spec.name] = mod            # dataclasses resolve annotations through sys.modules
    spec.loader.exec_module(mod)
    return mod


def filter_spec(filters: dict | None):
    """FilterSpec from a request's `filters` object; ValueError names a bad field."""
    return filters_mod().FilterSpec.from_dict(filters or {})


@lru_cache(maxsize=8)
def macro_catalog(platform: str) -> dict:
    from .housekeeping import orfs_flow_dir
    flow = orfs_flow_dir()
    return filters_mod().load_macro_catalog(platform, flow.parent) if flow else {}

MAX_REPO_BYTES = 500 * 1024 * 1024
# yosys/ORFS-known cells a design may instantiate without defining
_PRIMS = {"and", "or", "nand", "nor", "xor", "xnor", "not", "buf", "bufif0", "bufif1",
          "notif0", "notif1", "pullup", "pulldown", "tran", "rtran",
          # statements _INST_RE also matches (`assert property (...)`, `wait (...)`)
          "assert", "assume", "cover", "restrict", "expect", "property", "sequence", "disable",
          "wait", "repeat", "while", "forever", "unique", "priority", "foreach", "do", "fork"}

_LICENSES = (("Apache License", "Apache-2.0"), ("MIT License", "MIT"),
             ("Permission is hereby granted, free of charge", "MIT"),
             ("GNU LESSER GENERAL PUBLIC LICENSE", "LGPL"), ("GNU GENERAL PUBLIC LICENSE", "GPL"),
             ("Mozilla Public License", "MPL-2.0"), ("CERN Open Hardware Licence", "CERN-OHL"),
             ("Solderpad Hardware License", "SHL"), ("ISC License", "ISC"),
             ("Redistribution and use in source and binary forms", "BSD"),
             ("This is free and unencumbered software", "Unlicense"))


def _num(text, cast=int):
    try:
        return cast(text)
    except (TypeError, ValueError):
        return None


def search(keyword: str, count: int = 10, min_stars: int = 5, filters: dict | None = None) -> list[dict]:
    """Candidate repositories, best first. With filters: screened on their file
    listing (no download), the ones that cannot match last and marked `skip`."""
    spec = filter_spec(filters)
    out = r2g_home() / "search" / time.strftime("%m%d%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    script = skills_dir() / "rtl-acquire" / "scripts" / "acquire" / "discover_repo_manifest_candidates.py"
    r = subprocess.run(["python3", str(script), "--keyword", keyword, "--backend", "github",
                        "--per-query-limit", str(max(1, min(count, 30))), "--min-stars", str(min_stars),
                        "--out-csv", str(out / "c.csv"), "--out-md", str(out / "c.md"),
                        "--prescreen-limit", str(max(1, min(count, 30))),
                        # one cache for every search: a repository is never listed twice
                        "--tree-cache-dir", str(r2g_home() / "search" / ".tree_cache"),
                        *spec.to_cli()],
                       capture_output=True, text=True, timeout=240)
    if r.returncode != 0 or not (out / "c.csv").is_file():
        raise RuntimeError("搜索失败：%s" % (r.stderr or r.stdout)[-400:])
    rows = list(csv.DictReader((out / "c.csv").open()))
    if not spec.active:
        rows.sort(key=lambda x: -float(x.get("score") or 0))
    # (with filters the script's own order stands: best fit first, ruled-out last)
    return [{"repo": x["full_name"], "url": x["repo_url"], "description": x.get("description", ""),
             "stars": int(x.get("stars") or 0), "size": x.get("size_guess"),
             "quality": x.get("quality_bucket"), "last_push": x.get("pushed_at"),
             "size_kb": _num(x.get("repo_size_kb")), "license": x.get("license") or None,
             "est_rtl_loc": _num(x.get("est_rtl_loc")), "hdl_files": _num(x.get("hdl_files")),
             "testbench_files": _num(x.get("testbench_files")),
             "macro_hints": [h for h in (x.get("macro_hints") or "").split("+") if h],
             "screen": x.get("prescreen") or None, "screen_reason": x.get("prescreen_reason") or None,
             "fit": _num(x.get("filter_fit"), float),
             "skip": x.get("clone_decision") == "skip_filter"} for x in rows[:count]]


def _license(root: Path) -> str:
    for p in sorted(root.glob("LICEN[CS]E*")) + sorted(root.glob("COPYING*")):
        try:
            head = p.read_text(errors="replace")[:4000]
        except OSError:
            continue
        for needle, name in _LICENSES:
            if needle.lower() in head.lower():
                return name
        return "见 %s（未识别）" % p.name
    return "未找到许可证文件"


# verification-only code synthesis never reads (no define is set for it)
_VERIF = {"FORMAL", "SIMULATION", "SIM", "COCOTB_SIM", "VERILATOR", "TESTBENCH"}
_DIRECTIVE = re.compile(r"^\s*`(ifdef|ifndef|elsif|else|endif)\b\s*(\w*)")


def strip_verification(text: str) -> str:
    """Drop the code under `ifdef FORMAL (and the other verification macros),
    nesting tracked, keeping their `else branches. Each frame: is this branch dropped?"""
    out, stack = [], []          # stack of [dropped_now, verif_frame]
    for line in text.splitlines(keepends=True):
        m = _DIRECTIVE.match(line)
        if m:
            kind, name = m.groups()
            if kind in ("ifdef", "ifndef"):
                verif = name in _VERIF
                stack.append([verif and kind == "ifdef", verif])
            elif stack and kind in ("else", "elsif"):
                if stack[-1][1]:
                    stack[-1][0] = not stack[-1][0] if kind == "else" else False
            elif stack and kind == "endif":
                stack.pop()
            out.append("\n")
            continue
        out.append("\n" if any(f[0] for f in stack) else line)
    return "".join(out)


def _modules(files: list[Path]) -> tuple[list[str], set[str]]:
    defined, used = [], set()
    for f in files:
        if f.suffix.lower() in (".vh", ".svh"):
            continue
        t = project._strip_comments(f.read_text(errors="replace"))
        t = project._strip_param_overrides(strip_verification(t))
        defined += project._MODULE_RE.findall(t)
        for body in re.split(r"\bmodule\b", t)[1:]:
            for typ, _inst in project._INST_RE.findall(body.split("endmodule")[0]):
                if typ not in project._KEYWORDS and not typ.startswith("end"):
                    used.add(typ)
    return defined, used


def _scan_root(src: Path) -> Path:
    """Where a design's testbench may live: the repository it was cloned into
    (the nearest ancestor with .git), else its own folder."""
    base = src if src.is_dir() else src.parent
    for anc in [base, *base.parents]:
        if (anc / ".git").exists():
            return anc
    return base


def source_metrics(src: Path, files: list, top: str, platform: str = "nangate45") -> dict:
    """What the source of ONE design says, for a job's filters: exact RTL lines,
    whether a testbench drives `top`, and the platform hard macros it instantiates."""
    F = filters_mod()
    src = Path(src)
    base = src if src.is_dir() else src.parent
    paths = [Path(f) for f in files]

    def rel(p: Path) -> str:
        try:
            return str(p.resolve().relative_to(base.resolve()))
        except ValueError:
            return p.name
    design_files = [p for p in paths if p.suffix.lower() in (".v", ".sv")
                    and not F.is_testbench_path(rel(p))] or paths
    tb = F.TestbenchIndex(_scan_root(src)).for_top(top, design_files)
    defined, used = _modules([p for p in design_files if p.is_file()])
    catalog = macro_catalog(platform)
    return {"rtl_loc": F.bundle_rtl_loc(design_files), "has_testbench": tb["has_testbench"],
            "testbench_files": tb["files"][:5],
            "macro_refs": sorted(m for m in used - set(defined) if m in catalog) if catalog else None,
            "closure_complete": not (used - set(defined) - _PRIMS)}


def designs_in(root: Path, limit: int = 40, filters: dict | None = None,
               platform: str = "nangate45") -> list[dict]:
    """One candidate per directory that holds HDL (its subdirectories included),
    each with the metrics the filters read and its verdict per filter."""
    F = filters_mod()
    spec = filter_spec(filters)
    catalog = macro_catalog(platform)
    dirs = sorted({p.parent for p in project.find_hdl(root)
                   if ".git" not in p.parts})
    tb_index = None
    out = []
    for d in dirs:
        files = project.find_hdl(d)
        # The design is what is left once verification code is set aside: a
        # testbench in the folder instantiates the real top, which would
        # otherwise make the TESTBENCH look like the only top candidate.
        design_files = [f for f in files
                        if not F.is_testbench_path(str(f.relative_to(root)))]
        if not design_files:
            continue                        # a folder of nothing but verification code
        defined, used = _modules(design_files)
        if not defined:
            continue
        tops = [m for m in dict.fromkeys(defined) if m not in used]
        missing = sorted(used - set(defined) - _PRIMS)
        macros = [m for m in missing if m in catalog]
        rtl_loc = F.bundle_rtl_loc(design_files)
        if tb_index is None:
            tb_index = F.TestbenchIndex(root)           # one pass over the repository
        tb_files: list[str] = []
        tb_state: bool | None = False
        for top in tops[:8]:
            found = tb_index.for_top(top, design_files)
            tb_files += [f for f in found["files"] if f not in tb_files]
            if found["has_testbench"] is None:
                tb_state = None
        has_tb = True if tb_files else tb_state
        metrics = {"rtl_loc": rtl_loc, "has_testbench": has_tb,
                   "macro_refs": macros if catalog else None,
                   "closure_complete": not missing}
        verdict = F.static_verdict(spec, metrics) if spec.active else {"verdict": None, "reasons": []}
        low, typical, high = F.CellPredictor().band(rtl_loc)
        out.append({"path": str(d), "rel": str(d.relative_to(root)) or ".", "files": len(files),
                    "lines": sum(f.read_text(errors="replace").count("\n") for f in files),
                    "rtl_loc": rtl_loc, "has_testbench": has_tb, "testbench_files": tb_files[:5],
                    "platform_macros": macros, "predicted_cells": typical,
                    "predicted_cells_range": [low, high],
                    "top_candidates": tops[:8], "missing_modules": missing[:12],
                    "self_contained": not missing,
                    "filter": verdict["verdict"],
                    "filter_reasons": [{k: r[k] for k in ("criterion", "verdict", "detail", "basis")}
                                       for r in verdict["reasons"]]})
    # designs the filters rule out last; then self-contained, then the smaller
    # (more focused) directories
    out.sort(key=lambda x: (x["filter"] == F.REJECT, not x["self_contained"],
                            len(x["top_candidates"]) != 1, x["lines"]))
    return out[:limit]


def fetch(url: str, filters: dict | None = None, platform: str = "nangate45") -> dict:
    m = re.match(r"^https://(github\.com|gitlab\.com|gitee\.com)/([\w.-]+)/([\w.-]+?)(?:\.git)?/?$", url)
    if not m:
        raise ValueError("只支持 github.com / gitlab.com / gitee.com 的仓库地址")
    filter_spec(filters)                   # a bad filter is refused before anything is downloaded
    dest = r2g_home() / "rtl_sources" / ("%s__%s" % (m.group(2), m.group(3)))
    if not (dest / ".git").is_dir():
        if dest.exists():
            shutil.rmtree(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        r = subprocess.run(["git", "clone", "--depth", "1", "--single-branch", "--no-tags", url, str(dest)],
                           capture_output=True, text=True, timeout=600,
                           env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
        if r.returncode != 0:
            shutil.rmtree(dest, ignore_errors=True)
            raise RuntimeError("克隆失败：%s" % r.stderr[-400:])
        size = sum(p.stat().st_size for p in dest.rglob("*") if p.is_file())
        if size > MAX_REPO_BYTES:
            shutil.rmtree(dest, ignore_errors=True)
            raise RuntimeError("仓库太大（%.0f MB > %d MB），已删除" % (size / 1e6, MAX_REPO_BYTES >> 20))
    designs = designs_in(dest, filters=filters, platform=platform)
    spec = filter_spec(filters)
    return {"repo": "%s/%s" % (m.group(2), m.group(3)), "local_path": str(dest),
            "license": _license(dest), "designs": designs,
            "filters": spec.to_dict(drop_defaults=True),
            "matching": (sum(1 for d in designs if d["filter"] != filters_mod().REJECT)
                         if spec.active else len(designs))}
