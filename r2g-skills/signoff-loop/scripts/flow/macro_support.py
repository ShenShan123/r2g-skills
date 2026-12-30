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

  pdn   A platform power-grid script serves the macros its authors had in
        mind. The sky130 platform SRAMs (platforms/sky130ram) name their supply
        pins vdd/gnd and expose them as met3 squares; the sky130hd script
        connects VPWR/VGND-style names and joins macro pins on met4 only, so the
        macro is left unpowered and pdngen stops with PDN-0217 "No grid found
        with name: CORE_macro_grid_1". `pdn` writes a wrapper that connects the
        macro's own supply pin names, sources the platform script unchanged,
        then gives each macro grid straps on the layer above the pins and the
        via connection down to them.

  lef   A macro's LEF is all the router and pdngen know of its metal, and the
        platform SRAMs' LEFs leave part of it out (all of met4, 8-13% of
        met1-met3 on sky130_sram_1rw1r_44x64_8). `lef` runs macro_lef_obs.py
        under KLayout for every macro that ships a real GDS and returns the
        ADDITIONAL_LEFS value with the completed copies swapped in.

  drc-diff  A logic-rule deck cannot judge an SRAM's interior (54,823 markers
        on a 1.2k-cell design, every one inside the macro). The design's DRC is
        what it ADDS to what its macros report standing alone: `drc-diff`
        removes from the design's report every marker that the macro-only run
        (macro_only_gds.py) also has, and appends the design-on-macro-metal
        overlaps macro_overlap.py found.

Every subcommand prints a one-line JSON result and exits 0; `changed`/`stubs`/
`out` tells the caller whether there is anything to pass to make.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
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


def macro_gds(config_mk: Path, platform_dir: str, platform: str) -> list[Path]:
    out = []
    for tok in expand(config_value(config_mk, "ADDITIONAL_GDS"), platform_dir, platform).split():
        p = Path(tok)
        if p.is_file() and p not in out:
            out.append(p)
    return out


def macro_table(config_mk: Path, platform_dir: str, platform: str) -> list[dict]:
    """One row per macro master the design binds: its LEF and, when the macro
    ships a real layout, its GDS (matched on the file stem)."""
    gds = {p.stem: p for p in macro_gds(config_mk, platform_dir, platform)}
    rows = []
    for lef in macro_lefs(config_mk, platform_dir, platform):
        for name, _ in lef_macros(lef):
            rows.append({"master": name, "lef": str(lef), "gds": str(gds[name]) if name in gds else ""})
    return rows


def platform_view(platform_dir: str, platform: str, key: str) -> Path:
    cfg = Path(platform_dir) / "config.mk"
    value = expand(config_value(cfg, key), platform_dir, platform).strip()
    if platform == "gf180":
        for option in ("METAL_OPTION", "KVALUE", "TRACK_OPTION"):
            setting = os.environ.get(option, config_value(cfg, option))
            if not re.fullmatch(r"[A-Za-z0-9_]+", setting):
                return Path()
            value = value.replace("$(" + option + ")", setting)
    return Path(value)


def routing_layer_map(platform_dir: str, platform: str) -> dict[str, str]:
    """{LEF routing layer: "layer/datatype"} as the platform's own DEF-to-GDS
    step writes it: the KLayout tech's layer map, keyed by the layer name plus
    the tech's routing suffix, limited to the layers the router may use
    (MIN_ROUTING_LAYER..MAX_ROUTING_LAYER of the platform config). sky130's li1
    is a routing layer in the tech LEF and below MIN_ROUTING_LAYER: no design
    wire can be on it over a macro, and declaring a macro's li1 cost 705,000
    rectangles on the largest platform SRAM. Empty when the platform files do
    not say."""
    cfg = Path(platform_dir) / "config.mk"
    lyt = platform_view(platform_dir, platform, "KLAYOUT_TECH_FILE")
    tlef = platform_view(platform_dir, platform, "TECH_LEF")
    if not (lyt.is_file() and tlef.is_file()):
        return {}
    routing = [m.group(1) for m in re.finditer(
        r"^[ \t]*LAYER[ \t]+(\S+)[ \t]*$(.*?)^[ \t]*END[ \t]+\1[ \t]*$",
        tlef.read_text(encoding="utf-8", errors="ignore"), flags=re.M | re.S)
        if re.search(r"^[ \t]*TYPE[ \t]+ROUTING\b", m.group(2), flags=re.M)]
    lo = expand(config_value(cfg, "MIN_ROUTING_LAYER"), platform_dir, platform).strip()
    hi = expand(config_value(cfg, "MAX_ROUTING_LAYER"), platform_dir, platform).strip()
    if lo in routing:
        routing = routing[routing.index(lo):]
    if hi in routing:
        routing = routing[:routing.index(hi) + 1]
    text = lyt.read_text(encoding="utf-8", errors="ignore")
    sfx = re.search(r"<routing-suffix(?:-string)?>([^<]*)</routing-suffix(?:-string)?>", text)
    suffix = sfx.group(1).strip() if sfx else ""
    entries = {}
    for body in re.findall(r"<layer-map>(.*?)</layer-map>", text, flags=re.S):
        for name, layer, dt in re.findall(r"'([^':]+?)\s*:\s*(\d+)/(\d+)'", body):
            entries.setdefault(name.strip(), f"{layer}/{dt}")
    if platform == "gf180" and not suffix:
        # The GF180 technology maps signal and special routes explicitly.
        return {name: entries[name + ".NET"] for name in routing if name + ".NET" in entries
                and entries[name + ".NET"] == entries.get(name + ".SPNET")}
    return {name: entries[name + suffix] for name in routing if name + suffix in entries}


