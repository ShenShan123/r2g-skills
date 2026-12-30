"""Find RTL for the user: search public repositories, fetch one, list its designs.

search()   rtl-acquire's discover_repo_manifest_candidates.py (GitHub search with
           its quality scoring) -> candidate repositories.
fetch()    shallow clone into R2G_HOME/rtl_sources, then one candidate per top in each
           directory holding HDL: its uninstantiated modules (top candidates)
           and their unresolved references. The UI uses usable_only to keep
           selectable source bundles. Diagnostic callers can inspect all rows.
           Users still need to check the license and run synthesis.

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
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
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


def macro_catalog(platform: str) -> dict:
    from .housekeeping import orfs_flow_dir
    flow = orfs_flow_dir()
    if not flow:
        return {}
    keys = ("R2G_GF180_PDK_ROOT", "PDK_ROOT", "CORNER", "CORNERS", "LIB_FILES",
            "METAL_OPTION", "POWER_OPTION")
    corner = os.environ.get("CORNER", "BC")
    keys += tuple(corner + suffix for suffix in ("_TEMPERATURE", "_VOLTAGE", "_LIB_FILES"))
    return _cached_catalog(platform, flow.parent, tuple(os.environ.get(k) for k in keys))


@lru_cache(maxsize=16)
def _cached_catalog(platform, orfs_root, process_settings):
    """Keep an entry from one PDK or timing corner out of another search."""
    return filters_mod().load_macro_catalog(platform, orfs_root)


macro_catalog.cache_clear = _cached_catalog.cache_clear

MAX_REPO_BYTES = 500 * 1024 * 1024
# yosys/ORFS-known cells a design may instantiate without defining
_PRIMS = {"and", "or", "nand", "nor", "xor", "xnor", "not", "buf", "bufif0", "bufif1",
          "notif0", "notif1", "pullup", "pulldown", "tran", "rtran",
          # statements _INST_RE also matches (`assert property (...)`, `wait (...)`)
          "assert", "assume", "cover", "restrict", "expect", "property", "sequence", "disable",
          "wait", "repeat", "while", "forever", "unique", "priority", "foreach", "do", "fork"}

# Cells only an FPGA vendor's tools provide: a design that instantiates one cannot
# be built on an ASIC platform, whatever its other files are.
_FPGA_RE = re.compile("|".join((
    # AMD/Xilinx
    r"RAMB(?:4|8|16|18|36)\w*", r"FIFO(?:16|18|36)\w*", r"LUT[1-6](?:_[12DL]|CY)?", r"CFGLUT5",
    r"BUFG(?:_\w+|CE\w*|MUX\w*|CTRL|DLL|P)?", r"BUF(?:R|H|HCE|IO|IO2|IO2_2CLK|MR|MRCE|PLL)",
    r"I?OBUF(?:DS|T|TDS)?(?:_\w+)?", r"IBUF(?:G|DS|GDS)?(?:_\w+)?", r"SRLC?(?:16|32)E?(?:_1)?",
    r"FD(?:[RSCP]|RS|CP)?E?(?:_1)?", r"RAM\d+X\d+[SD]\w*", r"RAM(?:32|64|128|256|512)M\w*",
    r"DSP48\w*", r"MMCM\w*", r"PLLE[234]_\w+", r"PLL_(?:BASE|ADV)", r"DCM(?:_\w+)?", r"CARRY[48]",
    r"MUXCY(?:_[DL])?", r"MUXF[5-9](?:_[DL])?", r"XORCY(?:_[DL])?", r"[IO]DDR(?:2|E[123]|_\w+)?",
    r"[IO]SERDES\w*", r"[IO]DELAY(?:CTRL|E[23]|_\w+)?", r"GT[XHYP]E\d_\w+", r"STARTUP\w*", r"BSCAN\w*",
    r"ICAP\w*", r"XADC", r"xpm_\w+",
    # Intel/Altera
    r"(?:stratix|cyclone|arria|hardcopy)[a-z0-9]*_\w+", r"altsyncram", r"altshift_taps", r"altpll\w*",
    r"altera_\w+", r"altddio_\w+", r"altclkctrl", r"altiobuf_\w+", r"[sd]cfifo(?:_mixed_widths)?",
    r"sld_\w+", r"lpm_\w+",
    # Lattice, Gowin
    r"SB_\w+", r"EHXPLL[A-Z]", r"TRELLIS_\w+", r"DP16KD", r"USRMCLK", r"FD1[SP]3\w+", r"rPLL", r"PLLVR")))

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


def proxy() -> str:
    """The proxy for reaching code-hosting sites: the saved setting, else none
    (the process environment's own *_proxy variables still apply)."""
    try:
        from . import config
        return (config.load().proxy or "").strip()
    except Exception:                                           # noqa: BLE001
        return ""


def _net_env() -> dict:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    p = proxy()
    if p:
        env.update({"https_proxy": p, "http_proxy": p, "HTTPS_PROXY": p, "HTTP_PROXY": p})
    flow = None
    try:
        from .housekeeping import orfs_flow_dir
        flow = orfs_flow_dir()
    except Exception:                                           # noqa: BLE001
        pass
    if flow and not env.get("ORFS_ROOT"):
        env["ORFS_ROOT"] = str(flow.parent)                     # the macro catalog of --macros required
    return env


_NET_HINT = "；本机可能无法直接访问该站点，可在「设置 → 网络代理」里填写代理地址后重试"


def search(keyword: str = "", count: int = 10, min_stars: int = 5, filters: dict | None = None,
           platform: str = "nangate45") -> list[dict]:
    """A blank topic discovers Verilog and SystemVerilog repositories.
    Candidate repositories, best first. With filters: screened on their file
    listing (no download), the ones that cannot match last and marked `skip`.
    With macros=required the search also asks for repositories that NAME the
    platform's hard-macro family (`macro_evidence`), and lists those first."""
    if not isinstance(keyword, str):
        raise ValueError("keyword must be a string")
    keyword = keyword.strip()[:120]
    count = max(1, min(count, 30))
    spec = filter_spec(filters)
    out = r2g_home() / "search" / str(time.time_ns())
    out.mkdir(parents=True, exist_ok=True)
    script = skills_dir() / "rtl-acquire" / "scripts" / "acquire" / "discover_repo_manifest_candidates.py"
    topic = ["--keyword=" + keyword] if keyword else []
    # The most starred HDL repository can be a simulator. Rank a full page
    # even for a one-result automatic search, without extra listing calls.
    page_size = count if topic else max(count, 12)
    r = subprocess.run(["python3", str(script), *topic, "--backend", "github",
                        "--per-query-limit", str(page_size), "--min-stars", str(min_stars),
                        "--out-csv", str(out / "c.csv"), "--out-md", str(out / "c.md"),
                        "--prescreen-limit", str(count),
                        # one cache for every search: a repository is never listed twice
                        "--tree-cache-dir", str(r2g_home() / "search" / ".tree_cache"),
                        "--platform", platform, *spec.to_cli()],
                       capture_output=True, text=True, timeout=300, env=_net_env())
    if r.returncode != 0 or not (out / "c.csv").is_file():
        raise RuntimeError("搜索失败：%s" % (r.stderr or r.stdout)[-400:])
    with (out / "c.csv").open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    incomplete = "backend query failed" in (r.stdout or "")
    if incomplete and not rows:
        if "RateLimited" in r.stdout:
            raise RuntimeError("搜索失败：GitHub 搜索被限流（未登录时每个出口地址每分钟 10 次，代理出口常与他人共用）。"
                               "请稍后重试；给服务设置环境变量 GITHUB_TOKEN 可基本避免")
        raise RuntimeError("搜索失败：无法连接代码托管站点" + ("" if proxy() else _NET_HINT))
    if not spec.active:
        rows.sort(key=lambda x: -float(x.get("score") or 0))
    # (with filters the script's own order stands: best fit first, ruled-out last)
    return [{"repo": x["full_name"], "url": x["repo_url"], "description": x.get("description", ""),
             "stars": int(x.get("stars") or 0), "size": x.get("size_guess"),
             "quality": x.get("quality_bucket"), "last_push": x.get("pushed_at"),
             **({"partial_search": True} if incomplete else {}),
             "size_kb": _num(x.get("repo_size_kb")), "license": x.get("license") or None,
             "est_rtl_loc": _num(x.get("est_rtl_loc")), "hdl_files": _num(x.get("hdl_files")),
             "testbench_files": _num(x.get("testbench_files")),
             "macro_hints": [h for h in (x.get("macro_hints") or "").split("+") if h],
             "screen": x.get("prescreen") or None, "screen_reason": x.get("prescreen_reason") or None,
             "fit": _num(x.get("filter_fit"), float),
             "macro_evidence": x.get("macro_evidence") or None,
             "skip": x.get("clone_decision") == "skip_filter"} for x in rows[:count]]


def _license(root: Path) -> str:
    for p in sorted(root.glob("LICEN[CS]E*")) + sorted(root.glob("COPYING*")):
        try:
            if p.is_symlink() or not p.is_file():
                continue
            with p.open(errors="replace") as stream:
                head = stream.read(4000)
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


def _hierarchy(files: list[Path], *, implementations: dict[str, set[Path]] | None = None,
               includes: dict[Path, set[str]] | None = None) -> dict[str, set[str]]:
    graph = {}
    for f in files:
        if f.suffix.lower() in (".vh", ".svh"):
            continue
        t = project._strip_comments(f.read_text(errors="replace"))
        if includes is not None and "`include" in t:
            # A conditional include may be simulation-only. Rule out only
            # literal headers required outside any preprocessor branch.
            depth = 0
            for line in t.splitlines():
                directive = _DIRECTIVE.match(line)
                if directive:
                    kind = directive[1]
                    if kind in ("ifdef", "ifndef"):
                        depth += 1
                    elif kind == "endif":
                        depth = max(0, depth - 1)
                elif not depth and (inc := re.match(r'^\s*`include\s+"([^"]+)"', line)):
                    includes.setdefault(f, set()).add(inc[1])
        t = project._strip_param_overrides(strip_verification(t))
        modules = project._MODULE_RE.finditer(t)
        for m in modules:
            children = graph.setdefault(m.group(1), set())
            end = t.find("endmodule", m.end())
            body = t[m.end():end if end >= 0 else len(t)]
            if implementations is not None:
                # A declaration with no body, or a truncated file with no
                # endmodule, cannot supply the implementation. Never guess
                # from a module name such as "stub" or "bb".
                impl = implementations.setdefault(m[1], set())
                if end >= 0 and body.partition(";")[2].strip():
                    impl.add(f)
            # Includes inline statements, conditional generates and instance arrays.
            body = re.sub(r'"(?:\\.|[^"\\])*"', '""', body)
            for typ, _inst in project._INST_RE.findall(body.replace(";", ";\n")):
                if typ not in project._KEYWORDS and not typ.startswith("end"):
                    children.add(typ)
            for typ in re.findall(r"(?:\)|\bbegin(?:\s*:\s*[\w$]+)?|\belse|\bgenerate)\s*(?<![\w$])"
                                  r"([A-Za-z_][\w$]*)\s+[A-Za-z_][\w$]*\s*(?:\[[^;\]]+\]\s*)?\(", body):
                if typ not in project._KEYWORDS and not typ.startswith("end"):
                    children.add(typ)
    return graph


def _modules(files: list[Path]) -> tuple[list[str], set[str]]:
    graph = _hierarchy(files)
    return list(graph), set().union(*graph.values())


def _reachable(graph: dict[str, set[str]], top: str) -> set[str]:
    seen, todo = set(), [top]
    while todo:
        node = todo.pop()
        if node not in seen:
            seen.add(node)
            todo.extend(graph.get(node, ()))
    return seen


def catalog_info(platform: str) -> dict:
    catalog = macro_catalog(platform)
    return dict(masters=len(catalog), layouts=sum(bool(row.get("gds")) for row in catalog.values()))


def _evidence(graph, top, macros, catalog, tb):
    reachable = _reachable(graph, top)
    refs = sorted(set(macros) & reachable)
    missing = sorted(reachable - set(graph) - _PRIMS - set(macros))
    return dict(has_testbench=tb["has_testbench"], testbench_files=tb["files"][:5],
                testbench_status=tb["status"], testbench_kind=tb["kind"],
                macro_refs=refs if catalog else None, closure_complete=not missing,
                missing_modules=missing[:12], platform_macros=refs,
                macro_layouts=[m for m in refs if catalog[m].get("gds")])


def _scan_root(src: Path) -> Path:
    """Where a design's testbench may live: the repository it was cloned into
    (the nearest ancestor that is a real git checkout -- never a shared place
    such as /tmp that merely holds a `.git` entry), else its own folder."""
    base = src if src.is_dir() else src.parent
    return filters_mod().enclosing_checkout(base) or base


def source_metrics(src: Path, files: list, top: str, platform: str = "nangate45", *,
                   indexes: dict | None = None) -> dict:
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
                    and not F.driver_file(p, named=F.is_testbench_path(rel(p)), keep_top=top)] or paths
    root = _scan_root(src)
    if indexes is None:
        indexes = {}
    if root not in indexes:
        indexes[root] = F.TestbenchIndex(root)
    tb = indexes[root].for_top(top, design_files)
    graph = _hierarchy([p for p in design_files if p.is_file()])
    catalog = macro_catalog(platform)
    return dict(rtl_loc=F.bundle_rtl_loc(design_files),
                **_evidence(graph, top, F.bundle_macro_refs(design_files, catalog), catalog, tb))


