"""Exercise the exact Python→Bash handoff without running a checker."""
import json
from pathlib import Path
import subprocess
import pytest

FLOW = Path(__file__).resolve().parents[1]/"scripts/flow"


@pytest.mark.parametrize("table,expected", [
    ([], "||"),
    ([{"master":"fakeram45_64x32","lef":"/fake.lef"}], "||"),
    ([{"master":"real","lef":"/a.lef","gds":"/a.gds"}], "real|real=/a.lef|metal2=13/0")])
def test_layer_map_cannot_become_a_master(table, expected):
    script = (FLOW/"run_drc.sh").read_text()
    start = script.index("  IFS=$'\\t' read -r _MI_MASTERS")
    stop = script.index("  if [[ -n \"${_MI_MASTERS",start)
    probe = 'set -eu\n_MI="$1"\n'+script[start:stop]+'printf "%s|%s|%s" "$_MI_MASTERS" "$_MI_PAIRS" "$_MI_LAYERS"'
    data = json.dumps({"table":table,"layers":{"metal2":"13/0"}})
    assert subprocess.check_output(["bash","-c",probe,"test",data],text=True)==expected


@pytest.mark.parametrize("exists",[True,False])
def test_gf180_def_needs_project_lef_and_library(tmp_path,exists):
    script = (FLOW/"run_netgen_lvs.sh").read_text()
    start = script.index("_gf_sram_lefs=()")
    stop = script.index('POWERED_NETLIST="$LVS_DIR/powered.v"',start)
    lef=tmp_path/"sram.lef"
    lib=tmp_path/"sram.lib"
    lib.touch()
    if exists:lef.touch()
    cfg=tmp_path/"config.mk"
    cfg.write_text(f"export ADDITIONAL_LIBS = {lib}\nexport ADDITIONAL_LEFS = {lef}\n")
    probe = ('set -eu\nPLATFORM=gf180\nDEF_FILE=chip.def\nLVS_LIBS=()\nFLOW_DIR="$1"\nCONFIG_MK="$2"\n'
             '_powered_netlist_unavailable() { exit 42; }\n'+script[start:stop]+
             'printf "%s|%s" "${LVS_LIBS[0]}" "${_gf_sram_lefs[0]}"\n')
    (tmp_path/"macro_support.py").write_bytes((FLOW/"macro_support.py").read_bytes())
    path=tmp_path/"snippet.sh"
    path.write_text(probe)
    r=subprocess.run(["bash",str(path),str(tmp_path),str(cfg)],capture_output=True,text=True)
    if exists:assert r.returncode==0 and r.stdout==f"{lib}|{lef}"
    else:assert r.returncode==42