def complete_lefs(config_mk: Path, platform_dir: str, platform: str, klayout: str, out_dir: Path) -> dict:
    """ADDITIONAL_LEFS with every real-layout macro's LEF completed from its GDS."""
    rows = macro_table(config_mk, platform_dir, platform)
    lefs = [str(p) for p in macro_lefs(config_mk, platform_dir, platform)]
    real = [r for r in rows if r["gds"]]
    if not real:
        return {"lefs": "", "reason": "no macro with a layout of its own (ADDITIONAL_GDS)"}
    layers = routing_layer_map(platform_dir, platform)
    if not layers:
        return {"lefs": "", "reason": "platform files do not give the routing layers' GDS numbers"}
    if not klayout:
        return {"lefs": "", "reason": "KLayout not available", "unchecked": [r["master"] for r in real]}
    script = Path(__file__).with_name("macro_lef_obs.py")
    layer_arg = ",".join(f"{k}={v}" for k, v in layers.items())
    out_dir.mkdir(parents=True, exist_ok=True)
    completed, notes, swap = [], {}, {}
    for row in real:
        lef, gds = Path(row["lef"]), Path(row["gds"])
        if len(lef_macros(lef)) != 1:
            notes[row["master"]] = "LEF holds more than one macro"
            continue
        out = out_dir / f"{row['master']}.lef"
        stamp = out.with_name(out.name + ".stamp")
        key = hashlib.sha256("|".join([
            str(lef), str(lef.stat().st_size), str(lef.stat().st_mtime_ns),
            str(gds), str(gds.stat().st_size), str(gds.stat().st_mtime_ns),
            layer_arg, hashlib.sha256(script.read_bytes()).hexdigest()]).encode()).hexdigest()
        cached = None
        if stamp.is_file():
            try:
                cached = json.loads(stamp.read_text())
            except ValueError:
                cached = None
        if not (cached and cached.get("key") == key and (not cached.get("out") or out.is_file())):
            tmp = out.with_name(out.name + f".tmp{os.getpid()}")
            env = dict(os.environ, QT_QPA_PLATFORM=os.environ.get("QT_QPA_PLATFORM", "offscreen"))
            try:
                r = subprocess.run([klayout, "-zz", "-r", str(script), "-rd", f"gds={gds}", "-rd", f"lef={lef}",
                                    "-rd", f"cell={row['master']}", "-rd", f"layers={layer_arg}",
                                    "-rd", f"out_lef={tmp}"], capture_output=True, text=True, timeout=3600, env=env)
                line = next((x for x in reversed(r.stdout.splitlines()) if x.startswith("{")), "")
                info = json.loads(line) if line else {"reason": (r.stderr or r.stdout).strip()[-300:] or "no output"}
            except (OSError, subprocess.SubprocessError, ValueError) as e:
                info = {"reason": f"KLayout run failed: {e}"}
            if info.get("out") and tmp.is_file():
                os.replace(tmp, out)
                info["out"] = str(out)
            else:
                tmp.unlink(missing_ok=True)
                info["out"] = ""
            cached = {"key": key, **info}
            stamp.write_text(json.dumps(cached))
        if cached.get("out"):
            swap[str(lef)] = cached["out"]
            completed.append({"master": row["master"], "obs": cached.get("added", {}),
                              "pin_geometry": cached.get("pin_geometry", {})})
        else:
            notes[row["master"]] = cached.get("reason", "")
    if not swap:
        return {"lefs": "", "reason": "nothing to complete", "notes": notes}
    return {"lefs": " ".join(swap.get(x, x) for x in lefs), "completed": completed, "notes": notes}


