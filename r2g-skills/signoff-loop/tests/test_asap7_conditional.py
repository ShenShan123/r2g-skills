"""ASAP7 is a CONDITIONAL platform: on exactly when the host has the Calibre apparatus.

What is pinned here (2026-11-25):
  * the capability probe — ready with everything, and for EACH item on its own: missing it
    makes the platform unavailable, names it, and nothing else changes (fail closed);
  * a licence that is configured but not reachable is missing; its value is never printed;
  * check_env.sh says ready / lists what is missing;
  * the Calibre runner's honesty rules, against stub tools: clean needs the WHOLE deck
    (both rule groups, the expected number of rule checks) with zero results; missing
    apparatus and a failed licence checkout read `skipped`; a budget expiry `timeout`;
  * the extractors: an ASAP7 verdict is only ever read from Calibre.
None of this needs Calibre, a licence or a deck: the real run is the 203 record in
docs/asap7_conditional_platform_20261125.md.
"""
from __future__ import annotations

import json
import os
import socket
import stat
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path

import pytest

import calibre_signoff as signoff
import platform_capability as pc

SKILL = Path(__file__).resolve().parents[1]
FLOW = SKILL / "scripts" / "flow"
EXTRACT = SKILL / "scripts" / "extract"
ITEMS = ("calibre_exe", "calibre_licence", "drc_deck", "lvs_deck", "openroad", "klayout")


