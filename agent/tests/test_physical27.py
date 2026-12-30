"""Synthetic worker exports. The test suite never invokes a tool or reads private runs."""
import hashlib
import json

import pytest

from r2g_agent import harness_forge as forge, harness_physical as hp, rsi_evidence as ev


def sha(data):
    return hashlib.sha256(data).hexdigest()


def write(path, obj):
    data = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
    path.write_bytes(data)
    return sha(data)


@pytest.fixture
def exports(tmp_path):
    case, top = "C00001", "unit"
    base = "/work/"+case
    project = base+"/out/asap7_"+case+"_bare"
    rtl = project+"/rtl/group/unit.v"
    tech = "/work/repo/r2g-skills/signoff-loop/assets/platforms/asap7/recipes/asap7_tech_um_skip.lef"
    sources = {f"{project}/constraints/{n}": ev.digest(n) for n in
               ("constraint.sdc", "asap7_pin_window.lef", "asap7_tech_asym.lef", "pdn_m1m2m3.tcl")}
    sources.update({rtl: ev.digest("RTL"), tech: hp.UM_LEF})
    prefix = f"export DESIGN_NAME = {top}\nexport PLATFORM = asap7\nexport VERILOG_FILES = {rtl}\n"
    config = prefix + f"# >>> r2g recipe {hp.UM}\noverride export TECH_LEF = {tech}\n# <<< r2g recipe {hp.UM}\n"
    sdc = b"create_clock -name core -period 200.0000\nset_input_delay 5.0000 port\n"
    env = [ev.digest(k) for k in ("drc", "lvs", "pex")]
    identity = sha(json.dumps(env).encode())
    p = dict(case=case, family="family", family_hash=sha(b"family"), receipt=ev.digest("receipt"),
             environment=identity, build="build", cores=4, aliases=[], abnormal=[], promotion_authorized=False,
             scope=ev.digest(["asap7", identity, "build", 4, .55]),
             origin=ev.Origin.from_case(dict(top=top, source_sha256={"group/unit.v": sources[rtl]})).as_record(),
             baseline=dict(passed=True, config_hash=ev.digest(prefix), gds=ev.digest("old"),
                           report=ev.digest("sign"), ppa=dict(core=100, die=125),
                           sdc=sha(b"create_clock -name core -period 200.000\nset_input_delay 5.000 port")),
             slots=[dict(passed=True, valid=True, recipes=[hp.UM, hp.LVT], config_hash=ev.digest("initial"))])
    folders = []
    for name, program in (("control", None), ("auto1", forge.build([("setup", 15, 70)]))):
        path = tmp_path/case/name
        (path/"proof").mkdir(parents=True)
        folders.append(path)
        q = dict(case=case, id=name, program=program, source=base, gds=p["baseline"]["gds"],
                 report=p["baseline"]["report"], limit=60, config=p["slots"][0]["config_hash"])
        result = dict(ok=True, seconds=10, flow_s=6, signoff_s=3, case=case, id=name,
                      request=write(path/"request.json", q), config=write(path/"config.mk", config.encode()),
                      sources=sources, top=top, checkpoint={"4_cts.odb": ev.digest("cts"), "4_cts.sdc": sha(sdc)},
                      **hp.TOOLS)
        dest = f"/worker/{case}/{name}"
        prefix_db = dest+"/work/results/asap7/unit/base/"
        log = [f"read_db {prefix_db}4_cts.odb", f"read_sdc {prefix_db}4_cts.sdc"]
        if program:
            result["script"] = write(path/"eco.tcl", forge.tcl(program).encode())
            log.extend(["source "+dest+"/eco.tcl", "R2G_ECO_BEGIN", "R2G_ECO_END"])
        log.append(prefix_db+"6_final.gds")
        sta = dict(finish__flow__errors__count=0, finish__design__instance__area__stdcell=33,
                   finish__power__total=0.001, finish__power__leakage__total=1e-6,
                   finish__design__core__area=100, finish__design__die__area=125,
                   finish__timing__setup__ws=-2, finish__timing__setup__tns=-3,
                   finish__timing__drv__setup_violation_count=2,
                   finish__timing__hold__ws=1, finish__timing__hold__tns=0,
                   finish__timing__drv__hold_violation_count=0)
        brief = dict(top=top, drc="violations", drc_results=1, lvs="CORRECT", wall_s=2.9)
        sign = dict(**brief, design_dir=dest, deck_drc_sha256=env[0], deck_lvs_sha256=env[1],
                    inputs=dict(original_gds_sha256=sha(name.encode()), pex_library_sha256=env[2],
                                drc_gds_sha256=ev.digest("d"), lvs_gds_sha256=ev.digest("l"),
                                source_cdl_sha256=ev.digest("cdl")),
                    drc_mode="flat", drc_groups={"A":"333 rule checks", "B":"ACTIVE.AUX.3"},
                    drc_rules_reported=334, drc_group_a=dict(complete=True, exit=0),
                    drc_group_b=dict(complete=True, exit=0, stopped_after_group_a_violations=False),
                    lvs_detail=dict(verdict="CORRECT", exit=0), drc_violations={"M5.S.5":1})
        files = {"sta.json": sta, "proof/signoff.json": sign, "6_final.sdc": sdc, "6_final.gds": name.encode(),
                 "6_final.v": b"module unit (); endmodule", "signoff.log": brief, "flow.log":"\n".join(log).encode()}
        result["artifacts"] = {k:write(path/k, v) for k, v in files.items()}
        result["artifacts"]["6_final.odb"] = ev.digest("not exported")
        write(path/"result.json", result)
    return p, *folders