def unique_gds(config_mk: Path, platform_dir: str, platform: str, klayout: str, out_dir: Path) -> dict:
    """ADDITIONAL_GDS with every macro GDS replaced by a copy whose sub-cells are
    named <master>__<name> (macro_gds_unique.py), so that no two macros share a
    cell name when ORFS merges them into the final GDS. Cached like complete_lefs."""
    rows = [r for r in macro_table(config_mk, platform_dir, platform) if r["gds"]]
    gds_all = [str(p) for p in macro_gds(config_mk, platform_dir, platform)]
    if not rows:
        return {"gds": "", "reason": "no macro with a layout of its own (ADDITIONAL_GDS)"}
    if not klayout:
        return {"gds": "", "reason": "KLayout not available", "unchecked": [r["master"] for r in rows]}
    script = Path(__file__).with_name("macro_gds_unique.py")
    out_dir.mkdir(parents=True, exist_ok=True)
    swap, notes, renamed = {}, {}, {}
    for row in rows:
        gds = Path(row["gds"])
        out = out_dir / f"{row['master']}.gds"
        stamp = out.with_name(out.name + ".stamp")
        key = hashlib.sha256("|".join([
            str(gds), str(gds.stat().st_size), str(gds.stat().st_mtime_ns), row["master"],
            hashlib.sha256(script.read_bytes()).hexdigest()]).encode()).hexdigest()
        try:
            cached = json.loads(stamp.read_text()) if stamp.is_file() else None
        except ValueError:
            cached = None
        if not (cached and cached.get("key") == key and (not cached.get("out") or out.is_file())):
            tmp = out.with_name(out.stem + f".tmp{os.getpid()}.gds")
            env = dict(os.environ, QT_QPA_PLATFORM=os.environ.get("QT_QPA_PLATFORM", "offscreen"))
            try:
                r = subprocess.run([klayout, "-zz", "-r", str(script), "-rd", f"gds={gds}",
                                    "-rd", f"cell={row['master']}", "-rd", f"out_gds={tmp}"],
                                   capture_output=True, text=True, timeout=3600, env=env)
                line = next((x for x in reversed(r.stdout.splitlines()) if x.startswith("{")), "")
                info = json.loads(line) if line else {"reason": (r.stderr or r.stdout).strip()[-300:] or "no output"}
            except (OSError, subprocess.SubprocessError, ValueError) as e:
                info = {"reason": f"KLayout run failed: {e}"}
            if info.get("out") and tmp.is_file():
                os.replace(tmp, out)
                info["out"] = str(out)
            else:
                tmp.unlink(missing_ok=True)
                info["out"] = ""
            cached = {"key": key, **info}
            stamp.write_text(json.dumps(cached))
        if cached.get("out"):
            swap[str(gds)] = cached["out"]
            renamed[row["master"]] = cached.get("renamed", 0)
        else:
            notes[row["master"]] = cached.get("reason", "")
    if not swap:
        return {"gds": "", "reason": "no macro GDS could be rewritten", "notes": notes}
    return {"gds": " ".join(swap.get(x, x) for x in gds_all), "renamed": renamed, "notes": notes}


_OBS_BLOCK = re.compile(r"^([ \t]*OBS[ \t]*\n)(.*?)(^[ \t]*END[ \t]*\n)", re.M | re.S)


def _keep_obs_layers(body: str, keep: set[str]) -> str:
    """The OBS body with only the LAYER groups whose layer is in `keep`."""
    out, cur = [], None
    for line in body.splitlines(keepends=True):
        m = re.match(r"[ \t]*LAYER[ \t]+(\S+)", line)
        if m:
            cur = m.group(1)
        if cur in keep:
            out.append(line)
    return "".join(out)


def lvs_lefs(lefs: list[Path], out_dir: Path) -> list[str]:
    """Copies of the macro LEFs for Magic's LVS extract: OBS kept only on the
    layers that carry the macro's supply pins.

    Magic reads a macro from its LEF so that LVS compares it by its pins, and
    painting obstructions is what Magic's LEF reader is slow at: the 103 MB LEF
    of sky130_sram_1rw1r_128x256_8 (1.8 M OBS rectangles) was still being read
    after an hour. Dropping ALL the OBS is wrong, though: without the
    obstruction on the supply-pin layer (met3 on the sky130 SRAMs) Magic's
    extraction joined the macro's VDD and VSS (pktbuf/RISC-V SoC, 2026-12-19,
    nets 3287 vs 3285). Keeping that layer's OBS keeps them apart and still
    reads in 0.45 s. A LEF whose supply-pin layers are unknown, or that has
    no OBS to drop, is used as it is. Rewritten only when the source changes."""
    out = []
    for lef in lefs:
        lef = Path(lef)
        text = lef.read_text(encoding="utf-8", errors="ignore")
        keep = {layer for pins in lef_supply_pins(lef).values()
                for pin in pins.values() for layer in pin["layers"]}
        if not keep:
            out.append(str(lef))
            continue
        stripped = _OBS_BLOCK.sub(lambda m: m.group(1) + _keep_obs_layers(m.group(2), keep) + m.group(3), text)
        if stripped == text:
            out.append(str(lef))
            continue
        dest = Path(out_dir) / f"{lef.stem}.lvs.lef"
        dest.parent.mkdir(parents=True, exist_ok=True)
        _write_if_changed(dest, stripped)
        out.append(str(dest))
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


