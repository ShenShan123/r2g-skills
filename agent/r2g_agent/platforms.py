"""Per-platform sizing and timing rules.

These are the rules the nangate45 frozen-spec campaign validated on 1249
designs (experiments/make_spec_table.py, the one place they were derived), so a
design entering through the agent is sized exactly like the designs the
knowledge base learned from:

  * clock period from a binned table on post-synthesis cell count,
  * utilization 50 % after a measured area allowance for cells synthesis never
    counts (taps, clock buffers, timing-repair buffers),
  * a core no smaller than the IO ring needs (place_pins positions per um of
    core perimeter) and no smaller than the PDN grid needs,
  * a 2 um inset between die and core.

SKY130 and GF180 use the same frozen sizing formula, with their own measured
constants. GF180 also requires the corrected PDN/tap apparatus in project.py.

ASAP7 is a CONDITIONAL platform: its sizing rules are here like any other, but it
can be used only on a host that has the Calibre apparatus its signoff needs
(Calibre, a reachable licence, the official r1p7 DRC and LVS decks, the
ASAP7-capable OpenROAD). `availability()` asks the skills' capability probe --
the same one check_env.sh and run_orfs.sh use -- so the UI, the tools and the
flow can never disagree about whether it is on.
"""
from __future__ import annotations

import json
import math
import subprocess
import sys
import threading
import time
from dataclasses import dataclass


@dataclass(frozen=True)
class Platform:
    name: str
    period_bins: tuple            # ((upper_cells_exclusive | None, period_ns), ...)
    area_allowance: float
    utilization: float
    io_pos_per_um: float
    pdn_floor_um: float
    core_inset_um: float = 2.0
    port_buffer_um2: float = 0.0  # area buffer_ports adds per IO pin
    # the period the SIZING synthesis runs at: the pilot's nominal period, i.e.
    # the one whose cell counts the period tiers were binned on
    sizing_period_ns: float = 2.0
    # SDC time units per ns: the SDC is written in the liberty's own unit (ASAP7: ps)
    time_scale: float = 1.0


PLATFORMS = {
    "nangate45": Platform(
        name="nangate45",
        period_bins=((100, 0.5), (1000, 1.0), (5000, 1.6), (None, 3.0)),
        area_allowance=1.021,
        utilization=0.5,
        io_pos_per_um=1.80,
        pdn_floor_um=32.0,
    ),
    "sky130hd": Platform(
        name="sky130hd", period_bins=((100, 1.8), (1000, 3.6), (5000, 6.5), (None, 16.0)),
        area_allowance=1.190, utilization=0.5, io_pos_per_um=0.90,
        pdn_floor_um=32.0, port_buffer_um2=10.0096, sizing_period_ns=5.0,
    ),
    "gf180": Platform(
        name="gf180", period_bins=((100, 2.2), (1000, 5.0), (5000, 9.0), (None, 16.0)),
        area_allowance=1.144, utilization=0.5, io_pos_per_um=0.885,
        pdn_floor_um=110.0, port_buffer_um2=42.336, sizing_period_ns=10.0,
    ),
    # ASAP7 frozen spec (experiments/make_spec_table.py, 2026-11-16): periods are TRUE ns,
    # written to the SDC in ps; core floor = the m1m2m3 PDN's proven 10 um.
    "asap7": Platform(
        name="asap7", period_bins=((100, 0.3), (1000, 0.5), (5000, 1.0), (None, 2.0)),
        area_allowance=1.10, utilization=0.5, io_pos_per_um=8.9,
        pdn_floor_um=10.0, port_buffer_um2=0.0729, sizing_period_ns=1.0, time_scale=1000.0,
    ),
}

LABELS = {"nangate45": "Nangate45 · 45 nm", "sky130hd": "SKY130 HD · 130 nm", "gf180": "GF180 MCU · 180 nm",
          "asap7": "ASAP7 · 7 nm"}

# Platforms that are on only when the host has what their signoff needs.
CONDITIONAL = {"asap7": {
    "note": "Needs your own Calibre licence and the official ASAP7 r1p7 DRC/LVS decks (not shipped with r2g).",
    "note_zh": "需要自备 Calibre 许可证和官方 ASAP7 r1p7 DRC/LVS 规则文件（r2g 不附带）。",
}}
PROBE_TTL_S = 30.0
_probe_cache: dict = {}
_probe_lock = threading.Lock()


