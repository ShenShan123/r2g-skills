"""Optional acquisition filters, applied at the CHEAPEST stage that can decide them.

A filter is only worth having if it stops work early. The four criteria below
cost very different amounts to measure, so each is checked as soon as its value
is known and never later:

  stage            cost per item       what is known there
  ---------------  ------------------  ------------------------------------------
  0 query          0 (rides the search) repository size on disk
  1 file listing   1 API call, no clone HDL bytes per directory, testbench files
  2 source         a clone, no synthesis exact RTL lines, testbench that drives the
                                        top, platform macros the RTL instantiates
  3 netlist        one synthesis        exact cell count, exact hard-macro count

Criteria (all optional; an empty FilterSpec changes nothing):
  rtl_loc    non-empty, comment-stripped RTL lines of the design's file bundle
  cells      instances in the synthesized netlist (hard macros included)
  macros     hard-macro INSTANCES in the synthesized netlist, i.e. instances of
             platform macro masters (fakeram45_*, sky130_sram_*, ...)
  testbench  whether the repository holds a testbench that drives this design

Every check returns one of three verdicts. `unknown` is NOT a pass: a value
that could not be measured is reported as unknown, and the caller decides what
to do with it (the search keeps such a repository, the corpus index refuses to
accept such a design). A `reject` always names the criterion and the numbers.

Decisions taken BEFORE the value is exact are of two kinds and are labelled:
  sound      cannot be wrong given how the flow works (e.g. a bundle that
             instantiates no undefined module has exactly 0 hard macros)
  predicted  very likely but not certain (e.g. cells predicted from RTL lines);
             `--filter-verify-predicted` runs these instead of skipping them

This module is stdlib-only and self-contained on purpose: the agent loads it by
file path (r2g_agent.rtl_search), so it must not import its siblings.
"""
from __future__ import annotations

import math
import os
import re
from functools import lru_cache
from dataclasses import dataclass, asdict
from pathlib import Path

PASS, REJECT, UNKNOWN = "pass", "reject", "unknown"
MACRO_MODES = ("any", "none", "required")
TB_MODES = ("any", "required", "absent")
HDL_SUFFIXES = (".v", ".sv", ".vhd", ".vhdl")

# ---------------------------------------------------------------- the spec


def _opt_int(value, name: str) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a whole number")
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a whole number, got {value!r}") from None
    if isinstance(value, float) and value != n:
        raise ValueError(f"{name} must be a whole number, got {value!r}")
    if n < 0:
        raise ValueError(f"{name} must not be negative, got {n}")
    return n


@dataclass(frozen=True)
class FilterSpec:
    min_rtl_loc: int | None = None
    max_rtl_loc: int | None = None
    min_cells: int | None = None
    max_cells: int | None = None
    macros: str = "any"
    min_macros: int | None = None
    max_macros: int | None = None
    min_macro_types: int | None = None
    macro_layout: str = "any"
    testbench: str = "any"

    # -- construction -----------------------------------------------------
    @classmethod
    def from_dict(cls, data: dict | None) -> "FilterSpec":
        """Build from a JSON object / policy block. Unknown keys are an error:
        a misspelt filter that silently filters nothing is worse than a refusal."""
        data = dict(data or {})
        known = set(cls.__dataclass_fields__)
        extra = sorted(set(data) - known)
        if extra:
            raise ValueError("unknown filter field(s): %s (known: %s)"
                             % (", ".join(extra), ", ".join(sorted(known))))
        ints = {k: _opt_int(data.get(k), k) for k in known if k not in ("macros", "testbench", "macro_layout")}
        macros = (data.get("macros") or "any")
        testbench = (data.get("testbench") or "any")
        if macros not in MACRO_MODES:
            raise ValueError("macros must be one of %s" % ", ".join(MACRO_MODES))
        if testbench not in TB_MODES:
            raise ValueError("testbench must be one of %s" % ", ".join(TB_MODES))
        layout = data.get("macro_layout", "any")
        if layout not in ("any", "gds"):
            raise ValueError("macro_layout must be any or gds")
        if ints["min_macro_types"] == 0:
            raise ValueError("min_macro_types must be positive")
        if ints["min_macro_types"] or layout == "gds":
            if macros == "none":
                raise ValueError("macro requirements contradict macros=none")
            if ints["max_macros"] is not None and (ints["min_macro_types"] or 1) > ints["max_macros"]:
                raise ValueError("macro types exceed instance limit")
            macros = "required"
        # a count range implies the mode; a mode implies its count bound
        if macros == "any":
            if ints["max_macros"] == 0:
                macros = "none"
            elif (ints["min_macros"] or 0) >= 1:
                macros = "required"
        if macros == "none":
            if (ints["min_macros"] or 0) >= 1:
                raise ValueError("macros=none contradicts min_macros=%d" % ints["min_macros"])
            ints["min_macros"], ints["max_macros"] = None, 0
        elif macros == "required":
            if ints["max_macros"] == 0:
                raise ValueError("macros=required contradicts max_macros=0")
            ints["min_macros"] = max(1, ints["min_macros"] or 1)
        for lo, hi in (("min_rtl_loc", "max_rtl_loc"), ("min_cells", "max_cells"),
                       ("min_macros", "max_macros")):
            if ints[lo] is not None and ints[hi] is not None and ints[lo] > ints[hi]:
                raise ValueError("%s=%d is larger than %s=%d" % (lo, ints[lo], hi, ints[hi]))
        return cls(macros=macros, testbench=testbench, macro_layout=layout, **ints)

    @classmethod
    def from_args(cls, args) -> "FilterSpec":
        return cls.from_dict({
            "min_rtl_loc": getattr(args, "min_rtl_loc", None),
            "max_rtl_loc": getattr(args, "max_rtl_loc", None),
            "min_cells": getattr(args, "min_cells", None),
            "max_cells": getattr(args, "max_cells", None),
            "macros": getattr(args, "macros", None) or "any",
            "min_macros": getattr(args, "min_macros", None),
            "max_macros": getattr(args, "max_macros", None),
            "min_macro_types": getattr(args, "min_macro_types", None),
            "macro_layout": getattr(args, "macro_layout", None) or "any",
            "testbench": getattr(args, "testbench", None) or "any",
        })

    # -- views --------------------------------------------------------------
    def to_dict(self, *, drop_defaults: bool = False) -> dict:
        d = asdict(self)
        if drop_defaults:
            d = {k: v for k, v in d.items() if v not in (None, "any")}
        return d

    def to_cli(self) -> list[str]:
        """The same spec as command-line flags (for passing to a child script)."""
        out: list[str] = []
        for key in ("min_rtl_loc", "max_rtl_loc", "min_cells", "max_cells"):
            if getattr(self, key) is not None:
                out += ["--" + key.replace("_", "-"), str(getattr(self, key))]
        if self.macros != "any":
            out += ["--macros", self.macros]
        if self.macros == "required" and (self.min_macros or 1) > 1:
            out += ["--min-macros", str(self.min_macros)]
        if self.macros != "none" and self.max_macros is not None:
            out += ["--max-macros", str(self.max_macros)]
        if self.min_macro_types:
            out += ["--min-macro-types", str(self.min_macro_types)]
        if self.macro_layout != "any":
            out += ["--macro-layout", self.macro_layout]
        if self.testbench != "any":
            out += ["--testbench", self.testbench]
        return out

    @property
    def loc_active(self) -> bool:
        return self.min_rtl_loc is not None or self.max_rtl_loc is not None

    @property
    def cells_active(self) -> bool:
        return self.min_cells is not None or self.max_cells is not None

    @property
    def macros_active(self) -> bool:
        return self.macros != "any" or self.min_macros is not None or self.max_macros is not None

    @property
    def testbench_active(self) -> bool:
        return self.testbench != "any"

    @property
    def active(self) -> bool:
        return self.loc_active or self.cells_active or self.macros_active or self.testbench_active

    def describe(self) -> str:
        parts = []
        if self.loc_active:
            parts.append("rtl_loc %s" % _range_text(self.min_rtl_loc, self.max_rtl_loc))
        if self.cells_active:
            parts.append("cells %s" % _range_text(self.min_cells, self.max_cells))
        if self.macros == "none":
            parts.append("no hard macros")
        elif self.macros_active:
            parts.append("hard macros %s" % _range_text(self.min_macros, self.max_macros))
        if self.min_macro_types:
            parts.append("at least %d distinct macro masters" % self.min_macro_types)
        if self.macro_layout == "gds":
            parts.append("physical GDS for each macro")
        if self.testbench_active:
            parts.append("testbench %s" % self.testbench)
        return "; ".join(parts) or "no filters"


