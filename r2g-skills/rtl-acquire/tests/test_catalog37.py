"""Platform-specific hard-macro catalog fixtures. No synthesis or external tools."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from common import acquire_filters as F  # noqa: E402


SRAM = "gf180mcu_fd_ip_sram__sram64x8m8wm1"
CORNERS = {"BC": ("ff_n40C_5v50", -40, 5.5), "TC": ("tt_025C_5v00", 25, 5),
           "WC": ("ss_125C_4v50", 125, 4.5)}


def _file(path, contents):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(contents)
    return path


def _lef(base, master):
    return _file(base / "lef" / (master + ".lef"),
                 f"MACRO {master}\n CLASS BLOCK ;\n SIZE 10 BY 8 ;\n PIN CLK\n"
                 f"   DIRECTION INPUT ;\n END CLK\nEND {master}\n")


def _lib(path, master, temp=25, volts=0.7):
    return _file(path, f"library({path.stem}) {{\n nom_temperature : {temp};\n"
                       f" nom_voltage : {volts};\n cell ({master}) {{}}\n}}\n")


@pytest.mark.parametrize("name", ["fakeram7_64x21", "fakeram_32x46", "fakeregfile_64x64"])
def test_asap7_nldm_abstract_and_rtl_model(tmp_path, name):
    plat = tmp_path / "flow/platforms/asap7"
    lef = _lef(plat, name)
    lib = _lib(plat / "lib/NLDM" / (name + ".lib"), name)
    _file(plat / "gds" / (name + ".gds"), "unqualified stub")
    catalog = F.load_macro_catalog("asap7", tmp_path)
    assert catalog == {name: {"lef": str(lef), "lib": str(lib)}}
    code = _file(tmp_path / "top.v", f"module {name}(input CLK); endmodule\n"
                 f"module top(input clk); {name} mem(.CLK(clk)); endmodule\n")
    assert F.bundle_macro_refs([code], catalog) == [name]
    assert F.lef_macro_info(lef, name)["width"] == 10


@pytest.mark.parametrize("issue", ["other_family", "wrong_lef", "core", "wrong_cell",
                                   "wrong_library", "no_lib", "prefix_only", "in_comment"])
def test_asap7_rejects_wrong_pair(tmp_path, issue):
    plat = tmp_path / "flow/platforms/asap7"
    name = "asap7sc7p5t_28_SRAM" if issue == "other_family" else "fakeram7_64x21"
    lef = _lef(plat, name)
    lib = _lib(plat / "lib/NLDM" / (name + ".lib"), name)
    if issue == "wrong_lef":
        lef.write_text(lef.read_text().replace(name, "other"))
    elif issue == "core":
        lef.write_text(lef.read_text().replace("BLOCK", "CORE"))
    elif issue == "wrong_cell":
        _lib(lib, "another")
    elif issue == "wrong_library":
        lib.write_text(lib.read_text().replace("library(" + name, "library(other"))
    elif issue == "no_lib":
        lib.unlink()
    elif issue == "prefix_only":
        lib.rename(lib.with_name(name + "_unverified.lib"))
    elif issue == "in_comment":
        lib.write_text("/* " + lib.read_text() + " */")
    assert F.load_macro_catalog("asap7", tmp_path) == {}


@pytest.fixture
def gf(tmp_path, monkeypatch):
    for key in ("CORNER", "CORNERS", "LIB_FILES", "R2G_GF180_PDK_ROOT", "POWER_OPTION", "METAL_OPTION"):
        monkeypatch.delenv(key, raising=False)
    for corner in CORNERS:
        for suffix in ("LIB_FILES", "TEMPERATURE", "VOLTAGE"):
            monkeypatch.delenv(corner + "_" + suffix, raising=False)
    (tmp_path / "flow/platforms/gf180").mkdir(parents=True)
    pdk = tmp_path / "pdk"
    ip = pdk / "gf180mcuC/libs.ref/gf180mcu_fd_ip_sram"
    monkeypatch.setenv("PDK_ROOT", str(pdk))
    _lef(ip, SRAM)
    _file(ip / "gds" / (SRAM + ".gds"), "test geometry")
    # Lexicographically first is not the BC 5 V model.
    _lib(ip / "lib" / (SRAM + "__ff_125C_1v98.lib"), SRAM, 125, 1.98)
    for suffix, temp, volts in CORNERS.values():
        _lib(ip / "lib" / (SRAM + "__" + suffix + ".lib"), SRAM, temp, volts)
    return ip


def test_gf180_default_and_search_family(tmp_path, gf, monkeypatch):
    catalog = F.load_macro_catalog("gf180", tmp_path)
    assert catalog == {SRAM: {"lef": str(gf / "lef" / (SRAM + ".lef")),
                              "lib": str(gf / "lib" / (SRAM + "__ff_n40C_5v50.lib")),
                              "gds": str(gf / "gds" / (SRAM + ".gds"))}}
    assert F.macro_families(catalog) == F.DEFAULT_MACRO_FAMILIES["gf180"] == ["gf180mcu_fd_ip_sram"]
    monkeypatch.delenv("PDK_ROOT")
    assert F.load_macro_catalog("gf180", tmp_path) == {}
    monkeypatch.setenv("R2G_GF180_PDK_ROOT", str(tmp_path / "pdk"))
    assert F.load_macro_catalog("gf180", tmp_path) == catalog


@pytest.mark.parametrize("corner", CORNERS)
def test_gf180_requires_selected_corner(tmp_path, gf, monkeypatch, corner):
    monkeypatch.setenv("CORNER", corner)
    lib = gf / "lib" / (SRAM + "__" + CORNERS[corner][0] + ".lib")
    assert F.load_macro_catalog("gf180", tmp_path)[SRAM]["lib"] == str(lib)
    lib.unlink()
    assert F.load_macro_catalog("gf180", tmp_path) == {}


@pytest.mark.parametrize("key,value", [("CORNER", "unknown"), ("BC_LIB_FILES", "other.lib"),
                                         ("POWER_OPTION", "3v3"), ("METAL_OPTION", "2LM_1TM"),
                                         ("CORNERS", "BC WC"), ("R2G_GF180_PDK_ROOT", "relative")])
def test_gf180_incompatible_configuration(tmp_path, gf, monkeypatch, key, value):
    monkeypatch.setenv(key, value)
    assert F.load_macro_catalog("gf180", tmp_path) == {}


@pytest.mark.parametrize("issue", ["empty_gds", "missing_gds", "wrong_cell", "voltage", "temperature"])
def test_gf180_inconsistent_views(tmp_path, gf, issue):
    gds = gf / "gds" / (SRAM + ".gds")
    lib = gf / "lib" / (SRAM + "__ff_n40C_5v50.lib")
    if issue == "empty_gds":
        gds.write_bytes(b"")
    elif issue == "missing_gds":
        gds.unlink()
    else:
        _lib(lib, "different" if issue == "wrong_cell" else SRAM,
             125 if issue == "temperature" else -40, 1.98 if issue == "voltage" else 5.5)
    assert F.load_macro_catalog("gf180", tmp_path) == {}


def test_gf180_unreadable_pdk_does_not_break_discovery(tmp_path, gf, monkeypatch):
    def blocked(*_args):
        raise PermissionError("no worker mount")

    monkeypatch.setattr(Path, "glob", blocked)
    assert F.load_macro_catalog("gf180", tmp_path) == {}
