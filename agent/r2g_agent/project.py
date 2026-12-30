"""Turn a folder of RTL into an r2g/ORFS project the skills can run.

Layout produced (the one signoff-loop's scripts expect):

  <project>/rtl/*.v             copies of the user's sources
  <project>/constraints/config.mk
  <project>/constraints/constraint.sdc
  <project>/metadata.json

Two passes. `create()` writes a synthesis-only config (no die yet). After
synthesis `apply_sizing()` reads the cell count and area yosys reports and
writes the explicit die and the binned clock period -- a tiny design sized by
CORE_UTILIZATION alone gets a core too narrow for the power grid (PDN-0185).
"""
from __future__ import annotations

import json
import hashlib
import math
import os
import re
import shutil
from pathlib import Path

from . import frontend, platforms
from . import profile as flow_profile

HDL_SUFFIXES = (".v", ".sv", ".vh", ".svh")

# Candidate clock port names, tried in order before a name-pattern fallback.
# Same list and SDC as the corpus driver the knowledge base was built on.
CLOCK_PORTS = ("clk clock i_clk clk_i core_clk CLK CLOCK HCLK clock_i sys_clk "
               "clk_in clkin clk_sys aclk ACLK wb_clk_i clock_in pclk PCLK "
               "clock0 clk0 clkA clk_a ref_clk refclk mclk MCLK fclk sclk")

SDC_TEMPLATE = """current_design {top}
set cand [get_ports -quiet {{{ports}}}]
if {{[llength $cand] == 0}} {{
  foreach p [all_inputs] {{
    if {{[regexp -nocase {{(^|_)(clk|clock)([0-9_]*$|_)}} [get_name $p]]}} {{
      lappend cand $p
    }}
  }}
}}
set _per {period}
if {{[llength $cand] > 0}} {{
  create_clock -name core_clk -period $_per [lindex $cand 0]
}} else {{
  create_clock -name virtual_clk -period $_per
}}
# setup uncertainty a share of the period; hold a fixed margin (skew does not
# scale with the period). Defaults 5 % / 20 ps / 15 %: experiments/conformance_check.py FROZEN
set_clock_uncertainty -setup [expr {{$_per * {unc}}}] [get_clocks *]
set_clock_uncertainty -hold {hold} [get_clocks *]
# I/O delay as a share of the period so port paths are constrained too
set _io [expr {{$_per * {io}}}]
set _clks [get_clocks *]
set _in [all_inputs]
foreach _c $cand {{
  set _in [lsearch -all -inline -not -exact $_in $_c]
}}
if {{[llength $_in] > 0}} {{
  set_input_delay  $_io -clock [lindex $_clks 0] $_in
}}
if {{[llength [all_outputs]] > 0}} {{
  set_output_delay $_io -clock [lindex $_clks 0] [all_outputs]
}}
"""

_MODULE_RE = re.compile(r"\bmodule\s+(?:(?:automatic|static)\s+)?([A-Za-z_][\w$]*)")
_INST_RE = re.compile(r"^\s*([A-Za-z_][\w$]*)\s+(?:#\s*\(.*?\)\s*)?([A-Za-z_][\w$]*)\s*(?:\[[^;\]]+\]\s*)?\(", re.M | re.S)
_KEYWORDS = {"module", "input", "output", "inout", "wire", "reg", "logic", "assign", "always",
             # A SystemVerilog process followed by "case (" or "if (" resembles an instance.
             "always_comb", "always_latch", "always_ff",
             "if", "else", "case", "for", "function", "task", "begin", "end", "initial",
             "generate", "localparam", "parameter", "integer", "genvar", "return"}


def _strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"//[^\n]*", "", text)


def find_hdl(src: Path) -> list[Path]:
    if src.is_file():
        return [src]
    return sorted(p for p in src.rglob("*") if p.suffix.lower() in HDL_SUFFIXES and p.is_file())


