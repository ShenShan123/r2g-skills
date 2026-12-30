"""Cross-check macro intake, private setup and signoff boundaries without EDA."""
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from r2g_agent import housekeeping, pipeline, project, rtl_search


FLOW = Path(__file__).resolve().parents[2] / "r2g-skills/signoff-loop/scripts/flow"
SRAM = "gf180mcu_fd_ip_sram__sram128x8m8wm1"
FAKE = "fakeram7_64x21"
SIGNALS = ".CLK(clk), .CEN(ena), .GWEN(we), .WEN(8'h0), .A(a), .D(d), .Q(q)"


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(subprocess, "Popen", Mock(side_effect=AssertionError("unexpected process")))
    for k in ("PDK_ROOT", "R2G_GF180_PDK_ROOT", "METAL_OPTION", "KVALUE", "TRACK_OPTION",
              "POWER_OPTION", "LIB_FILES", "CORNER", "CORNERS"):
        monkeypatch.delenv(k, raising=False)
    for corner in ("BC", "WC", "TC"):
        for key in ("LIB_FILES", "VOLTAGE", "TEMPERATURE"):
            monkeypatch.delenv(corner + "_" + key, raising=False)
    rtl_search.macro_catalog.cache_clear()
    yield
    rtl_search.macro_catalog.cache_clear()