def _range_text(lo, hi) -> str:
    if lo is not None and hi is not None:
        return "%d..%d" % (lo, hi)
    return ">=%d" % lo if lo is not None else "<=%d" % hi


def add_cli_args(parser) -> None:
    """The one definition of the filter flags; every script calls this."""
    g = parser.add_argument_group(
        "acquisition filters (all optional; none set = no filtering)")
    g.add_argument("--min-rtl-loc", type=int, default=None,
                   help="fewest non-empty, comment-stripped RTL lines of the design bundle")
    g.add_argument("--max-rtl-loc", type=int, default=None)
    g.add_argument("--min-cells", type=int, default=None,
                   help="fewest post-synthesis cells (exact; applied after synthesis, "
                        "predicted from RTL lines before it)")
    g.add_argument("--max-cells", type=int, default=None)
    g.add_argument("--macros", choices=MACRO_MODES, default="any",
                   help="hard-macro instances in the synthesized netlist: any | none | required")
    g.add_argument("--min-macros", type=int, default=None,
                   help="fewest hard-macro instances (implies --macros required)")
    g.add_argument("--max-macros", type=int, default=None)
    g.add_argument("--min-macro-types", type=int, help="minimum distinct hard-macro masters after synthesis")
    g.add_argument("--macro-layout", choices=("any", "gds"), default="any",
                   help="gds requires a real layout for each retained hard-macro master")
    g.add_argument("--testbench", choices=TB_MODES, default="any",
                   help="any | required (a testbench that drives the design exists) | absent")
    g.add_argument("--filter-verify-predicted", action="store_true",
                   help="synthesize candidates the filters only PREDICT will miss, instead of "
                        "skipping them (slower, exact). Sound skips are unaffected.")


def _one(criterion: str, verdict: str, detail: str, **extra) -> dict:
    return {"criterion": criterion, "verdict": verdict, "detail": detail, **extra}


def combine(reasons: list[dict]) -> dict:
    """reject wins over unknown wins over pass."""
    verdict = PASS
    if any(r["verdict"] == REJECT for r in reasons):
        verdict = REJECT
    elif any(r["verdict"] == UNKNOWN for r in reasons):
        verdict = UNKNOWN
    return {"verdict": verdict, "reasons": reasons}


def _in_range(value, lo, hi) -> bool:
    return (lo is None or value >= lo) and (hi is None or value <= hi)


def reason_text(result: dict, verdicts: tuple[str, ...] = (REJECT, UNKNOWN)) -> str:
    return "; ".join("%s: %s" % (r["criterion"], r["detail"])
                     for r in result.get("reasons", []) if r["verdict"] in verdicts)


# ---------------------------------------------------------------- RTL lines

_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.S)
_LINE_COMMENT = re.compile(r"//[^\n]*")
_VHDL_COMMENT = re.compile(r"--[^\n]*")


def count_rtl_loc(text: str, *, vhdl: bool = False) -> int:
    """Non-empty lines once comments are removed."""
    if vhdl:
        text = _VHDL_COMMENT.sub("", text)
    else:
        text = _BLOCK_COMMENT.sub(lambda m: "\n" * m.group(0).count("\n"), text)
        text = _LINE_COMMENT.sub("", text)
    return sum(1 for line in text.splitlines() if line.strip())


def bundle_rtl_loc(paths) -> int:
    total = 0
    for p in paths:
        p = Path(p)
        try:
            total += count_rtl_loc(p.read_text(errors="ignore"),
                                   vhdl=p.suffix.lower() in (".vhd", ".vhdl"))
        except OSError:
            continue
    return total


# ---------------------------------------------------------------- testbenches

_TB_DIR_PARTS = {"tb", "tbs", "testbench", "testbenches", "bench", "benches", "sim", "simulation",
                 "test", "tests", "verif", "verification", "dv", "cocotb", "formal"}
_TB_NAME = re.compile(r"(^|[_\-.])(tb|testbench|test|bench|sim|tester)([_\-.]|$)|_tb\d*$|^tb\d*_", re.I)
# A simulation task in an error branch or a synthesizable RAM initializer
# is not stimulus. Never use $error/$display alone to classify a wrapper.
_TB_STIMULUS = re.compile(r"\$(?:finish|stop|dumpfile|dumpvars)\b|"
                          r"\b(?:initial|always)\b[^;]*?#\s*(?:\d|\(|[A-Za-z_])|\bforever\s*#")


def hdl_test_modules(text: str, named: bool = False) -> list[str]:
    """Only match stimulus and an instance in the same module."""
    body = _LINE_COMMENT.sub("", _BLOCK_COMMENT.sub("", text))
    body = re.sub(r'"(?:\\.|[^"\\])*"', '""', body)
    candidates = []
    for m in re.finditer(r"(?s)\bmodule\s+([\w$]+)\b(.*?)\bendmodule\b", body):
        name, code = m.groups()
        # A task/function may have inputs of its own, even in a portless bench.
        outer = re.sub(r"(?s)\b(task|function)\b.*?\bend\1\b", "", code)
        if (named or _TB_NAME.search(name) or _TB_STIMULUS.search(code)) and not re.search(
                r"\b(?:input|inout|output)\b", outer):
            candidates.append(code)
    return candidates


def driver_file(path: Path, *, named: bool = False, keep_top: str | None = None) -> bool:
    """A separate HDL driver with a nonstandard file name, never a mixed bundle."""
    try:
        if path.stat().st_size > 2 << 20:
            return False
        text = path.read_text(errors="ignore")
    except OSError:
        return False
    names = re.findall(r"\bmodule\s+([\w$]+)", _LINE_COMMENT.sub("", _BLOCK_COMMENT.sub("", text)))
    return bool(names) and keep_top not in names and len(hdl_test_modules(text, named=named)) == len(names)


def is_testbench_path(rel: str) -> bool:
    """Does this path LOOK like verification code? Name-only evidence."""
    p = Path(rel)
    if p.suffix.lower() not in HDL_SUFFIXES + (".py", ".cpp", ".cc"):
        return False
    if _TB_NAME.search(p.stem):
        return True
    return any(part.lower() in _TB_DIR_PARTS for part in p.parts[:-1])


def _instantiates(text: str, module: str) -> bool:
    return re.search(r"(?<![\w$.`])%s(?![\w$])\s*(#\s*\(|[A-Za-z_\\][\w$\[\]:]*\s*\()" % re.escape(module),
                     text) is not None


