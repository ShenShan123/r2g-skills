"""ASAP7 in the agent: listed everywhere, usable only where the capability probe says so.

The agent never decides this itself: `platforms.availability` asks the skills' probe
(platform_capability.py), the same one check_env.sh and run_orfs.sh use. Two real probes run
here against a fake host (no Calibre needed): one with every item present, one with none.
"""
import json
import os
import socket
import stat
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from r2g_agent import config, platforms, project, server, tools

ASAP7_VARS = ("CALIBRE_EXE", "MGC_HOME", "CALIBRE_HOME", "MGLS_LICENSE_FILE", "SALT_LICENSE_SERVER",
              "LM_LICENSE_FILE", "ASAP7_CALIBRE_DRC_DECK", "ASAP7_CALIBRE_LVS_DECK", "ASAP7_PDK_DIR",
              "ASAP7_LVS_CELL_CDL", "R2G_ASAP7_OPENROAD_EXE", "CALIBRE_DRC_RULES")
MISSING = [{"key": "calibre_exe", "label": "Calibre executable", "label_zh": "Calibre 可执行文件", "configure": "set CALIBRE_EXE"},
           {"key": "drc_deck", "label": "official ASAP7 Calibre DRC deck", "label_zh": "官方 ASAP7 Calibre DRC 规则文件",
            "configure": "set ASAP7_CALIBRE_DRC_DECK"}]


@pytest.fixture(autouse=True)
def fresh_probe(monkeypatch):
    platforms._probe_cache.clear()
    monkeypatch.delenv("R2G_REPLAY_MAP", raising=False)
    monkeypatch.setattr(tools, "_REPLAY", None)
    yield
    platforms._probe_cache.clear()