def _script(name):
    spec = importlib.util.spec_from_file_location(name, FLOW / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    paths = sys.path[:]
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path[:] = paths
    return module


def _file(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data)
    return path


def _pair(parent, name, libfile, corner):
    pins = [("VDD", "POWER"), ("VSS", "GROUND")] + [
        (k, "SIGNAL") for k in ("CLK", "CEN", "GWEN", "WEN", "A", "D", "Q")]
    _file(parent / "lef" / (name + ".lef"), f"MACRO {name}\n CLASS BLOCK ;\n SIZE 50 BY 20 ;\n"
          + "".join(f" PIN {k}\n  USE {use} ;\n END {k}\n" for k, use in pins) + f"END {name}\n")
    _file(libfile, f"library({libfile.stem}) {{\n{corner}\ncell({name}) {{\n"
          + "".join("pin(" + k + ") {}\n" for k, use in pins if use == "SIGNAL")
          + "pg_pin(VDD) { pg_type : primary_power; }\npg_pin(VSS) { pg_type : primary_ground; }\n}\n}\n")


@pytest.fixture
def kit(tmp_path, monkeypatch):
    flow = tmp_path / "orfs/flow"
    monkeypatch.setattr(housekeeping, "orfs_flow_dir", lambda: flow)
    (flow / "platforms/gf180").mkdir(parents=True)
    pdk = tmp_path / "pdk"
    monkeypatch.setenv("PDK_ROOT", str(pdk))
    ip = pdk / "gf180mcuC/libs.ref/gf180mcu_fd_ip_sram"
    for corner, nominal in (("ff_n40C_5v50", "nom_temperature : -40; nom_voltage : 5.5;"),
                            ("tt_025C_5v00", "nom_temperature : 25; nom_voltage : 5.0;")):
        _pair(ip, SRAM, ip / "lib" / (SRAM + "__" + corner + ".lib"), nominal)
    _file(ip / "gds" / (SRAM + ".gds"), "fixture")
    asap = flow / "platforms/asap7"
    _pair(asap, FAKE, asap / "lib/NLDM" / (FAKE + ".lib"), "")
    return flow


def test_catalog_observes_changes_without_manual_refresh(kit, tmp_path, monkeypatch):
    lookup = rtl_search.macro_catalog
    assert lookup("gf180")[SRAM]["lib"].endswith("__ff_n40C_5v50.lib")
    monkeypatch.setenv("CORNER", "TC")
    assert lookup("gf180")[SRAM]["lib"].endswith("__tt_025C_5v00.lib")
    for key in ("TC_TEMPERATURE", "TC_LIB_FILES", "TC_VOLTAGE", "CORNERS", "METAL_OPTION",
                "POWER_OPTION", "PDK_ROOT", "R2G_GF180_PDK_ROOT"):
        with monkeypatch.context() as changed:
            changed.setenv(key, str(tmp_path / "unsupported"))
            assert lookup("gf180") == {}
        assert SRAM in lookup("gf180")
    assert FAKE in lookup("asap7")
    monkeypatch.setattr(housekeeping, "orfs_flow_dir", lambda: tmp_path / "other/flow")
    assert lookup("asap7") == {} and lookup("gf180") == {}


def test_create_gf180_strips_model_then_power_only_on_copy(kit, tmp_path):
    src = tmp_path / "src"
    dut = _file(src / "top.v", f"module top(input clk);\n {SRAM} mem ({SIGNALS}, .VDD(1'b1), .VSS(1'b0));\n"
                "endmodule\n")
    original = dut.read_bytes()
    _file(src / "model.v", f"module {SRAM}(CLK,CEN,GWEN,WEN,A,D,Q,VDD,VSS); endmodule\n")
    dest = tmp_path / "workspace"
    meta = project.create(src, dest, "gf180", top="top")
    assert dut.read_bytes() == original
    assert [Path(f).name for f in meta["files"]] == ["top.v"]
    assert {fx["recipe"] for fx in meta["frontend_fixes"]} == {
        "macro_model_not_synthesized", "gf180_sram_power_ports"}
    staged = (dest / "rtl/top.v").read_text()
    assert SIGNALS in staged and ".VDD" not in staged and ".VSS" not in staged
    cfg = dest / "constraints/config.mk"
    assert "GDS_ALLOW_EMPTY" not in cfg.read_text()
    assert meta["macros"][SRAM]["gds"] in cfg.read_text()
    pdn = dest / "constraints/gf180_pdn.tcl"
    assert sha256(pdn.read_bytes()).hexdigest() == meta["macro_pdn"]["sha256"]
    assert "Metal3 Metal4" in pdn.read_text() and "r2g_sram" in pdn.read_text()
    first = pdn.read_bytes()
    project._write_config(dest, meta, None)
    assert pdn.read_bytes() == first
    model, = _script("macro_support").macro_table(cfg, str(kit / "platforms/gf180"), "gf180")
    assert model["master"] == SRAM and model["gds"] == meta["macros"][SRAM]["gds"]


def test_gf180_excludes_unqualified_grid_and_keeps_baseline(kit, tmp_path):
    src = _file(tmp_path / "src/top.v", "module top(input clk); endmodule\n")
    dest = tmp_path / "workspace"
    meta = project.create(src.parent, dest, "gf180", top="top")
    pdn = dest / "constraints/gf180_pdn.tcl"
    base = (FLOW / "platforms/gf180/pdn.tcl").read_bytes()
    assert pdn.read_bytes() == base and "macro_pdn" not in meta
    for macros in ({SRAM: {}}, {"unverified": {"gds": "placeholder.gds"}}):
        with pytest.raises(ValueError, match="macro power"):
            project._write_config(dest, dict(meta, macros=macros), None)
        assert pdn.read_bytes() == base


def test_asap7_abstract_has_no_signoff_geometry(kit, tmp_path):
    src = _file(tmp_path / "src/top.v", f"module top(input clk);\n {FAKE} mem(.CLK(clk));\nendmodule\n")
    dest = tmp_path / "workspace"
    meta = project.create(src.parent, dest, "asap7", top="top")
    assert list(meta["macros"]) == [FAKE] and "gds" not in meta["macros"][FAKE]
    config = (dest / "constraints/config.mk").read_text()
    assert "export GDS_ALLOW_EMPTY = " + FAKE in config
    assert "ADDITIONAL_GDS" not in config and "lib/NLDM/" + FAKE + ".lib" in config


def test_gf180_layer_map_honors_range_options_and_special_net_conflicts(tmp_path, monkeypatch):
    mod = _script("macro_support")
    _file(tmp_path / "config.mk", """export METAL_OPTION ?= 5LM_1TM
export KVALUE ?= 9
export TRACK_OPTION ?= 9t
export TECH_LEF ?= $(PLATFORM_DIR)/$(METAL_OPTION)_$(KVALUE)K_$(TRACK_OPTION).lef
export KLAYOUT_TECH_FILE = $(PLATFORM_DIR)/$(TRACK_OPTION).lyt
export MIN_ROUTING_LAYER = Metal2
export MAX_ROUTING_LAYER = Metal4
""")
    _file(tmp_path / "5LM_1TM_9K_9t.lef", "".join(
        f"LAYER Metal{i}\n TYPE ROUTING ;\nEND Metal{i}\n" for i in range(1, 6)))
    _file(tmp_path / "9t.lyt", """<layer-map>
    'Metal1.NET : 34/0' 'Metal1.SPNET : 34/0'
    'Metal2.NET : 36/0' 'Metal2.SPNET : 36/0'
    'Metal3.NET : 42/0' 'Metal3.SPNET : 42/1'
    'Metal4.NET : 46/0' 'Metal4.SPNET : 46/0'
    'Metal5.NET : 47/0' 'Metal5.SPNET : 47/0'
    </layer-map>""")
    assert mod.routing_layer_map(str(tmp_path), "gf180") == {"Metal2": "36/0", "Metal4": "46/0"}
    for unsupported in ("7t", "../9t"):
        monkeypatch.setenv("TRACK_OPTION", unsupported)
        assert mod.routing_layer_map(str(tmp_path), "gf180") == {}


@pytest.mark.parametrize("netlist", [None, "", "module top;", "module other; INV a(); endmodule",
                                     "module top; endmodule"])
def test_abstract_scope_requires_positive_final_census(tmp_path, monkeypatch, netlist):
    run = tmp_path / "backend/RUN_1"
    if netlist is not None:
        _file(run / "results/1_2_yosys.v", netlist)
    monkeypatch.setattr(pipeline, "latest_run", lambda _: run)
    meta = {"top": "top", "macros": {FAKE: {}, "physical": {"gds": "real.gds"}}}
    assert pipeline.abstract_masters(tmp_path, meta) == [FAKE]


def test_abstract_scope_follows_reachable_hierarchy(tmp_path, monkeypatch):
    run = tmp_path / "backend/RUN_1"
    _file(run / "results/1_2_yosys.v",
          f"module decoy; fakeregfile_64x64 unused(); endmodule\n"
          f"module wrapper; {FAKE} active(); endmodule\nmodule top; wrapper child(); endmodule\n")
    monkeypatch.setattr(pipeline, "latest_run", lambda _: run)
    meta = {"top": "top", "macros": {FAKE: {}, "fakeregfile_64x64": {}}}
    assert pipeline.abstract_masters(tmp_path, meta) == [FAKE]


@pytest.mark.parametrize("platform,master,final,proceed", [
    ("asap7", FAKE, FAKE, False), ("asap7", None, "INV", True),
    ("asap7", FAKE, "INV", True), ("gf180", SRAM, SRAM, True)])
def test_signoff_dispatch_accounts_for_physical_support(tmp_path, monkeypatch, platform, master, final, proceed):
    run = tmp_path / "backend/RUN_1"
    _file(run / "reports_orfs/synth_stat.txt", "fixture")
    _file(run / "results/1_2_yosys.v", f"module top(input clk);\n {final} m(.CLK(clk));\nendmodule\n")
    worker = object.__new__(pipeline.Pipeline)
    worker.store = Mock()
    worker.store.job.return_value = {"spec": {}}
    worker._flow_cores = Mock(return_value=1)
    worker._stage = Mock()
    worker._ok = Mock()
    worker._fail = Mock()
    worker._sh = Mock(return_value=0)
    worker._repair_after_signoff = Mock(return_value=False)
    macros = {} if not master else {master: {"gds": "ram.gds"} if master == SRAM else {}}
    meta = dict(profile_changed=[], top="top", files=["top.v"], macros=macros, frontend_fixes=[], missing_data_files=[])
    monkeypatch.setattr(project, "create", lambda *a, **kw: meta)
    monkeypatch.setattr(pipeline, "latest_run", lambda _: run)
    sizing = dict(cells=1, binding="area", die_side_um=10, period_ns=1, period_source="tiers")
    monkeypatch.setattr(project, "apply_sizing", lambda *a: sizing)
    monkeypatch.setattr(pipeline, "signoff_verdict", lambda _: dict(dual_clean=True, lvs="clean",
                                                                  drc="clean", drc_violations=0))
    worker._run_design_inner("j", "dut", tmp_path, "top", tmp_path, platform)
    assert [c.args[2] for c in worker._sh.call_args_list] == ["synth", "flow"] + (["signoff"] if proceed else [])
    if not proceed:
        scopes = [c.kwargs["detail"]["macro_scope"] for c in worker.store.set_design.call_args_list
                  if "macro_scope" in c.kwargs.get("detail", {})]
        assert len(scopes) == 1 and not scopes[0]["signoff_supported"]
        assert scopes[0]["abstract_masters"] == [FAKE]
        worker._fail.assert_called_once()
        worker._repair_after_signoff.assert_not_called()


@pytest.mark.parametrize("mode", ["drc", "lvs"])
@pytest.mark.parametrize("empty", [True, False])
@pytest.mark.parametrize("master", [FAKE, "fakeram_512x8", "fakeregfile_64x64", "INV_ASAP7_75t_R"])
def test_calibre_prep_blocks_abstract_cells_even_with_placeholder_geometry(tmp_path, monkeypatch,
                                                                          mode, empty, master):
    """Exercise the embedded checks with a stub hierarchy only."""
    prep = _script("calibre_signoff").PREP_GDS
    child = SimpleNamespace(name=master, is_empty=lambda: empty)
    top = SimpleNamespace(name="dut", is_top=lambda: True, called_cells=lambda: [33])
    layout = SimpleNamespace(read=Mock(), write=Mock(), cell=lambda idx: top if idx == "dut" else child,
                             find_layer=lambda *_: None)
    monkeypatch.setitem(sys.modules, "pya", SimpleNamespace(Layout=lambda: layout))
    for key, value in dict(SRC="fixture", OUT=str(tmp_path), TOP="dut", MODE=mode).items():
        monkeypatch.setenv(key, value)
    if master.startswith("fake"):
        with pytest.raises(ValueError, match="abstract macro"):
            exec(prep, {})
        layout.write.assert_not_called()
    else:
        exec(prep, {})
        layout.write.assert_called_once()


def test_abstract_nangate_scope_is_explicit(tmp_path):
    master = "fakeram45_256x16"
    (tmp_path/"metadata.json").write_text(json.dumps(dict(
        platform="nangate45", macros={master:{"lef": "ram.lef"}},
        sizing={"macros":{"masters":{master: 4}}})))
    info = pipeline.signoff_verdict(tmp_path)
    assert "无 GDS" in info["drc_scope"] and not info["dual_clean"]
