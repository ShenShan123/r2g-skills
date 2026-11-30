"""SKILL.md's Platform Support Matrix must match platform_capability.py's probe.

failure-patterns.md #32 closed with the lesson "a support-matrix 'Yes' must be
backed by an executable deck resolution on that platform" — but that lesson was
only ever applied to the sky130hs row that prompted it. On 2026-08-01 a gf180
round found the gf180 row still promising `KLayout DRC=Yes, KLayout LVS=Yes,
RCX=Yes` while this ORFS checkout ships gf180 with no `drc/`, no `lvs/` and no
`RCX_RULES` (probe: tier=installed, drc_deck/lvs/antenna/rcx all MISS). The
ihp-sg13g2 row overclaimed KLayout LVS the same way.

Prose cannot be trusted to stay true, so the table is now machine-checked: this
test parses the matrix out of SKILL.md and asserts every probed column against
`probe_platform`. Editing the table to disagree with the toolchain fails here.

Only the capabilities the probe actually measures are asserted (KLayout DRC,
the selected LVS engine, RCX) plus the tier. A working Netgen setup does not
establish that a KLayout LVS deck exists. Magic DRC remains outside this probe.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

import platform_capability as pc

from .conftest import production_toolchain_env

SKILL_MD = Path(__file__).resolve().parents[1] / "SKILL.md"

# Matrix column header -> (probe capability key, human label).
PROBED_COLUMNS = {
    "KLayout DRC": "drc_deck",
    "KLayout LVS": "lvs",
    "RCX": "rcx",
}


def _parse_matrix(text: str) -> list[dict]:
    """Rows of the '#### Platform Support Matrix' table as {column: cell} dicts."""
    section = text.split("#### Platform Support Matrix", 1)
    assert len(section) == 2, "SKILL.md lost its '#### Platform Support Matrix' heading"
    lines = section[1].splitlines()

    header, rows, seen_header = None, [], False
    for line in lines:
        stripped = line.strip()
        if not stripped.startswith("|"):
            if seen_header:
                break  # table ended (footnotes / next section)
            continue
        cells = [c.strip() for c in stripped.strip("|").split("|")]
        if header is None:
            header, seen_header = cells, True
            continue
        if set("".join(cells)) <= set("-: "):
            continue  # separator row
        rows.append(dict(zip(header, cells)))
    assert header is not None, "no table found under the Platform Support Matrix heading"
    return rows


def _cell_says_yes(cell: str) -> bool:
    """'Yes', 'Yes¹', '**Yes**' -> True; 'No', 'No³', '—' -> False."""
    body = re.sub(r"[^A-Za-z]", "", cell).lower()
    assert body in ("yes", "no", ""), f"undecidable matrix cell {cell!r}"
    return body == "yes"


def _strip_footnote(cell: str) -> str:
    """'installed³' -> 'installed'."""
    return re.sub(r"[^a-z_]", "", cell.lower())


MATRIX = _parse_matrix(SKILL_MD.read_text())

# Resolve the SAME environment main() probes under (RMD3-P1-02): _env.sh, not
# ambient. Probing ambient made every row skip for want of a flow dir, and a
# suite of skips reads exactly like a suite of passes.
# conftest isolates every other test from this machine's pins; the matrix check
# is about THIS machine's toolchain, so it resolves it the production way.
with production_toolchain_env():
    _ENV = pc.resolve_signoff_env()
_PROBE_ENV = _ENV if _ENV is not None else None
FLOW_DIR = pc.find_flow_dir(env=_PROBE_ENV)
_PIN_FILE = Path(__file__).resolve().parents[1] / "references" / "env.local.sh"


def test_probe_resolves_the_pinned_toolchain_when_pins_exist():
    """A pinned worktree whose probe silently fell back to another ORFS would turn
    every row below into a skip (review F1, 2026-09-23). Fail, never skip, then."""
    if not _PIN_FILE.is_file():
        pytest.skip(f"no pin file at {_PIN_FILE}: nothing pinned to resolve")
    m = re.search(r'^\s*export\s+ORFS_ROOT="?([^"\s]+)"?', _PIN_FILE.read_text(), re.M)
    if not m:
        pytest.skip(f"{_PIN_FILE} does not pin ORFS_ROOT")
    assert FLOW_DIR and Path(FLOW_DIR).resolve() == (Path(m.group(1)) / "flow").resolve(), (
        f"pinned ORFS_ROOT={m.group(1)} but the probe resolved {FLOW_DIR}")


def _installed(platform: str) -> bool:
    return bool(FLOW_DIR) and (Path(FLOW_DIR) / "platforms" / platform).is_dir()


def _unprovisioned_reasons(caps: dict) -> list[str] | None:
    """Why each capability the probe reports missing is absent from THIS checkout,
    or None when any of them has no provisioning explanation.

    SKILL.md documents a provisioned toolchain: decks the skill installs
    (tools/install_nangate45_*.sh, tools/patch_sky130hs_lyt.py; the probe returns
    their `hint`) and the sky130 netgen LVS stack (magic, netgen and a readable
    sky130A PDK, which eda-install provides). A checkout without them is an
    environment gap, not a false matrix. A missing capability with neither is
    exactly the overclaim this test exists to catch, so it is never skipped.
    """
    reasons = []
    for key in caps.get("missing") or []:
        cap = caps.get(key) or {}
        if cap.get("hint"):
            reasons.append(f"{key}: {cap['hint']}")
        elif cap.get("engine") == "netgen" and not all(
                cap.get(k) for k in ("magic", "netgen", "pdk_tech")):
            reasons.append(f"{key}: magic/netgen/sky130A PDK not provisioned")
        else:
            return None
    return reasons or None


def test_matrix_is_not_vacuous():
    """A parser that silently matches nothing would make every check below pass."""
    assert len(MATRIX) >= 5, f"parsed only {len(MATRIX)} matrix rows — parser drifted"
    assert "Tier" in MATRIX[0], "matrix lost its Tier column"
    for col in PROBED_COLUMNS:
        assert col in MATRIX[0], f"matrix lost its {col!r} column"


def test_probe_actually_ran_on_this_checkout():
    """Guard the skip path: an all-skipped run must not read as a green matrix.

    Skipping is honest only when ORFS is genuinely absent. Whenever a flow dir
    resolves, most of the matrix must really have been probed.
    """
    if not FLOW_DIR:
        pytest.skip("no ORFS flow dir on this machine — matrix cannot be checked")
    checked = [r["Platform"] for r in MATRIX if _installed(r["Platform"])]
    assert len(checked) >= 5, (
        f"only {len(checked)} of {len(MATRIX)} matrix platforms are installed under "
        f"{FLOW_DIR} ({checked}) — the row checks below would be near-vacuous"
    )


@pytest.mark.parametrize("row", MATRIX, ids=[r["Platform"] for r in MATRIX])
def test_matrix_row_matches_probe(row):
    if not FLOW_DIR:
        pytest.skip("no ORFS flow dir — cannot probe platform capability")
    platform = row["Platform"]
    if not _installed(platform):
        pytest.skip(f"{platform} not installed in this ORFS checkout")

    caps = pc.probe_platform(FLOW_DIR, platform, env=_PROBE_ENV)
    if _strip_footnote(row["Tier"]) == "conditional":
        # A conditional platform (asap7) has no fixed tier: it is strict-ready exactly
        # when the host has its Calibre apparatus, refused otherwise. The matrix may
        # therefore claim NO open-source checker for it, on any host.
        assert caps.get("conditional") is True, f"{platform} is documented conditional: {caps}"
        assert caps.get("tier") in ("strict_signoff_ready", "conditional_unavailable"), caps.get("tier")
        assert caps["strict_signoff_ready"] == (not pc.asap7_missing(caps["apparatus"]))
        for column in ("KLayout DRC", "KLayout LVS", "Magic DRC", "Netgen LVS"):
            assert not _cell_says_yes(row[column]), (
                f"SKILL.md claims {platform} {column}={row[column]!r}; an ASAP7 verdict "
                f"is only ever read from Calibre with the official decks")
        if caps["strict_signoff_ready"]:
            assert caps["drc_deck"]["engine"] == caps["lvs"]["engine"] == "calibre"
            assert _cell_says_yes(row["RCX"]) == bool(caps["rcx"]["ok"])
        return
    if caps.get("tier") != _strip_footnote(row["Tier"]):
        reasons = _unprovisioned_reasons(caps)
        if reasons:
            pytest.skip(f"{platform} is not provisioned in {FLOW_DIR}: " + "; ".join(reasons))

    assert _strip_footnote(row["Tier"]) == caps.get("tier"), (
        f"SKILL.md says {platform} tier={row['Tier']!r} but the probe reports "
        f"{caps.get('tier')!r} (missing={caps.get('missing')})"
    )
    if "drc_deck" not in caps:
        # An `unsupported` platform short-circuits before capability probing, so
        # there is nothing to compare against — the matrix must then claim nothing.
        assert caps.get("tier") == "unsupported", (
            f"{platform} returned no capability keys but is not unsupported: {caps}")
        for column in PROBED_COLUMNS:
            assert not _cell_says_yes(row[column]), (
                f"SKILL.md claims {platform} {column}={row[column]!r}, but {platform} "
                f"is unsupported in this version and is never probed "
                f"({caps.get('unsupported_reason')})")
        return

    for column, cap_key in PROBED_COLUMNS.items():
        if cap_key == "lvs" and caps[cap_key].get("engine") == "netgen":
            column = "Netgen LVS"
        documented = _cell_says_yes(row[column])
        probed = bool(caps[cap_key]["ok"])
        assert documented == probed, (
            f"SKILL.md says {platform} {column}={row[column]!r} but the probe "
            f"reports {cap_key}={'ok' if probed else 'MISS'} ({caps[cap_key]}). "
            "A support-matrix 'Yes' must be backed by an executable deck "
            "resolution on that platform (failure-patterns.md #32)."
        )