class TestbenchIndex:
    """One pass over a repository's verification-capable files, reused for every
    design in it (a repository can hold hundreds of candidate tops; walking the
    tree once per candidate would dominate discovery)."""

    def __init__(self, repo_dir, *, max_files: int = 6000, max_bytes: int = 2 << 20):
        self.root = Path(repo_dir) if repo_dir else None
        self.status = "ok"
        self.entries: list[dict] = []
        if self.root is None or not self.root.is_dir():
            self.status = "not_scanned"
            return
        scanned = 0

        def incomplete(_error=None):
            self.status = "truncated"

        for dirpath, dirnames, filenames in os.walk(self.root, onerror=incomplete):
            dirnames[:] = sorted(d for d in dirnames if d not in (".git", "node_modules", ".github"))
            for fn in sorted(filenames):
                p = Path(dirpath) / fn
                suffix = p.suffix.lower()
                is_hdl = suffix in (".v", ".sv")
                if not (is_hdl or fn == "Makefile" or suffix in (".py", ".mk")):
                    continue
                scanned += 1
                if scanned > max_files:
                    self.status = "truncated"
                    return
                try:
                    if p.is_symlink() or not p.is_file() or p.stat().st_size > max_bytes:
                        incomplete()
                        continue
                    text = p.read_text(errors="ignore")
                except OSError:
                    incomplete()
                    continue
                rel = str(p.relative_to(self.root))
                if is_hdl:
                    named = is_testbench_path(rel)
                    for code in hdl_test_modules(text, named):
                        self.entries.append({"rel": rel, "path": str(p.resolve()), "kind": "hdl",
                                             "text": code, "named": named})
                else:
                    text = re.sub(r"(?m)#.*$", "", text)
                    if fn == "Makefile" or suffix == ".mk":
                        if not re.search(r"(?mi)(?:cocotb|^\s*(?:export\s+)?MODULE\s*[:?+]?=)", text):
                            continue
                        kind = "make"
                    elif "cocotb" in text:
                        kind = "py"
                    else:
                        continue
                    self.entries.append({"rel": rel, "path": str(p.resolve()), "kind": kind, "text": text})

    def for_top(self, top: str, bundle_paths=()) -> dict:
        """Testbenches that DRIVE `top`.

        A file counts when it is not part of the design bundle and either
          * is HDL, instantiates `top`, and is named like a testbench or carries
            stimulus (`initial`, $finish, ...) -- a plain wrapper is not one; or
          * is a cocotb/Makefile harness naming `top` as its toplevel.
        A testbench-named file that never mentions `top` goes to `unrelated`: it
        shows the repository is verified, not that THIS design is, so it does
        not satisfy testbench=required.
        """
        out = {"has_testbench": None, "files": [], "unrelated": [], "kind": None,
               "status": self.status}
        if self.status == "not_scanned" or not top:
            out["status"] = "not_scanned"
            return out
        bundle = {str(Path(p).resolve()) for p in bundle_paths}
        make_top = re.compile(r"(?m)^\s*(?:export\s+)?(?:COCOTB_TOPLEVEL|TOPLEVEL)\s*[:?+]?=\s*%s\s*$" % re.escape(top))
        py_top = re.compile(r"(toplevel|hdl_toplevel)\s*=\s*[\"']%s[\"']" % re.escape(top))
        for e in self.entries:
            if e["path"] in bundle:
                continue
            hit = False
            if e["kind"] == "hdl":
                hit = top in e["text"] and _instantiates(e["text"], top)
                if not hit and e["named"]:
                    out["unrelated"].append(e["rel"])
            elif e["kind"] == "make":
                hit = bool(make_top.search(e["text"]))
            else:
                hit = bool(py_top.search(e["text"]))
            if hit:
                out["files"].append(e["rel"])
                out["kind"] = out["kind"] or ("hdl" if e["kind"] == "hdl" else "cocotb")
        out["files"] = sorted(set(out["files"]))[:20]
        out["unrelated"] = sorted(set(out["unrelated"]) - set(out["files"]))[:20]
        # a truncated scan that found nothing proves nothing
        out["has_testbench"] = True if out["files"] else (None if self.status == "truncated" else False)
        return out


def enclosing_checkout(path) -> Path | None:
    """The git checkout that holds `path`, or None.

    An ancestor counts only when its `.git` is a real one (a directory with a
    HEAD, or the gitfile of a worktree/submodule) and the ancestor is not a
    shared place: the filesystem root, $HOME, or a sticky world-writable
    directory such as /tmp. A bare `.git` entry proves nothing -- an empty
    `/tmp/.git` left by another user (seen 2026-12-19) made the whole of /tmp
    "the repository", so every design under it was scanned against thousands
    of unrelated files and read as having a testbench.
    """
    start = Path(path).resolve()
    for anc in [start, *start.parents]:
        git = anc / ".git"
        try:
            real = (git / "HEAD").is_file() if git.is_dir() else (
                git.is_file() and git.read_text(errors="ignore").lstrip().startswith("gitdir:"))
            if not real:
                continue
            mode = anc.stat().st_mode
        except OSError:
            continue
        shared = anc in (Path(anc.anchor), Path.home()) or bool(mode & 0o1000 and mode & 0o002)
        return None if shared else anc
    return None


def find_testbenches(repo_dir, top: str, bundle_paths=()) -> dict:
    """One-off form of TestbenchIndex(repo_dir).for_top(top, bundle_paths)."""
    return TestbenchIndex(repo_dir).for_top(top, bundle_paths)


# ---------------------------------------------------------------- hard macros

_LEF_MACRO = re.compile(r"(?m)^\s*MACRO\s+(\S+)(.*?)^\s*END\s+\1\b", re.S)
_ASAP7_ABSTRACT = re.compile(r"(?:fakeram7?|fakeregfile)_\d+x\d+")
_GF180_SRAM = re.compile(r"gf180mcu_fd_ip_sram__sram(?:64|128|256|512)x8m8wm1")
# Match the three 5 V ORFS gf180/config.mk standard-cell operating points.
_GF180_CORNERS = {"BC": ("ff_n40C_5v50", -40, 5.5), "TC": ("tt_025C_5v00", 25, 5.0),
                  "WC": ("ss_125C_4v50", 125, 4.5)}


def _paired_master(lef: Path, lib: Path, *, nominal=None) -> bool:
    """Check the identities inside single-master LEF and Liberty files too."""
    try:
        if not lef.is_file() or not lib.is_file():
            return False
        blocks = _LEF_MACRO.findall(lef.read_text())
        if len(blocks) != 1 or blocks[0][0] != lef.stem or not re.search(
                r"(?m)^\s*CLASS\s+BLOCK\s*;", blocks[0][1]):
            return False
        text = re.sub(r"/\*.*?\*/|//[^\n]*", "", lib.read_text(), flags=re.S)
        for group, expected in (("library", lib.stem), ("cell", lef.stem)):
            if re.findall(r'\b' + group + r'\s*\(\s*"?([\w.]+)"?\s*\)\s*\{', text) != [expected]:
                return False
        if nominal:
            for field, value in zip(("nom_temperature", "nom_voltage"), nominal):
                values = re.findall(r"\b" + field + r"\s*:\s*([^\s;]+)\s*;", text)
                if len(values) != 1 or float(values[0]) != value:
                    return False
    except (OSError, ValueError):
        return False
    return True