def lef_supply_pins(lef: Path) -> dict[str, dict[str, dict]]:
    """{macro: {pin: {"use": "POWER"|"GROUND", "layers": [...]}}} for each MACRO."""
    text = lef.read_text(encoding="utf-8", errors="ignore")
    out: dict[str, dict[str, dict]] = {}
    for m in re.finditer(r"^[ \t]*MACRO[ \t]+(\S+)(.*?)^[ \t]*END[ \t]+\1[ \t]*$", text, flags=re.M | re.S):
        pins = {}
        for p in re.finditer(r"^[ \t]*PIN[ \t]+(\S+)(.*?)^[ \t]*END[ \t]+\1[ \t]*$", m.group(2), flags=re.M | re.S):
            use = re.search(r"\bUSE[ \t]+(POWER|GROUND)\b", p.group(2), flags=re.I)
            if use:
                layers = list(dict.fromkeys(re.findall(r"^[ \t]*LAYER[ \t]+(\S+)", p.group(2), flags=re.M)))
                pins[p.group(1)] = {"use": use.group(1).upper(), "layers": layers}
        out[m.group(1)] = pins
    return out


def _tcl_arg(line: str, flag: str) -> str:
    """Value of `-flag {value}` / `-flag value` in one Tcl command, else ''."""
    m = re.search(rf"(?<![\w-])-{flag}[ \t]+(?:\{{([^}}]*)\}}|\"([^\"]*)\"|(\S+))", line)
    return next((g for g in m.groups() if g is not None), "").strip() if m else ""


def parse_pdn(text: str) -> dict:
    """What a pdngen script declares: supply nets with their pin patterns, the
    macro grids with the layer pairs they connect, the non-followpin straps."""
    text = re.sub(r"\\\r?\n", " ", text)
    nets = {"POWER": "", "GROUND": ""}
    patterns: dict[str, list[str]] = {}
    macro_grids: dict[str, list[tuple[str, str]]] = {}
    grids: set[str] = set()
    straps: dict[str, dict[str, str]] = {}
    connects: list[tuple[str, tuple[str, str]]] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("add_global_connection"):
            net, pat = _tcl_arg(line, "net"), _tcl_arg(line, "pin_pattern")
            if net and pat:
                patterns.setdefault(net, []).append(pat)
            if net and re.search(r"(?<![\w-])-power\b", line):
                nets["POWER"] = nets["POWER"] or net
            if net and re.search(r"(?<![\w-])-ground\b", line):
                nets["GROUND"] = nets["GROUND"] or net
        elif line.startswith("define_pdn_grid"):
            name = _tcl_arg(line, "name")
            if name:
                grids.add(name)
                if re.search(r"(?<![\w-])-macro\b", line):
                    macro_grids.setdefault(name, [])
        elif line.startswith("add_pdn_stripe"):
            if not re.search(r"(?<![\w-])-followpins\b", line):
                layer = _tcl_arg(line, "layer")
                if layer and _tcl_arg(line, "grid") not in macro_grids:
                    straps.setdefault(layer, {k: _tcl_arg(line, k) for k in ("width", "pitch", "offset", "spacing")})
        elif line.startswith("add_pdn_connect"):
            pair = _tcl_arg(line, "layers").split()
            if len(pair) == 2:
                connects.append((_tcl_arg(line, "grid"), (pair[0], pair[1])))
    for grid, pair in connects:
        if grid in macro_grids:
            macro_grids[grid].append(pair)
    return {"nets": nets, "patterns": patterns, "macro_grids": macro_grids, "straps": straps}


def _pattern_matches(pattern: str, pin: str) -> bool:
    try:
        return re.search(pattern, pin) is not None
    except re.error:
        return pattern == pin


def _write_if_changed(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not (path.is_file() and path.read_text(encoding="utf-8", errors="ignore") == text):
        tmp = path.with_name(path.name + f".tmp{os.getpid()}")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)


