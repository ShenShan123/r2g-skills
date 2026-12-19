#!/usr/bin/env python3
"""Signoff plumbing for designs with hard macros (fakeram45, sky130 SRAM, ...).

Two defects surface on EVERY macro design unless handled, and neither is the
design's fault (references/failure-patterns.md, "Hard-macro designs: placement
blockages in the GDS + macro masters missing from the LVS CDL"):

  lyt   The platform KLayout tech (.lyt) asks the DEF reader to PRODUCE the DEF's
        placement blockages on a layer named PLACEMENT_BLK that the layer map
        does not carry. KLayout then picks a free layer number for it, and on
        nangate45 that number is 24/0 = via7: every macro halo becomes a giant
        via7 polygon in 6_final.gds and the deck reports VIA7.3/VIA7.4 on it.
        `lyt` writes a copy of the tech with placement-blockage output off.

  cdl   OpenROAD's write_cdl needs a .SUBCKT for every master in the design
        ([ERROR ODB-0287] otherwise) and the platform CDL lists standard cells
        only. `cdl` appends one empty .SUBCKT per macro master, pins in LEF
        order. An abstract macro (LEF + liberty, empty GDS cell) is then a black
        box on both sides, which is all an abstract macro can be.

Both subcommands print a one-line JSON result and exit 0; `changed`/`stubs`
tells the caller whether there is anything to pass to make.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

_ASSIGN_RE = r"^[ \t]*(?:override[ \t]+)?(?:export[ \t]+)?{name}[ \t]*[:+?]?=[ \t]*(.*)$"


def config_value(config_mk: Path, name: str) -> str:
    """Joined value of every assignment to `name` (continuation lines folded)."""
    try:
        text = config_mk.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""
    text = re.sub(r"\\\r?\n", " ", text)
    vals = re.findall(_ASSIGN_RE.format(name=re.escape(name)), text, flags=re.M)
    return " ".join(v.split("#", 1)[0].strip() for v in vals).strip()


def expand(value: str, platform_dir: str, platform: str) -> str:
    return (value.replace("$(PLATFORM_DIR)", platform_dir).replace("${PLATFORM_DIR}", platform_dir)
            .replace("$(PLATFORM)", platform).replace("${PLATFORM}", platform))


def macro_lefs(config_mk: Path, platform_dir: str, platform: str) -> list[Path]:
    out = []
    for tok in expand(config_value(config_mk, "ADDITIONAL_LEFS"), platform_dir, platform).split():
        p = Path(tok)
        if p.is_file() and p not in out:
            out.append(p)
    return out


def lef_macros(lef: Path) -> list[tuple[str, list[str]]]:
    """[(macro name, [pin names in file order])] for every MACRO in a LEF."""
    text = lef.read_text(encoding="utf-8", errors="ignore")
    out = []
    for m in re.finditer(r"^[ \t]*MACRO[ \t]+(\S+)(.*?)^[ \t]*END[ \t]+\1[ \t]*$", text, flags=re.M | re.S):
        pins = re.findall(r"^[ \t]*PIN[ \t]+(\S+)", m.group(2), flags=re.M)
        out.append((m.group(1), pins))
    return out


def cdl_subckts(cdl: Path) -> set[str]:
    try:
        text = cdl.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return set()
    return {n.lower() for n in re.findall(r"^[ \t]*\.subckt[ \t]+(\S+)", text, flags=re.M | re.I)}


def build_cdl(base: Path, lefs: list[Path], out: Path) -> dict:
    have = cdl_subckts(base)
    stubs, skipped = [], []
    for lef in lefs:
        for name, pins in lef_macros(lef):
            if name.lower() in have:
                skipped.append(name)
                continue
            have.add(name.lower())
            stubs.append((name, pins, lef))
    if not stubs:
        return {"stubs": [], "already_defined": skipped, "out": ""}
    body = base.read_text(encoding="utf-8", errors="ignore")
    if not body.endswith("\n"):
        body += "\n"
    # One card per line: every CDL reader takes a long line, while '+' continuation
    # support differs between OpenROAD's write_cdl, KLayout and Netgen.
    parts = [body, "\n* --- r2g: black-box entries for hard macros (pins in LEF order) ---\n"]
    for name, pins, lef in stubs:
        parts.append(f"* {name}: from {lef.name}\n{' '.join(['.SUBCKT', name, *pins])}\n.ENDS {name}\n")
    out.parent.mkdir(parents=True, exist_ok=True)
    new = "".join(parts)
    if not (out.is_file() and out.read_text(encoding="utf-8", errors="ignore") == new):
        tmp = out.with_name(out.name + f".tmp{os.getpid()}")
        tmp.write_text(new, encoding="utf-8")
        os.replace(tmp, out)
    return {"stubs": [n for n, _, _ in stubs], "already_defined": skipped, "out": str(out)}


def patch_lyt(template: Path, out: Path) -> dict:
    text = template.read_text(encoding="utf-8", errors="ignore")
    m = re.search(r"<produce-placement-blockages>\s*true\s*</produce-placement-blockages>", text)
    if not m:
        return {"changed": False, "reason": "tech does not produce placement blockages", "out": ""}
    layer = re.search(r"<placement-blockage-layer>([^<]*)</placement-blockage-layer>", text)
    name = (layer.group(1).strip() if layer else "") or "PLACEMENT_BLK"
    maps = " ".join(re.findall(r"<layer-map>(.*?)</layer-map>", text, flags=re.S))
    if re.search(rf"'{re.escape(name)}\s*:", maps):
        return {"changed": False, "reason": f"{name} is mapped explicitly", "out": ""}
    new = text[:m.start()] + "<produce-placement-blockages>false</produce-placement-blockages>" + text[m.end():]
    out.parent.mkdir(parents=True, exist_ok=True)
    # Rewrite only on a content change: the file is a make prerequisite of the
    # GDS, and a fresh mtime on every call would re-merge an unchanged layout.
    if not (out.is_file() and out.read_text(encoding="utf-8", errors="ignore") == new):
        tmp = out.with_name(out.name + f".tmp{os.getpid()}")
        tmp.write_text(new, encoding="utf-8")
        os.replace(tmp, out)
    return {"changed": True, "layer": name, "out": str(out)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("cdl", "lyt", "has-macros"):
        sp = sub.add_parser(name)
        sp.add_argument("--config", required=True, type=Path, help="the project's constraints/config.mk")
        sp.add_argument("--platform-dir", required=True)
        sp.add_argument("--platform", default="")
        if name == "cdl":
            sp.add_argument("--base", required=True, type=Path, help="CDL the stubs are appended to")
        if name == "lyt":
            sp.add_argument("--template", required=True, type=Path, help="the platform .lyt")
        if name != "has-macros":
            sp.add_argument("--out", required=True, type=Path)
    a = ap.parse_args(argv)
    platform = a.platform or Path(a.platform_dir).name
    lefs = macro_lefs(a.config, a.platform_dir, platform)
    if a.cmd == "has-macros":
        res = {"macro_lefs": [str(p) for p in lefs]}
    elif not lefs:
        res = {"stubs": [], "changed": False, "reason": "config.mk names no ADDITIONAL_LEFS", "out": ""}
    elif a.cmd == "cdl":
        if not a.base.is_file():
            res = {"stubs": [], "reason": f"base CDL not found: {a.base}", "out": ""}
        else:
            res = build_cdl(a.base, lefs, a.out)
    else:
        if not a.template.is_file():
            res = {"changed": False, "reason": f"tech file not found: {a.template}", "out": ""}
        else:
            res = patch_lyt(a.template, a.out)
    print(json.dumps(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