def _gf180_catalog() -> dict[str, dict]:
    # The IP lives in the separate open_pdks installation. Never substitute
    # the first of the 15 same-master Liberty files or fall back to a stub GDS.
    root = os.environ.get("R2G_GF180_PDK_ROOT", os.environ.get("PDK_ROOT", ""))
    corner = os.environ.get("CORNER", "BC")
    if (not root or not Path(root).is_absolute() or corner not in _GF180_CORNERS
            or os.environ.get("POWER_OPTION", "5v0") != "5v0"
            or os.environ.get("METAL_OPTION", "5LM_1TM") != "5LM_1TM"
            or any(os.environ.get(key) for key in ("CORNERS", "LIB_FILES", corner + "_LIB_FILES",
                                                    corner + "_TEMPERATURE", corner + "_VOLTAGE"))):
        return {}
    ip = Path(root) / "gf180mcuC/libs.ref/gf180mcu_fd_ip_sram"
    suffix, temperature, voltage = _GF180_CORNERS[corner]
    catalog = {}
    try:
        lefs = sorted((ip / "lef").glob("gf180mcu_fd_ip_sram__*.lef"))
    except OSError:  # A controller can inherit an inaccessible worker mount.
        return {}
    for lef in lefs:
        if not _GF180_SRAM.fullmatch(lef.stem):
            continue
        lib = ip / "lib" / (lef.stem + "__" + suffix + ".lib")
        gds = ip / "gds" / (lef.stem + ".gds")
        try:
            if not gds.is_file() or not gds.stat().st_size:
                continue
        except OSError:
            continue
        if _paired_master(lef, lib, nominal=(temperature, voltage)):
            catalog[lef.stem] = {"lef": str(lef), "lib": str(lib), "gds": str(gds)}
    return catalog


def load_macro_catalog(platform: str, orfs_root=None) -> dict[str, dict]:
    """Hard macros this platform ships: name -> {lef, lib}.

    A macro is a LEF `MACRO` of `CLASS BLOCK` that has a liberty file of the same
    stem (platforms/<p>/lef + lib, and platforms/sky130ram/<name>/ for the
    sky130 platforms). ASAP7 abstract memories use lib/NLDM. GF180 SRAM requires
    PDK_ROOT or R2G_GF180_PDK_ROOT containing gf180mcuC. A catalog entry
    describes a model available for binding, never a signoff verdict.
    """
    root = Path(orfs_root or os.environ.get("ORFS_ROOT") or "")
    plat = root / "flow" / "platforms"
    if not platform or not plat.is_dir():
        return {}
    if platform == "gf180":
        return _gf180_catalog() if (plat / platform).is_dir() else {}
    if platform == "asap7":
        # The ASAP7 *_SRAM_* standard cells are not memory blocks. Fake RAM
        # models have no internal layout, even if an empty GDS stub is nearby.
        catalog = {}
        directory = plat / platform
        for lef in sorted((directory / "lef").glob("fake*.lef")):
            lib = directory / "lib/NLDM" / (lef.stem + ".lib")
            if _ASAP7_ABSTRACT.fullmatch(lef.stem) and _paired_master(lef, lib):
                catalog[lef.stem] = {"lef": str(lef), "lib": str(lib)}
        return catalog
    dirs: list[tuple[Path, Path]] = [(plat / platform / "lef", plat / platform / "lib")]
    if platform.startswith("sky130"):
        ram = plat / "sky130ram"
        if ram.is_dir():
            dirs += [(d, d) for d in sorted(ram.iterdir()) if d.is_dir() and d.name != "configs"]
    catalog: dict[str, dict] = {}
    for lef_dir, lib_dir in dirs:
        if not lef_dir.is_dir():
            continue
        for lef in sorted(lef_dir.glob("*.lef")):
            libs = sorted(lib_dir.glob(lef.stem + "*.lib"))
            if not libs:
                continue
            try:
                text = lef.read_text(errors="ignore")
            except OSError:
                continue
            for m in _LEF_MACRO.finditer(text):
                if re.search(r"CLASS\s+BLOCK", m.group(2)):
                    entry = {"lef": str(lef), "lib": str(libs[0])}
                    # a real layout when the platform ships one (sky130ram); a
                    # macro without it is an abstract (nangate45 fakeram)
                    for gds in (lef.with_suffix(".gds"), lef.parent.parent / "gds" / (lef.stem + ".gds")):
                        if gds.is_file():
                            entry["gds"] = str(gds)
                            break
                    catalog[m.group(1)] = entry
    return catalog


_LEF_SIZE = re.compile(r"\bSIZE\s+([\d.]+)\s+BY\s+([\d.]+)")
_LEF_PIN = re.compile(r"(?m)^\s*PIN\s+(\S+)\s*$(.*?)^\s*END\s+\1\s*$", re.S)


def lef_macro_info(lef, name: str) -> dict | None:
    """Footprint and pins of one LEF macro: {"width", "height" (um), "pins":
    [{"name", "direction", "use"}]} in LEF order; None when it is not there."""
    try:
        text = Path(lef).read_text(errors="ignore")
    except OSError:
        return None
    for m in _LEF_MACRO.finditer(text):
        if m.group(1) != name:
            continue
        body = m.group(2)
        size = _LEF_SIZE.search(body)
        pins = []
        for pin in _LEF_PIN.finditer(body):
            direction = re.search(r"\bDIRECTION\s+(\w+)", pin.group(2))
            use = re.search(r"\bUSE\s+(\w+)", pin.group(2))
            pins.append({"name": pin.group(1), "direction": (direction.group(1) if direction else "INOUT").upper(),
                         "use": (use.group(1) if use else "SIGNAL").upper()})
        return {"width": float(size.group(1)) if size else 0.0,
                "height": float(size.group(2)) if size else 0.0, "pins": pins}
    return None


def macro_family(name: str) -> str:
    """The search word of a macro master: fakeram45_64x32 -> fakeram45,
    sky130_sram_1rw1r_64x256_8 -> sky130_sram."""
    if _GF180_SRAM.fullmatch(name):
        return "gf180mcu_fd_ip_sram"
    return re.split(r"_(?=\d)", name, maxsplit=1)[0]


def macro_families(catalog: dict) -> list[str]:
    return sorted({macro_family(n) for n in catalog})


# What a repository that uses a platform's hard macros says in its README, for
# hosts where the ORFS checkout (the catalog) is not at hand.
DEFAULT_MACRO_FAMILIES = {"nangate45": ["fakeram45"], "sky130hd": ["sky130_sram"],
                          "sky130hs": ["sky130_sram"], "gf180": ["gf180mcu_fd_ip_sram"],
                          "asap7": ["fakeram7", "fakeram", "fakeregfile"]}


def macro_search_queries(keyword: str, families, qualifiers=()) -> list[tuple[str, str]]:
    """Stage-0 queries for `macros=required`: [(query, evidence)].

    A repository that instantiates a platform macro almost always NAMES the
    macro family in its README or description, and almost never in the few
    words a keyword search matches. So the search asks for the family name
    itself -- first together with the keyword, then alone -- instead of
    cloning keyword hits and finding, one synthesis at a time, that none of
    them contains a macro. No language qualifier: such repositories are often
    classified Tcl or Python by their flow scripts; the file listing settles
    whether there is HDL."""
    tail = " ".join(["in:name,description,readme", *qualifiers])
    out = []
    for family in families:
        if keyword.strip() and keyword.strip().lower() != family.lower():
            out.append(("%s %s %s" % (keyword.strip(), family, tail), family))
        out.append(("%s %s" % (family, tail), family))
    return out


@lru_cache(maxsize=512)
def _signal_pin_names(lef: str, name: str) -> tuple[str, ...]:
    info = lef_macro_info(lef, name)
    if not info:
        return ()
    return tuple(sorted({re.sub(r"\[\d+\]$", "", p["name"]) for p in info["pins"]
                         if p["use"] not in ("POWER", "GROUND")}))