def find_includes(src: Path, files: list[Path], listed: list[Path]) -> list[Path]:
    """Upload files the sources need that `find_hdl` does not pick up by suffix.

    An `include target can carry any suffix (`HardFloat_localFuncs.vi`,
    `.inc`, `.h`); staging only HDL suffixes dropped it from the project and
    synthesis stopped on "Can't open include file". Returns every manifest-listed
    file plus every file an `include names, resolved by path suffix as
    `frontend.included_headers` matches them, transitively. These are copied as
    auxiliary files only: `fix_sources` still compiles HDL suffixes alone."""
    if src.is_file():
        return []
    pool = [p for p in src.rglob("*") if p.is_file() and ".git" not in p.relative_to(src).parts]
    have = set(files)
    extra = [p for p in listed if p not in have]
    have.update(extra)
    todo = list(have)
    while todo:
        f = todo.pop()
        text = _strip_comments(f.read_text(errors="replace"))
        for name in frontend._INCLUDE_RE.findall(text):
            parts = Path(name).parts
            if any(h.parts[-len(parts):] == parts for h in have):
                continue
            hits = [p for p in pool if p.parts[-len(parts):] == parts]
            if len(hits) == 1:
                extra.append(hits[0])
                have.add(hits[0])
                todo.append(hits[0])
    return sorted(set(extra))


def _flow_path(relative: Path) -> Path:
    """ORFS make lists cannot represent whitespace; keep source bytes intact."""
    def component(part):
        if not re.search(r'\s', part):
            return part
        safe = Path(re.sub(r'\s+', '_', part))
        # Preserve the HDL suffix: discovery and synthesis use it to decide
        # whether this is a compilable source rather than an auxiliary file.
        return safe.stem + '_' + hashlib.sha256(part.encode()).hexdigest()[:8] + safe.suffix
    return Path(*(component(part) for part in relative.parts))


def _strip_param_overrides(text: str) -> str:
    """Remove every `#( ... )` group, parentheses balanced.

    A non-greedy regex stops at the first `)`, so `sub #(.A(A), .B(B)) u0 (`
    did not read as an instantiation and `sub` looked like a top module -- the
    wrong top was then synthesised on its own and passed sign-off."""
    out, i, n = [], 0, len(text)
    while i < n:
        if text[i] == "#":
            j = i + 1
            while j < n and text[j].isspace():
                j += 1
            if j < n and text[j] == "(":
                depth, k = 0, j
                while k < n:
                    if text[k] == "(":
                        depth += 1
                    elif text[k] == ")":
                        depth -= 1
                        if depth == 0:
                            break
                    k += 1
                out.append(" ")
                i = k + 1
                continue
        out.append(text[i])
        i += 1
    return "".join(out)


def module_candidates(files: list[Path], *, skip_drivers: bool = False) -> tuple[list[str], list[str]]:
    """(uninstantiated modules, every defined module), in source order."""
    from . import rtl_search
    defined, used = [], set()
    for f in files:
        if skip_drivers and rtl_search.filters_mod().driver_file(f):
            continue
        if f.suffix.lower() in (".vh", ".svh"):
            continue
        t = _strip_param_overrides(_strip_comments(f.read_text(errors="replace")))
        defined += _MODULE_RE.findall(t)
        for body in re.split(r"\bmodule\b", t)[1:]:
            for typ, _inst in _INST_RE.findall(body.split("endmodule")[0].replace(";", ";\n")):
                if typ not in _KEYWORDS:
                    used.add(typ)
    defined = list(dict.fromkeys(defined))
    return [m for m in defined if m not in used], defined


def probe_hdl(src: Path, max_entries: int = 200_000) -> int:
    """Number of HDL files under `src`, walking at most `max_entries` entries.

    Raises ValueError for a folder too large to be one design or one batch
    (a mistyped "/" would otherwise make the server walk the whole disk)."""
    src = Path(src)
    if src.is_file():
        return 1 if src.suffix.lower() in HDL_SUFFIXES else 0
    seen = found = 0
    for root, dirs, names in os.walk(src):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        seen += len(dirs) + len(names)
        if seen > max_entries:
            raise ValueError("目录下文件太多（超过 %d 个），请指向更具体的目录：%s" % (max_entries, src))
        found += sum(1 for n in names if Path(n).suffix.lower() in HDL_SUFFIXES)
    return found