def designs_in(root: Path, limit: int | None = 40, filters: dict | None = None,
               platform: str = "nangate45", *, compact: bool = False) -> list[dict]:
    """One row per (directory, top), best first; limit=None returns every row.
    Siblings never share verification evidence."""
    F = filters_mod()
    spec = filter_spec(filters)
    catalog = macro_catalog(platform)
    predictor = F.CellPredictor()
    paths = [p for p in project.find_hdl(root) if ".git" not in p.parts and not p.is_symlink()]
    drivers = {p for p in paths if F.driver_file(p, named=F.is_testbench_path(str(p.relative_to(root))))}
    index = F.TestbenchIndex(root)
    out, defined = [], set()
    seen_sources = set()
    headers = None
    # Index descendants once; large IP repositories contain thousands of directories.
    by_dir = {p.parent: [] for p in paths}
    for p in paths:
        for parent in p.parents:
            if parent in by_dir:
                by_dir[parent].append(p)
            if parent == root:
                break
    # A parent recursively contains the child's HDL. Prefer the smallest
    # source tree that actually supplies all definitions and required headers.
    for d, files in sorted(by_dir.items(), key=lambda pair: (-len(pair[0].parts), pair[0])):
        design_files = [p for p in files if p not in drivers]
        manifest = d / "design.json"
        if manifest.is_symlink():
            continue
        if manifest.is_file():
            try:
                listed = json.loads(manifest.read_text()).get("files")
                if listed:
                    if not isinstance(listed, list) or any(
                        not isinstance(f, str) or Path(f).is_absolute() or ".." in Path(f).parts
                        or not (d / f).is_file() or (d / f).resolve() != d.resolve() / f for f in listed
                    ):
                        continue
                    allowed = {d / f for f in listed}
                    design_files = [p for p in design_files if p in allowed]
            except (ValueError, AttributeError, TypeError, OSError):
                continue
        if not design_files:
            continue
        implementations, includes = {}, {}
        graph = _hierarchy(design_files, implementations=implementations if compact else None,
                           includes=includes if compact else None)
        defined.update(graph)
        used = set().union(*graph.values())
        macros = F.bundle_macro_refs(design_files, catalog)
        tops = [m for m in graph if m not in used and m not in catalog]
        if not tops:
            continue
        loc = F.bundle_rtl_loc(design_files)
        lines = sum(f.read_text(errors="replace").count("\n") for f in files)
        low, typical, high = predictor.band(loc)
        for top in tops:
            reachable = _reachable(graph, top)
            if compact:
                required = (reachable & graph.keys()) - catalog.keys()
                sources = frozenset(f for name in required for f in implementations[name])
                if any(not implementations[name] for name in required):
                    continue
                needed = {Path(h) for f in sources for h in includes.get(f, ())}
                if needed and headers is None:
                    headers = {}
                    for h in root.rglob("*"):
                        if ".git" not in h.parts and not h.is_symlink() and h.is_file():
                            headers.setdefault(h.name, []).append(h)
                if any(not any(p.is_relative_to(d) and p.parts[-len(h.parts):] == h.parts
                               for p in headers.get(h.name, ())) for h in needed):
                    continue
                # Distinct manifests can select different defines. Two sibling
                # directories can implement unrelated designs with the same name.
                signature = (top, sources, frozenset(reachable))
                if not manifest.is_file():
                    if signature in seen_sources:
                        continue
                    seen_sources.add(signature)
            metrics = _evidence(graph, top, macros, catalog, index.for_top(top, design_files))
            metrics["rtl_loc"] = loc
            verdict = F.static_verdict(spec, metrics) if spec.active else {"verdict": None, "reasons": []}
            out.append(dict(metrics, path=str(d), rel=str(d.relative_to(root)), files=len(files),
                            lines=lines, top_candidates=[top], self_contained=metrics["closure_complete"],
                            fpga_primitives=sorted(m for m in reachable - set(graph)
                                                   if _FPGA_RE.fullmatch(m)),
                            predicted_cells=typical, predicted_cells_range=[low, high],
                            predicted_cells_likely=list(predictor.likely(loc)),
                            filter=verdict["verdict"], filter_reasons=verdict["reasons"],
                            fit_rank=F.fit_rank(spec, metrics, predictor)))
    for row in out:
        row["selectable"] = selectable(row)
        # a name the repository defines in another folder is its own module, not a vendor's
        row["fpga_primitives"] = [m for m in row["fpga_primitives"] if m not in defined][:12]
    out.sort(key=lambda x: (not x["selectable"], x["filter"] == F.REJECT, not x["self_contained"],
                            x["fit_rank"], x["rtl_loc"] if spec.cells_active else x["lines"], x["rel"], x["top_candidates"][0]))
    return out[:limit]