def models_macro(definition: str, entry: dict, name: str) -> bool:
    """Is a module the bundle defines under a macro's NAME a model (or an empty
    stub) of that macro? It is when it has every signal pin of the LEF macro:
    such a file is there for simulation, and the design means the hard macro.
    A module that merely shares the name keeps the design macro-free."""
    pins = _signal_pin_names(entry.get("lef", ""), name)
    return bool(pins) and all(re.search(r"(?<![\w$])%s(?![\w$])" % re.escape(p), definition) for p in pins)


def bundle_macro_refs(paths, catalog: dict) -> list[str]:
    """Hard macros a file bundle instantiates: catalog masters it instantiates
    and either does not define, or defines only as a model/stub of the macro
    (see models_macro). This is the ONE rule both the synthesis binder and the
    "no macro referenced => exactly 0 hard macros" filter rule read, so they
    cannot disagree."""
    if not catalog:
        return []
    found: set[str] = set()
    own: set[str] = set()
    for path in paths:
        try:
            text = Path(path).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        hits = [name for name in catalog if name in text]
        if not hits:
            continue
        body = _LINE_COMMENT.sub("", _BLOCK_COMMENT.sub("", text))
        for name in hits:
            esc = re.escape(name)
            definition = re.search(r"(?s)\bmodule\s+%s(?![\w$])(.*?)\bendmodule\b" % esc, body)
            if definition and not models_macro(definition.group(1), catalog[name], name):
                own.add(name)
            rest = re.sub(r"\bmodule\s+%s(?![\w$])" % esc, "module r2g_definition_", body)
            if _instantiates(rest, name):
                found.add(name)
    return sorted(found - own)


def _mask_comments(text: str) -> str:
    """`text` with comments blanked out, every other character where it was."""
    blank = lambda m: re.sub(r"[^\n]", " ", m.group(0))
    return _LINE_COMMENT.sub(blank, _BLOCK_COMMENT.sub(blank, text))


def without_macro_models(paths, catalog: dict, bound, out_dir=None) -> tuple[list[Path], list[dict]]:
    """The source list to synthesize once the bundle's own models of the macros
    it is bound to are taken out: (paths, [{file, macros, action}]).

    bundle_macro_refs decides that a design which instantiates a catalog macro
    and carries a module of the same name with the macro's pins MEANS the hard
    macro -- the module is a simulation model. Synthesis has to agree. Handed the
    model, Yosys elaborates it in place of the liberty black box and the design
    comes out with no macro at all (a real accelerator with three SRAM buffers:
    730 cells, 0 macros, and the "has hard macros" filter then turned it away).

    Each model module is cut out of its file. A file left with nothing to
    compile is dropped from the list; otherwise the cut text is written -- over
    the file itself when `out_dir` is None (a project's private copy), or to
    `out_dir/<name>` so a source tree that is not ours is never edited."""
    bound = [n for n in (bound or ()) if n in (catalog or {})]
    kept: list[Path] = []
    changes: list[dict] = []
    for path in paths:
        path = Path(path)
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            kept.append(path)
            continue
        cut = []
        for name in bound:
            if name not in text:
                continue
            masked = _mask_comments(text)
            m = re.search(r"(?s)(?:\(\*[^)]*\*\)\s*)?\bmodule\s+%s(?![\w$])(.*?)\bendmodule\b" % re.escape(name), masked)
            if m and models_macro(m.group(1), catalog[name], name):
                text = text[:m.start()] + "// r2g: model of the hard macro %s removed (the macro itself is bound)\n" % name + text[m.end():]
                cut.append(name)
        if not cut:
            kept.append(path)
            continue
        rest = _mask_comments(text)
        if not re.search(r"\b(module|package|interface|primitive)\b|`(define|include)\b", rest):
            changes.append({"file": str(path), "macros": cut, "action": "dropped"})
            continue
        dest = path if out_dir is None else Path(out_dir) / path.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")
        kept.append(dest)
        changes.append({"file": str(path), "macros": cut, "action": "module_removed"})
    return kept, changes


def macro_refs(instantiated, defined, catalog: dict) -> list[str]:
    """Platform macros a bundle instantiates without defining them."""
    defined = set(defined or ())
    return sorted(n for n in set(instantiated or ()) if n in catalog and n not in defined)


_NL_MODULE = re.compile(r"(?s)\bmodule\s+(\\\S+|[A-Za-z_][\w$]*)(.*?)\bendmodule\b")
_NL_INSTANCE = re.compile(r"(?s)^(\\\S+|[A-Za-z_][\w$]*)\s+(?:#\s*\(.*?\)\s*)?(\\\S+|[A-Za-z_][\w$.\[\]]*)\s*\(")
_NL_KEYWORDS = {"module", "endmodule", "input", "output", "inout", "wire", "reg", "logic", "assign",
                "parameter", "localparam", "specify", "endspecify", "function", "task", "always",
                "initial", "generate", "if", "else", "for", "case", "begin", "end", "supply0",
                "supply1", "tri", "wand", "wor", "defparam", "genvar", "integer"}


def netlist_census(netlist, top: str | None, macro_names) -> dict:
    """Exact instance counts of a synthesized (gate-level) netlist.

    Hierarchy-aware: an ORFS netlist is flat by default, but with
    SYNTH_HIERARCHICAL a submodule instantiated N times contributes N times its
    leaves. Returns {"cells": leaf instances incl. macros, "macro_count",
    "macros": {name: n}, "std_cells"}; raises ValueError when the netlist has no
    module at all (an empty or truncated file is not a 0-cell design).
    """
    text = Path(netlist).read_text(errors="ignore")
    text = _LINE_COMMENT.sub("", _BLOCK_COMMENT.sub("", text))
    text = re.sub(r"\(\*.*?\*\)", "", text, flags=re.S)        # yosys attributes
    macro_names = set(macro_names or ())
    modules: dict[str, dict[str, int]] = {}
    for m in _NL_MODULE.finditer(text):
        name = m.group(1).lstrip("\\")
        counts: dict[str, int] = {}
        for statement in m.group(2).split(";"):
            im = _NL_INSTANCE.match(statement.strip())
            if not im:
                continue
            master = im.group(1).lstrip("\\")
            if master in _NL_KEYWORDS:
                continue
            counts[master] = counts.get(master, 0) + 1
        modules[name] = counts
    if not modules:
        raise ValueError("no module found in %s" % netlist)
    if top is None:
        used = {m for c in modules.values() for m in c}
        roots = [n for n in modules if n not in used]
        if len(roots) != 1:
            raise ValueError("netlist has no unique root")
        top = roots[0]
    if top not in modules:
        raise ValueError("requested top absent from netlist: %s" % top)
    memo: dict[str, dict[str, int]] = {}

    def leaves(name: str, stack: tuple[str, ...]) -> dict[str, int]:
        if name in memo:
            return memo[name]
        total: dict[str, int] = {}
        for master, n in modules[name].items():
            if master in modules and master not in stack and master not in macro_names:
                for leaf, k in leaves(master, stack + (name,)).items():
                    total[leaf] = total.get(leaf, 0) + n * k
            else:
                total[master] = total.get(master, 0) + n
        memo[name] = total
        return total

    flat = leaves(top, ())
    macros = {k: v for k, v in sorted(flat.items()) if k in macro_names}
    macro_count = sum(macros.values())
    cells = sum(flat.values())
    return {"top": top, "cells": cells, "std_cells": cells - macro_count,
            "macro_count": macro_count, "macros": macros}


# ---------------------------------------------------------------- cells from RTL lines