def infer_top(files: list[Path], hint: str | None = None) -> tuple[str, str]:
    """(top, how). The module no other module instantiates.

    If several are uninstantiated (e.g. an unused helper module in a library
    file) and exactly one is named like `hint` (the folder), take it and say
    so. Otherwise ambiguity is an error, never a guess."""
    tops, defined = module_candidates(files, skip_drivers=True)
    if not defined:
        raise ValueError("no module definition found in the HDL files")
    if len(tops) == 1:
        return tops[0], "自动识别（唯一未被例化的模块）"
    if hint:
        named = [m for m in tops if m.lower() == hint.lower()]
        if len(named) == 1:
            return named[0], "按文件夹名在候选 %s 中选定" % ", ".join(tops)
    raise ValueError("cannot infer the top module (candidates: %s); give it explicitly"
                     % (", ".join(tops) or "none"))


def create(src: Path, project: Path, platform: str, top: str | None = None,
           name: str | None = None, params: dict | None = None) -> dict:
    """Copy the RTL in and write the synthesis-stage config. Returns metadata."""
    platforms.get(platform)
    prof, changed = flow_profile.merge(platform, params)     # refuse bad values before copying anything
    files = find_hdl(src)
    if not files:
        raise ValueError("no Verilog/SystemVerilog files under %s" % src)
    meta_file = src / "design.json" if src.is_dir() else None
    manifest = json.loads(meta_file.read_text()) if meta_file and meta_file.is_file() else {}
    how = "用户指定" if top else ""
    if top is None and manifest.get("top"):
        top, how = manifest["top"], "design.json 指定"
    # design.json "files": the exact sources to compile (paths relative to the
    # folder), as a corpus file list states them; everything else in the folder
    # is only there to be `include`d or $readmem'd. Without it every HDL file is
    # a source candidate.
    listed = [src / f for f in manifest.get("files") or []]
    missing_listed = [str(f) for f in listed if not f.is_file()]
    if missing_listed:
        raise ValueError("design.json 列出的源文件不存在：%s" % ", ".join(missing_listed[:5]))
    if not top:
        top, how = infer_top(listed or files, hint=(src.name if src.is_dir() else src.stem))
    rtl = project / "rtl"
    if project.exists():
        shutil.rmtree(project)
    (project / "constraints").mkdir(parents=True)
    rtl.mkdir()
    copied = []
    original_paths = {}
    path_map = {}
    base = src if src.is_dir() else src.parent
    for f in files + find_includes(src, files, listed):
        relative = f.relative_to(base)
        dst = rtl / _flow_path(relative)
        if dst in original_paths and original_paths[dst] != f:
            raise ValueError('source staging path collision')
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, dst)
        if _flow_path(relative) != relative:
            # Preserve literal include paths as auxiliary copies as well.
            original_copy = rtl / relative
            original_copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, original_copy)
            path_map[str(relative)] = str(_flow_path(relative))
        copied.append(dst)
        original_paths[dst] = f
    if listed:
        # Files were staged in discovery order. Restore the manifest order
        # before filtering, keeping auxiliary includes available for lookup.
        order = {}
        for f in listed:
            order.setdefault(rtl / _flow_path(f.relative_to(base)), len(order))
        staged = sorted(copied, key=lambda p: order.get(p, len(order)))
        sources, fixes, missing = frontend.fix_sources(
            staged, base, rtl, only=set(order), original_paths=original_paths)
        for f in listed:
            if f.suffix.lower() not in (".v", ".sv", ".vh", ".svh"):
                fixes.append({"recipe": "header_not_source", "file": str(f.relative_to(base)),
                              "detail": "清单把 %s 文件列成了源文件，它不是可单独编译的 Verilog，不编译" % f.suffix})
    else:
        # A collocated simulation driver must remain available to acquisition
        # without becoming a synthesis input. Explicit manifests win.
        from . import rtl_search
        rules = rtl_search.filters_mod()
        # An auto-detected driver cannot impose manifest ordering or turn
        # a design unit it includes for simulation into a synthesis header.
        synthesis = [p for p in copied if p.suffix.lower() not in (".v", ".sv")
                     or not rules.driver_file(original_paths[p], keep_top=top)]
        sources, fixes, missing = frontend.fix_sources(
            synthesis, base, rtl, original_paths=original_paths)
    if not sources:
        raise ValueError("no compilable Verilog/SystemVerilog source under %s" % src)
    inc_dirs = sorted({str(p.parent) for p in copied} | ({str(rtl)} if path_map else set()) |
                      {str(rtl / _flow_path(Path(d))) for d in manifest.get("include_dirs") or []
                       if (rtl / _flow_path(Path(d))).is_dir()})
    macros = bind_macros(sources, platform)
    if macros:
        # the bundle's own simulation models of those macros must not reach
        # synthesis: Yosys would elaborate the model instead of the hard macro
        from . import rtl_search
        sources, cut = rtl_search.filters_mod().without_macro_models(
            sources, rtl_search.macro_catalog(platform), list(macros))
        if platform == "gf180":
            from .macro_power37 import normalize
            fixes.extend(normalize(rtl, sources, macros, top=top))
        for c in cut:
            fixes.append({"recipe": "macro_model_not_synthesized", "file": Path(c["file"]).name,
                          "detail": "硬宏 %s 的仿真模型不参与综合，改用硬宏本身" % "、".join(c["macros"])})
    meta = {
        "design_name": name or top,
        "top": top,
        "top_source": how,
        "platform": platform,
        "source": str(src),
        "source_path_map": path_map,
        "files": [str(p) for p in sources],
        "filter_files": [str(p) for p in (listed or files)],
        "include_dirs": inc_dirs,
        "defines": manifest.get("defines") or [],
        "frontend_fixes": fixes,
        "missing_data_files": missing,
        "macros": macros,
        "synth_hooks": [],
        "flow_profile": prof,
        "profile_changed": changed,
        "status": "created",
    }
    _write_config(project, meta, sizing=None)
    (project / "metadata.json").write_text(json.dumps(meta, indent=2))
    return meta