def summarize(rows: list[dict], shown: int) -> dict:
    """Totals over EVERY design of a repository; the page lists only the first `shown`.

    Each design counts once: selectable, rejected by a filter, incomplete (a module
    definition is missing), or unverified. When none is selectable, `relax` names
    each filter that alone keeps designs out, with how many dropping it would free."""
    rejected = [d for d in rows if d["filter"] == "reject"]
    rest = [d for d in rows if d["filter"] != "reject" and not d["selectable"]]
    incomplete = [d for d in rest if not d["self_contained"]]
    by, relax = {}, []
    for d in rejected:
        for r in d["filter_reasons"]:
            if r["verdict"] == "reject":
                by[r["criterion"]] = by.get(r["criterion"], 0) + 1
    usable = sum(d["selectable"] for d in rows)
    if not usable:
        for c in sorted({r["criterion"] for d in rows for r in d["filter_reasons"]}):
            n = 0
            for d in rows:
                reasons = [r for r in d["filter_reasons"] if r["criterion"] != c]
                verdict = "reject" if any(r["verdict"] == "reject" for r in reasons) else None
                n += selectable(dict(d, filter=verdict, filter_reasons=reasons))
            if n:
                relax.append({"criterion": c, "designs": n})
        relax.sort(key=lambda r: -r["designs"])
    return dict(total=len(rows), shown=shown, selectable=usable, rejected=len(rejected), rejected_by=by,
                incomplete=len(incomplete), fpga_only=sum(bool(d["fpga_primitives"]) for d in incomplete),
                unverified=len(rest) - len(incomplete),
                complete=sum(d["self_contained"] for d in rows), relax=relax)


