"""Propose an isolated GF180 remap for repeated CO.6a markers.

This is a development trial. Locations are diagnostic only: no item is
waived or subtracted, and both physical checks must be run on the new GDS.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import xml.etree.ElementTree as ET


def _hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _require(test, why):
    if not test:
        raise ValueError("GF180 remap: " + why)


def locate(report: Path, design: Path, lefs: list[Path], top: str) -> dict:
    """Pair top-level edge pairs with placed components in a matching DEF."""
    tree = ET.parse(report)
    _require(tree.findtext("top-cell") == top and tree.find("items") is not None, "report top")
    text = design.read_text()
    _require(re.findall(r"(?m)^DESIGN\s+(\w+)\s*;", text) == [top], "DEF top")
    units = re.findall(r"(?m)^UNITS DISTANCE MICRONS (\d+)\s*;", text)
    _require(len(units) == 1 and int(units[0]) > 0, "DEF units")
    scale = int(units[0])
    sizes = {}
    for path in lefs:
        for block in re.finditer(r"(?ms)^MACRO\s+(\w+)\s.*?^END\s+\1\s*$", path.read_text()):
            match = re.search(r"\bSIZE\s+([.\d]+) BY ([.\d]+)", block[0])
            _require(match and block[1] not in sizes, "missing or duplicate dimensions")
            sizes[block[1]] = tuple(map(float, match.groups()))
    data = re.search(r"(?ms)^COMPONENTS (\d+)\s*;(.*?)^END COMPONENTS", text)
    _require(data, "DEF components")
    boxes = []
    for name, master, x, y, orient in re.findall(
            r"(?m)^\s*- (\S+) (\S+) .*?\+ (?:FIXED|PLACED) \( (\d+) (\d+) \) (\w+)", data[2]):
        _require(orient in ("N", "S", "FN", "FS") and master in sizes, "unknown placement")
        x, y = int(x) / scale, int(y) / scale
        w, h = sizes[master]
        boxes.append(dict(instance=name, cell=master, orient=orient, bounds=[x, y, x+w, y+h]))
    _require(len(boxes) == int(data[1]), "incomplete placement")
    hits = []
    items = tree.findall("./items/item")
    _require(3 <= len(items) <= 64, "not a small repeated violation set")
    for item in items:
        values = item.findall("values/value")
        _require(item.findtext("cell") == top and len(values) == 1 and
                 re.fullmatch(r"edge-pair: [-0-9.,();/ ]+", values[0].text or ""), "unexpected marker")
        points = list(map(float, re.findall(r"-?[\d.]+", values[0].text)))
        _require(len(points) == 8, "unexpected edge pair")
        near = []
        for box in boxes:
            a, b, c, d = box["bounds"]
            if any(a <= x <= c and b <= y <= d for x, y in zip(points[::2], points[1::2])):
                near.append(box)
        hits.append(dict(points=points, category=item.findtext("category"), locations=near))
    return dict(def_sha256=_hash(design), input_sha256=_hash(report), count=len(boxes),
                macros=[x for x in boxes if "sram" in x["cell"]], markers=hits)


def proposal(evidence: dict) -> dict:
    """One family, one orientation, same local edges in at least three instances."""
    markers = evidence["markers"]
    _require(evidence["macros"] and 3 <= len(markers) <= 64, "need a macro design and repeated hits")
    signatures, instances = set(), set()
    for item in markers:
        _require(item["category"] == "'CO.6a'" and len(item["locations"]) == 1, "mixed or ambiguous markers")
        row = item["locations"][0]
        match = re.fullmatch(r"(gf180mcu_fd_sc_mcu9t5v0__(?:aoi|oai)\d{2,3})_[24]", row["cell"])
        _require(match, "unsupported cell family")
        a, b, c, d = row["bounds"]
        points = item["points"]
        _require(len(points) == 8 and all(a < x < c and b < y < d
                 for x, y in zip(points[::2], points[1::2])), "boundary marker")
        offsets = tuple(round(v - (b if i % 2 else a), 5) for i, v in enumerate(points))
        signatures.add((row["cell"], row["orient"], offsets))
        instances.add(row["instance"])
    _require(len(signatures) == 1 and len(instances) >= 3, "no repeatable signature")
    master, orient, offsets = signatures.pop()
    return dict(recipe="gf180_co6a_remap", from_stage="synth", master=master,
                orientation=orient, offsets=offsets, instances=len(instances),
                def_sha256=evidence["def_sha256"], report_sha256=evidence["input_sha256"])


def trial_config(config: str, platform_config: str, evidence: dict) -> str:
    """Keep the platform's default exclusion. Never write to the parent."""
    repair = proposal(evidence)
    _require(not os.getenv("R2G_REPAIR_ACTION_POLICY_FILE") and not os.getenv("DONT_USE_CELLS")
             and not re.search(r"\bDONT_USE_CELLS\b", config)
             and re.search(r"(?m)^export PLATFORM\s*=\s*gf180\s*$", config)
             and re.findall(r"(?m)^export DONT_USE_CELLS\s*=\s*(\S+)\s*$", platform_config) == ["*_1"],
             "unexpected platform or existing policy")
    family = repair["master"].rsplit("_", 1)[0]
    return config + f"\noverride export DONT_USE_CELLS = *_1 {family}_2 {family}_4\n"