def bind_macros(sources, platform: str) -> dict:
    """Hard macros of this platform the design instantiates, with what the flow
    needs to place and sign them off: {master: {lef, lib, gds?, width, height}}.

    The rule for "instantiates a macro" is rtl-acquire's (acquire_filters.
    bundle_macro_refs), so the acquisition filters, the corpus synthesis and this
    flow agree on which designs contain macros."""
    from . import rtl_search
    catalog = rtl_search.macro_catalog(platform)
    if not catalog:
        return {}
    F = rtl_search.filters_mod()
    out = {}
    for name in F.bundle_macro_refs([Path(p) for p in sources], catalog):
        info = F.lef_macro_info(catalog[name]["lef"], name) or {}
        out[name] = {**catalog[name], "width": info.get("width", 0.0), "height": info.get("height", 0.0)}
    return out


def macro_halo(platform: str) -> tuple[float, float]:
    """MACRO_PLACE_HALO of the platform config (um, x y): the keep-out the macro
    placer leaves around every macro, which the die has to have room for."""
    from .housekeeping import orfs_flow_dir
    flow = orfs_flow_dir()
    try:
        text = (flow / "platforms" / platform / "config.mk").read_text(errors="replace")
        m = re.search(r"^\s*export\s+MACRO_PLACE_HALO\s*\??=\s*([\d.]+)\s+([\d.]+)", text, re.M)
        if m:
            return float(m.group(1)), float(m.group(2))
    except (OSError, AttributeError):
        pass
    return 10.0, 10.0