MAX_LISTED = 40


def fetch(url: str, filters: dict | None = None, platform: str = "nangate45", *,
          usable_only: bool = False, max_listed: int | None = MAX_LISTED) -> dict:
    """Inspect source. In usable-only mode publish a new checkout only after
    finding a selectable design. A different filter never evicts an old copy.
    A collection can request the full pool with max_listed=None. UI and tool
    responses stay bounded independently of the collection's attempt limit."""
    m = re.match(r"^https://(github\.com|gitlab\.com|gitee\.com)/([\w.-]+)/([\w.-]+?)(?:\.git)?/?$", url)
    if not m or m.group(2) in {".", ".."} or m.group(3) in {".", ".."}:
        raise ValueError("只支持 github.com / gitlab.com / gitee.com 的仓库地址")
    filter_spec(filters)                   # a bad filter is refused before anything is downloaded
    dest = r2g_home() / "rtl_sources" / ("%s__%s" % (m.group(2), m.group(3)))
    def inspect(root: Path) -> dict:
        _clone(url, root)
        rows = designs_in(root, limit=None, filters=filters, platform=platform, compact=usable_only)
        designs = ([d for d in rows if d["selectable"]] if usable_only else rows)[:max_listed]
        info = dict(_fetched(m, root, designs, filters), catalog=catalog_info(platform),
                    summary=summarize(rows, len(designs)))
        if root != dest:
            info["local_path"] = None
            if designs:
                root.rename(dest)
                info["local_path"] = str(dest)
                for d in designs:
                    d["path"] = str(dest / d["rel"])
        return info

    with _clone_lock(dest):
        if dest.parent.is_symlink() or dest.is_symlink():
            raise ValueError("下载目录是符号链接，已停止")
        if usable_only and not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".check-") as tmp:
                return inspect(Path(tmp) / dest.name)
        return inspect(dest)