def _probe(name: str) -> dict:
    """One conditional platform's verdict from the skills' capability probe. Fails closed."""
    from .paths import repo_root, signoff_scripts
    script = signoff_scripts() / "flow" / "platform_capability.py"
    try:
        r = subprocess.run([sys.executable, str(script), "--platform", name], cwd=repo_root(),
                           capture_output=True, text=True, timeout=180)
        caps = json.loads(r.stdout)["platforms"][name]
    except Exception as e:                                      # noqa: BLE001
        msg = "capability probe failed: %s" % (str(e)[:200] or type(e).__name__)
        return {"available": False,
                "missing": [{"key": "probe", "label": msg, "label_zh": "环境探测失败", "configure": ""}]}
    if caps.get("strict_signoff_ready"):
        return {"available": True, "missing": []}
    missing = caps.get("missing_items") or [
        {"key": k, "label": k, "label_zh": k, "configure": ""} for k in caps.get("missing") or ["unknown"]]
    return {"available": False,
            "missing": [{k: m.get(k, "") for k in ("key", "label", "label_zh", "configure")} for m in missing]}


def availability(name: str, refresh: bool = False) -> dict:
    """{"available": bool, "missing": [{key, label, label_zh, configure}]} for one platform.

    Unconditional platforms are always available here (their toolchain is check_env.sh's
    business, as before). A conditional platform is probed live, cached for PROBE_TTL_S.
    """
    if name not in PLATFORMS:
        return {"available": False, "missing": [{"key": "unknown_platform", "label": "unknown platform %s" % name,
                                                 "label_zh": "未知平台 %s" % name, "configure": ""}]}
    if name not in CONDITIONAL:
        return {"available": True, "missing": []}
    with _probe_lock:
        hit = _probe_cache.get(name)
        if hit and not refresh and time.monotonic() - hit[0] < PROBE_TTL_S:
            return hit[1]
        res = _probe(name)
        _probe_cache[name] = (time.monotonic(), res)
        return res


def unavailable_message(name: str, av: dict | None = None) -> str | None:
    """The refusal text for an unavailable platform (None when it may be used)."""
    av = av or availability(name)
    if av["available"]:
        return None
    return "平台 %s 在本机不可用，缺少：%s (platform %s is not available on this host; needs: %s)" % (
        name, "、".join(m["label_zh"] or m["label"] for m in av["missing"]),
        name, ", ".join(m["label"] for m in av["missing"]))


def require_available(name: str) -> None:
    get(name)
    msg = unavailable_message(name)
    if msg:
        raise ValueError(msg)


def listing() -> list[dict]:
    """Every platform, with whether it can be used here and what is missing (for the UI and CLI)."""
    out = []
    for name in PLATFORMS:
        av = availability(name)
        out.append({"id": name, "label": LABELS[name], "available": av["available"], "missing": av["missing"],
                    "conditional": name in CONDITIONAL, **CONDITIONAL.get(name, {})})
    return out


def get(name: str) -> Platform:
    try:
        return PLATFORMS[name]
    except KeyError:
        raise ValueError("platform %r is not supported in this version (supported: %s)"
                         % (name, ", ".join(sorted(PLATFORMS)))) from None


def period_for(p: Platform, cells: int) -> float:
    for upper, ns in p.period_bins:
        if upper is None or cells < upper:
            return ns
    raise AssertionError("last bin must have upper=None")


# Share of the macro region (macros + their halos) the macro placer can actually
# fill: rectangles of different sizes never tile, and it also needs channels for
# the pins on the macro edges.
MACRO_PACKING = 0.60


def die_for(p: Platform, cell_area_um2: float, pins: int, macro: dict | None = None) -> dict:
    """Square die from area, pins and the PDN floor; returns sides in um.

    `macro` (project.macro_demand) adds the hard macros: their own area leaves the
    standard-cell term (yosys counts it in the chip area, and a macro is not
    placed at 50 % utilization), their halo footprint is added at MACRO_PACKING,
    and the core is never narrower than the largest macro with its halo plus a
    routing margin on both sides."""
    macro_core = macro_floor = 0.0
    if macro:
        cell_area_um2 = max(cell_area_um2 - macro["area_um2"], 0.0)
        macro_core = macro["halo_area_um2"] / MACRO_PACKING
        macro_floor = macro["max_side_um"] * 1.25
    eff = max(cell_area_um2 * p.area_allowance, cell_area_um2 + pins * p.port_buffer_um2)
    derived = math.sqrt(eff / p.utilization + macro_core) if eff + macro_core > 0 else 0.0
    pin_need = pins / (p.io_pos_per_um * 4.0) if pins > 0 else 0.0
    core = math.ceil(max(derived, pin_need, p.pdn_floor_um, macro_floor))
    top = max(derived, pin_need, p.pdn_floor_um, macro_floor)
    return {
        "core_side_um": core,
        "die_side_um": core + 2 * p.core_inset_um,
        "core_inset_um": p.core_inset_um,
        "binding": ("pins" if pin_need >= top
                    else "pdn_floor" if p.pdn_floor_um >= top
                    else "macros" if macro and (macro_floor >= top or macro_core > eff / p.utilization)
                    else "area"),
    }