def _asap7_macro_grid(project: Path, meta: dict, masters: dict) -> Path:
    """Only use the ORFS M4→M5 bridge for surviving abstract M4 RAMs."""
    roots = set()
    for name in masters:
        model = meta["macros"][name]
        if model.get("gds") or not re.fullmatch(r"(?:fakeram7?|fakeregfile)_\d+x\d+", name):
            raise ValueError("Unknown ASAP7 macro grid: " + name)
        lef = Path(model["lef"])
        text = lef.read_text()
        for port, use in (("VDD", "POWER"), ("VSS", "GROUND")):
            pin = re.search(r"(?ms)^\s*PIN\s+" + port + r"\s*$(.*?)^\s*END\s+" + port + r"\s*$", text)
            if (not pin or not re.search(r"\bUSE\s+" + use + r"\s*;", pin[1]) or
                    set(re.findall(r"\bLAYER\s+(\w+)", pin[1])) != {"M4"}):
                raise ValueError("Unsupported ASAP7 supply pin: " + name + "/" + port)
        roots.add(lef.parent.parent)
    if len(roots) != 1:
        raise ValueError("Inconsistent ASAP7 macro platforms")
    source = roots.pop() / "openRoad/pdn/grid_strategy-M1-M2-M5-M6.tcl"
    raw = source.read_bytes()
    if not re.search(rb"add_pdn_connect[^\n]*-layers\s+\{M4\s+M5\}", raw):
        raise ValueError("ASAP7 macro grid lacks M4/M5 connections")
    path = project / "constraints/asap7_macro_pdn.tcl"
    path.write_bytes(raw)
    meta["macro_pdn"] = {"recipe": "asap7_ram_m4_m5", "source": str(source),
                         "sha256": hashlib.sha256(raw).hexdigest()}
    return path