def _exe(path: Path) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    # The live probe now validates the version banner as well as exit status.
    version = 'if [ "$1" = "-version" ]; then echo "Calibre vTEST"; fi\n' if path.name == "calibre" else ""
    path.write_text("#!/bin/sh\n" + version + "exit 0\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


@pytest.fixture
def bare_host(tmp_path, monkeypatch):
    """A host with ORFS and KLayout but none of the ASAP7 apparatus."""
    pdir = tmp_path / "orfs" / "flow" / "platforms" / "asap7"
    (pdir / "lib").mkdir(parents=True)
    (pdir / "lib" / "a.lib").write_text("lib")
    (pdir / "rcx.rules").write_text("r")
    (pdir / "config.mk").write_text("export RCX_RULES = $(PLATFORM_DIR)/rcx.rules\n")
    (tmp_path / "orfs" / "flow" / "Makefile").write_text("all:\n")
    for k in ASAP7_VARS + ("R2G_ENV_FILE",):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("R2G_IGNORE_ENV_LOCAL", "1")
    monkeypatch.setenv("ORFS_ROOT", str(tmp_path / "orfs"))
    monkeypatch.setenv("KLAYOUT_CMD", _exe(tmp_path / "klayout"))
    monkeypatch.setenv("OPENROAD_EXE", _exe(tmp_path / "stock" / "openroad"))
    monkeypatch.setenv("PATH", ":".join(p for p in os.environ["PATH"].split(":") if "calibre" not in p.lower()))
    return tmp_path


@pytest.fixture
def asap7_host(bare_host, monkeypatch):
    tmp = bare_host
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    for n in ("drc.rul", "lvs.rul"):
        (tmp / n).write_text("x" * 4096)
    monkeypatch.setenv("CALIBRE_EXE", _exe(tmp / "cal" / "bin" / "calibre"))
    monkeypatch.setenv("MGLS_LICENSE_FILE", "%d@127.0.0.1" % srv.getsockname()[1])
    monkeypatch.setenv("ASAP7_CALIBRE_DRC_DECK", str(tmp / "drc.rul"))
    monkeypatch.setenv("ASAP7_CALIBRE_LVS_DECK", str(tmp / "lvs.rul"))
    yield tmp
    srv.close()


def _client():
    server.STATE.clear()
    server.init_runtime(config.Config())
    return TestClient(server.app)


# ------------------------------------------------------------------ the live probe
def test_real_probe_without_the_apparatus(bare_host):
    av = platforms.availability("asap7")
    assert av["available"] is False
    keys = [m["key"] for m in av["missing"]]
    assert keys == ["calibre_exe", "calibre_licence", "drc_deck", "lvs_deck"]    # the pinned OpenROAD is enough
    assert all(m["label"] and m["label_zh"] and m["configure"] for m in av["missing"])
    msg = platforms.unavailable_message("asap7")
    assert "Calibre executable" in msg and "Calibre 可执行文件" in msg and "asap7" in msg


def test_real_probe_with_the_apparatus_turns_it_on_by_itself(asap7_host):
    assert platforms.availability("asap7") == {"available": True, "missing": []}
    row = next(p for p in platforms.listing() if p["id"] == "asap7")
    assert row["available"] is True and row["missing"] == [] and row["conditional"] is True
    platforms.require_available("asap7")                 # no flag anywhere: the environment decides


def test_each_missing_item_is_named(asap7_host, monkeypatch):
    for var, key in (("CALIBRE_EXE", "calibre_exe"), ("MGLS_LICENSE_FILE", "calibre_licence"),
                     ("ASAP7_CALIBRE_DRC_DECK", "drc_deck"), ("ASAP7_CALIBRE_LVS_DECK", "lvs_deck")):
        with monkeypatch.context() as m:
            m.delenv(var)
            av = platforms.availability("asap7", refresh=True)
            assert av["available"] is False and [x["key"] for x in av["missing"]] == [key], var
    with monkeypatch.context() as m:        # a declared ASAP7 OpenROAD that does not exist fails closed
        m.setenv("R2G_ASAP7_OPENROAD_EXE", str(asap7_host / "no" / "openroad"))
        av = platforms.availability("asap7", refresh=True)
        assert av["available"] is False and [x["key"] for x in av["missing"]] == ["openroad"]


def test_a_broken_probe_fails_closed(monkeypatch, tmp_path):
    monkeypatch.setenv("R2G_REPO", str(tmp_path))        # no skills there: the probe cannot run
    av = platforms.availability("asap7")
    assert av["available"] is False and av["missing"][0]["key"] == "probe"


def test_probe_result_is_cached_briefly(monkeypatch):
    calls = []
    monkeypatch.setattr(platforms, "_probe", lambda n: calls.append(n) or {"available": False, "missing": MISSING})
    for _ in range(5):
        platforms.availability("asap7")
    assert calls == ["asap7"]
    platforms.availability("asap7", refresh=True)
    assert len(calls) == 2


def test_other_platforms_never_run_a_probe(monkeypatch):
    monkeypatch.setattr(platforms, "_probe", lambda n: pytest.fail("probed %s" % n))
    for name in ("nangate45", "sky130hd", "gf180"):
        assert platforms.availability(name) == {"available": True, "missing": []}
        platforms.require_available(name)
    assert platforms.availability("tsmc28")["available"] is False


# ------------------------------------------------------------------ API, tools, CLI
@pytest.fixture
def unavailable(monkeypatch):
    monkeypatch.setattr(platforms, "_probe", lambda n: {"available": False, "missing": MISSING})


@pytest.fixture
def available(monkeypatch):
    monkeypatch.setattr(platforms, "_probe", lambda n: {"available": True, "missing": []})


def test_api_lists_every_platform_with_available_and_missing(unavailable):
    rows = _client().get("/api/platforms").json()["platforms"]
    assert [r["id"] for r in rows] == ["nangate45", "sky130hd", "gf180", "asap7"]
    for r in rows[:3]:                                   # unchanged apart from the added fields
        assert r["available"] is True and r["missing"] == [] and r["conditional"] is False
        assert r["label"] == platforms.LABELS[r["id"]]
    a7 = rows[3]
    assert a7["available"] is False and a7["conditional"] is True and a7["missing"] == MISSING
    assert "Calibre" in a7["note"] and "Calibre" in a7["note_zh"]


def test_api_lists_asap7_available_when_the_probe_passes(available):
    a7 = _client().get("/api/platforms").json()["platforms"][3]
    assert a7["id"] == "asap7" and a7["available"] is True and a7["missing"] == []


def test_submitting_on_an_unavailable_platform_is_a_400_with_the_list(unavailable):
    c = _client()
    r = c.post("/api/jobs", json={"designs": [{"example": "counter8"}], "platform": "asap7", "output": "signoff"})
    assert r.status_code == 400
    assert "Calibre executable" in r.json()["detail"] and "official ASAP7 Calibre DRC deck" in r.json()["detail"]
    assert c.get("/api/jobs").json() == []               # nothing was created
    assert c.get("/api/params?platform=asap7").status_code == 400


def test_tools_refuse_with_the_same_list(unavailable):
    _client()
    r = tools.start_job([{"example": "counter8"}], platform="asap7")
    assert "Calibre executable" in r["error"] and r["missing"] == MISSING
    assert "Calibre executable" in tools.call("flow_params", {"platform": "asap7"})["error"]
    with pytest.raises(ValueError, match="Calibre executable"):
        tools.RT.pipeline.submit([{"name": "x", "path": "/nonexistent"}], platform="asap7")
    assert "start_batch" in tools.REGISTRY and "asap7" in tools.replay_platforms()


def test_check_environment_reports_not_ready_with_the_list(unavailable, monkeypatch):
    class R:
        returncode, stdout = 1, "asap7        NOT AVAILABLE on this host — needs: Calibre executable\n"
    monkeypatch.setattr(tools.subprocess, "run", lambda *a, **k: R)
    monkeypatch.setattr(tools.knowledge, "summary", lambda: {})
    r = tools.check_environment("asap7")
    assert r["ok"] is False and r["available"] is False and r["missing"] == MISSING and "Calibre executable" in r["error"]


def test_check_environment_needs_both_the_table_and_the_probe(available, monkeypatch):
    class R:
        returncode, stdout = 0, "asap7        STRICT-READY                 drc_deck=ok lvs=ok\n"
    monkeypatch.setattr(tools.subprocess, "run", lambda *a, **k: R)
    monkeypatch.setattr(tools.knowledge, "summary", lambda: {})
    assert tools.check_environment("asap7")["ok"] is True
    R.stdout = "asap7        NOT AVAILABLE on this host\n"
    assert tools.check_environment("asap7")["ok"] is False


def test_params_and_jobs_work_when_available(available, monkeypatch):
    c = _client()
    d = c.get("/api/params?platform=asap7").json()["defaults"]
    assert d["period_tiers"] == [[100, 0.3], [1000, 0.5], [5000, 1.0], [None, 2.0]] and d["pdn_floor_um"] == 10.0
    seen = {}
    monkeypatch.setattr(tools.RT.pipeline, "submit", lambda src, **kw: seen.update(kw) or "job1")
    r = c.post("/api/jobs", json={"designs": [{"example": "counter8"}], "platform": "asap7", "output": "signoff"})
    assert r.status_code == 200 and seen["platform"] == "asap7"


def test_cli_prints_availability_and_the_missing_items(unavailable, capsys):
    from r2g_agent import cli
    assert cli.main(["platforms"]) == 0
    out = capsys.readouterr().out
    assert "nangate45" in out and "asap7" in out and "不可用" in out
    assert "Calibre 可执行文件" in out and "official ASAP7 Calibre DRC deck" in out
    assert cli.main(["platforms", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["platforms"][3]["missing"] == MISSING
    assert cli.main(["params", "--platform", "asap7"]) == 2
    assert "Calibre executable" in capsys.readouterr().out


# ------------------------------------------------------------------ project: the SDC is in ps
def test_asap7_sdc_is_written_in_the_librarys_ps(tmp_path):
    src = tmp_path / "s"
    src.mkdir()
    (src / "t.v").write_text("module t(input clk, output q); assign q = clk; endmodule\n")
    project.create(src, tmp_path / "p", "asap7")
    sdc = (tmp_path / "p" / "constraints" / "constraint.sdc").read_text()
    assert "set _per 1000" in sdc and "set_clock_uncertainty -hold 20 " in sdc      # 1.0 ns, 0.020 ns
    (tmp_path / "st.txt").write_text("=== t ===\n   500  40.0   500  40.0 cells\n   Chip area for module '\\\\t': 40.000000\n")
    (tmp_path / "n.v").write_text("module t(clk, q);\n input clk;\n output q;\nendmodule\n")
    s = project.apply_sizing(tmp_path / "p", tmp_path / "st.txt", tmp_path / "n.v")
    assert s["period_ns"] == 0.5 and s["core_side_um"] == 10 and s["die_side_um"] == 14     # true ns; PDN floor
    assert "set _per 500" in (tmp_path / "p" / "constraints" / "constraint.sdc").read_text()
    # every other platform keeps the exact text it always got
    project.create(src, tmp_path / "n45", "nangate45")
    n45 = (tmp_path / "n45" / "constraints" / "constraint.sdc").read_text()
    assert "set _per 2.0" in n45 and "set_clock_uncertainty -hold 0.02 " in n45


def test_graph_python_is_found_through_an_env_file_that_sources_another(tmp_path, monkeypatch):
    """The verifier must run under the torch venv even when the tool file sets the pin indirectly;
    otherwise it runs under a bare python3 and every dual-clean design is voided as 0/0 checks
    (the first ASAP7 job on 203, 2026-11-25)."""
    from r2g_agent import pipeline
    monkeypatch.delenv("R2G_GRAPH_PYTHON", raising=False)
    monkeypatch.setenv("R2G_REPO", str(tmp_path / "norepo"))          # no env.local.sh pin there
    inner = tmp_path / "tools.env"
    inner.write_text('export R2G_GRAPH_PYTHON="/venv/bin/python"\n')
    outer = tmp_path / "host.env"
    outer.write_text(". %s\nexport CALIBRE_EXE=/x\n" % inner)
    monkeypatch.setenv("R2G_ENV_FILE", str(outer))
    assert pipeline.graph_python() == "/venv/bin/python"
    monkeypatch.setenv("R2G_ENV_FILE", str(inner))                    # the direct form still works
    assert pipeline.graph_python() == "/venv/bin/python"
    empty = tmp_path / "none.env"
    empty.write_text("export ORFS_ROOT=/o\n")
    monkeypatch.setenv("R2G_ENV_FILE", str(empty))
    assert pipeline.graph_python() is None
