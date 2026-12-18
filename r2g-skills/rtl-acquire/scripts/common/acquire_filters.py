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
        ints = {k: _opt_int(data.get(k), k) for k in known if k not in ("macros", "testbench")}
        macros = (data.get("macros") or "any")
        testbench = (data.get("testbench") or "any")
        if macros not in MACRO_MODES:
            raise ValueError("macros must be one of %s" % ", ".join(MACRO_MODES))
        if testbench not in TB_MODES:
            raise ValueError("testbench must be one of %s" % ", ".join(TB_MODES))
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
        return cls(macros=macros, testbench=testbench, **ints)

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
_TB_STIMULUS = re.compile(r"\$(finish|stop|display|monitor|dumpfile|dumpvars|fatal|error)\b|\binitial\b")


def is_testbench_path(rel: str) -> bool:
    """Does this path LOOK like verification code? Name-only evidence."""
    p = Path(rel)
    if p.suffix.lower() not in HDL_SUFFIXES + (".py", ".cpp", ".cc"):
        return False
    if _TB_NAME.search(p.stem):
        return True
    return any(part.lower() in _TB_DIR_PARTS for part in p.parts[:-1])


def _instantiates(text: str, module: str) -> bool:
    return re.search(r"(?<![\w$.`])%s\s*(#\s*\(|[A-Za-z_\\][\w$\[\]:]*\s*\()" % re.escape(module),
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
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = sorted(d for d in dirnames if d not in (".git", "node_modules", ".github"))
            for fn in sorted(filenames):
                p = Path(dirpath) / fn
                suffix = p.suffix.lower()
                is_hdl = suffix in (".v", ".sv")
                if not (is_hdl or fn == "Makefile" or suffix in (".py", ".mk")):
                    continue
                if len(self.entries) >= max_files:
                    self.status = "truncated"
                    return
                try:
                    if p.stat().st_size > max_bytes:
                        continue
                    text = p.read_text(errors="ignore")
                except OSError:
                    continue
                rel = str(p.relative_to(self.root))
                if is_hdl:
                    body = _LINE_COMMENT.sub("", _BLOCK_COMMENT.sub("", text))
                    named = is_testbench_path(rel)
                    stimulus = bool(_TB_STIMULUS.search(body))
                    if not (named or stimulus):
                        continue            # plain design code can never be a testbench
                    self.entries.append({"rel": rel, "path": str(p.resolve()), "kind": "hdl",
                                         "text": body, "named": named, "stimulus": stimulus})
                elif fn == "Makefile" or suffix == ".mk":
                    if "TOPLEVEL" in text:
                        self.entries.append({"rel": rel, "path": str(p.resolve()),
                                             "kind": "make", "text": text})
                elif "cocotb" in text:
                    self.entries.append({"rel": rel, "path": str(p.resolve()),
                                         "kind": "py", "text": text})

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
        make_top = re.compile(r"(?m)^\s*(?:export\s+)?TOPLEVEL\s*[:?+]?=\s*%s\s*$" % re.escape(top))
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
        out["files"] = sorted(out["files"])[:20]
        out["unrelated"] = sorted(out["unrelated"])[:20]
        # a truncated scan that found nothing proves nothing
        out["has_testbench"] = True if out["files"] else (None if self.status == "truncated" else False)
        return out


def find_testbenches(repo_dir, top: str, bundle_paths=()) -> dict:
    """One-off form of TestbenchIndex(repo_dir).for_top(top, bundle_paths)."""
    return TestbenchIndex(repo_dir).for_top(top, bundle_paths)


# ---------------------------------------------------------------- hard macros

_LEF_MACRO = re.compile(r"(?m)^\s*MACRO\s+(\S+)(.*?)^\s*END\s+\1\b", re.S)


def load_macro_catalog(platform: str, orfs_root=None) -> dict[str, dict]:
    """Hard macros this platform ships: name -> {lef, lib}.

    A macro is a LEF `MACRO` of `CLASS BLOCK` that has a liberty file of the same
    stem beside it (platforms/<p>/lef + lib, and platforms/sky130ram/<name>/ for
    the sky130 platforms). Only these can be bound at synthesis, so only these
    can ever be counted as hard-macro instances.
    """
    root = Path(orfs_root or os.environ.get("ORFS_ROOT") or "")
    plat = root / "flow" / "platforms"
    if not platform or not plat.is_dir():
        return {}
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
                    catalog[m.group(1)] = {"lef": str(lef), "lib": str(libs[0])}
    return catalog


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
    if top is None or top not in modules:
        used = {m for c in modules.values() for m in c}
        roots = [n for n in modules if n not in used]
        top = roots[0] if len(roots) == 1 else (top if top in modules else next(iter(modules)))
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

# cells per RTL line: [low, typical, high]. The spread is real -- an 8-line
# registered 32x32 multiplier maps to ~3100 nangate45 cells (389 per line), and
# a generate loop or inferred register file goes higher -- so the prior is
# deliberately wide: on its own it only rules out the absurd, and it narrows
# solely on this corpus's OWN measured designs (calibrate()). What the typical
# value buys is ORDER: candidates nearest the wanted range are synthesized first.
PRIOR_CELLS_PER_LOC = (0.05, 4.0, 1000.0)
MIN_CALIBRATION_ROWS = 30


@dataclass(frozen=True)
class CellPredictor:
    low: float = PRIOR_CELLS_PER_LOC[0]
    typical: float = PRIOR_CELLS_PER_LOC[1]
    high: float = PRIOR_CELLS_PER_LOC[2]
    samples: int = 0
    source: str = "prior"

    @classmethod
    def calibrate(cls, pairs) -> "CellPredictor":
        """pairs: iterable of (rtl_loc, cells) from already-synthesized designs.

        With enough of them the band becomes the observed 1%..99% ratio range,
        widened 2x each side and never narrower than a decade around the median.
        """
        ratios = sorted(c / l for l, c in pairs if l and c and l > 0 and c > 0)
        if len(ratios) < MIN_CALIBRATION_ROWS:
            return cls(samples=len(ratios))

        def q(f: float) -> float:
            return ratios[min(len(ratios) - 1, max(0, int(round(f * (len(ratios) - 1)))))]
        med = q(0.5)
        low = min(q(0.01) / 2.0, med / math.sqrt(10))
        high = max(q(0.99) * 2.0, med * math.sqrt(10))
        return cls(low=low, typical=med, high=high, samples=len(ratios), source="calibrated")

    def band(self, rtl_loc: int) -> tuple[int, int, int]:
        return (int(rtl_loc * self.low), int(round(rtl_loc * self.typical)),
                int(math.ceil(rtl_loc * self.high)))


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
            reasons.append(_one("macros", UNKNOWN, "platform macros not checked", basis="predicted"))
        elif spec.macros == "none" and refs:
            reasons.append(_one("macros", REJECT, "instantiates platform macro(s) %s"
                                % ", ".join(refs[:4]), basis="predicted"))
        elif spec.macros == "none":
            # nothing undefined => nothing can be bound as a macro => exactly 0
            reasons.append(_one("macros", PASS if complete else UNKNOWN,
                                "no platform macro instantiated", basis="sound" if complete else "predicted"))
        elif not refs:
            reasons.append(_one("macros", REJECT, "instantiates no platform macro, so the netlist "
                                "will hold 0 hard macros", basis="sound"))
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
                reasons.append(_one("cells", UNKNOWN, "about %d cells predicted (%d..%d); exact after "
                                    "synthesis" % (typical, low, high), basis="predicted",
                                    predicted_cells=[low, typical, high]))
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
    if spec.macros == "none" and metrics.get("macro_refs"):
        rank += 3.0
    if spec.testbench == "required" and metrics.get("has_testbench") is False:
        rank += 3.0
    return rank


# ---------------------------------------------------------------- stage 3: netlist


def post_synth_verdict(spec: FilterSpec, cells: int | None, macro_count: int | None) -> dict:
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
    return combine(reasons)


# ---------------------------------------------------------------- stage 0: query

# Conservative bytes-per-line bounds. On disk, RTL runs ~25-40 bytes per
# non-empty line; these bounds are 2.5x either side of that so a decision made
# from a byte count is never wrong about the line count.
BYTES_PER_LOC = (12.0, 33.0, 80.0)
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
    macro_hints: list[str] = []
    for path, size in entries:
        p = Path(path)
        low_parts = [x.lower() for x in p.parts]
        if any(x in _SKIP_DIR_PARTS for x in low_parts[:-1]):
            continue
        suffix = p.suffix.lower()
        if suffix in (".lef", ".lib", ".gds") or re.search(r"(sram|fakeram|_ram_macro)", p.name.lower()):
            macro_hints.append(path)
        if suffix not in HDL_SUFFIXES + (".py", ".cpp", ".cc"):
            continue
        if is_testbench_path(path):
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
    lo_bpl, mid_bpl, hi_bpl = BYTES_PER_LOC
    truncated = tree.get("truncated")
    if tree.get("hdl_files", 0) == 0 and not truncated:
        reasons.append(_one("rtl", REJECT, "no HDL design file in the repository", basis="exact"))
        return {**combine(reasons), "fit": 0.0, "est_rtl_loc": 0}
    pred = predictor or CellPredictor()
    min_loc = effective_min_rtl_loc(spec, pred)
    max_loc = spec.max_rtl_loc
    if spec.max_cells is not None:
        implied_hi = rtl_loc_bounds_for_cells(spec, pred)[1]
        max_loc = implied_hi if max_loc is None else min(max_loc, implied_hi)
    total_loc_hi = tree["hdl_bytes"] / lo_bpl            # the whole repository as ONE design
    smallest_loc_lo = tree["smallest_file_bytes"] / hi_bpl
    est_loc = int(tree["hdl_bytes"] / mid_bpl)
    if min_loc is not None or max_loc is not None:
        wanted = _range_text(min_loc, max_loc)
        if min_loc is not None and total_loc_hi < min_loc and not truncated:
            reasons.append(_one("rtl_loc", REJECT,
                                "all %d HDL files together are about %d lines (at most %d), wanted %s"
                                % (tree["hdl_files"], est_loc, int(total_loc_hi), wanted), basis="sound"))
        elif max_loc is not None and smallest_loc_lo > max_loc and not truncated:
            reasons.append(_one("rtl_loc", REJECT,
                                "the smallest HDL file alone is at least %d lines, wanted %s"
                                % (int(smallest_loc_lo), wanted), basis="sound"))
        else:
            reasons.append(_one("rtl_loc", UNKNOWN, "about %d lines of HDL in %d files; per-design "
                                "lines are exact after download" % (est_loc, tree["hdl_files"]),
                                basis="predicted"))
    if spec.testbench_active:
        n_tb = tree.get("testbench_file_count", 0)
        if truncated:
            reasons.append(_one("testbench", UNKNOWN, "file listing truncated", basis="predicted"))
        elif spec.testbench == "required" and n_tb == 0:
            reasons.append(_one("testbench", REJECT, "no testbench-like file anywhere in the "
                                "repository", basis="sound"))
        elif spec.testbench == "required":
            reasons.append(_one("testbench", UNKNOWN, "%d testbench-like file(s); whether one drives "
                                "the chosen design is exact after download" % n_tb, basis="predicted"))
        elif n_tb == 0:
            reasons.append(_one("testbench", PASS, "no testbench-like file", basis="sound"))
        else:
            reasons.append(_one("testbench", UNKNOWN, "%d testbench-like file(s); a design they do "
                                "not drive still qualifies" % n_tb, basis="predicted"))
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
        fit = 0.0
    if spec.macros == "required":
        fit *= 1.0 if tree.get("macro_hints") else 0.5
    elif spec.macros == "none" and tree.get("macro_hints"):
        fit *= 0.7
    return {**combine(reasons), "fit": round(fit, 3), "est_rtl_loc": est_loc}


def is_design_hdl(path: str) -> bool:
    return Path(path).suffix.lower() in HDL_SUFFIXES and not is_testbench_path(path)