def _write_config(project: Path, meta: dict, sizing: dict | None) -> None:
    p = platforms.get(meta["platform"])
    lines = [
        "export DESIGN_NAME = %s" % meta["top"],
        "export PLATFORM    = %s" % meta["platform"],
        "export VERILOG_FILES = %s" % " ".join(meta["files"]),
        "export VERILOG_INCLUDE_DIRS = %s" % " ".join(meta["include_dirs"]),
        "export SDC_FILE = %s" % (project / "constraints" / "constraint.sdc"),
        "export ABC_AREA = 1",
        "export SYNTH_MEMORY_MAX_BITS = 131072",
    ]
    if meta["platform"] == "gf180":
        # These are apparatus corrections, identical for every design and rerun.
        # Copy into the project so exported jobs remain reproducible.
        from .paths import signoff_scripts
        apparatus = signoff_scripts() / "flow/platforms/gf180"
        provenance = json.loads((apparatus / "provenance.json").read_text())
        for knob, filename in (("PDN_TCL", "pdn.tcl"), ("TAPCELL_TCL", "tapcell.tcl")):
            raw = (apparatus / filename).read_bytes()
            if hashlib.sha256(raw).hexdigest() != provenance["files"][filename]["sha256"]:
                raise ValueError("GF180 apparatus hash mismatch: " + filename)
            if knob == "PDN_TCL" and meta.get("macros"):
                if not all(re.fullmatch(r"gf180mcu_fd_ip_sram__sram(?:64|128|256|512)x8m8wm1", m)
                           and model.get("gds") for m, model in meta["macros"].items()):
                    raise ValueError("Unknown GF180 macro power grid")
                # The base grid handles standard cells. The fixed GF180 SRAM
                # supplies are on Metal3 and must reach the common Metal4 mesh.
                raw += b"""
foreach r2g_inst [[ord::get_db_block] getInsts] {
  if {[$r2g_inst isBlock]} {
    define_pdn_grid -name r2g_sram -voltage_domains {CORE} -macro -default -grid_over_boundary
    add_pdn_connect -grid r2g_sram -layers {Metal3 Metal4}
    break
  }
}
"""
                meta["macro_pdn"] = {"recipe": "gf180_sram_m3_m4", "sha256": hashlib.sha256(raw).hexdigest()}
            dest = project / "constraints" / ("gf180_" + filename)
            dest.write_bytes(raw)
            lines.append("export %s = %s" % (knob, dest))
        meta["platform_apparatus"] = provenance
    prof = meta.get("flow_profile") or flow_profile.defaults(meta["platform"])
    macros = meta.get("macros") or {}
    if macros:
        # ORFS black-boxes every ADDITIONAL_LIBS cell at synthesis, places the
        # macros (rtl_macro_placer) and gives them the platform's macro PDN grid.
        uniq = lambda key: " ".join(dict.fromkeys(m[key] for m in macros.values() if m.get(key)))
        lines += ["export ADDITIONAL_LEFS = %s" % uniq("lef"), "export ADDITIONAL_LIBS = %s" % uniq("lib")]
        if uniq("gds"):
            lines.append("export ADDITIONAL_GDS = %s" % uniq("gds"))
        abstract = [n for n, m in macros.items() if not m.get("gds")]
        if abstract:
            # an abstract macro (LEF + liberty, no layout) is an empty cell in the final GDS
            lines.append("export GDS_ALLOW_EMPTY = %s" % "|".join(re.escape(n) for n in abstract))
            if meta["platform"] == "asap7" and sizing and sizing.get("macros"):
                grid = _asap7_macro_grid(project, meta, sizing["macros"]["masters"])
                lines.append(f"export PDN_TCL = {grid}")
    if meta.get("defines"):
        lines.append("export VERILOG_DEFINES = %s" % " ".join("-D" + d for d in meta["defines"]))
    # not set by the frozen baseline the defaults come from; only on request
    if prof.get("place_density_lb_addon"):
        lines.append("export PLACE_DENSITY_LB_ADDON = %g" % prof["place_density_lb_addon"])
    if meta.get("synth_hooks"):
        lines.append("export SYNTH_CANONICALIZE_TCL = %s"
                     % frontend.write_synth_hook(project, meta["synth_hooks"]))
    if sizing:
        d, i = sizing["die_side_um"], sizing["core_inset_um"]
        lines += ["export DIE_AREA  = 0 0 %g %g" % (d, d),
                  "export CORE_AREA = %g %g %g %g" % (i, i, d - i, d - i)]
        period = sizing["period_ns"]
    else:
        # the sizing synthesis: its only job is to measure cells and area, at the
        # period the tiers were binned on; the die below is not used
        lines.append("export CORE_UTILIZATION = %d" % round(prof["utilization"] * 100))
        period = prof.get("period_ns") or p.sizing_period_ns
    (project / "constraints" / "config.mk").write_text("\n".join(lines) + "\n")
    # The SDC is written in the liberty's time unit (ASAP7: ps); every stored number stays true ns.
    # Unscaled platforms get the exact text they always got.
    hold = prof["hold_uncertainty_ns"]
    if p.time_scale != 1.0:
        period, hold = "%g" % (float(period) * p.time_scale), hold * p.time_scale
    (project / "constraints" / "constraint.sdc").write_text(
        SDC_TEMPLATE.format(top=meta["top"], ports=CLOCK_PORTS, period=period,
                            unc="%g" % (prof["setup_uncertainty_pct"] / 100.0),
                            hold="%g" % hold, io="%g" % (prof["io_pct"] / 100.0)))


_NUM = r"[\d.]+(?:[eE][+-]?\d+)?"
# yosys prints large areas in scientific notation ("3359 6.25E+03 3359 6.25E+03 cells")
_STAT_RE = re.compile(r"^\s*(\d+)\s+(%s|-)\s+\d+\s+(?:%s|-)\s+cells\s*$" % (_NUM, _NUM), re.M)