# cells per RTL line: [low, typical, high], MEASURED on 92 real designs that went
# through nangate45 synthesis (2026-12-19; references/acquisition_filters.md
# "How good is the cell estimate"). The spread is real and no static reading of
# the source narrows it much: an 8-line registered 32x32 multiplier maps to ~3100
# cells (389 per line), an inferred register file goes higher, a file of
# parameters and wrappers maps to almost nothing. Measured ratios: median 13.5,
# middle half 3..42, 1%..99% 0.06..346; a log-log fit on lines is off by x4.2 at
# the median and x16 at the 90th percentile, and adding declared bits, memory
# bits, operator and always/case/instance counts only brings that to x3.5.
#
# So the number plays three separate roles, each with the width it can carry:
#   low/high   rule a design OUT before synthesis. low is half the measured 1st
#              percentile. high is NOT taken from the sample: a generate loop
#              replicates logic without adding lines, and the first real macro
#              design run after the measurement (a 168-element accelerator
#              array, 1336 lines -> 1.41 M cells) sat at 1058 per line, above
#              every one of the 92. So "too small to reach the minimum" is only
#              claimed below 1/5000 of it;
#   likely     the middle half, the range worth showing a person;
#   typical    the median, used only for ORDER: nearest the wanted range first.
# The exact count comes from the netlist, one synthesis in, before any
# place-and-route.
PRIOR_CELLS_PER_LOC = (0.03, 13.5, 5000.0)
PRIOR_LIKELY_PER_LOC = (3.0, 42.0)
MIN_CALIBRATION_ROWS = 30


@dataclass(frozen=True)
class CellPredictor:
    low: float = PRIOR_CELLS_PER_LOC[0]
    typical: float = PRIOR_CELLS_PER_LOC[1]
    high: float = PRIOR_CELLS_PER_LOC[2]
    samples: int = 0
    source: str = "prior"
    likely_low: float = PRIOR_LIKELY_PER_LOC[0]
    likely_high: float = PRIOR_LIKELY_PER_LOC[1]

    @classmethod
    def calibrate(cls, pairs) -> "CellPredictor":
        """pairs: iterable of (rtl_loc, cells) from already-synthesized designs.

        With enough of them the median and the likely range (the middle half)
        become the corpus's own, and the low bound half its 1st percentile. The
        HIGH bound only ever widens: replicated structure puts no ceiling on
        cells per line, and a sample of dozens cannot show the tail.
        """
        ratios = sorted(c / l for l, c in pairs if l and c and l > 0 and c > 0)
        if len(ratios) < MIN_CALIBRATION_ROWS:
            return cls(samples=len(ratios))

        def q(f: float) -> float:
            return ratios[min(len(ratios) - 1, max(0, int(round(f * (len(ratios) - 1)))))]
        med = q(0.5)
        low = min(q(0.01) / 2.0, med / math.sqrt(10))
        high = max(q(0.99) * 2.0, med * math.sqrt(10), PRIOR_CELLS_PER_LOC[2])
        return cls(low=low, typical=med, high=high, samples=len(ratios), source="calibrated",
                   likely_low=q(0.25), likely_high=q(0.75))

    def band(self, rtl_loc: int) -> tuple[int, int, int]:
        return (int(rtl_loc * self.low), int(round(rtl_loc * self.typical)),
                int(math.ceil(rtl_loc * self.high)))

    def likely(self, rtl_loc: int) -> tuple[int, int]:
        """The middle half of measured designs with this many RTL lines."""
        return (int(rtl_loc * self.likely_low), int(math.ceil(rtl_loc * self.likely_high)))


def rtl_loc_bounds_for_cells(spec: FilterSpec, predictor: CellPredictor) -> tuple[int | None, int | None]:
    """RTL-line range outside which the cells range is unreachable per the band."""
    lo = int(math.ceil(spec.min_cells / predictor.high)) if spec.min_cells else None
    hi = int(spec.max_cells / predictor.low) if spec.max_cells is not None else None
    return lo, hi


# ---------------------------------------------------------------- stage 2: source


def static_verdict(spec: FilterSpec, metrics: dict, predictor: CellPredictor | None = None) -> dict:
    """What can be decided from the downloaded source, before synthesis.

    metrics: rtl_loc (int), has_testbench (bool | None), macro_refs (list | None),
             closure_complete (bool | None: no undefined module left in the bundle)
    Each reason carries `basis`: exact | sound | predicted.
    """
    reasons: list[dict] = []
    loc = metrics.get("rtl_loc")
    if spec.loc_active:
        if loc is None:
            reasons.append(_one("rtl_loc", UNKNOWN, "RTL lines not measured", basis="exact"))
        elif _in_range(loc, spec.min_rtl_loc, spec.max_rtl_loc):
            reasons.append(_one("rtl_loc", PASS, "%d lines" % loc, basis="exact"))
        else:
            reasons.append(_one("rtl_loc", REJECT, "%d lines, wanted %s"
                                % (loc, _range_text(spec.min_rtl_loc, spec.max_rtl_loc)), basis="exact"))
    if spec.testbench_active:
        has_tb = metrics.get("has_testbench")
        if has_tb is None:
            reasons.append(_one("testbench", UNKNOWN, "repository not scanned for testbenches",
                                basis="exact"))
        elif has_tb == (spec.testbench == "required"):
            reasons.append(_one("testbench", PASS, "found" if has_tb else "none found", basis="exact"))
        else:
            reasons.append(_one("testbench", REJECT,
                                "no testbench drives this design" if spec.testbench == "required"
                                else "a testbench drives this design", basis="exact"))
    if spec.macros_active:
        refs = metrics.get("macro_refs")
        complete = metrics.get("closure_complete")
        if refs is None:
            # No macro catalog for this platform: the binder (project.bind_macros,
            # expand_candidates) binds nothing, so the netlist holds exactly 0 hard
            # macros. UNKNOWN here filtered every macros=none design on such a
            # platform before synthesis (review of the 2026-12-19 acquisition patch).
            reasons.append(_one("macros", PASS if spec.macros == "none" else REJECT,
                                "the platform has no bindable hard macro, so the netlist will "
                                "hold 0 hard macros", basis="sound"))
        elif spec.macros == "none" and refs:
            # Unused memories and inactive generate branches may disappear.
            reasons.append(_one("macros", UNKNOWN, "instantiates platform macro(s) %s"
                                % ", ".join(refs[:4]), basis="predicted"))
        elif spec.macros == "none":
            # nothing undefined => nothing can be bound as a macro => exactly 0
            reasons.append(_one("macros", PASS if complete else UNKNOWN,
                                "no platform macro instantiated", basis="sound" if complete else "predicted"))
        elif not refs and spec.macros == "required" and complete is not False:
            reasons.append(_one("macros", REJECT, "instantiates no platform macro, so the netlist "
                                "will hold 0 hard macros", basis="sound"))
        elif not refs:
            reasons.append(_one("macros", UNKNOWN, "macro count not established", basis="predicted"))
        else:
            reasons.append(_one("macros", UNKNOWN, "instantiates %s; the count is exact after synthesis"
                                % ", ".join(refs[:4]), basis="predicted"))
    if spec.cells_active:
        pred = predictor or CellPredictor()
        if loc is None:
            reasons.append(_one("cells", UNKNOWN, "exact after synthesis", basis="predicted"))
        else:
            low, typical, high = pred.band(loc)
            if (spec.min_cells is not None and high < spec.min_cells) or \
               (spec.max_cells is not None and low > spec.max_cells):
                reasons.append(_one("cells", REJECT,
                                    "%d RTL lines predict %d..%d cells (%s band), wanted %s"
                                    % (loc, low, high, pred.source,
                                       _range_text(spec.min_cells, spec.max_cells)),
                                    basis="predicted", predicted_cells=[low, typical, high]))
            else:
                likely = pred.likely(loc)
                reasons.append(_one("cells", UNKNOWN, "about %d cells predicted (half of measured "
                                    "designs fall in %d..%d); exact after synthesis"
                                    % (typical, likely[0], likely[1]), basis="predicted",
                                    predicted_cells=[low, typical, high],
                                    likely_cells=list(likely)))
    return combine(reasons)