# pdngen does not cut a macro grid's straps around that macro's OWN metal: on the
# sky130 platform SRAM 11 of the met4 straps ran along the macro's met4 wires for
# 12-23 um each -- power shorted into the macro. A block-level routing
# obstruction does cut them, so the macro's obstructions on the strap layer are
# copied to the block (grown by the layer spacing) for the length of pdngen and
# removed again by the POST_PDN_TCL file written next to this one.
_PDN_KEEPOUT_TCL = r"""# keep the macro-grid straps off the macros' own metal (removed again after pdngen)
if { ![info exists ::r2g_macro_pdn_obs] } { set ::r2g_macro_pdn_obs {} }
proc r2g_macro_pdn_point { orient ox oy x y } {
  switch -- $orient {
    R0 { set p [list $x $y] }
    R90 { set p [list [expr { -$y }] $x] }
    R180 { set p [list [expr { -$x }] [expr { -$y }]] }
    R270 { set p [list $y [expr { -$x }]] }
    MY { set p [list [expr { -$x }] $y] }
    MYR90 { set p [list [expr { -$y }] [expr { -$x }]] }
    MX { set p [list $x [expr { -$y }]] }
    MXR90 { set p [list $y $x] }
    default { error "r2g: macro orientation $orient not understood" }
  }
  return [list [expr { [lindex $p 0] + $ox }] [expr { [lindex $p 1] + $oy }]]
}
proc r2g_macro_pdn_keepout { layer_name } {
  set block [ord::get_db_block]
  set layer [[ord::get_db_tech] findLayer $layer_name]
  if { $layer == "NULL" } { return }
  set grow [$layer getSpacing]
  set n 0
  foreach inst [$block getInsts] {
    set master [$inst getMaster]
    if { ![$master isBlock] } { continue }
    set orient [$inst getOrient]
    lassign [$inst getOrigin] ox oy
    foreach obs [$master getObstructions] {
      set obs_layer [$obs getTechLayer]
      if { $obs_layer == "NULL" || [$obs_layer getName] != $layer_name } { continue }
      lassign [r2g_macro_pdn_point $orient $ox $oy [$obs xMin] [$obs yMin]] ax ay
      lassign [r2g_macro_pdn_point $orient $ox $oy [$obs xMax] [$obs yMax]] bx by
      lappend ::r2g_macro_pdn_obs [odb::dbObstruction_create $block $layer \
        [expr { min($ax, $bx) - $grow }] [expr { min($ay, $by) - $grow }] \
        [expr { max($ax, $bx) + $grow }] [expr { max($ay, $by) + $grow }]]
      incr n
    }
  }
  puts "r2g: $n keep-out rectangles on $layer_name for the macro power straps"
}
"""
_PDN_POST_TCL = r"""# r2g: generated by signoff-loop/scripts/flow/macro_support.py pdn -- do not edit.
# Removes the keep-out rectangles the macro PDN wrapper added for pdngen.
if { [info exists ::r2g_macro_pdn_obs] } {
  foreach r2g_obs $::r2g_macro_pdn_obs { odb::dbObstruction_destroy $r2g_obs }
  puts "r2g: removed [llength $::r2g_macro_pdn_obs] macro power-strap keep-out rectangles"
  unset ::r2g_macro_pdn_obs
}
"""


def build_pdn(template: Path, lefs: list[Path], out: Path, post_chain: str = "") -> dict:
    """Wrapper PDN script for macros the platform script leaves unpowered.

    Nothing is written (out == "") when the platform script already serves
    every macro: its global connections match the supply pin names and one of
    its macro-grid connections lands on a layer the pins are drawn on.
    """
    plan = parse_pdn(template.read_text(encoding="utf-8", errors="ignore"))
    nets, grids = plan["nets"], plan["macro_grids"]
    if not (nets["POWER"] and nets["GROUND"]):
        return {"out": "", "reason": "platform PDN script declares no -power/-ground net"}
    connect_lines, need_layers, masters = [], [], []
    for lef in lefs:
        for macro, pins in lef_supply_pins(lef).items():
            touched = False
            for pin, info in pins.items():
                net = nets[info["use"]]
                if not any(_pattern_matches(p, pin) for p in plan["patterns"].get(net, [])):
                    flag = "-power" if info["use"] == "POWER" else "-ground"
                    line = (f"add_global_connection -net {{{net}}} -inst_pattern {{.*}} "
                            f"-pin_pattern {{^{re.escape(pin)}$}} {flag}")
                    if line not in connect_lines:
                        connect_lines.append(line)
                    touched = True
                served = {layer for pairs in grids.values() for pair in pairs for layer in pair}
                if info["layers"] and not served.intersection(info["layers"]):
                    for layer in info["layers"]:
                        if layer not in need_layers:
                            need_layers.append(layer)
                    touched = True
            if touched and macro not in masters:
                masters.append(macro)
    if not connect_lines and not need_layers:
        return {"out": "", "reason": "platform PDN script already serves these macros"}
    grid_lines, skipped, strap_layers = [], [], []
    if need_layers:
        if not grids:
            return {"out": "", "reason": "platform PDN script defines no macro grid", "masters": masters,
                    "unserved_pin_layers": need_layers}
        for grid, pairs in grids.items():
            # the layer the platform joins macro pins on: the lower one of its pair
            strap_layer = pairs[0][0] if pairs else ""
            strap = plan["straps"].get(strap_layer)
            if not strap or not (strap.get("width") and strap.get("pitch")):
                skipped.append(grid)
                continue
            args = "".join(f" -{k} {{{strap[k]}}}" for k in ("width", "pitch", "offset", "spacing") if strap.get(k))
            grid_lines.append(f"add_pdn_stripe -grid {{{grid}}} -layer {{{strap_layer}}}{args}")
            if strap_layer not in strap_layers:
                strap_layers.append(strap_layer)
            for layer in need_layers:
                if layer != strap_layer:
                    grid_lines.append(f"add_pdn_connect -grid {{{grid}}} -layers {{{layer} {strap_layer}}}")
        if not grid_lines:
            return {"out": "", "reason": "no core strap to copy onto the macro grids", "masters": masters,
                    "unserved_pin_layers": need_layers}
    parts = ["# r2g: generated by signoff-loop/scripts/flow/macro_support.py pdn -- do not edit.\n"
             f"# Powers hard macros the platform script leaves unconnected: {', '.join(masters)}\n"
             "# (references/failure-patterns.md, \"Hard-macro designs\").\n"]
    if connect_lines:
        parts.append("# the macros' own supply pin names\n" + "\n".join(connect_lines) + "\n")
    parts.append(f"source {{{template}}}\n")
    post = ""
    if grid_lines:
        parts.append(f"# supply pins drawn on {', '.join(need_layers)}: straps above them and the vias down\n"
                     + "\n".join(grid_lines) + "\n")
        parts.append(_PDN_KEEPOUT_TCL + "".join(f"r2g_macro_pdn_keepout {{{layer}}}\n" for layer in strap_layers))
        post_path = out.with_name(out.stem + "_post.tcl")
        chain = f"source {{{post_chain}}}\n" if post_chain else ""
        _write_if_changed(post_path, _PDN_POST_TCL + chain)
        post = str(post_path)
    _write_if_changed(out, "".join(parts))
    return {"out": str(out), "post": post, "masters": masters, "global_connections": len(connect_lines),
            "pin_layers": need_layers, "grids_without_strap": skipped}


