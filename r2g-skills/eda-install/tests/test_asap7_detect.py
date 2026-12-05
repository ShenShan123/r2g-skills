"""ASAP7 detection (scripts/setup/detect_asap7.sh, 2026-12-05): a licensed site gets ASAP7 from the one-click install.

  * Calibre and the official decks are found in conventional install roots, through symlinks (real installs and
    deck releases are symlink trees), and the aok VCO hint is recognised;
  * the ~400-byte placeholder the public PDK ships is never mistaken for a deck;
  * explicit settings win over search; a licence value is never printed;
  * write_env_local.sh pins what was detected (and nothing on a host without it).
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

EDA_ROOT = Path(__file__).resolve().parents[1]
DETECT = EDA_ROOT / "scripts" / "setup" / "detect_asap7.sh"
WRITE_ENV = EDA_ROOT / "scripts" / "setup" / "write_env_local.sh"
A7 = ("CALIBRE_EXE", "MGC_HOME", "CALIBRE_HOME", "MGLS_LICENSE_FILE", "SALT_LICENSE_SERVER", "LM_LICENSE_FILE",
      "ASAP7_CALIBRE_DRC_DECK", "ASAP7_CALIBRE_LVS_DECK", "ASAP7_PDK_DIR", "USE_CALIBRE_VCO")


def _site(tmp: Path) -> Path:
    """A fake EDA root shaped like a real one: Siemens/calibre/<ver>/aok_cal_<ver>/bin/calibre -> ../pkgs/..., and a
    deck release whose rule files are symlinks to dated files."""
    root = tmp / "eda"
    pk = root / "Siemens/calibre/2025.1/aok_cal_2025.1/pkgs/icv/bin"
    pk.mkdir(parents=True)
    (pk / "calibre").write_text("#!/bin/sh\necho Calibre v2025.1\n")
    (pk / "calibre").chmod(0o755)
    b = root / "Siemens/calibre/2025.1/aok_cal_2025.1/bin"
    b.mkdir()
    (b / "calibre").symlink_to("../pkgs/icv/bin/calibre")
    for kind in ("drc", "lvs"):
        d = root / "decks/calibre/ruledirs" / kind
        d.mkdir(parents=True)
        real = d / ("%sRules_calibre_asap7_201222a.rul" % kind)
        real.write_text("#ENCRYPTED\n" + "x" * 8192)
        (d / ("%sRules_calibre_asap7.rul" % kind)).symlink_to(real.name)
    return root


def _run(tmp, **env):
    e = {k: v for k, v in os.environ.items() if k not in A7}
    e.update(HOME=str(tmp / "home"), R2G_ASAP7_SEARCH_ROOTS=str(tmp / "eda"), **env)
    (tmp / "home").mkdir(exist_ok=True)
    out = subprocess.run(["bash", str(DETECT)], env=e, capture_output=True, text=True, check=True).stdout
    return dict(line.split("=", 1) for line in out.splitlines() if "=" in line), out


def test_finds_calibre_and_decks_through_symlinks(tmp_path):
    _site(tmp_path)
    got, _ = _run(tmp_path)
    assert got["CALIBRE_DETECTED"].endswith("aok_cal_2025.1/bin/calibre") and got["CALIBRE_DETECTED_FROM"] == "search"
    assert got["CALIBRE_VCO_HINT"] == "aok"
    assert got["ASAP7_DRC_DECK_DETECTED"].endswith("drc/drcRules_calibre_asap7.rul")
    assert got["ASAP7_LVS_DECK_DETECTED"].endswith("lvs/lvsRules_calibre_asap7.rul")
    assert got["SH_IS_DASH"] in ("0", "1") and got["HAVE_LIBNUMA"] in ("0", "1")


def test_the_public_placeholder_is_not_a_deck_and_absence_is_empty(tmp_path):
    ph = tmp_path / "eda" / "pdk" / "calibre" / "ruledirs" / "drc"
    ph.mkdir(parents=True)
    (ph / "drcRules_calibre_asap7.rul").write_text("Request the deck from ASU.\n")     # the placeholder README
    got, _ = _run(tmp_path)
    assert got["ASAP7_DRC_DECK_DETECTED"] == "" and got["CALIBRE_DETECTED"] == ""


def test_explicit_settings_win_and_the_licence_value_is_never_printed(tmp_path):
    _site(tmp_path)
    mine = tmp_path / "mine" / "calibre"
    mine.parent.mkdir()
    mine.write_text("#!/bin/sh\n")
    mine.chmod(0o755)
    got, raw = _run(tmp_path, CALIBRE_EXE=str(mine), MGLS_LICENSE_FILE="27020@secret.example")
    assert got["CALIBRE_DETECTED"] == str(mine) and got["CALIBRE_DETECTED_FROM"] == "env"
    assert got["CALIBRE_LICENCE_VAR"] == "MGLS_LICENSE_FILE" and "secret.example" not in raw


def test_write_env_local_pins_what_was_detected(tmp_path):
    root = _site(tmp_path)
    refs = tmp_path / "references"
    refs.mkdir()
    (tmp_path / "home").mkdir()
    e = {k: v for k, v in os.environ.items() if k not in A7}
    e.update(HOME=str(tmp_path / "home"), R2G_ASAP7_SEARCH_ROOTS=str(root))
    subprocess.run(["bash", str(WRITE_ENV), "--target", str(refs)], env=e, capture_output=True, text=True, check=True)
    body = (refs / "env.local.sh").read_text()
    assert "aok_cal_2025.1/bin/calibre" in body and "drcRules_calibre_asap7.rul" in body
    assert 'export USE_CALIBRE_VCO="aok"' in body
    # off switch, and a host without it gets no ASAP7 block
    (refs / "env.local.sh").unlink()
    subprocess.run(["bash", str(WRITE_ENV), "--target", str(refs)], env={**e, "R2G_ASAP7_DETECT": "0"},
                   capture_output=True, text=True, check=True)
    assert "ASAP7" not in (refs / "env.local.sh").read_text()