def presynth_decision(spec: FilterSpec, metrics: dict, predictor: CellPredictor | None = None,
                      *, verify_predicted: bool = False) -> dict:
    """run | skip — should this candidate be synthesized at all?

    Skips on any exact or sound reject (basis "exact"), and on a source
    criterion that could not be measured (basis "unverified"). A predicted
    reject skips too (basis "predicted") unless `verify_predicted`; then the
    candidate runs and the netlist decides.
    """
    result = static_verdict(spec, metrics, predictor)
    hard = [r for r in result["reasons"] if r["verdict"] == REJECT and r.get("basis") != "predicted"]
    soft = [r for r in result["reasons"] if r["verdict"] == REJECT and r.get("basis") == "predicted"]
    if hard:
        return {"action": "skip", "basis": "exact", "reasons": hard, "static": result}
    # RTL lines and the testbench are source facts: synthesis cannot settle them
    # later, so a candidate on which they could not be measured must not slip
    # through to "accepted". Unknown is not a pass.
    blind = [r for r in result["reasons"]
             if r["verdict"] == UNKNOWN and r["criterion"] in ("rtl_loc", "testbench")]
    if blind:
        return {"action": "skip", "basis": "unverified", "reasons": blind, "static": result}
    if soft and not verify_predicted:
        return {"action": "skip", "basis": "predicted", "reasons": soft, "static": result}
    return {"action": "run", "basis": "predicted" if soft else None, "reasons": soft, "static": result}


def priority(spec: FilterSpec, metrics: dict, predictor: CellPredictor | None = None) -> tuple[float, int]:
    """Shared source priority. Equal cell fits prefer smaller bundles as a cheap proxy."""
    loc = (metrics.get("rtl_loc") or 0) if spec.cells_active else 0
    return fit_rank(spec, metrics, predictor), loc


def fit_rank(spec: FilterSpec, metrics: dict, predictor: CellPredictor | None = None) -> float:
    """Lower runs first. 0 = everything measurable already fits.

    Orders the synthesis queue so the candidates most likely to pass come first:
    with a target count, the round then stops after the fewest synthesis runs.
    """
    rank = 0.0
    loc = metrics.get("rtl_loc")
    if spec.cells_active and loc:
        typical = (predictor or CellPredictor()).band(loc)[1] or 1
        lo = spec.min_cells if spec.min_cells is not None else typical
        hi = spec.max_cells if spec.max_cells is not None else typical
        if typical < lo:
            rank += math.log10(max(lo, 1) / typical)
        elif typical > hi:
            rank += math.log10(typical / max(hi, 1))
    if spec.macros in ("required",) and not metrics.get("macro_refs"):
        rank += 3.0
    if spec.min_macro_types and metrics.get("macro_refs"):
        rank += max(0, spec.min_macro_types - len(set(metrics["macro_refs"])))
    if spec.macro_layout == "gds" and metrics.get("macro_layouts") is not None:
        rank += bool(set(metrics.get("macro_refs") or ()) - set(metrics["macro_layouts"]))
    if spec.macros == "none" and metrics.get("macro_refs"):
        rank += 3.0
    if spec.testbench == "required" and metrics.get("has_testbench") is False:
        rank += 3.0
    return rank


# ---------------------------------------------------------------- stage 3: netlist


def post_synth_verdict(spec: FilterSpec, cells: int | None, macro_count: int | None, *,
                       masters=None, physical=None) -> dict:
    """The exact decision, on the synthesized netlist."""
    reasons: list[dict] = []
    if spec.cells_active:
        if cells is None:
            reasons.append(_one("cells", UNKNOWN, "cell count not measured", basis="exact"))
        elif _in_range(cells, spec.min_cells, spec.max_cells):
            reasons.append(_one("cells", PASS, "%d cells" % cells, basis="exact"))
        else:
            reasons.append(_one("cells", REJECT, "%d cells, wanted %s"
                                % (cells, _range_text(spec.min_cells, spec.max_cells)), basis="exact"))
    if spec.macros_active:
        if macro_count is None:
            reasons.append(_one("macros", UNKNOWN, "hard-macro count not measured", basis="exact"))
        elif _in_range(macro_count, spec.min_macros, spec.max_macros):
            reasons.append(_one("macros", PASS, "%d hard macro(s)" % macro_count, basis="exact"))
        else:
            reasons.append(_one("macros", REJECT, "%d hard macro(s), wanted %s"
                                % (macro_count, "none" if spec.macros == "none"
                                   else _range_text(spec.min_macros, spec.max_macros)), basis="exact"))
    if spec.min_macro_types or spec.macro_layout == "gds":
        known = (isinstance(masters, dict) and all(type(v) is int and v > 0 for v in masters.values())
                 and sum(masters.values()) == macro_count)
        if spec.min_macro_types:
            if not known:
                reasons.append(_one("macro_types", UNKNOWN, "master census missing", basis="unverified"))
            else:
                reasons.append(_one("macro_types", PASS if len(masters) >= spec.min_macro_types else REJECT,
                                    "%d distinct masters, wanted >=%d" % (len(masters), spec.min_macro_types),
                                    basis="exact"))
        if spec.macro_layout == "gds":
            if not known or physical is None:
                reasons.append(_one("macro_layout", UNKNOWN, "layout inventory missing", basis="unverified"))
            else:
                missing = set(masters) - set(physical)
                reasons.append(_one("macro_layout", REJECT if missing else PASS,
                                    "missing GDS: " + ", ".join(sorted(missing)) if missing else "all GDS present",
                                    basis="exact"))
    return combine(reasons)


# ---------------------------------------------------------------- stage 0: query

# Conservative bytes-per-line bounds. Measured on the same 92 designs: 23 / 44 /
# 79 bytes per RTL line at the 5th / 50th / 95th percentile. The outer bounds are
# about 2x beyond the measured tails so a decision made from a byte count is
# never wrong about the line count; the middle value is the measured median.
BYTES_PER_LOC = (12.0, 44.0, 160.0)
# A git repository stores its files compressed: at least this many bytes of
# pack per RTL line (RTL compresses ~4-6x), so min_rtl_loc lines cannot fit in
# a repository smaller than min_rtl_loc * this.
PACKED_BYTES_PER_LOC = 2.0
MAX_CLONE_KB = 500 * 1024

_TB_TERMS = ("testbench", "cocotb", "verification")
_MACRO_TERMS = ("sram", "memory", "cache", "soc")


def effective_min_rtl_loc(spec: FilterSpec, predictor: CellPredictor | None = None) -> int | None:
    """The larger of the asked-for minimum and the one the cells range implies."""
    lo = spec.min_rtl_loc
    if spec.min_cells:
        implied = rtl_loc_bounds_for_cells(spec, predictor or CellPredictor())[0]
        lo = max(lo or 0, implied or 0) or None
    return lo


def github_qualifiers(spec: FilterSpec, predictor: CellPredictor | None = None,
                      *, max_clone_kb: int = MAX_CLONE_KB) -> list[str]:
    """Search qualifiers that cost nothing and cannot exclude a valid repository:
    a repository too small to hold the wanted lines, or too large to be cloned."""
    out = ["size:<=%d" % max_clone_kb] if max_clone_kb else []
    lo = effective_min_rtl_loc(spec, predictor)
    if lo:
        kb = int(lo * PACKED_BYTES_PER_LOC / 1024)
        if kb >= 1:
            out.append("size:>=%d" % kb)
    return out