OVERLAP_RULE = "r2g.macro_overlap"
_ROT = {"r0": (1, 0, 0, 1), "r90": (0, -1, 1, 0), "r180": (-1, 0, 0, -1), "r270": (0, 1, -1, 0),
        "m0": (1, 0, 0, -1), "m45": (0, 1, 1, 0), "m90": (-1, 0, 0, 1), "m135": (0, -1, -1, 0)}
_NUM = r"-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?"


def _parse_trans(text: str):
    """KLayout DCplxTrans string ("r180 *1 487.86,280.32") -> (a, b, c, d, dx, dy),
    with x' = a*x + b*y + dx and y' = c*x + d*y + dy; None when not understood."""
    text = (text or "").strip()
    rot = re.match(r"([rm]\d+)", text)
    disp = re.search(rf"({_NUM})\s*,\s*({_NUM})\s*$", text)
    mag = re.search(rf"\*\s*({_NUM})", text)
    if not rot or rot.group(1) not in _ROT or not disp:
        return None
    k = float(mag.group(1)) if mag else 1.0
    a, b, c, d = (k * v for v in _ROT[rot.group(1)])
    return (a, b, c, d, float(disp.group(1)), float(disp.group(2)))


def _rdb_cell_transforms(root) -> dict[str, list]:
    """{cell name: [transform to the top cell, ...]}; the top cell maps to identity.
    A deep-mode report lists each cell once with the placements it stands for."""
    out: dict[str, list] = {}
    cells = root.find("cells")
    for c in (cells if cells is not None else []):
        name = (c.findtext("name") or "").strip()
        refs = c.find("references")
        trans = []
        for r in (refs if refs is not None else []):
            trans.append(_parse_trans(r.findtext("trans")))
        out[name] = trans or [(1.0, 0.0, 0.0, 1.0, 0.0, 0.0)]
    return out


def _marker_boxes(item, transforms: dict) -> tuple[str, list]:
    """(rule, [bounding box in top-cell coordinates, 1 nm units, per placement]).
    A box is None when the cell's placement is not understood. The cell a
    deep-mode run files a marker under is an artifact of the hierarchy around it
    -- the same marker lands in the top cell in one run and in a subcell in
    another, or is listed once per hierarchy level -- so cells never enter the
    comparison; only where the violation is, and under which rule."""
    cat = (item.findtext("category") or "").strip().strip("'")
    cell = (item.findtext("cell") or "").strip()
    pts = [(float(x), float(y)) for v in item.iter("value")
           for x, y in re.findall(rf"({_NUM})\s*,\s*({_NUM})", v.text or "")]
    boxes = []
    for t in transforms.get(cell) or [None]:
        if t is None or not pts:
            boxes.append(None)
            continue
        a, b, c, d, dx, dy = t
        xs = [round((a * x + b * y + dx) * 1000) for x, y in pts]
        ys = [round((c * x + d * y + dy) * 1000) for x, y in pts]
        boxes.append((min(xs), min(ys), max(xs), max(ys)))
    return cat, boxes


_BIN = 20000        # 20 um buckets for the baseline index (1 nm units)
_TOL = 2            # nm: rounding slack between two runs' coordinates


