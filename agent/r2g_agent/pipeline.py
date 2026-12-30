"""The RTL -> signed-off layout -> graph dataset pipeline, one design at a time.

Stages, each a call into an existing skill script (nothing re-implemented):

  prepare   project.create                      RTL copied, synthesis config
  synth     signoff-loop run_orfs.sh (synth)    cells, area, IO pins
  size      project.apply_sizing                explicit die + binned period
  flow      run_orfs.sh FROM_STAGE=floorplan    reuses the synthesis result
  signoff   tools/run_signoff.sh                DRC + LVS + RCX verdicts
  repair    fix_signoff.sh (if not dual-clean)  diagnose -> apply -> re-check
  graph     def-graph run_graphs.sh             b..f graphs + netlist graph
  verify    tools/verify_graph_dataset.py       independent re-derivation
  preview   render_gds_preview.py               layout picture for the UI

A design PASSES only when the deterministic checks say so: DRC clean, LVS
clean, graph manifest ok, verifier green. No verdict (a crashed or timed-out
checker) is not a pass. The model never writes a verdict; it can only read one.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import signal
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path

from . import collection as acquisition
from . import backend, diagnosis, frontend, housekeeping, knowledge, platforms, profile
from . import process_memory, project as proj
from .jobs import CANCELLED, CANCELLING, FAILED, PASSED, RUNNING, JobStore
from .processes import stop_orphan as stop_execution
from .paths import defgraph_scripts, r2g_home, repo_root, signoff_scripts, skills_dir, tools_dir

STAGES = ["prepare", "synth", "size", "flow", "signoff", "repair", "graph", "verify", "preview"]
# the "graph" stage builds whichever dataset the job asked for (graph or image)
# "signoff" stops once DRC and LVS are clean: the task of the R2G vs bare-agent
# comparison (experiments/bare_agent), where neither arm builds a dataset.
OUTPUTS = ("graph", "image", "signoff")
STAGE_LABEL = {"prepare": "准备工程", "synth": "综合", "size": "定尺寸与时钟", "flow": "按最终时钟综合并布局布线",
               "signoff": "签核 DRC/LVS", "repair": "自动修复", "graph": "生成数据集", "verify": "数据集校验",
               "preview": "版图预览"}


def _want(lo, hi) -> str:
    if lo is not None and hi is not None:
        return "%d–%d" % (lo, hi)
    return "≥%d" % lo if lo is not None else "≤%d" % hi


def filter_reason_text(reason: dict, measured: dict, fspec) -> str:
    """One filter reason as the user reads it (the rule module's own `detail`
    is English, for the command line)."""
    c, unknown = reason["criterion"], reason["verdict"] == "unknown"
    if c == "rtl_loc":
        return "RTL 行数未能统计" if unknown else "RTL %d 行，要求 %s" % (
            measured.get("rtl_loc"), _want(fspec.min_rtl_loc, fspec.max_rtl_loc))
    if c == "testbench":
        if unknown:
            return "未能扫描测试平台"
        return "没有驱动该设计的测试平台" if fspec.testbench == "required" else "存在驱动该设计的测试平台"
    if c == "cells":
        return "单元数未能统计" if unknown else "综合后 %d 个单元，要求 %s" % (
            measured.get("cells"), _want(fspec.min_cells, fspec.max_cells))
    if c == "macro_types":
        return "硬宏种类未能统计" if unknown else "硬宏种类不足，要求至少 %d 种" % fspec.min_macro_types
    if c == "macro_layout":
        return "无法确认硬宏版图" if unknown else "存在不带 GDS 版图的硬宏"
    if c == "macros":
        if unknown:
            return "硬宏数量未能统计"
        if measured.get("macro_count") is None:
            return "该顶层未引用平台硬宏"
        want = "不含硬宏" if fspec.macros == "none" else _want(fspec.min_macros, fspec.max_macros) + " 个"
        return "综合后 %d 个硬宏，要求 %s" % (measured.get("macro_count"), want)
    return "%s：%s" % (c, reason.get("detail", ""))


class Cancelled(Exception):
    pass


class StopUnconfirmed(Exception):
    pass


class ShuttingDown(Exception):
    """The server is stopping: leave the design as it is (running, owner gone);
    the next server restarts it without counting the stop as a crash."""


MAX_RESTARTS = 2


def _proc_start(pid: int) -> str | None:
    """Kernel start time of a process (field 22 of /proc/<pid>/stat), None if gone."""
    try:
        stat = Path("/proc/%d/stat" % pid).read_text()
    except OSError:
        return None
    return stat.rsplit(")", 1)[1].split()[19]


# this process, as an owner a later process can test for liveness; the start time
# guards against a recycled pid
OWNER = "%d:%s" % (os.getpid(), _proc_start(os.getpid()))


def _group_members(pgid: int) -> list[int]:
    out = []
    for d in Path("/proc").iterdir():
        if d.name.isdigit():
            try:
                if int((d / "stat").read_text().rsplit(")", 1)[1].split()[2]) == pgid:
                    out.append(int(d.name))
            except (OSError, ValueError, IndexError):
                pass
    return out


def stop_orphan(pgid, project: str, grace: float = 10.0) -> bool:
    """Stop a dead server's stage process group -- only if some member's command
    line names this design's project (a recycled pgid is someone else's)."""
    if not pgid or not project:
        return False
    members = _group_members(int(pgid))
    ours = False
    for pid in members:
        try:
            if project.encode() in Path("/proc/%d/cmdline" % pid).read_bytes():
                ours = True
                break
        except OSError:
            pass
    if not ours:
        return False
    try:
        os.killpg(int(pgid), signal.SIGTERM)
        deadline = time.time() + grace
        while time.time() < deadline and _group_members(int(pgid)):
            time.sleep(0.5)
        if _group_members(int(pgid)):
            os.killpg(int(pgid), signal.SIGKILL)
    except ProcessLookupError:
        pass
    return True


def owner_alive(owner: str | None) -> bool:
    if not owner:
        return False
    pid, _, start = owner.partition(":")
    return pid.isdigit() and _proc_start(int(pid)) == start


def graph_python() -> str | None:
    """The torch venv def-graph pins (R2G_GRAPH_PYTHON), for the verifier."""
    if os.environ.get("R2G_GRAPH_PYTHON"):
        return os.environ["R2G_GRAPH_PYTHON"]
    # env.local.sh is gitignored, so a `git archive` runtime has none; the
    # deployment's declared tool file (R2G_ENV_FILE) carries the same pin. Without
    # either, the verifier ran under a bare python3, imported nothing and the
    # attempt was voided as a zero-check verification (2026-10-28, four designs).
    pins = [skills_dir() / "def-graph" / "references" / "env.local.sh"]
    if os.environ.get("R2G_ENV_FILE"):
        pins.append(Path(os.environ["R2G_ENV_FILE"]))
    for pin in pins:
        if pin.is_file():
            m = re.search(r'^export R2G_GRAPH_PYTHON="?([^"\n]+)"?', pin.read_text(), re.M)
            if m:
                return m.group(1)
    # A tool file may set the pin indirectly (it sources another file, or builds the path from a
    # variable): ask the shell what the flow scripts themselves would see. Found 2026-11-25 -- an
    # env file that `.`-included its tool list hid the pin from the text match above, and three
    # dual-clean designs were voided as zero-check verifications.
    for pin in pins:
        if pin.is_file():
            try:
                out = subprocess.run(["bash", "-c", 'source "$1" >/dev/null 2>&1; printf %s "${R2G_GRAPH_PYTHON:-}"',
                                      "_", str(pin)], capture_output=True, text=True, timeout=60).stdout.strip()
            except (OSError, subprocess.SubprocessError):
                out = ""
            if out:
                return out
    return None


def latest_run(project: Path) -> Path | None:
    runs = sorted((project / "backend").glob("RUN_*"), key=lambda p: p.stat().st_mtime)
    return runs[-1] if runs else None


def _macro_retry_completed(project: Path, repair: dict, top: str) -> bool:
    """A successful make can mean stale placement, or an incomplete stage list."""
    run = latest_run(project)
    if not run or run.name == repair["parent"] or run.is_symlink():
        return False
    try:
        state = json.loads((run / "run-meta.json").read_bytes())
        resume = json.loads((run / "resume_meta.json").read_bytes())
        floor = resume["parent_lineage"]["floorplan"]
        stages = [json.loads(t) for t in (run / "stage_log.jsonl").read_text().splitlines()]
        log = (run / "flow.log").read_text(errors="replace")
        densities = re.findall(r"Placement target density:\s+([0-9.]+)", log)
        layout = run / "final/6_final.gds"
        return bool(state["run_tag"] == run.name and state["make_status"] == 0
                    and state["platform"] == "sky130hd" and state["design_name"] == top
                    and state["finish_completed"] is True and resume["from_stage"] == "place"
                    and resume["no_clean"] is False and resume["enforced"] is True
                    and floor["parent_run"] == repair["parent"] and floor["verified"] is True
                    and floor["source"] == "recorded" and floor["sha256"] == floor["parent_sha256"]
                    and [(x["stage"], x["status"]) for x in stages] ==
                    [(n, 0) for n in ("place", "cts", "route", "finish")]
                    and densities and 0 < float(densities[-1]) < repair["previous_target"]
                    and not layout.is_symlink() and layout.is_file() and layout.stat().st_size > 0)
    except (TypeError, KeyError, OSError, ValueError):
        return False


def abstract_masters(project: Path, meta: dict) -> list[str]:
    """Recheck instantiated cells after synthesis. Unknown counts fail closed."""
    from . import rtl_search
    abstract = {k for k, model in meta["macros"].items() if not model.get("gds")}
    run = latest_run(project)
    if abstract and run and meta.get("top"):
        try:
            census = rtl_search.filters_mod().netlist_census(
                run / "results/1_2_yosys.v", meta["top"], meta["macros"])
            if census["cells"] > 0:
                abstract.intersection_update(census["macros"])
        except (OSError, ValueError):
            pass
    return sorted(abstract)


def read_json(p: Path) -> dict:
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return {}


# KLayout's bound per DRC run. run_signoff.sh defaults to 1 h, and 5 of the first
# 57 designs of the n45 reproduction (61k-99k cells) hit it in the deck's antenna
# section (FreePDK45.lydrc:376) and read "stuck" -- the same layouts the experiment
# graded under 6 h (experiments/signoff45.py --timeout 21600). Same ruler, same bound.
DRC_TIMEOUT_S = 6 * 3600
ORFS_FLOW_STAGES = 6     # synth floorplan place cts route finish
# Signoff repair rounds. fix_signoff.sh still stops after two non-improving rounds
# past its base 3; a cap of 3 cut the nangate45 antenna ladder (diode repair, deck
# diodes, accumulate) before rung r3 (antenna_ratio_overconstrain), which alone
# cleared C01972-class layouts in the historical arm (243 -> 8 -> 6 -> 6, stopped).
REPAIR_MAX_ITERS = 5


def signoff_verdict(project: Path) -> dict:
    drc = read_json(project / "reports" / "drc.json")
    lvs = read_json(project / "reports" / "lvs.json")
    v = {
        "drc": drc.get("status") or "missing",
        "drc_violations": drc.get("total_violations"),
        "lvs": lvs.get("status") or "missing",
        "lvs_mismatches": lvs.get("mismatch_count"),
        "drc_scope": drc.get("scope_note") or drc.get("note"),
    }
    v["dual_clean"] = v["drc"] == "clean" and v["lvs"] == "clean"
    # A hard macro with a real layout is judged two ways, and the page says so
    # instead of showing a bare count: what the logic deck reports inside the
    # macro standing alone is not the design's (run_drc.sh, macro_interior), and
    # LVS compares the macro by its pins (run_netgen_lvs.sh, blackboxed_macros).
    notes = []
    meta = read_json(project / "metadata.json")
    if isinstance(meta, dict) and meta.get("platform") == "nangate45":
        masters = ((meta.get("sizing") or {}).get("macros") or {}).get("masters") or {}
        abstract = [m for m in masters if m in (meta.get("macros") or {})
                    and not meta["macros"][m].get("gds")]
        if abstract:
            notes.append("含 %d 种无 GDS 的抽象硬宏，检查范围不含其内部电路和版图" % len(abstract))
    mi = drc.get("macro_interior") or {}
    if mi.get("status") == "baseline_failed":
        notes.append("硬宏自身的 DRC 基线没有跑成，违例数含硬宏内部的标记")
    elif mi.get("macro_markers"):
        notes.append("硬宏内部另有 %d 处标记，是硬宏单独检查时就有的，不计入设计" % mi["macro_markers"])
    if mi.get("macro_overlaps"):
        notes.append("其中 %d 处是设计金属压在硬宏内部金属上" % mi["macro_overlaps"])
    if lvs.get("blackboxed_macros"):
        notes.append("LVS 把 %d 种硬宏当作黑盒，只比对引脚" % len(lvs["blackboxed_macros"]))
    if notes:
        v["drc_scope"] = "；".join(([v["drc_scope"]] if v["drc_scope"] else []) + notes)
    return v


class DesignBudgetExpired(Exception):
    pass


def _budget_end(detail):
    """Queued time is free only before the first slot has started."""
    if detail.get("minutes_per_design") and detail.get("slot_started") is not None:
        return detail["slot_started"] + detail["minutes_per_design"] * 60
    return None


def _check_budget(end):
    if end is not None and time.time() >= end:
        raise DesignBudgetExpired()


class Pipeline:
    """Runs designs of a job on a thread pool; one subprocess tree per stage."""

    worker_policy = None
    _recorder = None
    _rsi50 = None
    _structural55 = None
    _control70 = None

    def __init__(self, store: JobStore, workers: int = 2, cores_per_design: int = 8,
                 ingest: bool = True, stage_timeout: int = 6 * 3600, min_free_gb: float = 50,
                 keep_intermediate: bool = False, retain_orfs: bool = False):
        self.store = store
        self._ledger_root = os.environ.get("R2G_RSI_LEDGER39")
        # Experimental subclasses retain their original worker policies.
        if type(self) is Pipeline and os.environ.get("R2G_RSI_MODE", "off") != "off":
            from .harness_runtime50 import Runtime
            self._rsi50 = Runtime()
            self.worker_policy = self._rsi50.policy
            self._ledger_root = self._ledger_root or str(self._rsi50.root)
        if type(self) is Pipeline and os.environ.get("R2G_STRUCTURAL_MODE", "off") != "off":
            from .harness_structural55 import operator
            from .rsi_evidence import digest
            self._structural55 = operator(os.environ)
            if self._structural55["key"] == "control70":
                from .harness_control70 import Controller
                self._control70 = Controller(self._structural55)
            self.worker_policy = "rsi55-" + digest([self.worker_policy, self._structural55])
        if self._ledger_root:
            from . import harness_ledger39
            self._recorder = harness_ledger39
        self.min_free_gb = min_free_gb
        self.keep_intermediate = keep_intermediate
        # Isolated, paired research jobs can replay a checked CTS from the
        # original variant. Production cleanup remains the default.
        self.retain_orfs = bool(keep_intermediate and retain_orfs)
        # the real limit is the machine-wide slots (self.workers, changeable while
        # running); the pool only needs enough threads to hold that many plus waiters
        self.pool = ThreadPoolExecutor(max_workers=max(32, workers * 2))
        self.workers = max(1, workers)
        self.cores = cores_per_design
        # Opt-in experiment control: preserve the requested thread budget even
        # for small designs. Normal interactive runs retain their adaptive cap.
        self.fixed_cores = os.environ.get("R2G_FIXED_CORES") == "1"
        self.ingest = ingest
        self.stage_timeout = stage_timeout
        self._procs: dict[tuple, subprocess.Popen] = {}
        # the user's own knowledge store (seeded from the shipped one, which the
        # skills refuse to write); every stage reads and writes this copy
        self.knowledge = knowledge.ensure() if ingest else {"action": "disabled"}
        self._cancel: set[str] = set()
        self._shutting_down = False
        self.stop_grace = 10.0
        self._lock = threading.Lock()

    # -- public -------------------------------------------------------------
    def submit(self, sources: list[dict], platform: str = "nangate45", title: str = "",
               output: str = "graph", params: dict | None = None, session_id: str | None = None,
               retry_of: str | None = None, filters: dict | None = None, collection: dict | None = None) -> str:
        """sources: [{"name":..., "path":..., "top": optional}]"""
        if output not in OUTPUTS:
            raise ValueError("output must be one of %s" % ", ".join(OUTPUTS))
        platforms.require_available(platform)    # a conditional platform (asap7) without its apparatus
        profile.merge(platform, params)          # a bad value is refused here, not per design
        designs, seen = [], set()
        for s in sources:
            name = re.sub(r"[^A-Za-z0-9_]+", "_", s.get("name") or Path(s["path"]).name)
            while name in seen:
                name += "_x"
            seen.add(name)
            designs.append({"name": name, "detail": {"source": str(s["path"]), "top": s.get("top"),
                                                     "requested_top": s.get("top")}})
        spec = {"platform": platform, "output": output, "sources": sources, "params": params or {}}
        if self.worker_policy is not None:
            spec["worker_policy"] = self.worker_policy
        from . import rtl_search
        fspec = rtl_search.filter_spec(filters)   # a bad filter is refused here, not per design
        if fspec.active:
            spec["filters"] = fspec.to_dict(drop_defaults=True)
        if session_id:
            spec['session_id'] = session_id
        if retry_of:
            spec['retry_of'] = retry_of
        if collection is not None:
            cfg = acquisition.validate(collection)
            if not sources and not cfg["repositories"]:
                raise ValueError("no collection candidates")
            spec.update(collection=cfg, sources=[])
            acquisition.extend(spec, sources, self.store)
            # Keep unattempted entries in the reserve, outside the design table.
            designs = []
            title = title or "采集目标 %d · %s · %s" % (cfg["target"], platform, output)
        jid = self.store.create_job(title or "%d 个设计 · %s · %s" % (len(designs), platform, output),
                                    spec, designs)
        ws = r2g_home() / "workspace" / jid
        for d in designs:
            # FLOW_VARIANT comes from the project folder name, so it carries the
            # job id: two jobs on one design must never share ORFS result dirs
            pdir = ws / ("%s__%s" % (d["name"], jid))
            self.store.set_design(jid, d["name"], project=str(pdir), detail={"owner": OWNER})
            self.pool.submit(self._run_design, jid, d["name"], Path(d["detail"]["source"]),
                             d["detail"].get("top"), pdir, platform, output)
        self.store.set_job(jid, RUNNING)
        threading.Thread(target=self._watch_job, args=(jid,), daemon=True).start()
        return jid

    def shutdown(self) -> None:
        """Server stopping: stop every running stage group (the designs restart on
        the next start, so nothing may keep writing to their FLOW_VARIANT)."""
        self._shutting_down = True
        try:
            # a deliberate stop is not a crash: the restart does not count against MAX_RESTARTS
            self.store.mark_owner_stopped(OWNER)
        except Exception:                                       # noqa: BLE001
            pass
        with self._lock:
            procs = list(self._procs.values())
        for p in procs:
            if p.poll() is None:
                try:
                    os.killpg(p.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass

    def cancel(self, jid: str) -> dict | None:
        result = self.store.request_cancel(jid)
        if result and result["cancel_requested"]:
            first_here = jid not in self._cancel
            self._cancel.add(jid)
            if not self.finalize_if_done(jid) and first_here:
                threading.Thread(target=self._watch_job, args=(jid,), daemon=True).start()
            result["status"] = self.store.job(jid)["status"]
        return result

    def _check_cancel(self, jid: str) -> None:
        if jid in self._cancel or self.store.should_stop(jid):
            raise Cancelled()

    def _expire_design(self, jid, name, stage, update=None):
        msg = "单个设计运行时间达到上限"
        expired = dict(update or {}, budget_expired=True, failed_stage=stage, reason=msg)
        if self.store.set_design(jid, name, status=FAILED, detail=expired):
            self.store.event(jid, name, stage, "fail", msg)
        elif self.store.cancel_requested(jid):
            self.store.set_design(jid, name, status=CANCELLED)

    def _check_cancel_while_running(self, jid: str) -> None:
        # Losing a bookkeeping read must not kill a healthy EDA subprocess.
        # The stage deadline still bounds execution, and the next poll retries
        # the cancellation check. In-memory cancellation remains immediate.
        if jid in self._cancel:
            raise Cancelled()
        try:
            self._check_cancel(jid)
        except sqlite3.OperationalError as exc:
            if 'locked' not in str(exc).lower() and 'busy' not in str(exc).lower():
                raise

    # -- internals ------------------------------------------------------------
    def _replenish(self, jid):
        """Fill only vacant delivery slots. No DB transaction spans a download."""
        j = self.store.job(jid)
        if not j or j["status"] != RUNNING or self._shutting_down:
            return
        spec = j["spec"]
        state = acquisition.state(j)
        room = min(self.workers - state["active"], state["target"] - state["passed"] - state["active"],
                   state["max_attempts"] - state["attempts"])
        if room <= 0 or state["stop"]:
            return
        cfg = spec["collection"]
        if not state["reserve"]:
            if state["active"]:
                return
            try:
                acquisition.reserve_repo(spec, self.store)
            except (ValueError, OSError, RuntimeError, subprocess.SubprocessError, KeyError, TypeError) as exc:
                cfg["fetch_errors"] = cfg.get("fetch_errors", 0) + 1
                self.store.event(jid, None, "job", "warn", "候补仓库读取失败，已跳过", {"error": type(exc).__name__})
        start = state["attempts"]
        ws = r2g_home() / "workspace" / jid
        wave = []
        for item in spec["sources"][start:start + room]:
            name = item["name"]
            detail = dict(source=item["path"], top=item["top"], requested_top=item["top"], owner=OWNER,
                          acquisition_key=item["key"], acquisition_group=item["group"],
                          cost_estimate=item["estimate"], minutes_per_design=cfg.get("minutes_per_design"))
            wave.append(dict(name=name, detail=detail, project=str(ws / ("%s__%s" % (name, jid)))))
        if self._shutting_down or not self.store.admit(jid, spec, wave):
            return
        for d in wave:
            self.pool.submit(self._run_design, jid, d["name"], Path(d["detail"]["source"]),
                             d["detail"]["top"], Path(d["project"]), spec["platform"], spec["output"])
        self.store.event(jid, None, "job", "info", "按交付目标新增 %d 个候选" % len(wave),
                         {"attempts": start + len(wave), "fetched": cfg["fetched"], "target": state["target"]})

    def _watch_job(self, jid: str) -> None:
        collect = None
        # never let one transient error (a busy database on a loaded machine)
        # end the watcher: a dead watcher leaves a finished job "running" forever
        while not self._shutting_down:
            try:
                if collect is None:
                    collect = bool((self.store.job(jid) or {}).get("spec", {}).get("collection"))
                if collect:
                    self._replenish(jid)
                if self.finalize_if_done(jid):
                    return
            except Exception:                                   # noqa: BLE001
                pass
            time.sleep(2)

    def finalize_if_done(self, jid: str) -> bool:
        """Close a job whose designs have all ended: package and record. True if closed."""
        j = self.store.job(jid)
        if not j or j["status"] not in (RUNNING, "pending", CANCELLING):
            return True
        sts = [d["status"] for d in j["designs"]]
        if not all(s in (PASSED, FAILED, CANCELLED) for s in sts):
            return False
        collection = acquisition.state(j) if j["spec"].get("collection") else None
        if collection and not collection["stop"]:
            return False
        # the web server's watcher and a terminal `r2g status` can both get here;
        # only the one that claims the job packages it and writes "任务结束"
        if not self.store.claim_job(jid):
            return True
        n_ok = sts.count(PASSED)
        # A design the acquisition filters set aside did not fail. A job in which
        # nothing failed is done even when nothing matched: the filters did what
        # they were asked to (result.no_match says so). A repository that
        # could not be inspected leaves the search incomplete.
        n_filtered = sum(1 for d in j["designs"]
                         if d["status"] == FAILED and (d.get("detail") or {}).get("filtered"))
        n_failed = sts.count(FAILED) - n_filtered
        # A source gate or a successful scan of an empty repository can
        # exhaust the pool before there are any design rows to dispatch.
        # Preserve download failures and cancellations as distinct outcomes.
        excluded_only = (collection and collection["stop"] == "pool_exhausted" and not sts
                         and (collection["ineligible"] or collection["fetched"]))
        cancelled = self.store.cancel_requested(jid)
        clean_no_match = (not cancelled and not (collection and collection["fetch_errors"])
                          and bool(excluded_only or (n_filtered and n_filtered == len(sts))))
        status = CANCELLED if cancelled else ("done" if n_ok or clean_no_match else FAILED)
        result = {"passed": n_ok, "total": len(sts), "failed": n_failed, "filtered": n_filtered}
        if collection:
            result["collection"] = collection
        if clean_no_match:
            result["no_match"] = True
        # a signoff-only job builds no dataset: packaging it failed on the missing
        # dataset/ folder and every such job read "package_error"
        if n_ok and (j.get("spec") or {}).get("output") != "signoff" and not self.store.deletion('job', jid):
            from .package import package_job
            try:
                result["package"] = str(package_job(self.store, jid))
            except Exception as e:                              # noqa: BLE001
                result["package_error"] = str(e)
        # Cancellation may arrive during packaging, after the initial read.
        if self.store.cancel_requested(jid):
            status = CANCELLED
            if collection:
                collection["stop"] = "cancelled"
        self.store.set_job(jid, status, result)
        self.store.event(jid, None, "job", "done",
                         "任务结束：%d/%d 个设计通过并产出数据集" % (n_ok, len(sts))
                         + ("，%d 个不符合筛选条件" % n_filtered if n_filtered else ""), result)
        return True

    def recover(self, resume: bool = False) -> list[str]:
        """At start-up: close jobs that finished while no watcher was alive, and
        deal with designs whose owning process has died.

        Only a DEAD owner's designs are touched: `r2g status` or `r2g run` in a
        terminal also starts a runtime, and a live web server's designs are its own.

        resume=True (the long-lived web server): a dead owner's queued designs are
        queued again here and its interrupted ones restart from the beginning, so a
        restart in the middle of a 2000-design batch loses nothing. A design
        interrupted MAX_RESTARTS times fails instead of looping. resume=False (a
        terminal command): nothing is adopted -- the next web server will -- and
        nothing is marked failed."""
        touched = []
        for jid in self.store.active_job_ids():
            full = self.store.job(jid)
            if full and full.get("spec", {}).get("worker_policy") != self.worker_policy:
                continue
            if not full or full["status"] not in (RUNNING, "pending", "finalizing", CANCELLING):
                continue
            act = [d for d in full["designs"] if d["status"] in (RUNNING, "pending")]
            if any(owner_alive((d.get("detail") or {}).get("owner")) for d in act):
                continue            # another live process owns this job and will close it
            if full["status"] == "finalizing":
                # its closer died mid-package: let one runtime take it back
                if time.time() - (full.get("updated") or 0) > 600 and self.store.claim_job(jid, ("finalizing",), RUNNING):
                    self.finalize_if_done(jid)
                continue
            if not act:
                if not self.finalize_if_done(jid) and resume and full["spec"].get("collection"):
                    self.store.claim_job(jid, ("pending",), RUNNING)
                    threading.Thread(target=self._watch_job, args=(jid,), daemon=True).start()
                touched.append(jid)
                continue
            if not resume:
                continue
            spec = full.get("spec") or {}
            n = 0
            for d in act:
                det = d.get("detail") or {}
                if not self.store.claim_design(jid, d["name"], det.get("owner"), OWNER):
                    continue
                cancelling = self.store.cancel_requested(jid)
                if d["status"] == RUNNING and (cancelling or det.get("pgid") or det.get("execution_id")):
                    # GNU timeout can leave a detached ORFS tree. Never fall
                    # back to a weaker argv match after an identity check
                    # fails, or restart a writer on top of an unconfirmed one.
                    if not stop_execution(det.get("pgid"), d["project"], self.stop_grace,
                                          expected_start=det.get("process_start"),
                                          execution_id=det.get("execution_id")):
                        # Leave the original record available for reinspection
                        # even when this server stays alive.
                        self.store.claim_design(jid, d["name"], OWNER, det.get("owner") or "")
                        self.store.event(jid, d["name"], "job", "warn", "停止尚未确认，保留执行记录供核对")
                        continue
                if cancelling:
                    self.store.set_design(jid, d["name"], status=CANCELLED)
                    continue
                if not det.get("source") or not d.get("project"):
                    self.store.set_design(jid, d["name"], status=FAILED,
                                          detail={"failed_stage": d["stage"], "reason": "记录不完整，无法恢复（可重新提交）"})
                    continue
                # a design stopped by a clean server shutdown restarts without a strike
                crashed = d["status"] == RUNNING and not det.get("graceful_stop")
                restarts = int(det.get("restarts") or 0) + (1 if crashed else 0)
                if restarts > MAX_RESTARTS:
                    msg = "运行中被中断了 %d 次，不再重试（可单独重新提交）" % restarts
                    self.store.set_design(jid, d["name"], status=FAILED,
                                          detail={"failed_stage": d["stage"], "reason": msg})
                    self.store.event(jid, d["name"], d["stage"], "fail", msg)
                    continue
                update = {"restarts": restarts, "graceful_stop": None}
                if d["status"] == RUNNING:
                    # Non-acquisition designs have no slot timer. Their old
                    # branch evidence is still ineligible after a restart.
                    update["resumed_after_start"] = True
                if "structural55_started" in det or "structural55" in det:
                    # Rebuilding from RTL invalidates any prior applied flag.
                    # Keep the first receipt for accounting across later crashes.
                    if "structural55_previous" not in det:
                        update["structural55_previous"] = det.get("structural55") or {
                            "status": "interrupted", "seconds": None}
                    update["structural55"] = {"status": "skipped", "applied": False,
                                              "reason": "restarted"}
                if det.get("slot_started") is not None:
                    # Preserve the original deadline. Wall time after recovery
                    # includes downtime even after an orderly shutdown.
                    update["resumed_after_start"] = True
                    end = _budget_end(det)
                    if end is not None and time.time() >= end:
                        self._expire_design(jid, d["name"], d["stage"], update)
                        continue
                if not self.store.set_design(jid, d["name"], status="pending", stage="prepare", detail=update):
                    if self.store.cancel_requested(jid):
                        self.store.set_design(jid, d["name"], status=CANCELLED)
                    continue
                self.store.event(jid, d["name"], "prepare", "warn",
                                 "服务重启后从头重新运行" if d["status"] == RUNNING else "服务重启后继续排队")
                top = det["requested_top"] if "requested_top" in det else det.get("top")
                self.pool.submit(self._run_design, jid, d["name"], Path(det["source"]), top,
                                 Path(d["project"]), spec.get("platform", "nangate45"), spec.get("output", "graph"))
                n += 1
            if n or spec.get("collection"):
                self.store.event(jid, None, "job", "info", "服务重启后恢复了 %d 个未完成的设计" % n)
                threading.Thread(target=self._watch_job, args=(jid,), daemon=True).start()
            else:
                self.finalize_if_done(jid)
            touched.append(jid)
        return touched

    def _flow_cores(self, cells: int) -> int:
        return self.cores if self.fixed_cores or cells >= 5000 else min(self.cores, 4)

    def _check_design_budget(self, jid, name):
        detail = (self.store.design(jid, name) or {}).get("detail") or {}
        end = _budget_end(detail)
        if self._control70:
            end = self._control70.cutoff(jid, name, end)
        _check_budget(end)
        return end

    def _sh(self, jid: str, name: str, stage: str, cmd: list[str], project: Path,
            env: dict | None = None, timeout: int | None = None) -> int:
        self._check_cancel(jid)
        budget_end = self._check_design_budget(jid, name)
        logdir = project / "agent_logs"
        logdir.mkdir(parents=True, exist_ok=True)
        e = dict(os.environ)
        e.update({"NUM_CORES": str(self.cores), "OMP_NUM_THREADS": str(self.cores),
                  "ORFS_TIMEOUT": str(self.stage_timeout)})
        if self.ingest:
            e.update(knowledge.env())
        e.update(env or {})
        if self._recorder:
            e.pop("R2G_RSI_LEDGER39", None)
        for k in tuple(k for k in e if k.startswith("R2G_STRUCTURAL_")):
            e.pop(k, None)
        if self._rsi50:
            for k in ("R2G_RSI_HOME", "R2G_RSI_MODE", "R2G_RSI_FAMILIES", "R2G_RSI_BUDGET_S",
                      "R2G_RSI_CHALLENGE59", "R2G_RSI_PROPOSER"):
                e.pop(k, None)
        if stage in ('flow', 'repair'):
            e.update(R2G_STAGE_VIEW_PYTHON=sys.executable, R2G_STAGE_VIEW_PHASE=stage)
        invocation = uuid.uuid4().hex
        e["EDACODE_EXECUTION_ID"] = invocation
        # A recipe cannot authorize itself to relax an operator's memory limit.
        memory_limit = process_memory.limit_mib(os.environ.get(process_memory.ENV))
        if e.get("R2G_ORFS_AUDIT_FILE"):
            # Children include signoff restaging and repair wrappers, not just
            # the pipeline's explicit run_orfs invocations.
            audit_bin = str(signoff_scripts() / "flow" / "orfs_audit_bin")
            e.setdefault("R2G_ORFS_REAL_MAKE", shutil.which("make", path=e.get("PATH")) or "/usr/bin/make")
            e["PATH"] = audit_bin + os.pathsep + e.get("PATH", os.defpath)
            e.update(R2G_ORFS_AUDIT_PYTHON=sys.executable,
                     R2G_ORFS_AUDIT_JOB=jid, R2G_ORFS_AUDIT_DESIGN=name,
                     R2G_ORFS_AUDIT_STAGE=stage, R2G_ORFS_AUDIT_PROJECT=str(project),
                     R2G_ORFS_AUDIT_EXECUTION=invocation)
        with open(logdir / ("%s.log" % stage), "ab") as log:
            log.write(("\n$ %s\n" % " ".join(cmd)).encode())
            log.flush()
            self._check_cancel(jid)
            _check_budget(budget_end)
            if self._recorder or self._control70:
                observed_start = time.monotonic()
                rc = None
            spawn = self._control70.process if self._control70 else subprocess.Popen
            p = spawn(cmd, cwd=repo_root(), env=e, stdout=log, stderr=subprocess.STDOUT,
                      start_new_session=True)
            with self._lock:
                self._procs[(jid, name)] = p
            # the stage's process group, so a restarted server can stop it if this
            # process dies without doing so (it would race the re-run on one FLOW_VARIANT)
            start = _proc_start(p.pid)
            try:
                self.store.set_design(jid, name, detail={"pgid": p.pid, "process_start": start,
                                                       "execution_id": invocation})
                if timeout is None and any(str(c).endswith("/run_orfs.sh") for c in cmd):
                    # run_orfs.sh bounds EACH stage with ORFS_TIMEOUT and archives the
                    # run (route.json, logs) when one expires. Bounding the whole call
                    # by one stage's budget killed it first: SKY130 C01134 spent ~6 h
                    # in detailed route, the call was cut before the archive, route.json
                    # read "unknown" and the area relief never ran. Leave room for every
                    # stage so the per-stage bound is the one that fires.
                    timeout = ORFS_FLOW_STAGES * self.stage_timeout + 1800
                deadline = time.monotonic() + (timeout or self.stage_timeout)
                while True:
                    self._check_cancel_while_running(jid)
                    remaining = deadline - time.monotonic()
                    if budget_end is not None:
                        remaining = min(remaining, budget_end - time.time())
                        _check_budget(budget_end)
                    if remaining <= 0:
                        rc = 124
                        break
                    try:
                        rc = p.wait(timeout=min(1.0, remaining))
                        break
                    except subprocess.TimeoutExpired:
                        if memory_limit is not None:
                            hit = process_memory.excess(p.pid, start, memory_limit)
                            if hit:
                                hit.update(stage=stage, execution_id=invocation, timestamp=time.time())
                                with (logdir / 'memory_limit.jsonl').open('a') as audit:
                                    audit.write(json.dumps(hit) + '\n')
                                raise process_memory.ProcessMemoryExceeded(
                                    "阶段 %s 中的进程占用 %.1f MiB，超过 %d MiB 限制"
                                    % (stage, hit['rss_bytes']/2**20, memory_limit))
            finally:
                prior_error = sys.exc_info()[0]
                # A shell killed with a running checker may contribute only its
                # own CPU time to wait4. Research workers record a second bound.
                observer = getattr(self, "_interruption_observer", None)
                sample = None
                if observer is not None and getattr(p, "returncode", None) is None:
                    try:
                        sample = process_memory.interrupted_cpu(p.pid, start)
                    except Exception:
                        # Accounting must never prevent process tree cleanup.
                        sample = None
                # Includes setsid() children in the bounded EDA checker. A TERM
                # delivered to the shell alone is not proof that tools stopped.
                stopped = stop_execution(p.pid, str(project), self.stop_grace,
                                         expected_start=start, execution_id=invocation)
                with self._lock:
                    self._procs.pop((jid, name), None)
                if stopped:
                    # Only wait4 credits a killed child to RUSAGE_CHILDREN.
                    # Sample before the next action can inherit this bill.
                    p.wait()
                    if sample is not None:
                        observer(invocation, sample)
                if self._recorder:
                    elapsed = time.monotonic()-observed_start
                    self._recorder.observe_command(invocation, stage, cmd, elapsed, rc)
                    if self._rsi50:
                        self._rsi50.command(stage, elapsed)
                if self._control70 and stopped:
                    self._control70.charge(jid, name, stage, invocation,
                                           time.monotonic()-observed_start, p.cpu_s, rc, stopped)
                if not stopped:
                    try:
                        with (logdir / 'process_cleanup.jsonl').open('a') as diagnostic:
                            diagnostic.write(json.dumps({'stage': stage, 'pgid': p.pid,
                                                         'execution_id': invocation,
                                                         'returncode': p.poll(),
                                                         'prior_error': prior_error.__name__ if prior_error else None,
                                                         'timestamp': time.time()}) + '\n')
                    except OSError as exc:
                        # Even a full disk cannot authorize deleting live files.
                        raise StopUnconfirmed("无法确认子进程已停止，诊断记录写入失败") from exc
                    raise StopUnconfirmed("无法确认子进程已停止，未标记为已取消")
        if self._shutting_down:
            raise ShuttingDown()
        self._check_cancel(jid)
        _check_budget(budget_end)
        return rc

    def _stage(self, jid: str, name: str, stage: str, msg: str | None = None) -> None:
        self._check_cancel(jid)
        self._check_design_budget(jid, name)
        self.store.set_design(jid, name, stage=stage, status=RUNNING)
        self._check_cancel(jid)
        self.store.event(jid, name, stage, "start", msg or STAGE_LABEL[stage])
        if self._recorder:
            self._recorder.observe_stage(stage)

    def _ok(self, jid, name, stage, msg, data=None):
        self._check_design_budget(jid, name)
        self._capture_view(jid, name, stage)
        self.store.event(jid, name, stage, "ok", msg, data)

    def _capture_view(self, jid, name, stage):
        from .stage_views import capture
        design = self.store.design(jid, name)
        if not design or not design.get('project'):
            return
        try:
            capture(Path(design['project']), stage, design.get('detail') or {})
        except Exception as exc:
            # Visualisation is optional and cannot change a design's verdict.
            self.store.event(jid, name, stage, 'info', '阶段预览暂不可用：' + str(exc))

    def _filter_spec(self, jid):
        """The job's acquisition filters (None when it has none)."""
        raw = (self.store.job(jid) or {}).get("spec", {}).get("filters")
        if not raw:
            return None
        from . import rtl_search
        return rtl_search.filter_spec(raw)

    def _filtered_out(self, jid, name, stage, reasons: list[dict], measured: dict, fspec) -> None:
        """End a design the job's filters rule out, BEFORE the next (costlier) stage.

        It is not a flow failure and is not recorded as one: nothing is ingested
        into the knowledge store, the event kind is `filtered`, and
        detail.filtered carries the criterion and the numbers so the UI and
        retry treat it as set aside, not broken. (The designs table has no status
        of its own for it; `failed` + detail.filtered is the encoding.)"""
        self._check_cancel(jid)
        self._check_design_budget(jid, name)
        unknown = all(r["verdict"] == "unknown" for r in reasons)
        text = "；".join(filter_reason_text(r, measured, fspec) for r in reasons)
        where = "综合前" if stage == "prepare" else "布局布线前"
        msg = ("无法确认是否符合筛选条件，已在%s停止：%s" if unknown
               else "不符合筛选条件，已在%s停止：%s") % (where, text)
        self._capture_view(jid, name, stage)
        self.store.event(jid, name, stage, "filtered", msg, {"reasons": reasons, "measured": measured})
        self.store.set_design(jid, name, status=FAILED, detail={
            "failed_stage": stage, "reason": msg,
            "filtered": {"stage": stage, "reasons": reasons, "measured": measured,
                         "unverified": unknown}})

    def _fail(self, jid, name, stage, msg, data=None, *, ingest_from=None):
        self._check_cancel(jid)
        self._capture_view(jid, name, stage)
        self.store.event(jid, name, stage, "fail", msg, data)
        if ingest_from is not None:
            # The watcher may package, release a delivery slot or delete a
            # terminal design. Ingest still owns a subprocess in its workspace.
            self._ingest(jid, name, ingest_from)
        self.store.set_design(jid, name, status=FAILED, detail={"failed_stage": stage, "reason": msg})

    def _run_design(self, jid: str, name: str, src: Path, top: str | None, pdir: Path,
                    platform: str, output: str = "graph") -> None:
        from .lifecycle import resource_lock
        with resource_lock('job', jid):
            if self._recorder:
                with self._recorder.observing(self._ledger_root, self, jid, name, pdir, platform, output, top):
                    return self._run_design_locked(jid, name, src, top, pdir, platform, output)
            self._run_design_locked(jid, name, src, top, pdir, platform, output)

    def _run_design_locked(self, jid: str, name: str, src: Path, top: str | None, pdir: Path,
                           platform: str, output: str = "graph") -> None:
        def stop():
            if self._shutting_down:
                raise ShuttingDown()
            self._check_cancel(jid)
            _check_budget(end)

        def waiting():
            self.store.event(jid, name, "prepare", "start",
                             "排队中：本机已有 %d 个设计在跑（上限 %d，网页、命令行、MCP 共用）"
                             % (housekeeping.slots_in_use(self.workers), self.workers))
        try:
            end = self._check_design_budget(jid, name)
            housekeeping.wait_for_disk(lambda: self.min_free_gb, should_stop=stop, poll=20,
                                       on_wait=lambda free: self.store.event(
                                           jid, name, "prepare", "warn",
                                           "磁盘只剩 %.0f GB（下限 %g GB），暂停开始新设计；清理出空间后自动继续"
                                           % (free, self.min_free_gb)))
            with housekeeping.design_slot(lambda: self.workers, should_stop=stop, on_wait=waiting):
                safe_cleanup = True
                try:
                    stop()
                    detail = self.store.design(jid, name)["detail"]
                    if detail.get("acquisition_key"):
                        if detail.get("slot_started") is None:
                            detail["slot_started"] = time.time()
                            self.store.set_design(jid, name, detail={"slot_started": detail["slot_started"]})
                        end = _budget_end(detail)
                        stop()
                        fingerprint = acquisition.fingerprint(src, top)
                        stop()
                        if fingerprint != detail["acquisition_key"]:
                            self._fail(jid, name, "prepare", "候选源码已变更，跳过本次尝试")
                            return
                    if self._rsi50:
                        with self._rsi50.observe(self, jid, name, pdir, platform, output):
                            self._run_design_inner(jid, name, src, top, pdir, platform, output)
                    else:
                        self._run_design_inner(jid, name, src, top, pdir, platform, output)
                    end = None  # cleanup after a terminal verdict is outside the design budget
                    stop()
                    if not self.keep_intermediate and self.store.design(jid, name)["status"] == PASSED:
                        freed = housekeeping.slim_passed(pdir)
                        if freed:
                            self.store.event(jid, name, "job", "info", "已删除中间版图文件 %.1f MB（数据集与报告保留）"
                                             % (freed / 1e6))
                except (StopUnconfirmed, ShuttingDown):
                    safe_cleanup = False
                    raise
                finally:
                    # the ORFS checkout's per-variant dirs duplicate backend/RUN_*
                    freed = housekeeping.drop_orfs_copies(pdir) if safe_cleanup and not self.retain_orfs else 0
                    if freed:
                        self.store.event(jid, name, "job", "info",
                                         "已清理 ORFS 目录中的重复中间文件 %.1f MB" % (freed / 1e6))
        except ShuttingDown:
            return
        except DesignBudgetExpired:
            self._expire_design(jid, name, self.store.design(jid, name)["stage"])
        except process_memory.ProcessMemoryExceeded as exc:
            self._fail(jid, name, self.store.design(jid, name)["stage"], str(exc))
        except Cancelled:
            self.store.set_design(jid, name, status=CANCELLED)
            self.store.event(jid, name, "job", "cancel", "已取消")
        except StopUnconfirmed as e:
            self.store.set_design(jid, name, detail={"reason": str(e)})
            self.store.event(jid, name, "job", "warn", str(e))
        except Exception as e:                                   # noqa: BLE001
            if self._shutting_down:
                return
            if self.store.cancel_requested(jid):
                self.store.set_design(jid, name, status=CANCELLED)
                self.store.event(jid, name, "job", "cancel", "已取消")
            else:
                self._fail(jid, name, self.store.design(jid, name).get("stage") or "prepare",
                           "内部错误：%s" % e)

    def _run_design_inner(self, jid, name, src, top, pdir, platform, output="graph") -> None:
        S = str(signoff_scripts())
        # prepare
        self._stage(jid, name, "prepare")
        params = (self.store.job(jid) or {}).get("spec", {}).get("params") or {}
        meta = proj.create(src, pdir, platform, top=top, name=name, params=params)
        if meta["profile_changed"]:
            self._ok(jid, name, "prepare", "使用自定义参数：%s" % "、".join(
                profile.FIELDS[k][0] if k in profile.FIELDS else k for k in meta["profile_changed"]))
        self._ok(jid, name, "prepare", "顶层模块 %s（%s），%d 个源文件"
                 % (meta["top"], meta.get("top_source") or "指定", len(meta["files"])),
                 {"top": meta["top"], "top_source": meta.get("top_source")})
        self.store.set_design(jid, name, detail={"top": meta["top"], "top_source": meta.get("top_source"),
                                                 "frontend_fixes": meta["frontend_fixes"],
                                                 "macros": sorted(meta.get("macros") or {})})
        if meta.get("macros"):
            self._ok(jid, name, "prepare", "绑定平台硬宏：%s（LEF + liberty）" % "、".join(sorted(meta["macros"])),
                     {"macros": sorted(meta["macros"])})
        for fx in meta["frontend_fixes"]:
            self._ok(jid, name, "prepare", "前端修复：%s（%s）" % (fx["detail"], fx["file"]), fx)
        for m in meta["missing_data_files"]:
            self._fail_soft(jid, name, "prepare", "缺少数据文件：%s 里的 $readmem 读取 %s，%s；请补传这个文件"
                            % (m["file"], m["reference"], m["reason"]), m)
        # Filters the SOURCE can answer are checked here, before synthesis is spent
        # on a design that cannot pass them (see rtl-acquire acquire_filters.py).
        fspec = self._filter_spec(jid)
        acq: dict = {}
        if fspec is not None:
            from . import rtl_search
            F = rtl_search.filters_mod()
            acq = rtl_search.source_metrics(src, meta.get("filter_files") or meta["files"], meta["top"], platform)
            self.store.set_design(jid, name, detail={"acquisition": acq})
            reasons = F.static_verdict(fspec, acq)["reasons"]
            source = [r for r in reasons
                      if r["criterion"] in ("rtl_loc", "testbench") and r["verdict"] != F.PASS]
            for reason in reasons:
                if (reason["criterion"] == "macros" and reason["verdict"] == F.REJECT
                        and not meta.get("macros")):
                    source.append(reason)
            if source:
                self._filtered_out(jid, name, "prepare", source, acq, fspec)
                return
        # synth, then at most one re-run per frontend recipe whose signature is in the log
        self._stage(jid, name, "synth")
        tried: list[str] = []
        while True:
            rc = self._sh(jid, name, "synth", ["bash", S + "/flow/run_orfs.sh", str(pdir), platform], pdir,
                          env={"ORFS_STAGES": "synth"})
            run = latest_run(pdir)
            stat = run / "reports_orfs" / "synth_stat.txt" if run else None
            if rc == 0 and stat and stat.is_file():
                break
            synth_log = self._synth_log_text(pdir, run)
            hits = frontend.match_synth_failure(synth_log,
                                                run / "results" / "1_2_yosys.v" if run else None, tried)
            if not hits:
                msg = "综合失败：%s" % (self._last_error(pdir) if run else "rc=%s" % rc)
                blocked = frontend.semantic_blockers(synth_log)
                if blocked:
                    msg += "；" + "；".join(b["reason"] for b in blocked)
                if meta["missing_data_files"]:
                    msg += "：缺少数据文件 %s" % "、".join(m["reference"] for m in meta["missing_data_files"])
                self._fail(jid, name, "synth", msg, {"log_tail": self._tail(pdir, "synth"),
                                                     "frontend_tried": tried,
                                                     "frontend_blocked": blocked}, ingest_from=pdir)
                return
            tried += [h["id"] for h in hits]
            for h in hits:
                if h["id"] == "sv_frontend":
                    try:
                        attempt = frontend.prepare_slang(pdir, meta)
                        self._ok(jid, name, "synth", "检测到源码解析失败，尝试 Slang 前端", {"recipe": h["id"]})
                        rc = self._sh(jid, name, "frontend", attempt["command"], pdir)
                        if rc != 0:
                            # say what is wrong with the RTL (file:line from either parser), not
                            # only that the fallback parser failed: a plain syntax error used to
                            # read "Slang 转换失败（rc=1），见 agent_logs/frontend.log"
                            raise ValueError("综合失败：%s；Slang 前端也无法解析（rc=%s，见 agent_logs/frontend.log）"
                                             % (self._frontend_error(pdir) or self._last_error(pdir), rc))
                        meta = proj.activate_slang(pdir, attempt)
                    except (OSError, ValueError) as exc:
                        self._fail(jid, name, "synth", str(exc), {
                            "recipe": h["id"], "frontend_tried": tried,
                            "log_tail": self._tail(pdir, "frontend")}, ingest_from=pdir)
                        return
                    fx_file = "frontend/slang.tcl"
                else:
                    meta = proj.add_synth_hooks(pdir, [h["id"]])
                    fx_file = "constraints/frontend_fix.tcl"
                fx = {"recipe": h["id"], "file": fx_file, "detail": h["label"]}
                meta["frontend_fixes"].append(fx)
                self._ok(jid, name, "synth", "前端修复：%s，重新综合" % h["label"], fx)
                (pdir / "metadata.json").write_text(json.dumps(meta, indent=2))
            self.store.set_design(jid, name, detail={"frontend_fixes": meta["frontend_fixes"]})
        # the flow synthesizes again from scratch, so a name-only hook added here
        # takes effect there; ports and logic are untouched (see CASE_RENAME_RECIPE)
        if os.environ.get("R2G_REQUIRE_ACYCLIC_SYNTH") == "1":
            loops = process_memory.loop_warnings(run)
            if loops != 0:
                msg = ("缺少最终综合日志，无法核查组合环" if loops is None
                       else "综合报告包含组合环告警，请确认是否需要专用时序约束")
                self._fail(jid, name, "synth", msg, {"loop_warnings": loops})
                return
        clash = frontend.case_collisions(run / "results" / "1_2_yosys.v", meta["top"])
        if clash and "case_rename" not in meta.get("synth_hooks", []):
            meta = proj.add_synth_hooks(pdir, ["case_rename"])
            fx = {"recipe": "case_rename", "file": "constraints/frontend_fix.tcl",
                  "detail": "%s：%s" % (frontend.CASE_RENAME_RECIPE["label"], ", ".join(clash[:5]))}
            meta["frontend_fixes"].append(fx)
            (pdir / "metadata.json").write_text(json.dumps(meta, indent=2))
            self._ok(jid, name, "synth", "前端兼容修复：" + fx["detail"], fx)
            self.store.set_design(jid, name, detail={"frontend_fixes": meta["frontend_fixes"]})
        # size
        self._stage(jid, name, "size")
        sizing = proj.apply_sizing(pdir, stat, run / "results" / "1_2_yosys.v")
        self.store.set_design(jid, name, detail={"sizing": sizing})
        self._ok(jid, name, "size", "%d 个单元，die %g µm（%s），时钟 %g ns（%s）"
                 % (sizing["cells"], sizing["die_side_um"],
                    {"area": "由面积决定", "pins": "由引脚数决定", "pdn_floor": "电源网格下限", "macros": "由硬宏决定",
                     "fixed": "自定义固定值", "pins_ppl": "按引脚数修正"}[sizing["binding"]],
                    sizing["period_ns"], "按单元数分档" if sizing["period_source"] == "tiers" else "自定义固定值"),
                 sizing)
        if sizing.get("macros"):
            mc = sizing["macros"]
            self._ok(jid, name, "size", "含 %d 个硬宏：%s" % (mc["count"], "、".join(
                "%s ×%d" % kv for kv in sorted(mc["masters"].items()))), mc)
        elif meta.get("macros"):
            # the RTL names a macro but none survived synthesis (unused, or optimised away)
            self._ok(jid, name, "size", "源码引用了硬宏 %s，但综合后的网表里没有它的实例"
                     % "、".join(sorted(meta["macros"])))
        if sizing["binding"] == "fixed" and sizing["rule_die_side_um"] > sizing["die_side_um"]:
            self._fail_soft(jid, name, "size", "固定 die %g µm 小于规则算出的 %g µm，可能放不下或拥塞"
                            % (sizing["die_side_um"], sizing["rule_die_side_um"]))
        # Cells and hard-macro instances are exact now: a design outside the
        # wanted range stops here, before place-and-route -- by far the most
        # expensive part of the flow.
        if fspec is not None and (fspec.cells_active or fspec.macros_active):
            catalog = rtl_search.macro_catalog(platform)
            physical = [k for k, v in catalog.items() if v.get("gds")]
            try:
                census = F.netlist_census(run / "results" / "1_2_yosys.v", meta["top"], catalog)
                # with no catalog nothing was bound: the census reads 0 and {} soundly
                macro_count = census["macro_count"]
                masters = census["macros"]
            except (OSError, ValueError):
                macro_count = masters = None
            acq = {**acq, "cells": sizing["cells"], "macro_count": macro_count, "masters": masters,
                   "physical": physical}
            self.store.set_design(jid, name, detail={"acquisition": acq})
            exact = [r for r in F.post_synth_verdict(fspec, sizing["cells"], macro_count,
                                                 masters=masters, physical=physical)["reasons"]
                     if r["verdict"] != F.PASS]
            if exact:
                self._filtered_out(jid, name, "size", exact, acq, fspec)
                return
        cores = self._flow_cores(sizing["cells"])
        # flow
        self._stage(jid, name, "flow")
        # from synthesis again, under the final SDC: the first synthesis only measured
        # the design at the tiers' nominal period, exactly as the baseline's pilot did,
        # and the baseline then synthesised every design at its own period
        rc = self._sh(jid, name, "flow", ["bash", S + "/flow/run_orfs.sh", str(pdir), platform], pdir,
                      env={"NUM_CORES": str(cores), "OMP_NUM_THREADS": str(cores)})
        # place_pins refusing the IO count (PPL-0024): grow only the die, from the
        # design's own reported numbers, and redo from floorplan (at most twice)
        for _ in range(2):
            if rc == 0:
                break
            sz = proj.ppl_corrected_die(pdir, self._run_log_text(latest_run(pdir)))
            if not sz:
                break
            fx = {"recipe": "ppl_die_correction", "file": "constraints/config.mk",
                  "detail": "引脚放不下（PPL-0024：%d 个引脚，只有 %d 个位置），die %g → %g µm"
                            % (sz["ppl"]["pins"], sz["ppl"]["positions"], sz["ppl"]["die_before_um"], sz["die_side_um"])}
            meta = json.loads((pdir / "metadata.json").read_text())
            meta.setdefault("flow_fixes", []).append(fx)
            (pdir / "metadata.json").write_text(json.dumps(meta, indent=2))
            self.store.set_design(jid, name, detail={"sizing": sz, "flow_fixes": meta["flow_fixes"]})
            self._ok(jid, name, "flow", "自动修复：%s，从 floorplan 重跑" % fx["detail"], fx)
            rc = self._sh(jid, name, "flow", ["bash", S + "/flow/run_orfs.sh", str(pdir), platform], pdir,
                          env={"FROM_STAGE": "floorplan", "NUM_CORES": str(cores), "OMP_NUM_THREADS": str(cores)})
        # Compatibility retries are selected from this run's actual diagnostic,
        # once per mechanism. They retain the original RTL and signoff criteria.
        for _ in range(2):
            if rc == 0:
                break
            run = latest_run(pdir)
            repair = backend.candidate(pdir, platform, self._run_log_text(run), run=run)
            if (repair is None and rc == 124 and platform == "sky130hd"
                    and os.environ.get("R2G_MACRO_ROUTE_RECOVERY") == "1"):
                deadline = self._check_design_budget(jid, name)
                if deadline:
                    repair = backend.macro_spread(pdir, run, remaining=deadline - time.time())
            if repair is None:
                break
            if repair["recipe"] == "macro_spread":
                rc = self._retry_macro_placement(jid, name, pdir, platform, cores, repair)
                break
            backend.apply(pdir, repair)
            meta = json.loads((pdir / 'metadata.json').read_text())
            meta.setdefault('flow_fixes', []).append(repair)
            (pdir / 'metadata.json').write_text(json.dumps(meta, indent=2))
            self.store.set_design(jid, name, detail={'flow_fixes': meta['flow_fixes']})
            self._ok(jid, name, 'flow', repair['detail'], repair)
            rc = self._sh(jid, name, 'flow', ['bash', S + '/flow/run_orfs.sh', str(pdir), platform],
                          pdir, env={'FROM_STAGE': repair['from_stage'], 'NUM_CORES': str(cores),
                                     'OMP_NUM_THREADS': str(cores)})
        if rc != 0 and self._repair_failed_route(jid, name, pdir, platform, cores):
            rc = 0
        if rc != 0:
            self._fail(jid, name, "flow", "布局布线失败（rc=%s）：%s" % (rc, self._last_error(pdir)),
                       {"log_tail": self._tail(pdir, "flow")}, ingest_from=pdir)
            return
        self._ok(jid, name, "flow", "布局布线完成")
        # signoff
        self._stage(jid, name, "signoff")
        if platform == "asap7" and meta.get("macros"):
            # The platform's fake memories have timing and obstruction views
            # only. Do not buy a Calibre run that cannot certify this layout.
            abstract = abstract_masters(pdir, meta)
            if abstract:
                scope = dict(abstract_masters=abstract, stage="implementation_only",
                             signoff_supported=False, reason="missing_macro_gds")
                self.store.set_design(jid, name, detail={"macro_scope": scope})
                self._fail(jid, name, "signoff",
                           "ASAP7 抽象硬宏缺少 GDS，仅保留布局布线结果，无法完成物理签核", scope)
                return
        signoff_rc = self._sh(jid, name, "signoff", ["bash", str(tools_dir() / "run_signoff.sh"), str(pdir), platform], pdir,
                 env={"DRC_TIMEOUT": str(DRC_TIMEOUT_S), "LVS_TIMEOUT": str(DRC_TIMEOUT_S),
                      "NETGEN_TIMEOUT": str(DRC_TIMEOUT_S),
                      "R2G_POWERED_NETLIST_TIMEOUT": str(DRC_TIMEOUT_S)}, timeout=3 * DRC_TIMEOUT_S + 3600)
        v = signoff_verdict(pdir)
        self.store.set_design(jid, name, detail={"signoff": v})
        (self._ok if v["dual_clean"] else self._fail_soft)(
            jid, name, "signoff", "DRC %s（%s 处），LVS %s" % (v["drc"], v["drc_violations"] or 0, v["lvs"]), v)
        controlled = self._control70 and platform == "asap7" and not meta.get("macros")
        with self._control70.window(jid, name) if controlled else nullcontext():
            if self._rsi50:
                self._rsi50.before_repair()
            if (self._structural55 and platform == "asap7" and not meta.get("macros")
                    and (signoff_rc == 0 or signoff_rc == 4 and os.getenv("R2G_SIGNOFF_STRICT_EXIT") == "1")):
                from .harness_structural55 import after_signoff
                v = after_signoff(self, jid, name, pdir, v, self._structural55)
            if not self._repair_after_signoff(jid, name, pdir, platform, v):
                return
            if self._rsi50:
                self._rsi50.after_signoff()
            if controlled:
                self._check_design_budget(jid, name)
        self._ingest(jid, name, pdir)
        if output == "signoff":
            self._check_design_budget(jid, name)
            self.store.set_design(jid, name, status=PASSED, stage="done", detail={"output": "signoff"})
            self.store.event(jid, name, "done", "ok", "完成：DRC/LVS 签核通过（仅签核，不生成数据集）")
            return
        if output == "image":
            n_ok, n_all = self._image_dataset(jid, name, pdir, platform)
            if n_ok is None:
                return
            self._preview(jid, name, pdir)
            self._check_design_budget(jid, name)
            self.store.set_design(jid, name, status=PASSED, stage="done",
                                  detail={"verify": {"passed": n_ok, "total": n_all}, "output": "image"})
            self.store.event(jid, name, "done", "ok", "完成：签核通过，图像数据集已校验")
            return
        # graph
        self._stage(jid, name, "graph")
        rc = self._sh(jid, name, "graph", ["bash", str(defgraph_scripts() / "flow" / "run_graphs.sh"),
                                           str(pdir), platform], pdir)
        man = read_json(pdir / "reports" / "graph_dataset.json")
        if rc != 0 or man.get("status") not in ("ok", "ok_with_label_gaps"):
            self._fail(jid, name, "graph", "转图失败（rc=%s，status=%s）" % (rc, man.get("status")))
            return
        self._ok(jid, name, "graph", "图数据集已生成（%s）" % man.get("status"),
                 {"status": man.get("status"), "graph_kind": man.get("graph_kind")})
        # verify
        self._stage(jid, name, "verify")
        gp = graph_python()
        vj = pdir / "reports" / "verify.json"
        rc = self._sh(jid, name, "verify", [gp or "python3", str(tools_dir() / "verify_graph_dataset.py"),
                                            str(pdir), "--json", str(vj)], pdir)
        res = read_json(vj).get("results") or []
        n_ok = sum(1 for r in res if r.get("ok"))
        if rc != 0 or not res or n_ok != len(res):
            # name the failing checks: "288/295" alone tells nobody whether it is a
            # stale input, a broken label or a physically extreme but genuine value
            bad = [r.get("check") for r in res if not r.get("ok")]
            self.store.set_design(jid, name, detail={"verify": {"passed": n_ok, "total": len(res),
                                                                "failed_checks": bad[:20]}})
            self._fail(jid, name, "verify", "数据集校验未通过：%d/%d，未通过项：%s"
                       % (n_ok, len(res), "；".join(bad[:5]) + ("……" if len(bad) > 5 else "")),
                       {"failed_checks": bad[:20]})
            return
        self._ok(jid, name, "verify", "数据集校验通过：%d/%d 项" % (n_ok, len(res)),
                 {"checks": len(res)})
        self._preview(jid, name, pdir)
        self._check_design_budget(jid, name)
        self.store.set_design(jid, name, status=PASSED, stage="done",
                              detail={"verify": {"passed": n_ok, "total": len(res)}})
        self.store.event(jid, name, "done", "ok", "完成：签核通过，数据集已校验")

    def _repair_after_signoff(self, jid, name, pdir, platform, v, *, defer_verdict=False):
        """Defer publication when a timing worker can still roll back this layout."""
        S = str(signoff_scripts())
        if not v["dual_clean"]:
            self._stage(jid, name, "repair", "自动修复：诊断 → 修改 → 重跑 → 重新签核")
            rc = self._sh(jid, name, "repair", ["bash", S + "/flow/fix_signoff.sh", str(pdir), platform,
                                           "--check", "both", "--max-iters", str(REPAIR_MAX_ITERS)], pdir,
                     env={"DRC_TIMEOUT": str(DRC_TIMEOUT_S), "LVS_TIMEOUT": str(DRC_TIMEOUT_S),
                          "NETGEN_TIMEOUT": str(DRC_TIMEOUT_S),
                          "R2G_POWERED_NETLIST_TIMEOUT": str(DRC_TIMEOUT_S)},
                     timeout=REPAIR_MAX_ITERS * (self.stage_timeout + 3 * DRC_TIMEOUT_S + 3600))
            v = signoff_verdict(pdir)
            if rc != 0 and v["dual_clean"]:
                # Previous clean reports can survive a failed staged rerun.
                # Preserve the process error without ingesting a false success.
                error = dict(v, dual_clean=False, repair_exit=rc)
                self.store.set_design(jid, name, detail={"signoff": error})
                self._fail(jid, name, "repair", "修复流程异常退出，未采用遗留的签核结果", error)
                return False
            fixes = [json.loads(l) for l in (pdir / "reports" / "fix_log.jsonl").read_text().splitlines()
                     if l.strip()] if (pdir / "reports" / "fix_log.jsonl").is_file() else []
            detail = {"repair": fixes[-5:]}
            if not defer_verdict:
                detail["signoff"] = v
            self.store.set_design(jid, name, detail=detail)
            if not v["dual_clean"]:
                self._fail(jid, name, "repair", "修复后仍未双清：DRC %s，LVS %s" % (v["drc"], v["lvs"]),
                           v, ingest_from=pdir)
                return False
            if not defer_verdict:
                self._ok(jid, name, "repair", "修复成功，DRC/LVS 均已清零", v)
        return True

    def _preview(self, jid, name, pdir: Path) -> None:
        """Layout picture for the UI (best effort, never decides anything)."""
        self._stage(jid, name, "preview")
        gds = latest_run(pdir) / "final" / "6_final.gds"
        if gds.is_file():
            self._sh(jid, name, "preview", ["python3", str(signoff_scripts() / "dashboard" / "render_gds_preview.py"),
                                            str(gds), str(pdir / "reports" / "layout.png"), "1200"], pdir, timeout=300)

    def _image_dataset(self, jid, name, pdir: Path, platform: str):
        """def-graph run_images.sh: GCell feature maps from the placement DEF,
        labels from the routed result, then its independent verifier. Returns
        (passed, total) or (None, None) after recording the failure."""
        self._stage(jid, name, "graph", "生成图像数据集（特征取自放置后版图，标签取自布线后）")
        rc = self._sh(jid, name, "graph", ["bash", str(defgraph_scripts() / "flow" / "run_images.sh"),
                                           str(pdir), platform], pdir)
        rep = read_json(pdir / "reports" / "image_dataset.json")
        v = rep.get("verify") or {}
        if rc != 0 or rep.get("status") != "ok":
            bad = v.get("failed_checks") or []
            self._fail(jid, name, "verify" if v else "graph",
                       "图像数据集未通过（status=%s）%s" % (rep.get("status"), rep.get("reason") or "")
                       + ("，未通过项：" + "；".join(bad[:5]) if bad else ""), rep)
            return None, None
        self.store.set_design(jid, name, detail={"image": {"shape": rep.get("shape"), "features": rep.get("features"),
                                                           "labels": rep.get("labels")}})
        self._capture_view(jid, name, 'graph')
        self._ok(jid, name, "verify", "图像数据集校验通过：%d/%d 项（%s 网格，%d 个特征通道 + %d 个标签通道）"
                 % (v["passed"], v["total"], "×".join(map(str, rep.get("shape") or [])),
                    len(rep.get("features") or []), len(rep.get("labels") or [])), rep)
        return v["passed"], v["total"]

    def _retry_macro_placement(self, jid, name, pdir, platform, cores, repair):
        """Keep the original geometry and restore its configuration on a failed retry."""
        from . import backend
        cfg = pdir / "constraints/config.mk"
        meta = pdir / "metadata.json"
        original = cfg.read_bytes()
        previous = meta.read_bytes()
        restore = True
        try:
            backend.apply(pdir, repair)
            row = json.loads(previous)
            row.setdefault("flow_fixes", []).append(repair)
            meta.write_text(json.dumps(row, indent=2))
            self._stage(jid, name, "flow", repair["detail"])
            script = signoff_scripts() / "flow/run_orfs.sh"
            rc = self._sh(jid, name, "flow", ["bash", str(script), str(pdir), platform], pdir,
                          env={"FROM_STAGE": "place", "NUM_CORES": str(cores), "OMP_NUM_THREADS": str(cores),
                               "ORFS_STAGES": "synth floorplan place cts route finish",
                               "R2G_RESUME_NO_CLEAN": "0", "R2G_RESUME_LINEAGE_ENFORCE": "1"})
            if rc == 0 and not _macro_retry_completed(pdir, repair, row["top"]):
                return 1
            if rc == 0:
                self.store.set_design(jid, name, detail={"flow_fixes": row["flow_fixes"]})
                restore = False
            return rc
        except StopUnconfirmed:
            restore = False
            raise
        finally:
            if restore:
                cfg.write_bytes(original)
                meta.write_bytes(previous)

    def _repair_failed_route(self, jid, name, pdir, platform, cores) -> bool:
        """One ordinary, promoted SKY130 area recipe, followed by normal signoff.

        A recipe's exit code alone never establishes a completed physical flow.
        No candidate means no physical retry. Failed attempts remain on disk.
        """
        if platform != "sky130hd":
            return False
        before = latest_run(pdir)
        if before is None:
            return False
        scripts = signoff_scripts()
        reports = pdir / "reports"
        reports.mkdir(exist_ok=True)
        rc = self._sh(jid, name, "flow", ["python3", str(scripts / "extract/extract_route.py"),
                      str(pdir), str(reports / "route.json")], pdir, timeout=60)
        route = read_json(reports / "route.json")
        if rc or route.get("backend_run") != before.name or route.get("status") not in ("fail", "timeout"):
            return False
        selection = reports / "route_repair_selection.tsv"
        rc = self._sh(jid, name, "flow", diagnosis.command(pdir, "route", "--next", selection),
                      pdir, timeout=300)
        selected = selection.read_text().strip().split("\t") if selection.is_file() else []
        if rc or selected != ["fixed_area_route_relief", "floorplan", "route"]:
            return False

        def inputs():
            paths = [pdir / "constraints/constraint.sdc"]
            paths += sorted(p for p in (pdir / "rtl").rglob("*") if p.is_file())
            return {str(p.relative_to(pdir)): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}

        original_inputs = inputs()
        (reports / "route_repair_before.json").write_text(json.dumps({
            "backend_run": before.name, "route": route, "input_sha256": original_inputs,
            "config": (pdir / "constraints/config.mk").read_text(),
            "selected": selected, "forced_selection": False}, indent=2))
        self._stage(jid, name, "repair", "布线失败：按已验证策略调整面积，重跑并重新签核")
        rc = self._sh(jid, name, "repair", ["bash", str(scripts / "flow/fix_signoff.sh"),
                      str(pdir), platform, "--check", "route", "--max-iters", "1"], pdir,
                      env={"NUM_CORES": str(cores), "OMP_NUM_THREADS": str(cores)},
                      timeout=ORFS_FLOW_STAGES * self.stage_timeout + 1800)
        after = latest_run(pdir)
        route = read_json(reports / "route.json")
        complete = (rc == 0 and after is not None and after != before
                    and read_json(after / "run-meta.json").get("make_status") == 0
                    and route.get("backend_run") == after.name
                    and route.get("status") == "clean" and route.get("completed") is True
                    and any(p.stat().st_size for p in (after / "final").glob("*.gds"))
                    and inputs() == original_inputs)
        (reports / "route_repair_result.json").write_text(json.dumps({
            "returncode": rc, "physical_flow_completed": complete,
            "before_run": before.name, "after_run": after.name if after else None,
            "route": route, "input_sha256": inputs(), "signoff_pending": complete}, indent=2))
        if not complete:
            return False
        meta = read_json(pdir / "metadata.json")
        fx = {"recipe": selected[0], "file": "constraints/config.mk",
              "detail": "布线恢复完成，等待 DRC/LVS 签核", "rerun_from": "floorplan"}
        meta.setdefault("flow_fixes", []).append(fx)
        (pdir / "metadata.json").write_text(json.dumps(meta, indent=2))
        self.store.set_design(jid, name, detail={"flow_fixes": meta["flow_fixes"]})
        self._ok(jid, name, "repair", fx["detail"], fx)
        return True

    def _fail_soft(self, jid, name, stage, msg, data=None):
        if stage == 'signoff':
            self._capture_view(jid, name, stage)
        self.store.event(jid, name, stage, "warn", msg, data)

    def _ingest(self, jid, name, pdir: Path) -> None:
        """Every flow -- clean, failed or partial -- goes into the knowledge store."""
        if self._recorder:
            self._recorder.observe_stage("ingest")
        if not self.ingest:
            return
        ing = skills_dir() / "signoff-loop" / "knowledge" / "ingest_run.py"
        try:
            rc = self._sh(jid, name, "ingest", ["python3", str(ing), str(pdir), "--db",
                                                knowledge.env()["R2G_KNOWLEDGE_DB"]], pdir, timeout=600)
        except (Cancelled, ShuttingDown, DesignBudgetExpired, StopUnconfirmed):
            raise
        except Exception as e:                                    # noqa: BLE001
            rc, err = -1, str(e)
        else:
            err = self._tail(pdir, "ingest", 3)
        # never silent: a swallowed refusal here once left every agent run unrecorded
        if rc != 0:
            self._fail_soft(jid, name, "ingest", "未能写入知识库（rc=%s）：%s" % (rc, err[-300:]))
            return
        end = self._check_design_budget(jid, name)
        try:
            ok, msg = knowledge.learn(deadline=end) if end is not None else knowledge.learn()
        except knowledge.LearningDeadlineExpired as exc:
            raise DesignBudgetExpired() from exc
        _check_budget(end)
        if not ok:
            self._fail_soft(jid, name, "ingest", "已写入知识库，但重新学习修复经验失败：%s" % msg[-300:])

    @staticmethod
    def _run_log_text(run: Path | None) -> str:
        # flow.log as well: it tees every stage, and a run that stopped before
        # run_orfs.sh archived logs/ (nangate45 C01347) has nothing else.
        parts = []
        for p in ([run / "flow.log"] + sorted((run / "logs").rglob("*.log")) if run else []):
            try:
                parts.append(p.read_text(errors="replace"))
            except OSError:
                pass
        return "\n".join(parts)

    @staticmethod
    def _synth_log_text(pdir: Path, run: Path | None) -> str:
        """The agent's synth log plus every ORFS log of the run (yosys writes its
        warnings there, not to stdout)."""
        parts = []
        for p in [pdir / "agent_logs" / "synth.log"] + (sorted((run / "logs").rglob("*.log")) if run else []):
            try:
                parts.append(p.read_text(errors="replace"))
            except OSError:
                pass
        return "\n".join(parts)

    @staticmethod
    def _tail(pdir: Path, stage: str, n: int = 40) -> str:
        p = pdir / "agent_logs" / ("%s.log" % stage)
        try:
            return "\n".join(p.read_text(errors="replace").splitlines()[-n:])
        except OSError:
            return ""

    @staticmethod
    def _frontend_error(pdir: Path) -> str:
        """The first `file:line:col: error: what` of the Slang frontend log, path dropped."""
        try:
            text = (pdir / "agent_logs" / "frontend.log").read_text(errors="replace")
        except OSError:
            return ""
        m = re.search(r"([^\s/]+:\d+(?::\d+)?): error: ([^\n]{0,140})", text)
        return "%s：%s" % (m.group(1), m.group(2).strip()) if m else ""

    @staticmethod
    def _last_error(pdir: Path) -> str:
        run = latest_run(pdir)
        if not run:
            return "无运行记录"
        for f in sorted((run / "logs").rglob("*.log"), key=lambda p: p.stat().st_mtime, reverse=True)[:6]:
            t = f.read_text(errors="replace")
            # a macro-placer error the flow recovered from (macro_place_fallback.tcl
            # placed the macros in rows) is not why a later step failed
            t = re.sub(r"\[ERROR MPL-\d+\](?=[\s\S]{0,2000}?r2g: MACRO PLACEMENT FALLBACK)", "[recovered MPL]", t)
            m = re.findall(r"\[ERROR [A-Z]+-\d+\][^\n]{0,120}", t)
            if m:
                return m[-1]
            # yosys: "<file>:<line>: ERROR: <what>" -- keep file name and line, drop the long path
            y = re.findall(r"([^\s/]+:\d+): ERROR: ([^\n]{0,120})", t) or re.findall(r"^ERROR: ([^\n]{0,140})", t, re.M)
            if y:
                return "%s：%s" % y[0] if isinstance(y[0], tuple) else y[0]
        return "见日志"