def synth_size(synth_stat: Path, top: str) -> tuple[int, float]:
    """(cells, area um2) of the TOP module from yosys' synth_stat.txt.

    A hierarchical report has one section per module and the first is a
    submodule; sizing from it gave dies 1/1.5-1/1.9 of the real area in the
    campaign. Read the top's own section when there are several."""
    t = synth_stat.read_text(errors="replace")
    start = 0
    if t.count("=== ") >= 2:
        i = t.find("=== %s ===" % top)
        start = i if i >= 0 else 0
    m = _STAT_RE.search(t, start)
    # the exact area is on the "Chip area for module" line; the table rounds it
    exact = re.search(r"Chip area for (?:top )?module '\\?%s':\s*(%s)" % (re.escape(top), _NUM), t)
    if m and exact:
        return int(m.group(1)), float(exact.group(1))
    if m and m.group(2) != "-":
        return int(m.group(1)), float(m.group(2))
    if not m:
        m2 = re.search(r"Chip area for (?:top )?module '\\?%s':\s*([\d.]+)" % re.escape(top), t)
        cells = re.search(r"Number of cells:\s*(\d+)", t[start:])
        if not (m2 and cells):
            raise ValueError("cannot read cells/area from %s" % synth_stat)
        return int(cells.group(1)), float(m2.group(1))
    return int(m.group(1)), float(m.group(2))


_PORT_RE = re.compile(r"^\s*(input|output|inout)\s+(?:wire\s+|reg\s+)?(?:\[(\d+):(\d+)\]\s*)?([^;]+);", re.M)


def count_io_bits(netlist: Path, top: str) -> int:
    """IO pin count of the top module in the synthesized netlist (bits, not ports)."""
    t = netlist.read_text(errors="replace")
    m = re.search(r"\bmodule\s+\\?%s\b" % re.escape(top), t)
    if not m:
        raise ValueError("top %s not in %s" % (top, netlist))
    body = t[m.start():t.find("endmodule", m.start())]
    n = 0
    for _dir, hi, lo, names in _PORT_RE.findall(body):
        width = abs(int(hi) - int(lo)) + 1 if hi else 1
        n += width * len([x for x in names.split(",") if x.strip()])
    return n


_PPL_RE = re.compile(r"\[ERROR PPL-0024\] Number of IO pins \((\d+)\) exceeds maximum number of available "
                     r"positions \((\d+)\)\. Increase the die perimeter from ([0-9.]+)\s*um")


def ppl_corrected_die(project: Path, log_text: str) -> dict | None:
    """The die a PPL-0024 refusal asks for, from the design's OWN numbers.

    place_pins reports the pins, the positions the current perimeter offers and
    that perimeter. Positions scale with the perimeter, so the side that fits is
    perimeter * pins / positions / 4, plus 1 % -- the per-design correction
    experiments/make_spec_table.py applies (the derived 1.80 positions/um is
    slightly optimistic on small dies). Only the die grows; the rest of the spec
    is untouched. None when there is no such refusal or nothing to grow."""
    m = None
    for m in _PPL_RE.finditer(log_text):
        pass
    if not m:
        return None
    pins, avail, perim = int(m.group(1)), int(m.group(2)), float(m.group(3))
    meta = json.loads((project / "metadata.json").read_text())
    sz = dict(meta["sizing"])
    need = math.ceil(perim * pins / avail * 1.01 / 4.0)
    if need <= sz["die_side_um"]:
        return None
    old = sz["die_side_um"]
    sz.update(die_side_um=need, core_side_um=need - 2 * sz["core_inset_um"], binding="pins_ppl",
              ppl={"pins": pins, "positions": avail, "perimeter_um": perim, "die_before_um": old})
    _write_config(project, meta, sz)
    meta["sizing"] = sz
    (project / "metadata.json").write_text(json.dumps(meta, indent=2))
    return sz