CLONE_TIMEOUT_S = 600
_clone_locks: dict[str, threading.Lock] = {}
_clone_locks_guard = threading.Lock()


def _clone_lock(dest: Path) -> threading.Lock:
    with _clone_locks_guard:
        return _clone_locks.setdefault(str(dest), threading.Lock())


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        pass
    return True


def _clone(url: str, dest: Path) -> None:
    """Shallow-clone `url` into `dest`, or do nothing when it is already there.

    The clone lands in a sibling directory and is renamed into place only when it
    is complete and within the size limit: a second request for the same
    repository (or one that arrives after the first was abandoned mid-download)
    used to find a half-written checkout with a .git in it and list its designs
    -- "0 designs" for a repository that has several."""
    if dest.exists() and dest.parent == r2g_home() / "rtl_sources":
        from .rtl_downloads import identity
        known = identity(dest)
        if not known or known["url"] != url.rstrip("/").removesuffix(".git"):
            raise ValueError("下载目录与仓库地址不匹配，已保留现有文件")
        return
    if (dest / ".git").is_dir() and (dest / ".r2g_clone_complete").is_file():
        return
    if dest.exists():
        shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    final = dest
    # A public repository name can end in ".part-123-4". Do not sweep
    # similarly named neighbours of a managed checkout.
    if final.parent != r2g_home() / "rtl_sources":
        for stale in final.parent.glob(final.name + ".part-*"):
            owner = re.fullmatch(r"(\d+)-\d+", stale.name[len(final.name) + 6:])
            if owner and not _pid_alive(int(owner.group(1))) and not (stale / ".r2g_clone_complete").exists():
                shutil.rmtree(stale, ignore_errors=True)
    dest = Path(tempfile.mkdtemp(dir=final.parent, prefix=".clone-"))
    # a stalled connection fails in 30 s, not after git's own multi-minute timeout
    try:
        r = subprocess.run(["git", "-c", "http.lowSpeedLimit=1000", "-c", "http.lowSpeedTime=30",
                            "clone", "--depth", "1", "--single-branch", "--no-tags", url, str(dest)],
                           capture_output=True, text=True, timeout=CLONE_TIMEOUT_S, env=_net_env())
    except subprocess.TimeoutExpired:
        # a slow but steady download can outlast the limit; the half-written
        # directory (100 MB and more) used to stay behind for good
        shutil.rmtree(dest, ignore_errors=True)
        raise RuntimeError("克隆超时（%d 分钟内未完成），已清理" % (CLONE_TIMEOUT_S // 60))
    except BaseException:
        shutil.rmtree(dest, ignore_errors=True)
        raise
    if r.returncode != 0:
        shutil.rmtree(dest, ignore_errors=True)
        net = re.search(r"unable to access|Could not resolve|timed out|Connection|TLS|SSL", r.stderr or "")
        raise RuntimeError("克隆失败：%s%s" % (r.stderr[-400:].strip(),
                                           _NET_HINT if net and not proxy() else ""))
    marker = dest / ".r2g_clone_complete"
    if marker.exists() or marker.is_symlink():
        shutil.rmtree(dest, ignore_errors=True)
        raise ValueError("仓库包含保留的下载标记文件")
    size = sum(p.stat().st_size for p in dest.rglob("*") if not p.is_symlink() and p.is_file())
    if size > MAX_REPO_BYTES:
        shutil.rmtree(dest, ignore_errors=True)
        raise RuntimeError("仓库太大（%.0f MB > %d MB），已删除" % (size / 1e6, MAX_REPO_BYTES >> 20))
    marker.write_text(url + "\n")
    os.replace(dest, final)


def selectable(d: dict) -> bool:
    """A source with unresolved netlist counts can still be submitted."""
    return bool(d["self_contained"] and d["top_candidates"] and d["filter"] != "reject"
                and not any(r["criterion"] == "testbench" and r["verdict"] == "unknown"
                            or r["criterion"] == "macros" and r["verdict"] != "pass"
                            and d.get("macro_refs") is None
                            for r in d.get("filter_reasons", [])))


def _fetched(m, dest: Path, designs: list[dict], filters: dict | None) -> dict:
    spec = filter_spec(filters)
    return {"repo": "%s/%s" % (m.group(2), m.group(3)), "local_path": str(dest),
            "license": _license(dest), "designs": designs,
            "filters": spec.to_dict(drop_defaults=True),
            "matching": sum(1 for d in designs if selectable(d))}