def drc_diff(design: Path, baseline: Path, out: Path, overlaps: Path | None = None) -> dict:
    """The design's DRC markers minus what its macros report standing alone.

    `baseline` is the same deck run on the macro-only layout (macro_only_gds.py:
    the same top cell, the same placements, nothing the design owns). A design
    marker is the macro's own when a baseline marker of the SAME RULE covers it
    in top-cell coordinates: that spot already violates that rule without the
    design. Everything else stays -- a marker somewhere new, and a marker that
    reaches beyond what the macro shows alone -- so the comparison can only
    over-count against the design. Markers are not paired one to one: a
    deep-mode report lists one violation once per hierarchy level it is seen
    from, and that number differs between the two runs.

    Writes `out` (the design-owned markers, a valid report database) and
    returns the counts.
    """
    from collections import Counter, defaultdict
    import xml.etree.ElementTree as ET
    base_root = ET.parse(str(baseline)).getroot()
    base_tr = _rdb_cell_transforms(base_root)
    index: dict = defaultdict(list)
    base_total = 0
    base_items = base_root.find("items")
    for el in (base_items if base_items is not None else []):
        if el.tag != "item":
            continue
        base_total += 1
        cat, boxes = _marker_boxes(el, base_tr)
        for box in boxes:
            if box is None:
                continue
            for gx in range(box[0] // _BIN, box[2] // _BIN + 1):
                for gy in range(box[1] // _BIN, box[3] // _BIN + 1):
                    index[(cat, gx, gy)].append(box)
    del base_root, base_items

    def covered(cat: str, box) -> bool:
        if box is None:
            return False
        for q in index.get((cat, box[0] // _BIN, box[1] // _BIN), ()):
            if q[0] - _TOL <= box[0] and q[1] - _TOL <= box[1] and box[2] <= q[2] + _TOL and box[3] <= q[3] + _TOL:
                return True
        return False

    tree = ET.parse(str(design))
    root = tree.getroot()
    tr = _rdb_cell_transforms(root)
    items = root.find("items")
    raw = kept = 0
    n_overlap = 0
    removed: Counter = Counter()
    for el in (list(items) if items is not None else []):
        if el.tag != "item":
            continue
        cat, boxes = _marker_boxes(el, tr)
        if cat == OVERLAP_RULE:      # a report already through a first pass: overlaps stay
            n_overlap += 1
            continue
        raw += 1
        # a marker standing for several placements is the macro's only if every one is
        if boxes and all(covered(cat, box) for box in boxes):
            removed[cat] += 1
            items.remove(el)
        else:
            kept += 1
    if overlaps is not None and overlaps.is_file():
        hits = json.loads(overlaps.read_text()).get("overlaps", [])
        if hits and items is not None:
            cats = root.find("categories")
            if cats is not None:
                cat = ET.SubElement(cats, "category")
                ET.SubElement(cat, "name").text = OVERLAP_RULE
                ET.SubElement(cat, "description").text = (
                    "design metal on hard-macro metal that is not a pin (a short a black-box LVS cannot see)")
                ET.SubElement(cat, "categories")
            top = (root.findtext("top-cell") or "").strip()
            for h in hits:
                x0, y0, x1, y1 = h["box"]
                item = ET.SubElement(items, "item")
                ET.SubElement(item, "tags")
                ET.SubElement(item, "category").text = f"'{OVERLAP_RULE}'"
                ET.SubElement(item, "cell").text = top
                ET.SubElement(item, "visited").text = "false"
                ET.SubElement(item, "multiplicity").text = "1"
                vals = ET.SubElement(item, "values")
                ET.SubElement(vals, "value").text = f"box: ({x0},{y0};{x1},{y1})"
                ET.SubElement(vals, "value").text = f"text: '{h.get('layer', '')} on {h.get('macro', '')}'"
                n_overlap += 1
    tmp = out.with_name(out.name + f".tmp{os.getpid()}")
    tree.write(str(tmp), encoding="utf-8", xml_declaration=True)
    os.replace(tmp, out)
    return {"raw_markers": raw, "macro_markers": raw - kept, "design_markers": kept,
            "macro_overlaps": n_overlap, "violations": kept + n_overlap,
            "baseline_markers": base_total,
            "macro_markers_by_rule": dict(removed.most_common()), "out": str(out)}


def drc_windows(design: Path, margin_um: float = 5.0, cap: int = 500) -> list[list[float]]:
    """Boxes (um, top-cell coordinates) around the design-owned markers of a
    drc_diff report, each grown by `margin_um` and merged where they touch.

    The macro-only baseline runs in KLayout's deep (hierarchical) mode, and deep
    mode does not always report a macro's own violation the same way twice: on
    the sky130 SRAM a met3 pin dot 0.2 um from a met3 line is an m3.2 the
    macro-only run does not list, yet the design run lists once a power via sits
    on the dot (same met3, no new geometry). A flat check of the macro shapes
    alone shows it. run_drc.sh therefore checks the macro-only layout once more,
    flat, inside these windows only. [] when there is nothing to recheck or
    more than `cap` markers (then the first-pass verdict stands)."""
    import xml.etree.ElementTree as ET
    root = ET.parse(str(design)).getroot()
    tr = _rdb_cell_transforms(root)
    boxes = []
    items = root.find("items")
    for el in (items if items is not None else []):
        if el.tag != "item":
            continue
        cat, bx = _marker_boxes(el, tr)
        if cat == OVERLAP_RULE:
            continue
        for b in bx:
            if b is None:
                continue
            boxes.append([b[0] / 1000 - margin_um, b[1] / 1000 - margin_um,
                          b[2] / 1000 + margin_um, b[3] / 1000 + margin_um])
            if len(boxes) > cap:
                return []
    merged = True
    while merged:
        merged = False
        out: list[list[float]] = []
        for b in boxes:
            for o in out:
                if b[0] <= o[2] and o[0] <= b[2] and b[1] <= o[3] and o[1] <= b[3]:
                    o[:] = [min(o[0], b[0]), min(o[1], b[1]), max(o[2], b[2]), max(o[3], b[3])]
                    merged = True
                    break
            else:
                out.append(list(b))
        boxes = out
    return [[round(v, 3) for v in b] for b in boxes]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("cdl", "lyt", "pdn", "lef", "gds", "has-macros"):
        sp = sub.add_parser(name)
        sp.add_argument("--config", required=True, type=Path, help="the project's constraints/config.mk")
        sp.add_argument("--platform-dir", required=True)
        sp.add_argument("--platform", default="")
        if name == "has-macros":
            sp.add_argument("--lvs-lef-dir", type=Path, default=None,
                            help="also write OBS-free copies of the macro LEFs here (Magic LVS)")
        if name == "cdl":
            sp.add_argument("--base", required=True, type=Path, help="CDL the stubs are appended to")
        if name == "lyt":
            sp.add_argument("--template", required=True, type=Path, help="the platform .lyt")
        if name == "pdn":
            sp.add_argument("--template", required=True, type=Path, help="the platform PDN_TCL")
        if name in ("lef", "gds"):
            sp.add_argument("--klayout", default="", help="KLayout executable (KLAYOUT_CMD)")
            sp.add_argument("--out-dir", required=True, type=Path)
        if name not in ("has-macros", "lef", "gds"):
            sp.add_argument("--out", required=True, type=Path)
    sp = sub.add_parser("drc-windows")
    sp.add_argument("--design", required=True, type=Path)
    sp.add_argument("--margin", type=float, default=5.0)
    sp.add_argument("--max", type=int, default=500)
    sp.add_argument("--out", required=True, type=Path)
    sp = sub.add_parser("drc-diff")
    sp.add_argument("--design", required=True, type=Path, help="report database of the design's DRC run")
    sp.add_argument("--baseline", required=True, type=Path, help="report database of the macro-only run")
    sp.add_argument("--overlaps", type=Path, default=None, help="macro_overlap.py result to append")
    sp.add_argument("--out", required=True, type=Path)
    a = ap.parse_args(argv)
    if a.cmd == "drc-windows":
        wins = drc_windows(a.design, a.margin, a.max)
        _write_if_changed(a.out, json.dumps({"windows": wins}))
        print(json.dumps({"windows": len(wins), "out": str(a.out)}))
        return 0
    if a.cmd == "drc-diff":
        print(json.dumps(drc_diff(a.design, a.baseline, a.out, a.overlaps)))
        return 0
    platform = a.platform or Path(a.platform_dir).name
    lefs = macro_lefs(a.config, a.platform_dir, platform)
    if a.cmd == "has-macros":
        table = macro_table(a.config, a.platform_dir, platform)
        res = {"macro_lefs": [str(p) for p in lefs], "masters": [r["master"] for r in table],
               "lvs_lefs": lvs_lefs(lefs, a.lvs_lef_dir) if (a.lvs_lef_dir and lefs) else [],
               "table": table, "layers": routing_layer_map(a.platform_dir, platform) if table else {}}
    elif a.cmd == "gds":
        res = unique_gds(a.config, a.platform_dir, platform, a.klayout, a.out_dir)
    elif a.cmd == "lef":
        res = (complete_lefs(a.config, a.platform_dir, platform, a.klayout, a.out_dir) if lefs
               else {"lefs": "", "reason": "config.mk names no ADDITIONAL_LEFS"})
    elif not lefs:
        res = {"stubs": [], "changed": False, "reason": "config.mk names no ADDITIONAL_LEFS", "out": ""}
    elif a.cmd == "cdl":
        if not a.base.is_file():
            res = {"stubs": [], "reason": f"base CDL not found: {a.base}", "out": ""}
        else:
            res = build_cdl(a.base, lefs, a.out)
    elif a.cmd == "pdn":
        if not a.template.is_file():
            res = {"reason": f"platform PDN script not found: {a.template}", "out": ""}
        else:
            res = build_pdn(a.template, lefs, a.out,
                            expand(config_value(a.config, "POST_PDN_TCL"), a.platform_dir, platform).strip())
    else:
        if platform == "gf180" and "$(" in str(a.template):
            a.template = platform_view(a.platform_dir, platform, "KLAYOUT_TECH_FILE")
        if not a.template.is_file():
            res = {"changed": False, "reason": f"tech file not found: {a.template}", "out": ""}
        else:
            res = patch_lyt(a.template, a.out)
    print(json.dumps(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