def test_full_and_replay(exports):
    p, c, d = exports
    ctrl = hp.verify(c, p)
    row = hp.verify(d, p, control=ctrl)
    assert row["receipt"] != ctrl["receipt"] and row["control"] == ctrl["receipt"]
    assert row["ok"] and row["metrics"]["setup_tns"] == -3 and not ev.closed(row["metrics"])
    assert row["metrics"]["area"] == 33 and row["seconds"] == 10 and not row["promotion_authorized"]
    for folder in (c, d):
        for k in hp.ARTIFACTS - hp.COMPACT - {"6_final.odb"}:
            (folder/k).unlink()
    assert hp.verify(c, p, compact=True) == ctrl
    assert hp.verify(d, p, compact=True, control=ctrl) == row
    with pytest.raises(ValueError):
        hp.verify(d, p, control=ctrl)


@pytest.mark.parametrize("target", ["request.json", "config.mk", "eco.tcl", "flow.log", "sta.json",
                                    "proof/signoff.json", "6_final.sdc", "6_final.gds", "6_final.v", "signoff.log"])
def test_every_export_is_bound(exports, target):
    p, c, d = exports
    with (d/target).open("ab") as f:
        f.write(b" ")
    with pytest.raises(ValueError):
        hp.verify(d, p, control=hp.verify(c, p))


@pytest.mark.parametrize(("file", "keys", "value"), [
    ("result.json", "checkpoint 4_cts.odb", ev.digest("different")),
    ("result.json", "worker", ev.digest("other")),
    ("result.json", "seconds", 8),
    ("result.json", "sources /work/C00001/out/asap7_C00001_bare/rtl/group/unit.v", ev.digest("different")),
    ("proof/signoff.json", "drc_group_b complete", False),
    ("proof/signoff.json", "drc_group_a exit", 1),
    ("proof/signoff.json", "lvs_detail verdict", "INCORRECT"),
    ("proof/signoff.json", "inputs pex_library_sha256", ev.digest("other")),
    ("proof/signoff.json", "inputs original_gds_sha256", ev.digest("other")),
    ("proof/signoff.json", "drc_violations", {}),
    ("sta.json", "finish__timing__setup__tns", 0),
    ("sta.json", "finish__power__total", 0),
])
def test_resealed_inconsistent_records(exports, file, keys, value):
    p, c, d = exports
    obj = row = json.loads((d/file).read_bytes())
    *nested, final = keys.split()
    for key in nested:
        row = row[key]
    row[final] = value
    digest = write(d/file, obj)
    if file != "result.json":
        r = json.loads((d/"result.json").read_bytes())
        r["artifacts"][file] = digest
        write(d/"result.json", r)
    with pytest.raises(ValueError):
        hp.verify(d, p, control=hp.verify(c, p))


@pytest.mark.parametrize("mode", ["extra_marker", "tcl", "sdc", "control_receipt", "alias", "family", "origin"])
def test_semantics_of_matching_receipts(exports, mode):
    p, c, d = exports
    ctrl = hp.verify(c, p)
    result = json.loads((d/"result.json").read_bytes())
    if mode == "extra_marker":
        result["artifacts"]["flow.log"] = write(d/"flow.log", (d/"flow.log").read_bytes()+b"\nR2G_ECO_BEGIN")
    elif mode == "tcl":
        result["script"] = write(d/"eco.tcl", forge.tcl(forge.build([("buffer", 5)])).encode())
    elif mode == "sdc":
        result["artifacts"]["6_final.sdc"] = write(d/"6_final.sdc", b"create_clock -period 300.0")
    elif mode == "control_receipt":
        ctrl["seconds"] = 0
    elif mode == "alias":
        p["aliases"].append("shared_top")
    elif mode == "family":
        p["family"] = "unrelated"
    elif mode == "origin":
        p["origin"]["files"] = []
    write(d/"result.json", result)
    with pytest.raises(ValueError):
        hp.verify(d, p, control=ctrl)


def test_timeout_is_charged_without_metrics(exports):
    p, c, d = exports
    q = json.loads((d/"request.json").read_bytes())
    failed = dict(case=p["case"], id=q["id"], ok=False, request=sha((d/"request.json").read_bytes()),
                  seconds=60.2, error="timed out")
    write(d/"result.json", failed)
    row = hp.verify(d, p, control=hp.verify(c, p))
    assert not row["ok"] and row["seconds"] == 60.2 and row["reason"] == "timed out"
    assert row["metrics"] is None and row["receipt"]