def add_synth_hooks(project: Path, recipe_ids: list[str]) -> dict:
    """Record synthesis-failure recipes and rewrite the synthesis config with them."""
    meta = json.loads((project / "metadata.json").read_text())
    meta["synth_hooks"] = list(dict.fromkeys(meta.get("synth_hooks", []) + recipe_ids))
    _write_config(project, meta, sizing=None)
    (project / "metadata.json").write_text(json.dumps(meta, indent=2))
    return meta


def activate_slang(project: Path, attempt: dict) -> dict:
    """Switch only after a successful translator exit (checked by the pipeline).

    Preserve original source configuration and hashes for inspection. Sizing
    rewrites config from this metadata, so it cannot revert the repaired input.
    """
    output = Path(attempt["output"])
    if not output.is_file() or not output.stat().st_size:
        raise ValueError("Slang 没有生成非空 Verilog 文件")
    meta = json.loads((project / "metadata.json").read_text())
    if meta.get("sv_frontend"):
        raise ValueError("Slang frontend already activated")
    meta["sv_frontend"] = {
        **attempt,
        "original_files": meta["files"],
        "original_include_dirs": meta["include_dirs"],
        "original_defines": meta.get("defines", []),
        "output_sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
    }
    meta["files"], meta["include_dirs"], meta["defines"] = [str(output)], [], []
    _write_config(project, meta, sizing=None)
    (project / "metadata.json").write_text(json.dumps(meta, indent=2))
    return meta


def macro_demand(meta: dict, netlist: Path) -> dict | None:
    """What the hard macros of the synthesized netlist ask of the die: how many
    instances of which master, their own area (which yosys' chip area already
    contains) and their footprint including the placement halo."""
    macros = meta.get("macros") or {}
    if not macros:
        return None
    from . import rtl_search
    try:
        census = rtl_search.filters_mod().netlist_census(netlist, meta["top"], set(macros))
    except (OSError, ValueError):
        return None
    counts = {n: c for n, c in (census.get("macros") or {}).items() if c}
    if not counts:
        return None
    hx, hy = macro_halo(meta["platform"])
    own = sum(c * macros[n]["width"] * macros[n]["height"] for n, c in counts.items())
    halo = sum(c * (macros[n]["width"] + 2 * hx) * (macros[n]["height"] + 2 * hy) for n, c in counts.items())
    return {"count": sum(counts.values()), "masters": counts, "area_um2": round(own, 3),
            "halo_area_um2": round(halo, 3), "halo_um": [hx, hy],
            "max_side_um": round(max(max(macros[n]["width"] + 2 * hx, macros[n]["height"] + 2 * hy)
                                     for n in counts), 3)}


def apply_sizing(project: Path, synth_stat: Path, netlist: Path) -> dict:
    meta = json.loads((project / "metadata.json").read_text())
    prof = meta.get("flow_profile") or flow_profile.defaults(meta["platform"])
    p = flow_profile.platform_view(meta["platform"], prof)
    cells, area = synth_size(synth_stat, meta["top"])
    pins = count_io_bits(netlist, meta["top"])
    macro = macro_demand(meta, netlist)
    if prof.get("die_side_um"):
        die = float(prof["die_side_um"])
        sizing = {"core_side_um": die - 2 * p.core_inset_um, "die_side_um": die,
                  "core_inset_um": p.core_inset_um, "binding": "fixed",
                  # what the rules would have chosen, so a too-small fixed die is visible
                  "rule_die_side_um": platforms.die_for(p, area, pins, macro)["die_side_um"]}
    else:
        sizing = platforms.die_for(p, area, pins, macro)
    if macro:
        sizing["macros"] = macro
    sizing.update(cells=cells, area_um2=area, pins=pins, period_ns=flow_profile.period(prof, cells),
                  period_source="fixed" if prof.get("period_ns") else "tiers")
    _write_config(project, meta, sizing)
    meta["sizing"] = sizing
    meta["status"] = "sized"
    (project / "metadata.json").write_text(json.dumps(meta, indent=2))
    return sizing