def score_adjustment(spec: FilterSpec, text: str, topics=()) -> tuple[int, list[str]]:
    """Ranking nudge from the repository's own description/topics (never a reject)."""
    text = " ".join([text or "", " ".join(topics or ())]).lower()
    bits: list[str] = []
    score = 0
    if spec.testbench == "required":
        hits = [t for t in _TB_TERMS + ("tb", "simulation") if re.search(r"\b%s\b" % t, text)]
        if hits:
            score += 15
            bits.append("testbench_terms=" + "+".join(hits))
    if spec.macros == "required":
        hits = [t for t in _MACRO_TERMS if t in text]
        if hits:
            score += 15
            bits.append("macro_terms=" + "+".join(hits))
    elif spec.macros == "none":
        hits = [t for t in ("sram", "cache", "soc") if t in text]
        if hits:
            score -= 10
            bits.append("macro_terms=" + "+".join(hits))
    return score, bits


# ---------------------------------------------------------------- stage 1: file listing

_SKIP_DIR_PARTS = {".git", "node_modules", "third_party", "thirdparty", "vendor", "docs", "doc"}
_FPGA_PARTS = {"fpga", "xilinx", "altera", "quartus", "vivado", "ise", "lattice", "boards", "board"}


def summarize_tree(entries, *, truncated: bool = False) -> dict:
    """Facts about a repository from its file LISTING (path + byte size), no clone.

    entries: iterable of (path, size_bytes). Returns HDL byte totals split into
    design vs testbench files, per-directory design units, and macro hints.
    """
    design: list[tuple[str, int]] = []
    tb: list[str] = []
    named_hdl_bytes = named_hdl_files = 0
    unknown_sizes = False
    macro_hints: list[str] = []
    for path, size in entries:
        p = Path(path)
        low_parts = [x.lower() for x in p.parts]
        if any(x in _SKIP_DIR_PARTS for x in low_parts[:-1]):
            continue
        suffix = p.suffix.lower()
        if suffix in (".lef", ".lib", ".gds") or re.search(r"(sram|fakeram|_ram_macro|^macros?\.s?v$)", p.name.lower()):
            macro_hints.append(path)
        if p.name == "Makefile" or suffix == ".mk":
            if any(part in _TB_DIR_PARTS for part in low_parts[:-1]):
                tb.append(path)
            continue
        if suffix not in HDL_SUFFIXES + (".py", ".cpp", ".cc"):
            continue
        if suffix in HDL_SUFFIXES and not size:
            unknown_sizes = True
        if is_testbench_path(path):
            if suffix in HDL_SUFFIXES:
                named_hdl_bytes += int(size or 0)
                named_hdl_files += 1
            if suffix in HDL_SUFFIXES or "cocotb" in path.lower() or suffix == ".py":
                tb.append(path)
            continue
        if suffix in HDL_SUFFIXES:
            design.append((path, int(size or 0)))
    by_dir: dict[str, int] = {}
    for path, size in design:
        parent = Path(path).parent
        # a design unit = a directory with everything below it
        for anc in [parent, *parent.parents]:
            by_dir[str(anc)] = by_dir.get(str(anc), 0) + size
    return {
        "hdl_files": len(design), "hdl_bytes": sum(s for _, s in design),
        "named_hdl_files": named_hdl_files, "named_hdl_bytes": named_hdl_bytes,
        "unknown_sizes": unknown_sizes,
        "largest_file_bytes": max((s for _, s in design), default=0),
        "smallest_file_bytes": min((s for _, s in design if s > 0), default=0),
        "unit_bytes": sorted(set(by_dir.values()) | {s for _, s in design if s > 0}),
        "testbench_files": sorted(tb)[:20], "testbench_file_count": len(tb),
        "macro_hints": sorted(macro_hints)[:10],
        "fpga_share": (sum(1 for p, _ in design if _FPGA_PARTS & {x.lower() for x in Path(p).parts})
                       / len(design)) if design else 0.0,
        "truncated": bool(truncated),
    }


def prescreen_repo(spec: FilterSpec, tree: dict, predictor: CellPredictor | None = None) -> dict:
    """Decide from the file listing whether a repository is worth cloning.

    reject  no design in it can satisfy the filters, whatever its content is
    unknown the listing was truncated or the criterion needs the source
    Also returns `fit` in [0,1]: the share of design units whose estimated size
    lies in the wanted range (used only to order the clone queue).
    """
    reasons: list[dict] = []
    mid_bpl = BYTES_PER_LOC[1]
    truncated = tree.get("truncated")
    if tree.get("hdl_files", 0) == 0 and tree.get("named_hdl_files"):
        reasons.append(_one("rtl", UNKNOWN, "only verification-named HDL files", basis="predicted"))
    elif tree.get("hdl_files", 0) == 0 and not truncated:
        reasons.append(_one("rtl", REJECT, "no HDL design file in the repository", basis="exact"))
        return {**combine(reasons), "fit": 0.0, "est_rtl_loc": 0}
    pred = predictor or CellPredictor()
    min_loc = effective_min_rtl_loc(spec, pred)
    max_loc = spec.max_rtl_loc
    if spec.max_cells is not None:
        implied_hi = rtl_loc_bounds_for_cells(spec, pred)[1]
        max_loc = implied_hi if max_loc is None else min(max_loc, implied_hi)
    est_loc = int(tree["hdl_bytes"] / mid_bpl)
    if min_loc is not None or max_loc is not None:
        wanted = _range_text(min_loc, max_loc)
        # One nonempty line requires at least one byte. Typical byte/line
        # ratios and predicted cells never prove a repository cannot fit.
        total_bytes = tree["hdl_bytes"] + tree.get("named_hdl_bytes", 0)
        if spec.min_rtl_loc and total_bytes < spec.min_rtl_loc and not (truncated or tree.get("unknown_sizes")):
            reasons.append(_one("rtl_loc", REJECT, "only %d HDL bytes, wanted %s lines"
                                % (total_bytes, wanted), basis="sound"))
        else:
            reasons.append(_one("rtl_loc", UNKNOWN, "about %d lines of HDL in %d files; per-design "
                                "lines are exact after download" % (est_loc, tree["hdl_files"]),
                                basis="predicted"))
    if spec.testbench_active:
        n_tb = tree.get("testbench_file_count", 0)
        # Makefiles, Python runners and unnamed HDL drivers are invisible to a
        # filename scan. Only use it to rank, for both required and absent.
        detail = ("file listing truncated" if truncated else
                  "%d name hints; check the selected top after download" % n_tb)
        reasons.append(_one("testbench", UNKNOWN, detail, basis="predicted"))
    if spec.macros_active:
        hints = tree.get("macro_hints") or []
        reasons.append(_one("macros", UNKNOWN,
                            ("macro-related files: %s" % ", ".join(Path(h).name for h in hints[:3]))
                            if hints else "no macro-related file names; exact after synthesis",
                            basis="predicted"))
    units = tree.get("unit_bytes") or []
    if (min_loc is not None or max_loc is not None) and units:
        fit = sum(1 for b in units if _in_range(b / mid_bpl, min_loc, max_loc)) / len(units)
    else:
        fit = 1.0
    if spec.testbench == "required" and tree.get("testbench_file_count", 0) == 0:
        fit *= 0.5
    if spec.macros == "required":
        fit *= 1.0 if tree.get("macro_hints") else 0.5
    elif spec.macros == "none" and tree.get("macro_hints"):
        fit *= 0.7
    return {**combine(reasons), "fit": round(fit, 3), "est_rtl_loc": est_loc}


def is_design_hdl(path: str) -> bool:
    return Path(path).suffix.lower() in HDL_SUFFIXES and not is_testbench_path(path)