def _exe(path: Path, body: str = "#!/bin/sh\nexit 0\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


CALIBRE_VERSION_STUB = "#!/bin/bash\necho '//  Calibre v2025.1_16.10    stub'\nexit 0\n"
ITEMS = ITEMS + ("calibre_runs",)


@pytest.fixture
def licence_server():
    """A listening TCP socket standing in for a licence server (reachable = connectable)."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    yield "%d@127.0.0.1" % srv.getsockname()[1]
    srv.close()


@pytest.fixture
def host(tmp_path, licence_server):
    """A fake host with the complete apparatus: (flow_dir, env)."""
    pdir = tmp_path / "orfs" / "flow" / "platforms" / "asap7"
    (pdir / "lib" / "NLDM").mkdir(parents=True)
    (pdir / "lib" / "NLDM" / "a.lib.gz").write_text("lib")
    (pdir / "rcx.rules").write_text("rules")
    (pdir / "config.mk").write_text("export RCX_RULES = $(PLATFORM_DIR)/rcx.rules\n"
                                    "export LIB_FILES += $($(CORNER)_LIB_FILES)\n")
    (tmp_path / "orfs" / "flow" / "Makefile").write_text("all:\n")
    decks = tmp_path / "decks"
    decks.mkdir()
    for n in ("drc.rul", "lvs.rul"):
        (decks / n).write_text("#ENCRYPTED\n" + "x" * 4096)
    env = {
        "PATH": "/usr/bin:/bin",
        "CALIBRE_EXE": str(_exe(tmp_path / "cal" / "bin" / "calibre", CALIBRE_VERSION_STUB)),
        "MGLS_LICENSE_FILE": licence_server,
        "ASAP7_CALIBRE_DRC_DECK": str(decks / "drc.rul"),
        "ASAP7_CALIBRE_LVS_DECK": str(decks / "lvs.rul"),
        "OPENROAD_EXE": str(_exe(tmp_path / "or" / "openroad")),          # the pinned stock build
        "KLAYOUT_CMD": str(_exe(tmp_path / "kl" / "klayout")),
    }
    return str(tmp_path / "orfs" / "flow"), env


# ------------------------------------------------------------------ the capability probe
def test_ready_when_every_item_is_present(host):
    flow, env = host
    caps = pc.probe_platform(flow, "asap7", env=env)
    assert caps["missing"] == [] and caps["strict_signoff_ready"] is True
    assert caps["tier"] == "strict_signoff_ready" and caps["conditional"] is True
    assert caps["drc_deck"]["engine"] == "calibre" and caps["lvs"]["engine"] == "calibre"
    assert caps["antenna"]["not_applicable"] is True
    assert pc.unsupported_reason("asap7", env=env, flow_dir=flow) is None
    assert "STRICT-READY" in pc._summary_line(caps)


@pytest.mark.parametrize("item", ITEMS)
def test_each_missing_item_alone_makes_it_unavailable(host, item):
    flow, env = host
    env = dict(env)
    if item == "calibre_runs":                         # present, but cannot start on this host
        env["CALIBRE_EXE"] = str(_exe(Path(env["CALIBRE_EXE"]).parent / "calibre_broken",
                                      "#!/bin/bash\necho 'libnuma.so.1: cannot open shared object file' >&2\nexit 127\n"))
    for var in {"calibre_exe": ["CALIBRE_EXE"], "calibre_licence": ["MGLS_LICENSE_FILE"],
                "drc_deck": ["ASAP7_CALIBRE_DRC_DECK"], "lvs_deck": ["ASAP7_CALIBRE_LVS_DECK"],
                "openroad": ["OPENROAD_EXE"], "klayout": ["KLAYOUT_CMD"], "calibre_runs": []}[item]:
        del env[var]
    env["PATH"] = ""                                   # nothing may be found by accident
    caps = pc.probe_platform(flow, "asap7", env=env)
    assert caps["missing"] == [item]
    assert caps["strict_signoff_ready"] is False and caps["supported"] is False
    assert caps["tier"] == "conditional_unavailable"
    label = caps["apparatus"][item]["label"]
    assert caps["unsupported_reason"] == "needs: " + label
    assert pc.unsupported_reason("asap7", env=env, flow_dir=flow) == "needs: " + label
    assert caps["missing_items"][0]["configure"] and caps["missing_items"][0]["label_zh"]
    line = pc._summary_line(caps)
    assert "NOT AVAILABLE" in line and "MISS " + label in line and "STRICT-READY" not in line
    # fail closed: no capability is claimed for a platform that is not available
    assert "lvs" not in caps and "rcx" not in caps


def test_missing_platform_dir_is_reported(host, tmp_path):
    _, env = host
    caps = pc.probe_platform(str(tmp_path / "empty"), "asap7", env=env)
    assert caps["missing"] == ["platform_dir"]


def test_a_configured_but_unreachable_licence_is_missing(host):
    flow, env = host
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()                                           # nothing listens there now
    caps = pc.probe_platform(flow, "asap7", env={**env, "MGLS_LICENSE_FILE": "%d@127.0.0.1" % port})
    assert caps["missing"] == ["calibre_licence"]
    assert "not reachable" in caps["apparatus"]["calibre_licence"]["detail"]


def test_licence_file_forms(host, tmp_path, licence_server):
    flow, env = host
    port = licence_server.split("@")[0]
    served = tmp_path / "served.lic"
    served.write_text("SERVER 127.0.0.1 ANY %s\nUSE_SERVER\n" % port)
    assert pc.licence_status({"MGLS_LICENSE_FILE": str(served)})["ok"] is True
    assert pc.licence_status({"MGLS_LICENSE_FILE": str(tmp_path / "absent.lic")})["ok"] is False
    dead = tmp_path / "dead.lic"
    dead.write_text("SERVER 127.0.0.1 ANY 1\n")          # port 1: nothing listens
    assert pc.licence_status({"MGLS_LICENSE_FILE": str(dead)})["ok"] is False
    assert pc.licence_status({})["ok"] is False


@pytest.mark.parametrize("breakage", ["placeholder_deck", "deck_is_a_directory", "openroad_not_executable",
                                      "calibre_not_executable"])
def test_fail_closed_on_things_that_only_look_configured(host, tmp_path, breakage):
    flow, env = host
    env = dict(env, PATH="")
    if breakage == "placeholder_deck":
        Path(env["ASAP7_CALIBRE_DRC_DECK"]).write_text("see https://asap.asu.edu\n")     # the public README
        want = "drc_deck"
    elif breakage == "deck_is_a_directory":
        env["ASAP7_CALIBRE_LVS_DECK"] = str(tmp_path)
        want = "lvs_deck"
    elif breakage == "openroad_not_executable":
        Path(env["OPENROAD_EXE"]).chmod(0o644)
        want = "openroad"
    else:
        Path(env["CALIBRE_EXE"]).chmod(0o644)
        want = "calibre_exe"
    caps = pc.probe_platform(flow, "asap7", env=env)
    assert caps["missing"] == [want] and caps["strict_signoff_ready"] is False


def test_default_route_is_the_stock_openroad_with_the_side_safe_lef(host):
    flow, env = host
    item = pc.probe_platform(flow, "asap7", env=env)["apparatus"]["openroad"]
    assert item["ok"] and item["route"] == "stock" and item["verified"] == "stock"
    assert item["path"] == env["OPENROAD_EXE"] and pc.asap7_route(env) == "stock"


def test_a_declared_asap7_openroad_selects_the_patched_route_and_says_it_is_a_declaration(host, tmp_path):
    flow, env = host
    exe = _exe(tmp_path / "a7" / "openroad")
    env = dict(env, R2G_ASAP7_OPENROAD_EXE=str(exe))
    item = pc.probe_platform(flow, "asap7", env=env)["apparatus"]["openroad"]
    assert item["ok"] and item["route"] == "patched" and item["path"] == str(exe)
    assert item["verified"] == "declared" and "cannot be detected" in item["detail"]
    assert "not verifiable from the binary" in pc._summary_line(pc.probe_platform(flow, "asap7", env=env))
    import hashlib
    Path(str(exe) + ".r2g-asap7.json").write_text(json.dumps(
        {"patch_sha256": "ab" * 32, "binary_sha256": hashlib.sha256(exe.read_bytes()).hexdigest(),
         "base_commit": "6b9d7fb806"}))
    assert pc.asap7_openroad(env)["verified"] == "installer_built"
    exe.write_text("#!/bin/sh\nexit 1\n")                # binary replaced after the build
    assert pc.asap7_openroad(env)["verified"] == "declared"


def test_a_declared_but_broken_asap7_openroad_is_not_replaced_by_the_stock_one(host, tmp_path):
    flow, env = host
    env = dict(env, R2G_ASAP7_OPENROAD_EXE=str(tmp_path / "gone" / "openroad"))
    caps = pc.probe_platform(flow, "asap7", env=env)
    assert caps["missing"] == ["openroad"] and caps["apparatus"]["openroad"]["route"] == "patched"


def test_the_manifest_never_carries_the_licence_value(host):
    flow, env = host
    r = subprocess.run([sys.executable, str(FLOW / "platform_capability.py"), "--flow-dir", flow,
                        "--platform", "asap7", "--no-resolve-env"],
                       env={**os.environ, **env}, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    man = json.loads(r.stdout)
    assert man["platforms"]["asap7"]["strict_signoff_ready"] is True
    assert man["resolved_env"]["MGLS_LICENSE_FILE"] == "<set>"
    assert env["MGLS_LICENSE_FILE"] not in r.stdout
    summary = subprocess.run([sys.executable, str(FLOW / "platform_capability.py"), "--flow-dir", flow,
                              "--platform", "asap7", "--no-resolve-env", "--summary", "--strict"],
                             env={**os.environ, **env}, capture_output=True, text=True, timeout=120)
    assert summary.returncode == 0 and env["MGLS_LICENSE_FILE"] not in summary.stdout


def test_other_platforms_do_not_see_the_asap7_variables(host):
    """Same probe, same answers, with or without the ASAP7 apparatus in the environment."""
    flow, env = host
    a = pc.probe_platform(flow, "nangate45", env={"PATH": ""})
    b = pc.probe_platform(flow, "nangate45", env={**env, "PATH": ""})
    assert a == b
    only_asap7 = {k: v for k, v in env.items() if k in pc.ASAP7_ENV_KEYS}
    assert pc.signoff_env_digest({"ORFS_ROOT": "/x"}) == pc.signoff_env_digest({"ORFS_ROOT": "/x", **only_asap7})


# ------------------------------------------------------------------ the frozen apparatus
def test_frozen_apparatus_is_appended_once_and_respects_the_config(tmp_path):
    cfg = tmp_path / "config.mk"
    cfg.write_text("export DESIGN_NAME = t\nexport PLATFORM = asap7\n")
    added = pc.ensure_asap7_config(str(cfg), route="stock")
    assert added == ["TECH_LEF", "SC_LEF", "PDN_TCL", "VIA_IN_PIN_MIN_LAYER", "VIA_IN_PIN_MAX_LAYER"]
    text = cfg.read_text()
    assert "override export TECH_LEF = " in text and "export VIA_IN_PIN_MAX_LAYER = M1" in text
    assert "asap7sc7p5t_R_side_safe_pin_window.lef" in text and "[pin-access route: stock]" in text
    for name in ("asap7_tech_asym.lef", "pdn_m1m2m3.tcl", *pc.ASAP7_SC_LEF.values()):
        assert (pc.ASAP7_ASSETS / name).is_file(), name
    assert pc.ensure_asap7_config(str(cfg), route="stock") == [] and cfg.read_text() == text    # idempotent
    # a repair recipe's (or the user's) own LEF is left alone
    mine = tmp_path / "mine.mk"
    mine.write_text("export PLATFORM = asap7\noverride export TECH_LEF = /my/tech.lef\nexport SC_LEF = /my/sc.lef\n")
    assert pc.ensure_asap7_config(str(mine), route="stock") == ["PDN_TCL", "VIA_IN_PIN_MIN_LAYER", "VIA_IN_PIN_MAX_LAYER"]
    assert mine.read_text().count("TECH_LEF") == 1


def test_the_cell_lef_follows_the_pin_access_route(tmp_path):
    """Stock OpenROAD gets the side-safe LEF; a declared patched build the edge pin-window LEF.
    The edge LEF on a stock OpenROAD is the known-bad combination and is called out."""
    patched = tmp_path / "p.mk"
    patched.write_text("export PLATFORM = asap7\n")
    pc.ensure_asap7_config(str(patched), route="patched")
    assert "asap7sc7p5t_R_edge_pin_window.lef" in patched.read_text()
    assert pc.asap7_config_route_conflict(str(patched), route="patched") is None
    assert "pin-access fix" in pc.asap7_config_route_conflict(str(patched), route="stock")
    stock = tmp_path / "s.mk"
    stock.write_text("export PLATFORM = asap7\n")
    pc.ensure_asap7_config(str(stock), route="stock")
    assert pc.asap7_config_route_conflict(str(stock), route="stock") is None
    assert pc.asap7_route({}) == "stock" and pc.asap7_route({"R2G_ASAP7_OPENROAD_EXE": "/x"}) == "patched"
    r = subprocess.run([sys.executable, str(FLOW / "platform_capability.py"), "--ensure-asap7-config", str(patched)],
                       env={k: v for k, v in os.environ.items() if k != "R2G_ASAP7_OPENROAD_EXE"},
                       capture_output=True, text=True)
    assert r.returncode == 0 and "WARNING" in r.stderr and "V0.M1.AUX.3" in r.stderr


def test_the_side_safe_lef_only_narrows_pins(tmp_path):
    """Same macros, same M1 metal (pin + OBS), fewer pin shapes near the cell sides — never more."""
    import re
    def macros(text):
        return dict(re.findall(r"MACRO (\S+)\n(.*?)\nEND \1", text, flags=re.S))
    def m1_area(body, section):
        tot = 0.0
        for blk in re.findall(section, body, flags=re.S):
            for x1, y1, x2, y2 in re.findall(r"RECT (\S+) (\S+) (\S+) (\S+) ;", blk):
                tot += (float(x2) - float(x1)) * (float(y2) - float(y1))
        return tot
    edge = macros((pc.ASAP7_ASSETS / "asap7sc7p5t_R_edge_pin_window.lef").read_text())
    safe = macros((pc.ASAP7_ASSETS / "asap7sc7p5t_R_side_safe_pin_window.lef").read_text())
    assert set(edge) == set(safe) and len(edge) == 212
    changed = [m for m in edge if edge[m] != safe[m]]
    assert len(changed) == 117
    for m in changed:
        pins = r"  PIN (?!VDD|VSS)\S+\n.*?LAYER M1 ;\n(.*?)    END"
        assert m1_area(safe[m], pins) < m1_area(edge[m], pins), m      # pin area only ever shrinks
        assert re.findall(r"  PIN (\S+)", safe[m]) == re.findall(r"  PIN (\S+)", edge[m])   # no pin disappears


def test_the_lvs_cell_library_is_the_recorded_one():
    import hashlib
    cdl = pc.ASAP7_ASSETS / "asap7sc7p5t_R_lvs_cells.cdl"
    assert hashlib.sha256(cdl.read_bytes()).hexdigest() == \
        "022309a875c9abd3e8c09cc93cbb307d9bbea0b02879461923c3ea71169262df"
    text = cdl.read_text()
    assert text.count(".SUBCKT ") == 212 and "BSD 3-Clause" in text


# ------------------------------------------------------------------ check_env.sh
def _check_env(flow, env, tmp_path):
    envfile = tmp_path / "host.env"
    envfile.write_text("".join('export %s="%s"\n' % kv for kv in env.items() if kv[0] != "PATH")
                       + 'export ORFS_ROOT="%s"\n' % Path(flow).parent)
    run_env = {k: v for k, v in os.environ.items()
               if k not in pc.ASAP7_ENV_KEYS and k not in ("KLAYOUT_CMD", "ORFS_ROOT", "FLOW_DIR", "OPENROAD_EXE")}
    run_env.update(R2G_ENV_FILE=str(envfile), R2G_IGNORE_ENV_LOCAL="1")
    return subprocess.run(["bash", str(FLOW / "check_env.sh"), "--platform", "asap7"], env=run_env,
                          capture_output=True, text=True, timeout=300)


def test_check_env_reports_ready(host, tmp_path):
    flow, env = host
    r = _check_env(flow, env, tmp_path)
    assert "asap7        STRICT-READY" in r.stdout, r.stdout[-3000:]
    assert "ok   Calibre licence: MGLS_LICENSE_FILE set, licence reachable" in r.stdout
    assert "MISS strict capability: asap7" not in r.stdout
    assert env["MGLS_LICENSE_FILE"] not in r.stdout + r.stderr


def test_check_env_lists_every_missing_item(host, tmp_path):
    flow, env = host
    bare = {k: v for k, v in env.items() if k in ("KLAYOUT_CMD", "OPENROAD_EXE")}
    r = _check_env(flow, bare, tmp_path)
    assert r.returncode != 0
    assert "asap7        NOT AVAILABLE on this host" in r.stdout
    assert "ok   OpenROAD for ASAP7" in r.stdout and "stock OpenROAD + side-safe cell LEF" in r.stdout
    for label in ("Calibre executable", "Calibre licence", "official ASAP7 Calibre DRC deck",
                  "official ASAP7 Calibre LVS deck"):
        assert "MISS " + label in r.stdout, label
    assert "MISS strict capability: asap7" in r.stdout


# ------------------------------------------------------------------ the Calibre runner (stub tools)
CALIBRE_STUB = r'''#!/usr/bin/env python3
import os, re, sys, time
mode = os.environ.get("STUB_MODE", "clean")
if "-version" in sys.argv:
    print("Calibre v2025.1_16.10 stub"); sys.exit(0)
svrf = open(sys.argv[-1]).read()
if "-lvs" in sys.argv:
    if mode == "licence":
        print("// ERROR: Could not check out the license for calibrelvs"); sys.exit(4)
    print("LVS completed. %s. See report file: mask.lvs.rep" % ("INCORRECT" if mode == "lvs_bad" else "CORRECT"))
    open("mask.lvs.rep", "w").write("rep\n"); sys.exit(0)
group_b = "DRC SELECT CHECK ACTIVE.AUX.3" in svrf
if mode == "licence":
    print("// ERROR: unable to obtain a license"); sys.exit(4)
if mode == "b_hangs" and group_b:
    time.sleep(60)
n = 1 if group_b else int(os.environ.get("STUB_A_RULES", "333"))
names = ["ACTIVE.AUX.3"] if group_b else ["M1.S.%d" % i for i in range(n)]
bad = {"M1.S.6": 6, "V0.M1.AUX.3": 2} if (mode == "a_dirty" and not group_b) else {}
if bad:
    names = list(bad) + names[: n - len(bad)]
with open("drc_report", "w") as f:
    for x in names:
        f.write("RULECHECK %s ..... TOTAL Result Count = %d (%d)\n" % (x, bad.get(x, 0), bad.get(x, 0)))
    f.write("--- SUMMARY\nTOTAL DRC RuleChecks Executed:   %d\n" % len(names))
'''
KLAYOUT_STUB = '''#!/bin/sh
cp "$SRC" "$OUT/$MODE.gds"
echo '{"top_level_pin_labels_copied": 3}' > "$OUT/gds_prep_$MODE.json"
'''
OPENROAD_STUB = r'''#!/usr/bin/env python3
import re, sys
tcl = open(sys.argv[-1]).read()
out = re.findall(r"\{([^}]*)\}", tcl)[-1]
open(out, "w").write(".SUBCKT t a b\nX1 a $3[0] INVx1_ASAP7_75t_R\nXf1 FILLER_ASAP7_75t_R\nXt1 VDD VSS TAPCELL_ASAP7_75t_R\n.ENDS\n")
'''


@pytest.fixture
def stub(tmp_path):
    decks = tmp_path / "decks"
    decks.mkdir()
    for n in ("drc.rul", "lvs.rul"):
        (decks / n).write_text("x" * 4096)
    (tmp_path / "6_final.gds").write_bytes(b"GDS" * 100)
    (tmp_path / "6_final.odb").write_bytes(b"ODB")
    env = dict(os.environ,
               CALIBRE_EXE=str(_exe(tmp_path / "cal" / "bin" / "calibre", CALIBRE_STUB)),
               KLAYOUT_CMD=str(_exe(tmp_path / "klayout", KLAYOUT_STUB)),
               R2G_ASAP7_OPENROAD_EXE=str(_exe(tmp_path / "openroad", OPENROAD_STUB)),
               MGLS_LICENSE_FILE="1@localhost", ASAP7_CALIBRE_DRC_DECK=str(decks / "drc.rul"),
               ASAP7_CALIBRE_LVS_DECK=str(decks / "lvs.rul"), R2G_CALIBRE_LOCK_DIR=str(tmp_path / "seats"),
               R2G_CALIBRE_LICENCE_RETRIES="1", R2G_CALIBRE_LICENCE_WAIT_S="0")
    for k in ("ASAP7_PDK_DIR", "CALIBRE_DRC_RULES", "ASAP7_LVS_CELL_CDL", "R2G_CALIBRE_DRC_KEEP_GOING",
              "R2G_CALIBRE_MAX_JOBS"):
        env.pop(k, None)

    def run(kind, mode="clean", timeout="60", **extra):
        out = tmp_path / ("%s_result.json" % kind)
        cmd = [sys.executable, str(FLOW / "calibre_signoff.py"), kind, "--gds", str(tmp_path / "6_final.gds"),
               "--top", "t", "--work", str(tmp_path / ("work_" + kind)), "--result", str(out),
               "--timeout", timeout, "--run-tag", "RUN_x"]
        if kind == "lvs":
            cmd += ["--odb", str(tmp_path / "6_final.odb")]
        r = subprocess.run(cmd, env={**env, "STUB_MODE": mode, **extra}, capture_output=True, text=True, timeout=180)
        return json.loads(out.read_text()), r
    run.env, run.tmp = env, tmp_path
    return run


@pytest.mark.parametrize("value", [None, "", "0"])
def test_calibre_no_default_seat_limit(monkeypatch, tmp_path, value):
    seats = tmp_path / "seats"
    monkeypatch.setenv("R2G_CALIBRE_LOCK_DIR", str(seats))
    if value is None:
        monkeypatch.delenv("R2G_CALIBRE_MAX_JOBS", raising=False)
    else:
        monkeypatch.setenv("R2G_CALIBRE_MAX_JOBS", value)
    with signoff.Seat() as slot:
        assert slot.fd is None and not seats.exists()


@pytest.mark.parametrize("limit", [1, 2])
def test_calibre_explicit_limit_waits_then_releases(monkeypatch, tmp_path, limit):
    def no_slots_left(_):
        raise TimeoutError("no slots left")

    monkeypatch.setenv("R2G_CALIBRE_LOCK_DIR", str(tmp_path))
    monkeypatch.setenv("R2G_CALIBRE_MAX_JOBS", str(limit))
    monkeypatch.setattr(signoff.time, "sleep", no_slots_left)
    with ExitStack() as stack:
        for _ in range(limit):
            assert stack.enter_context(signoff.Seat()).fd is not None
        with pytest.raises(TimeoutError, match="no slots left"), signoff.Seat():
            pytest.fail("extra seat acquired")
    with signoff.Seat() as slot:
        assert slot.fd is not None


@pytest.mark.parametrize("value", ["-1", "abc"])
def test_calibre_invalid_limit_fails_explicitly(monkeypatch, value):
    monkeypatch.setenv("R2G_CALIBRE_MAX_JOBS", value)
    with pytest.raises(ValueError, match="R2G_CALIBRE_MAX_JOBS"), signoff.Seat():
        pytest.fail("invalid limit accepted")


def test_drc_clean_needs_the_whole_deck(stub):
    res, r = stub("drc")
    assert r.returncode == 0, r.stderr
    assert res["status"] == "clean" and res["total_violations"] == 0 and res["engine"] == "calibre"
    assert res["rules_executed"] == 334 and res["groups"]["B"]["rules_executed"] == 1
    assert res["gds_sha256"] and res["deck_sha256"] and res["run_tag"] == "RUN_x"


def test_drc_violations_are_reported_per_rule_and_the_slow_check_is_skipped(stub):
    res, _ = stub("drc", "a_dirty")
    assert res["status"] == "violations" and res["total_violations"] == 8
    assert {k: v["count"] for k, v in res["categories"].items()} == {"M1.S.6": 6, "V0.M1.AUX.3": 2}
    assert "B" not in res["groups"] and res["slow_check_skipped_after_violations"] is True


def test_drc_explicit_full_check_preserves_group_a_violations(stub):
    res, _ = stub("drc", "a_dirty", R2G_CALIBRE_DRC_KEEP_GOING="1", R2G_CALIBRE_MAX_JOBS="2")
    assert res["status"] == "violations" and res["total_violations"] == 8
    assert res["rules_executed"] == 334 and res["groups"]["B"]["complete"]
    assert not res["slow_check_skipped_after_violations"]
    assert (stub.tmp / "seats/seat0").exists()


def test_drc_with_an_unfinished_slow_check_is_never_clean(stub):
    res, r = stub("drc", "b_hangs", timeout="3")
    assert res["status"] == "timeout" and res["total_violations"] is None
    assert "ACTIVE.AUX.3" in res["reason"] and r.returncode != 0


def test_drc_with_the_wrong_number_of_rule_checks_is_not_clean(stub):
    res, _ = stub("drc", STUB_A_RULES="12")
    assert res["status"] == "failed" and "rule checks" in res["reason"]


def test_a_failed_licence_checkout_reads_skipped_after_retrying(stub):
    res, r = stub("drc", "licence")
    assert res["status"] == "skipped" and "licence_unavailable" in res["reason"]
    assert res["groups"]["A"]["attempts"] == 2 and r.returncode == 0
    res, _ = stub("lvs", "licence")
    assert res["status"] == "skipped" and res["reason"] == "calibre_licence_unavailable"


@pytest.mark.parametrize("drop,item", [("CALIBRE_EXE", "calibre_exe"), ("MGLS_LICENSE_FILE", "calibre_licence"),
                                       ("ASAP7_CALIBRE_DRC_DECK", "drc_deck"), ("KLAYOUT_CMD", "klayout")])
def test_missing_apparatus_is_skipped_never_clean(stub, drop, item):
    env = {k: v for k, v in stub.env.items() if k != drop}
    env["PATH"] = str(Path(sys.executable).parent)       # no calibre / klayout to stumble on
    for k in ("MGC_HOME", "CALIBRE_HOME", "SALT_LICENSE_SERVER", "LM_LICENSE_FILE"):
        env.pop(k, None)
    out = stub.tmp / "skip.json"
    r = subprocess.run([sys.executable, str(FLOW / "calibre_signoff.py"), "drc", "--gds", str(stub.tmp / "6_final.gds"),
                        "--top", "t", "--work", str(stub.tmp / "w"), "--result", str(out)],
                       env=env, capture_output=True, text=True, timeout=120)
    res = json.loads(out.read_text())
    assert r.returncode == 0 and res["status"] == "skipped" and res["missing"] == [item]
    assert res["total_violations"] is None


def test_lvs_verdict_is_calibres_word(stub):
    res, _ = stub("lvs")
    assert res["status"] == "clean" and res["verdict"] == "CORRECT" and res["tool"] == "calibre"
    assert res["inputs"]["zero_device_instances_omitted"] == {"FILLER_ASAP7_75t_R": 1, "TAPCELL_ASAP7_75t_R": 1}
    assert res["inputs"]["dollar_chars_renamed"] == 1
    src = (stub.tmp / "work_lvs" / "source.cdl").read_text()
    assert "_DOLLAR_3[0]" in src and "FILLER" not in src.split(".SUBCKT t a b")[1]
    assert ".SUBCKT INVx1_ASAP7_75t_R" in src                      # the cell library is prepended
    res, _ = stub("lvs", "lvs_bad")
    assert res["status"] == "fail" and res["verdict"] == "INCORRECT" and res["match"] is False


def test_a_layout_rewritten_during_the_check_voids_the_verdict(stub):
    slow = stub.env["CALIBRE_EXE"]
    Path(slow).write_text(CALIBRE_STUB.replace('svrf = open(sys.argv[-1]).read()',
                          'svrf = open(sys.argv[-1]).read()\nopen(os.environ["GDS"], "ab").write(b"x")'))
    res, _ = stub("drc", GDS=str(stub.tmp / "6_final.gds"))
    assert res["status"] == "failed" and res["reason"] == "layout_changed_under_signoff"


# ------------------------------------------------------------------ the extractors
def _project(tmp_path, platform="asap7"):
    p = tmp_path / "proj"
    for d in ("constraints", "drc", "lvs", "reports"):
        (p / d).mkdir(parents=True)
    (p / "constraints" / "config.mk").write_text("export DESIGN_NAME = t\nexport PLATFORM = %s\n" % platform)
    return p


def _extract(script, proj):
    out = proj / "reports" / "out.json"
    r = subprocess.run([sys.executable, str(EXTRACT / script), str(proj), str(out)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return json.loads(out.read_text())


@pytest.mark.parametrize("result,want", [
    ({"status": "clean", "total_violations": 0}, "clean"),
    ({"status": "violations", "total_violations": 8,
      "categories": {"M1.S.6": {"count": 6}, "V0.M1.AUX.3": {"count": 2}}}, "fail"),
    ({"status": "skipped", "reason": "asap7_calibre_apparatus_missing: calibre_exe", "total_violations": None}, "skipped"),
    ({"status": "timeout", "total_violations": None}, "timeout"),
    ({"status": "failed", "total_violations": None}, "failed"),
    ({"status": "clean", "total_violations": None}, "unknown"),          # clean without a count is not clean
    ({"status": "violations", "total_violations": 0}, "unknown"),
])
def test_extract_drc_reads_the_calibre_verdict(tmp_path, result, want):
    proj = _project(tmp_path)
    (proj / "drc" / "drc_result.json").write_text(json.dumps({"engine": "calibre", **result}))
    # an old KLayout artifact claiming zero must not matter
    (proj / "drc" / "6_drc_count.rpt").write_text("0\n")
    got = _extract("extract_drc.py", proj)
    assert got["status"] == want and got["engine"] == "calibre"
    if want == "fail":
        assert got["total_violations"] == 8 and got["categories"]["M1.S.6"]["count"] == 6


def test_asap7_without_a_calibre_verdict_is_never_clean(tmp_path):
    """A zero-violation KLayout artifact on an asap7 project is not a signoff."""
    proj = _project(tmp_path)
    (proj / "drc" / "6_drc_count.rpt").write_text("0\n")
    (proj / "drc" / "6_drc.lyrdb").write_text("<report-database><categories/><items/></report-database>")
    got = _extract("extract_drc.py", proj)
    assert got["status"] == "skipped" and got["total_violations"] is None
    assert got["reason"] == "asap7_requires_calibre_drc"
    # the same artifacts on another platform keep reading the way they always did
    other = _project(tmp_path / "o", "nangate45")
    (other / "drc" / "6_drc_count.rpt").write_text("0\n")
    (other / "drc" / "6_drc.lyrdb").write_text("<report-database><categories/><items/></report-database>")
    assert _extract("extract_drc.py", other)["status"] == "clean"


@pytest.mark.parametrize("result,want", [
    ({"status": "clean", "verdict": "CORRECT"}, "clean"),
    ({"status": "fail", "verdict": "INCORRECT", "mismatch_class": "calibre_lvs_incorrect"}, "fail"),
    ({"status": "skipped", "reason": "asap7_calibre_apparatus_missing: lvs_deck"}, "skipped"),
    ({"status": "timeout"}, "timeout"),
    ({"status": "error"}, "error"),
    ({"status": "clean"}, "unknown"),                     # clean is Calibre's word, never inferred
    ({"status": "passed", "verdict": "CORRECT"}, "unknown"),
])
def test_extract_lvs_reads_the_calibre_verdict(tmp_path, result, want):
    proj = _project(tmp_path)
    (proj / "lvs" / "calibre_lvs_result.json").write_text(json.dumps({"tool": "calibre", **result}))
    got = _extract("extract_lvs.py", proj)
    assert got["status"] == want and got["tool"] == "calibre"
    assert got["mismatch_count"] == (0 if want == "clean" else None)


def test_a_newer_verdict_of_another_tool_outranks_a_stale_calibre_one(tmp_path):
    proj = _project(tmp_path)
    cal = proj / "lvs" / "calibre_lvs_result.json"
    cal.write_text(json.dumps({"tool": "calibre", "status": "clean", "verdict": "CORRECT"}))
    old = time.time() - 3600
    os.utime(cal, (old, old))
    (proj / "lvs" / "lvs_result.json").write_text(json.dumps({"status": "skipped", "reason": "re-run skipped"}))
    assert _extract("extract_lvs.py", proj)["status"] == "skipped"


# ------------------------------------------------------------------ dispatch
@pytest.mark.parametrize("script,target", [("run_drc.sh", "run_calibre_drc.sh"), ("run_lvs.sh", "run_calibre_lvs.sh")])
def test_asap7_is_handed_to_calibre_before_any_open_checker(script, target):
    text = (FLOW / script).read_text()
    at = text.index('if [[ "$PLATFORM" == "asap7" ]]; then')
    assert target in text[at:at + 200] and "exec bash" in text[at:at + 200]
    for later in ("_env.sh", "klayout", "KLAYOUT_LVS_FILE", "run_netgen_lvs.sh"):
        if later in text:
            assert text.index(later, at) > at
    assert text[:at].count("klayout -") == 0


def test_run_calibre_scripts_skip_without_the_apparatus(tmp_path):
    """End to end through the shell wrappers on a fake ORFS: no apparatus -> skipped, exit 0,
    and the extractor turns that into a non-clean reports/*.json."""
    orfs = tmp_path / "orfs"
    (orfs / "flow" / "platforms" / "asap7").mkdir(parents=True)
    (orfs / "flow" / "Makefile").write_text("all:\n")
    (orfs / "flow" / "platforms" / "asap7" / "config.mk").write_text("export PLATFORM = asap7\n")
    proj = _project(tmp_path)
    (proj / "constraints" / "config.mk").write_text(
        "export DESIGN_NAME = t\nexport PLATFORM = asap7\nexport VERILOG_FILES = /x.v\n")
    (proj / "constraints" / "constraint.sdc").write_text("")
    run = proj / "backend" / "RUN_2026-01-01_00-00-00"
    (run / "results").mkdir(parents=True)
    (run / "results" / "6_final.gds").write_bytes(b"GDS")
    (run / "results" / "6_final.odb").write_bytes(b"ODB")
    env = {k: v for k, v in os.environ.items() if k not in pc.ASAP7_ENV_KEYS and k != "R2G_ENV_FILE"}
    env.update(ORFS_ROOT=str(orfs), R2G_IGNORE_ENV_LOCAL="1", R2G_JOURNAL_DB=str(tmp_path / "j.sqlite"),
               PATH=":".join(p for p in os.environ["PATH"].split(":") if "calibre" not in p.lower()))
    for script, rel, extractor in (("run_drc.sh", "drc/drc_result.json", "extract_drc.py"),
                                   ("run_lvs.sh", "lvs/calibre_lvs_result.json", "extract_lvs.py")):
        r = subprocess.run(["bash", str(FLOW / script), str(proj), "asap7"], env=env, capture_output=True,
                           text=True, timeout=300)
        assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
        res = json.loads((proj / rel).read_text())
        assert res["status"] == "skipped" and "calibre_exe" in res["missing"], res
        assert _extract(extractor, proj)["status"] == "skipped"


def test_calibre_runs_reports_why_a_present_calibre_cannot_start(tmp_path):
    import platform_capability as pc
    pc._RUNS_CACHE.clear()
    bad = _exe(tmp_path / "c1" / "calibre", "#!/bin/bash\necho 'calibre: error while loading shared libraries: "
                                            "libnuma.so.1: cannot open shared object file' >&2\nexit 127\n")
    got = pc.calibre_runs(str(bad), {"PATH": "/usr/bin:/bin"})
    assert got["ok"] is False and "libnuma" in got["detail"]
    good = _exe(tmp_path / "c2" / "calibre", CALIBRE_VERSION_STUB)
    assert pc.calibre_runs(str(good), {"PATH": "/usr/bin:/bin"}) == {"ok": True, "version": "//  Calibre v2025.1_16.10    stub"}


def test_a_sh_launcher_runs_through_bash_where_sh_is_dash(tmp_path, monkeypatch):
    import os, platform_capability as pc
    sh = _exe(tmp_path / "sh_launcher", "#!/bin/sh\nexit 0\n")
    bash_shebang = _exe(tmp_path / "bash_launcher", "#!/bin/bash\nexit 0\n")
    real = os.path.realpath
    monkeypatch.setattr(pc.os.path, "realpath", lambda p: "/usr/bin/dash" if p == "/bin/sh" else real(p))
    assert pc.calibre_command(str(sh))[0].endswith("bash") and pc.calibre_command(str(sh))[1] == str(sh)
    assert pc.calibre_command(str(bash_shebang)) == [str(bash_shebang)]
    monkeypatch.setattr(pc.os.path, "realpath", lambda p: "/usr/bin/bash" if p == "/bin/sh" else real(p))
    assert pc.calibre_command(str(sh)) == [str(sh)]                    # /bin/sh is bash: run it as is


def test_an_aok_install_tree_gets_its_vco_automatically(tmp_path):
    """Section 4.1 rerun: every first ASAP7 check failed with 'Invalid operating system environment' because the
    probe ran an aok_cal_* Calibre without USE_CALIBRE_VCO=aok."""
    import platform_capability as pc
    pc._RUNS_CACHE.clear()
    exe = _exe(tmp_path / "Siemens/calibre/2025.1/aok_cal_2025.1/bin/calibre",
               "#!/bin/bash\n[ \"$USE_CALIBRE_VCO\" = aok ] || { echo 'Invalid operating system environment, "
               "VENDOR=unknown OS VERSION=22'; exit 1; }\necho '//  Calibre v2025.1_16.10'\n")
    assert pc.calibre_env(str(exe), {})["USE_CALIBRE_VCO"] == "aok"
    assert pc.calibre_env(str(exe), {"USE_CALIBRE_VCO": "ixl"})["USE_CALIBRE_VCO"] == "ixl"   # explicit wins
    assert "USE_CALIBRE_VCO" not in pc.calibre_env(str(_exe(tmp_path / "plain" / "calibre", CALIBRE_VERSION_STUB)), {})
    assert pc.calibre_runs(str(exe), {"PATH": "/usr/bin:/bin"})["ok"] is True
