"""The tools a model may call. Each is a plain function returning JSON-able data.

The same registry backs the built-in agent loop and the MCP server, so any
MCP client (Claude Code, Cursor, Cherry Studio, ...) gets exactly the tools the
web UI's agent has.

Tools report; they never let the caller assert an outcome. There is no tool to
mark a design passed -- a design passes only inside the pipeline, when DRC and
LVS are clean and the dataset verifier is green.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from contextvars import ContextVar
from pathlib import Path
from types import SimpleNamespace

from .collection import SCHEMA as COLLECTION_SCHEMA
from . import diagnosis, knowledge, platforms
from . import project as project_mod
from .jobs import JobStore
from .paths import examples_dir, repo_root, signoff_scripts, skills_dir
from .pipeline import STAGE_LABEL, Pipeline


class Runtime:
    """Process-wide handles the tools use."""
    store: JobStore | None = None
    pipeline: Pipeline | None = None
    platform: str = "nangate45"


RT = Runtime()
CURRENT_SESSION = ContextVar('r2g_session', default=None)
CURRENT_STOP = ContextVar('r2g_stop', default=None)       # the turn's should_stop(), for tools that wait
CURRENT_ADAPTER = ContextVar('r2g_adapter', default=None)  # the turn's model, for tools that run sub-agents
DIAG_CACHE = ContextVar('r2g_diagnosis_cache', default=None)  # local to one user turn
DIAG_TURN_BUDGET = ContextVar('r2g_diagnosis_turn_budget', default=None)
CURRENT_USAGE = ContextVar('r2g_usage', default=None)      # callback(payload): record a sub-agent model call
REGISTRY: dict[str, dict] = {}

# Replay (measuring another model's orchestration of finished R2G jobs without re-running EDA):
# R2G_REPLAY_MAP names a JSON {design name: {"job_id", "platform", "output"}} of recorded jobs in this
# server's store. start_job then attaches the design's recorded job instead of submitting a pipeline
# (the pipeline makes no model calls, so every model call of a run is in the chats), and job_status
# answers with the job as it looked when submitted until the measurement runner first polls it over
# HTTP -- the moment a real run moves from the submission chat to the explanation chat.
# R2G_REPLAY_LOG records every attach, argument divergence and early peek. Off when unset.
_REPLAY: dict | None = None
REPLAY_PENDING: set = set()


def replay_map() -> dict:
    global _REPLAY
    if _REPLAY is None:
        p = os.environ.get("R2G_REPLAY_MAP")
        _REPLAY = json.loads(Path(p).read_text()) if p else {}
    return _REPLAY


def replay_platforms() -> list:
    """Process platforms the tool schemas offer: the known ones, plus (replay only) any platform a
    recorded job in R2G_REPLAY_MAP ran on. A conditional platform (asap7) is in the schema on every
    host; a tool called with it on a host without its apparatus refuses with the missing items."""
    extra = sorted({r.get("platform") for r in replay_map().values()} - set(platforms.PLATFORMS) - {None})
    return list(platforms.PLATFORMS) + extra


def _replay_only(platform: str) -> bool:
    """Replay answers for a platform recorded in R2G_REPLAY_MAP that this host cannot run itself."""
    return (platform in {r.get("platform") for r in replay_map().values()}
            and not platforms.availability(platform)["available"])


def replay_log(rec: dict) -> None:
    p = os.environ.get("R2G_REPLAY_LOG")
    if p:
        with open(p, "a") as f:
            f.write(json.dumps({**rec, "session": CURRENT_SESSION.get()}) + "\n")


def tool(description: str, parameters: dict):
    def deco(fn):
        REGISTRY[fn.__name__] = {"fn": fn, "spec": {"name": fn.__name__, "description": description,
                                                     "parameters": parameters}}
        return fn
    return deco


def specs() -> list[dict]:
    return [t["spec"] for t in REGISTRY.values()]


def call(name: str, arguments: dict) -> dict:
    if name not in REGISTRY:
        return {"error": "unknown tool %s" % name}
    if REPLAY_PENDING and name != "job_status" and (arguments or {}).get("job_id") in REPLAY_PENDING:
        replay_log({"event": "early_peek", "tool": name, "job_id": arguments["job_id"]})
    try:
        return REGISTRY[name]["fn"](**(arguments or {}))
    except TypeError as e:
        return {"error": "bad arguments: %s" % e}
    except Exception as e:                                     # noqa: BLE001
        return {"error": str(e)}


def _obj(props: dict, required: list | None = None) -> dict:
    return {"type": "object", "properties": props, "required": required or []}


# ---------------------------------------------------------------------------
_FILTERS_SCHEMA = {
    "type": "object",
    "description": "optional design filters; give only the ones the user asked for. "
                   "min_rtl_loc/max_rtl_loc: non-empty RTL lines of the design. "
                   "min_cells/max_cells: post-synthesis cells. "
                   "macros: 'none' | 'required' (hard-macro instances in the synthesized netlist), "
                   "with min_macros/max_macros for a count range. "
                   "min_macro_types counts distinct masters, macro_layout=gds requires a physical file for each. "
                   "testbench: 'required' | 'absent' (a testbench that drives the design).",
    "properties": {"min_rtl_loc": {"type": "integer"}, "max_rtl_loc": {"type": "integer"},
                   "min_cells": {"type": "integer"}, "max_cells": {"type": "integer"},
                   "macros": {"type": "string", "enum": ["any", "none", "required"]},
                   "min_macro_types": {"type": "integer", "minimum": 1},
                   "macro_layout": {"type": "string", "enum": ["any", "gds"]},
                   "min_macros": {"type": "integer"}, "max_macros": {"type": "integer"},
                   "testbench": {"type": "string", "enum": ["any", "required", "absent"]}}}


@tool("List the built-in example RTL designs that can be run immediately (good for a quick demo).",
      _obj({}))
def list_examples() -> dict:
    out = []
    for d in sorted(examples_dir().iterdir()):
        if d.is_dir():
            meta = json.loads((d / "design.json").read_text()) if (d / "design.json").is_file() else {}
            out.append({"name": d.name, "top": meta.get("top"), "description": meta.get("description", "")})
    return {"examples": out}


@tool("Start a background job that takes RTL designs through synthesis, place-and-route, DRC/LVS "
      "sign-off, automatic repair, and dataset construction (graph or image). Returns a job_id immediately; "
      "the job runs for minutes to hours. Each design is either a built-in example name or a "
      "directory/file path of Verilog sources on this machine.",
      _obj({"designs": {"type": "array", "description": "designs to run",
                        "items": {"type": "object", "properties": {
                            "example": {"type": "string", "description": "built-in example name"},
                            "path": {"type": "string", "description": "RTL directory or file path"},
                            "top": {"type": "string", "description": "top module (optional; inferred if omitted)"},
                            "name": {"type": "string", "description": "display name (optional)"}}}},
            "platform": {"type": "string", "enum": replay_platforms(), "description": "process platform"},
            "output": {"type": "string", "enum": ["graph", "image", "signoff"],
                       "description": "dataset type: 'graph' = PyG graph datasets (b..f views + netlist graph); "
                                      "'image' = CircuitNet-style GCell feature maps (features from the placement "
                                      "layout, congestion/IR-drop label maps from the routed one); 'signoff' = "
                                      "stop once DRC and LVS are clean, no dataset. Ask the user if "
                                      "they did not say which."},
            "collection": COLLECTION_SCHEMA,
            "filters": {**_FILTERS_SCHEMA, "description": "optional: only designs matching these run to the end. "
                        "RTL lines and testbench are checked before synthesis, cells and hard-macro "
                        "instances right after it; a non-matching design stops there, before "
                        "place-and-route, and is reported as filtered (not failed). "
                        + _FILTERS_SCHEMA["description"]},
            "title": {"type": "string"}, "params": {"type": "object", "description": "flow parameters overriding r2g's measured defaults (omit to use the defaults; call flow_params first). Keys: period_ns, period_tiers, utilization, area_allowance, pdn_floor_um, die_side_um, io_pct, setup_uncertainty_pct, hold_uncertainty_ns, place_density_lb_addon"}}, ["designs"]))
def start_job(designs: list, platform: str = "nangate45", output: str = "graph", title: str = "",
              params: dict | None = None, filters: dict | None = None, collection: dict | None = None) -> dict:
    try:
        from . import rtl_search
        rtl_search.filter_spec(filters)
    except ValueError as e:
        return {"error": "bad filters: %s" % e}
    if not isinstance(designs, list):
        return {"error": "designs must be a list of {example|path, top, name} objects"}
    if len(designs) > 5000:
        return {"error": "at most 5000 designs per job (got %d)" % len(designs)}
    sources = []
    for d in designs:
        if not isinstance(d, dict):
            return {"error": "each design must be an object with 'example' or 'path'"}
        bad = [k for k in ("example", "path", "top", "name") if d.get(k) is not None and not isinstance(d[k], str)]
        if bad:
            return {"error": "design field %s must be a string" % bad[0]}
        top = (d.get("top") or "").strip() or None
        if top and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", top):
            return {"error": "not a valid Verilog module name for top: %r" % top}
        if d.get("example"):
            if not re.fullmatch(r"[A-Za-z0-9_]+", d["example"]) or not (examples_dir() / d["example"]).is_dir():
                return {"error": "no such example: %s" % d["example"]}
            p = examples_dir() / d["example"]
            sources.append({"name": d.get("name") or d["example"], "path": str(p), "top": top})
        elif d.get("path"):
            p = Path(d["path"]).expanduser()
            if not p.is_absolute():
                return {"error": "path must be absolute: %s" % d["path"]}
            if not p.exists():
                return {"error": "path does not exist: %s" % p}
            try:
                # (replay attaches a recorded job by name and reads no RTL)
                if not replay_map() and not project_mod.probe_hdl(p):
                    return {"error": "no Verilog/SystemVerilog (.v/.sv) files under %s" % p}
            except ValueError as e:
                return {"error": str(e)}
            if not replay_map():
                # the top module is settled before the design takes a queue slot: an undecidable top used to
                # surface minutes later as "内部错误：cannot infer the top module", a wrong one as a synthesis failure
                err = _check_top(p, top, check_named=len(designs) <= 200)
                if err:
                    return {"error": err}
            sources.append({"name": d.get("name") or p.stem, "path": str(p.resolve()), "top": top})
        else:
            return {"error": "each design needs 'example' or 'path'"}
    if not sources and not (isinstance(collection, dict) and collection.get("repositories")):
        return {"error": "no designs given"}
    if not replay_map():
        try:
            platforms.require_available(platform)
        except ValueError as e:
            return {"error": str(e), "missing": platforms.availability(platform)["missing"]
                    if platform in platforms.PLATFORMS else []}
    if replay_map():
        # a recorded job is found by design name, or by its source directory's name (the measurement copies each
        # design to inputs/<name>): a model that picks its own design name would get a real job in a live run
        recs = [replay_map().get(s["name"]) or replay_map().get(Path(s["path"]).name) for s in sources]
        if len(sources) != 1 or not recs[0]:
            replay_log({"event": "no_recorded_job", "designs": [s["name"] for s in sources]})
            return {"error": "replay: no recorded job for %s" % [s["name"] for s in sources]}
        rec = recs[0]
        div = {k: [v, rec.get(k)] for k, v in (("platform", platform), ("output", output)) if rec.get(k) not in (None, v)}
        if sources[0]["name"] not in replay_map():
            div["name"] = [sources[0]["name"], Path(sources[0]["path"]).name]
        if params:
            div["params"] = [params, None]
        replay_log({"event": "attach", "design": sources[0]["name"], "job_id": rec["job_id"], "divergence": div})
        REPLAY_PENDING.add(rec["job_id"])
        return {"job_id": rec["job_id"], "designs": [s["name"] for s in sources],
                "note": "running in background; use job_status to follow progress"}
    try:
        jid = RT.pipeline.submit(sources, platform=platform, title=title, output=output, params=params,
                                 session_id=CURRENT_SESSION.get(), filters=filters,
                                 **({"collection": collection} if collection is not None else {}))
    except ValueError as e:
        return {"error": str(e)}
    if collection is not None:
        return {"job_id": jid, "target": collection["target"], "max_attempts": collection["max_attempts"]}
    return {"job_id": jid, "designs": [s["name"] for s in sources],
            "note": "running in background; use job_status to follow progress"}


@tool("The flow parameters r2g uses by default (from the selected platform frozen baseline: clock period tiers "
      "by cell count, 50% utilization, area allowance, power-grid minimum, SDC margins) and what each "
      "may be set to. Use it to explain the defaults, or before passing `params` to start_job/start_batch "
      "when the user wants their own (e.g. a fixed clock period).",
      _obj({"platform": {"type": "string", "enum": replay_platforms()}}))
def flow_params(platform: str = "nangate45") -> dict:
    if _replay_only(platform):
        replay_log({"event": "flow_params_replay_platform", "platform": platform})
        return {"platform": platform, "defaults": None,
                "note": "replay: this platform's recorded jobs ran with its frozen baseline parameters; start_job uses them"}
    from . import profile
    platforms.require_available(platform)       # ValueError naming what is missing
    return profile.describe(platform)


@tool("Scan a folder whose subfolders are designs (one design per subfolder; a folder with only HDL "
      "files is one design). Lists each with its top module, or why its top could not be decided "
      "(those are skipped). Use before start_batch to tell the user what will run.",
      _obj({"path": {"type": "string", "description": "folder on this machine"}}, ["path"]))
def scan_batch(path: str) -> dict:
    from . import batch
    try:
        r = batch.scan(Path(path))
    except ValueError as e:
        return {"error": str(e)}
    bad = [d for d in r["designs"] if d["problem"]]
    return {"root": r["root"], "total": r["total"], "will_run": r["ok"], "skipped": r["skipped"],
            "first": [{k: d[k] for k in ("name", "top", "files")} for d in r["designs"] if not d["problem"]][:20],
            "skipped_designs": [{"name": d["name"], "problem": d["problem"]} for d in bad][:30]}


@tool("Submit every design in a folder of design folders as ONE job (see scan_batch). For tens to "
      "thousands of designs; they queue under the machine-wide concurrency limit and survive a server "
      "restart. Designs whose top module cannot be decided are skipped and listed.",
      _obj({"path": {"type": "string"}, "output": {"type": "string", "enum": ["graph", "image"]},
            "platform": {"type": "string", "enum": replay_platforms()}, "title": {"type": "string"},
            "params": {"type": "object", "description": "flow parameters overriding r2g's measured defaults (omit to use the defaults; call flow_params first). Keys: period_ns, period_tiers, utilization, area_allowance, pdn_floor_um, die_side_um, io_pct, setup_uncertainty_pct, hold_uncertainty_ns, place_density_lb_addon"},
            "collection": COLLECTION_SCHEMA,
            "filters": {**_FILTERS_SCHEMA, "description": "optional: only designs matching these run to the end; "
                        "the others stop before synthesis (RTL lines, testbench) or right after it (cells, "
                        "hard macros) and are reported as filtered. " + _FILTERS_SCHEMA["description"]}},
           ["path", "output"]))
def start_batch(path: str, output: str = "graph", platform: str = "nangate45", title: str = "",
                params: dict | None = None, filters: dict | None = None, collection: dict | None = None) -> dict:
    from . import batch
    try:
        r = batch.scan(Path(path))
    except ValueError as e:
        return {"error": str(e)}
    src = batch.sources(r)
    if not src:
        return {"error": "no design with a decidable top module under %s" % path}
    try:
        platforms.require_available(platform)
    except ValueError as e:
        return {"error": str(e)}
    try:
        jid = RT.pipeline.submit(src, platform=platform, output=output, params=params,
                                 session_id=CURRENT_SESSION.get(), filters=filters,
                                 **({"collection": collection} if collection is not None else {}),
                                 title=title or "批量 · %s · %d 个设计" % (Path(r["root"]).name, len(src)))
    except ValueError as e:
        return {"error": str(e)}
    if collection is not None:
        return {"job_id": jid, "candidates": len(src), "skipped": r["skipped"],
                "target": collection["target"], "max_attempts": collection["max_attempts"]}
    return {"job_id": jid, "submitted": len(src), "skipped": r["skipped"],
            "skipped_designs": [{"name": d["name"], "problem": d["problem"]} for d in r["designs"] if d["problem"]][:30],
            "note": "queued in background; use job_status for counts"}


@tool("Progress of a job: overall status and, per design, the current stage and verdicts so far. "
      "A job with many designs is summarised: counts, failure reasons grouped, and the running ones.",
      _obj({"job_id": {"type": "string"}}, ["job_id"]))
def job_status(job_id: str) -> dict:
    j = RT.store.job(job_id)
    if not j:
        return {"error": "no such job"}
    if job_id in REPLAY_PENDING:
        # replay: the job as it looked right after submission (a real run sees it just starting)
        return {"job_id": job_id, "status": "running", "title": j["title"], "result": None,
                "designs": [{"name": d["name"], "status": "running", "stage": STAGE_LABEL.get("prepare", "prepare"),
                             "sizing": None, "signoff": None, "failed_stage": None, "reason": None}
                            for d in j["designs"]]}
    progress = {}
    if j.get("spec", {}).get("collection"):
        from .collection import state
        progress["collection"] = (j.get("result") or {}).get("collection") or state(j)
    if len(j["designs"]) > 30:
        return {**_batch_summary(j), **progress}
    designs = []
    for d in j["designs"]:
        det = d.get("detail") or {}
        designs.append({"name": d["name"], "status": d["status"],
                        "stage": STAGE_LABEL.get(d["stage"], d["stage"]),
                        "sizing": {k: det.get("sizing", {}).get(k) for k in ("cells", "die_side_um", "period_ns")}
                        if det.get("sizing") else None,
                        "signoff": det.get("signoff"), "failed_stage": det.get("failed_stage"),
                        "reason": det.get("reason")})
    return {"job_id": job_id, "status": j["status"], "title": j["title"], "result": j.get("result"),
            "designs": designs, **progress}


ACTIVE_JOB = ("running", "pending", "cancelling", "finalizing")        # jobs.JobStore._job_filter
WAIT_POLL_S = 1.0
WAIT_MAX_S = 600


def _job_marks(j: dict) -> tuple:
    """What wait_for_job watches: the job's status and each design's status once it is no longer
    pending/running (a design merely starting is not news worth returning for)."""
    return j["status"], tuple(sorted((d["name"], d["status"] if d["status"] not in ("pending", "running") else "in progress")
                                     for d in j["designs"]))


@tool("Wait for a job instead of polling job_status: returns as soon as the job ends or any of its designs "
      "finishes or fails, or after timeout_s. The answer is job_status's, plus `changed` (the designs whose "
      "status changed while waiting) and `timed_out`. One call replaces many polls; use it only when the "
      "user asked to be told when something finishes. A flow stage takes minutes: on `timed_out` report "
      "the current stage and stop, do not call it again and again.",
      _obj({"job_id": {"type": "string"},
            "timeout_s": {"type": "integer", "description": "seconds to wait, default 120, max 600"}}, ["job_id"]))
def wait_for_job(job_id: str, timeout_s: int = 120) -> dict:
    j = RT.store.job(job_id)
    if not j:
        return {"error": "no such job"}
    if job_id in REPLAY_PENDING:
        return job_status(job_id)                # replay measures the chat, not the wait
    try:
        budget = max(0, min(int(timeout_s), WAIT_MAX_S))
    except (TypeError, ValueError):
        budget = 120
    stop = CURRENT_STOP.get()
    start, t_end = _job_marks(j), time.monotonic() + budget
    stopped = False
    while j["status"] in ACTIVE_JOB and _job_marks(j) == start and time.monotonic() < t_end:
        if stop is not None and stop():
            stopped = True
            break
        time.sleep(min(WAIT_POLL_S, max(0.0, t_end - time.monotonic())))
        j = RT.store.job(job_id)
        if not j:
            return {"error": "the job was deleted while waiting"}
    before = dict(start[1])
    out = job_status(job_id)
    out["changed"] = [{"name": n, "from": before.get(n), "to": s} for n, s in _job_marks(j)[1] if before.get(n) != s]
    out["timed_out"] = bool(j["status"] in ACTIVE_JOB and not out["changed"] and not stopped)
    if stopped:
        out["stopped_by_user"] = True
    return out


class DiagnosisTurnBudget:
    """An optional cap shared by every diagnosis tool call within one chat turn."""

    @classmethod
    def from_env(cls):
        raw = os.environ.get("R2G_DIAG_TURN_LIMIT", "").strip()
        if not raw:
            return None
        try:
            limit = int(raw) if raw.isascii() and raw.isdecimal() else None
        except ValueError:
            limit = None
        return cls(limit)

    def __init__(self, limit):
        self.limit = limit if limit is not None else 0
        self.invalid = limit is None
        self.spent = 0
        self._lock = threading.Lock()

    @property
    def remaining(self):
        return self.limit - self.spent

    def wrap(self, adapter):
        def stream(*args, **kwargs):
            # Worker threads share this adapter. Charge actual attempts, including
            # provider failures, before opening the stream. Don't serialize the I/O.
            with self._lock:
                if not self.remaining:
                    raise RuntimeError("diagnosis turn budget exhausted")
                self.spent += 1
            return adapter.stream(*args, **kwargs)

        return SimpleNamespace(stream=stream, rsi_executor_id=getattr(adapter, "rsi_executor_id", None))

    def report(self):
        out = dict(limit=self.limit, spent=self.spent, remaining=self.remaining, exhausted=not self.remaining)
        if self.invalid:
            out["config_error"] = "R2G_DIAG_TURN_LIMIT must be a non-negative integer"
        return out


@tool("Triage failed designs in batches. auto uses confirmed final check records first, then read-only "
      "sub-agents for ambiguous failures. records uses no model. deep investigates specific designs via logs. "
      "For one local overview of all failures set max_model_calls=0 and omit designs, max_designs and cursor. "
      "Record verdicts identify failed checks only. Treat ungrounded conclusions as unconfirmed. "
      "unresolved lists checked designs still needing review. unchecked_count counts those yet to inspect.",
      _obj({"job_id": {"type": "string"},
            "designs": {"type": "array", "items": {"type": "string"},
                        "description": "failed designs to explain; default: every failed design of the job"},
            "cursor": {"type": "string", "description": "Pass next_cursor with the same designs, mode and "
                       "max_model_calls for the next page. Each page has its own budget."},
            "mode": {"type": "string", "enum": ["auto", "records", "deep"]},
            "max_model_calls": {"type": "integer", "minimum": 0, "maximum": 200,
                                "description": "Shared cap across this page, including retries. Zero for local evidence only."},
            "workers": {"type": "integer", "minimum": 1, "maximum": 4,
                        "description": "Concurrent diagnosis calls, default 2."},
            "max_designs": {"type": "integer", "description": "Request a detail page (max 40). Default 12 "
                            "except for a zero-budget overview in auto or records mode."}}, ["job_id"]))
def diagnose_failures(job_id: str, designs: list | None = None, max_designs: int | None = None, mode: str = "auto",
                      max_model_calls: int | None = None, workers: int = 2, cursor: str | None = None) -> dict:
    from . import subagents
    if max_model_calls is not None and (type(max_model_calls) is not int or not 0 <= max_model_calls <= 200):
        return {"error": "max_model_calls must be an integer between 0 and 200"}
    if type(workers) is not int or not 1 <= workers <= subagents.WORKERS:
        return {"error": "workers must be an integer between 1 and 4"}
    if mode not in ("auto", "records", "deep"):
        return {"error": "expected auto, records or deep"}
    j = RT.store.job(job_id)
    if not j:
        return {"error": "no such job"}
    failed = {d["name"]: d for d in j["designs"]
              if d["status"] == "failed" and not (d.get("detail") or {}).get("filtered")}
    want = list(dict.fromkeys(d for d in (failed if designs is None else designs) if d in failed))
    # A single local pass uses one failure list, even if a live job changes
    # between chat turns. Explicit detail pages and model calls remain capped.
    local_scan = (mode in ("auto", "records") and max_model_calls == 0
                  and designs is None and max_designs is None and cursor is None)
    cap = len(want) if local_scan else 12
    if max_designs is not None:
        try:
            cap = max(1, min(int(max_designs), 40))
        except (TypeError, ValueError):
            pass
    found, pending = {}, []
    stop = CURRENT_STOP.get()
    observations = subagents.Observations(sys.modules[__name__])
    host = getattr(getattr(RT, "pipeline", None), "_rsi50", None)
    adaptive = mode == "auto" and os.environ.get("R2G_RSI_CONTEXT",
                "1" if getattr(host, "mode", None) == "auto" else "0") == "1"
    budget = DIAG_TURN_BUDGET.get()
    can_call = max_model_calls != 0 and (budget is None or budget.remaining > 0)
    cache = DIAG_CACHE.get() if mode == "auto" else None
    # Cache validation reads both the record's events and its log. Only do
    # that work for designs whose verdict could actually be reused.
    cached_designs = {d for jid, d, _ in (cache or {}) if jid == job_id}
    # For an explicit shortlist, keep the requested design order. For large batches,
    # avoid spending the whole review window on the first recurring failure.
    paged = cursor is not None or len(want) > cap
    order = subagents.diverse_order(want, failed) if designs is None and paged else want

    def continuation(index):
        # A live job can gain or lose failures between pages. Reject a shifted
        # window, a stale design version or an accidental increase in model budget.
        rows = [(d, failed[d].get("updated")) for d in order]
        key = json.dumps([job_id, designs is None, mode, max_model_calls, rows, index])
        return f"{index}-{hashlib.sha256(key.encode()).hexdigest()[:20]}"

    start = 0
    if cursor is not None:
        token = re.fullmatch(r"([1-9][0-9]{0,9})-[0-9a-f]{20}", cursor) if isinstance(cursor, str) else None
        start = int(token[1]) if token else 0
        if not 0 < start < len(order) or cursor != continuation(start):
            return {"error": "Invalid or stale diagnosis cursor. Check job status and refresh the failure list."}
    end = start
    for d in order[start:start + cap]:
        if stop and stop():
            break
        end += 1
        row = failed[d]
        v = subagents.from_record(row) if mode != "deep" else None
        if not v and mode == "auto" and row.get("stage") in ("flow", "synth", "graph", "repair"):
            log = observations.call("read_log", dict(job_id=job_id, design=d, stage=row["stage"], lines=80))
            v = subagents.from_log(row, log.get("log_tail"))
            if adaptive and not v and not log.get("error"):
                v = subagents.from_flow_error(row, log.get("log_tail"))
        if adaptive and not v and (d in cached_designs or can_call):
            observations.prepare(job_id, row, (j.get("spec") or {}).get("platform"))
        if not v and d in cached_designs:
            cached = cache.get(observations.cache_key(job_id, d))
            if cached:
                v = dict(cached, source="turn_cache", model_calls=0)
        if local_scan:
            # No model retries in this pass. Do not keep every log in memory.
            observations.reads.clear()
        if v:
            found[d] = v
        else:
            pending.append(d)
    adapter = CURRENT_ADAPTER.get()
    if not local_scan:
        pending = subagents.diverse_order(pending, failed, observations.plans)
    limit = subagents.MAX_STEPS * len(pending)
    if mode == "records":
        limit = 0
    elif max_model_calls is not None:
        limit = min(limit, max_model_calls)
    elif mode == "auto" and len(pending) > 1:
        limit = min(limit, 3 * len(pending))
    if budget is not None:
        # Keep the requested page limit in the cursor, even when the turn
        # balance shrinks. Pass the effective cap also for a single design.
        limit = min(limit, budget.remaining)
    if pending and limit:
        if adapter is None and not found:
            return {"error": "diagnose_failures needs the chat's model for unresolved designs; "
                             "use mode=records or design_detail / read_log"}
        if adapter is not None:
            # Advisory examples belong only to the requested design. Never
            # propagate a model's interpretation of them to other designs.
            grouped = not adaptive and mode != "deep" and os.environ.get("R2G_DIAG_GROUPED") == "1"
            run = subagents.diagnose_grouped if grouped else subagents.diagnose_many
            options = {}
            if budget is not None or len(pending) > 1 or max_model_calls is not None:
                options.update(workers=workers, max_model_calls=limit)
            reader = subagents.lighter(adapter)
            if budget is not None:
                reader = budget.wrap(reader)
            for v in run(reader, observations, job_id, pending, should_stop=stop, **options):
                if v.pop("_reusable", False) and cache is not None:
                    cache[observations.cache_key(job_id, v["design"])] = {
                        k: value for k, value in v.items() if k not in ("usage", "seconds", "model_calls")}
                found[v["design"]] = dict(v, source="model")
    attempts = [found[d] for d in want if d in found]
    verdicts = [v for v in attempts if not v.get("deferred") and not v.get("error")]
    completed = {v["design"] for v in verdicts}
    spent = sum(v.get("model_calls", 0) for v in attempts)
    telemetry = {}
    if budget is not None:
        telemetry["turn_budget"] = budget.report()
    if adaptive:
        usage = [u for v in attempts for u in v.get("usage", [])]
        complete = len(usage) == spent and all(
            u.get("usage_reported") and u.get("stream_complete") and type(u.get("total_tokens")) is int
            for u in usage)
        telemetry["rsi"] = {
            "message_chars": sum(u["rsi_message_chars"] for u in usage),
            "total_tokens": sum(u["total_tokens"] for u in usage) if complete else None,
            "with_examples": sum(bool(u["rsi_examples"]) for u in usage),
            "calls_by_route": {r: sum(u["rsi_route"] == r for u in usage)
                               for r in sorted({u["rsi_route"] for u in usage})},
        }
    sink = CURRENT_USAGE.get()
    for v in attempts:
        for u in v.pop("usage", []):
            if sink is not None:
                sink({**u, "subagent": "diagnose_failures", "design": v["design"]})
    # Keep the legacy list in request order. Only unresolved names have
    # actually been considered on this page and may need a model follow-up.
    remaining = set(order[start:]) - completed
    return {"job_id": job_id, "failed": len(failed), "diagnosed": len(verdicts),
            **({"local_scan": True} if local_scan else {}),
            "not_diagnosed": [d for d in want if d in remaining],
            "unresolved": [d for d in order[start:end] if d not in completed],
            "unchecked_count": len(order) - end,
            "next_cursor": continuation(end) if end == start + cap and end < len(order) else None,
            "incomplete": {v["design"]: v["error"] for v in attempts if v.get("error")},
            "unconfirmed": [v["design"] for v in verdicts if not v.get("grounded")],
            "subagent_model_calls": spent,
            "dispatch": {**telemetry, "local": sum(v["source"] in ("record", "log") for v in verdicts),
                         "reused": sum(v["source"] == "turn_cache" for v in verdicts),
                         "pending_initially": len(pending), "model_call_limit": limit,
                         "workers": min(workers, len(pending), limit),
                         "budget_exhausted": bool(spent == limit and any(d not in completed for d in pending))},
            "groups": subagents.group(verdicts),
            "verdicts": [{k: val for k, val in v.items() if k not in ("model_calls", "seconds") and val is not None}
                         for v in verdicts]}


def _batch_summary(j: dict) -> dict:
    counts, reasons, running = {}, {}, []
    for d in j["designs"]:
        det = d.get("detail") or {}
        # set aside by the acquisition filters: not a failure, and not a failure reason
        view = "filtered" if d["status"] == "failed" and det.get("filtered") else d["status"]
        counts[view] = counts.get(view, 0) + 1
        if view == "failed":
            # file names and numbers out, so one yosys error across 2000 files is one group
            msg = re.sub(r"^[^：]*失败：", "", det.get("reason") or "")
            msg = re.sub(r"^[^\s：]+\.s?vh?[^：]*：", "", msg)
            key = "%s: %s" % (det.get("failed_stage"), re.sub(r"\d+", "N", msg)[:60])
            r = reasons.setdefault(key, {"count": 0, "examples": []})
            r["count"] += 1
            if len(r["examples"]) < 3:
                r["examples"].append(d["name"])
        elif d["status"] == "running":
            running.append({"name": d["name"], "stage": STAGE_LABEL.get(d["stage"], d["stage"])})
    return {"job_id": j["id"], "status": j["status"], "title": j["title"], "total": len(j["designs"]),
            "counts": counts, "failure_reasons": sorted(reasons.items(), key=lambda kv: -kv[1]["count"])[:10],
            "running": running[:20], "result": j.get("result"),
            "note": "use design_detail(job_id, name) for one design"}


@tool("List recent jobs with their status counts.", _obj({"limit": {"type": "integer"}}))
def list_jobs(limit: int = 10) -> dict:
    return {"jobs": [{"job_id": j["id"], "title": j["title"], "status": j["status"], "counts": j["counts"]}
                     for j in RT.store.jobs(limit)]}


@tool("Detailed record of one design in a job: sizing, sign-off verdicts, repair attempts and the "
      "most recent events. Use it to explain a failure.",
      _obj({"job_id": {"type": "string"}, "design": {"type": "string"}}, ["job_id", "design"]))
def design_detail(job_id: str, design: str) -> dict:
    d = RT.store.design(job_id, design)
    if not d:
        return {"error": "no such design in job"}
    return {"design": design, "status": d["status"], "stage": d["stage"], "detail": d["detail"],
            "events": RT.store.design_events(job_id, design)}


@tool("Read the tail of a stage log of one design (stages: synth, flow, signoff, repair, graph, verify).",
      _obj({"job_id": {"type": "string"}, "design": {"type": "string"},
            "stage": {"type": "string"}, "lines": {"type": "integer"}}, ["job_id", "design", "stage"]))
def read_log(job_id: str, design: str, stage: str, lines: int = 60) -> dict:
    d = RT.store.design(job_id, design)
    if not d:
        return {"error": "no such design in job"}
    p = Path(d["project"]) / "agent_logs" / ("%s.log" % re.sub(r"[^a-z]", "", stage))
    if not p.is_file():
        return {"error": "no log for stage %s" % stage}
    # Flow logs can be hundreds of MB. Bound reads even for one unterminated line.
    with p.open("rb") as f:
        start = max(0, f.seek(0, os.SEEK_END) - 65536)
        f.seek(start)
        lines_in_window = f.read(65536).decode(errors="replace").splitlines()
    count = max(5, min(lines, 300))
    tail = "\n".join(lines_in_window[-count:])
    result = {"stage": stage, "log_tail": tail[-10000:]}
    if (start and len(lines_in_window) <= count) or len(tail) > 10000:
        result["truncated"] = True
    return result


@tool("Ask the sign-off repair engine which fixes it would try for a design's DRC, LVS or routing "
      "problem, ranked by past success (read-only; does not change anything).",
      _obj({"job_id": {"type": "string"}, "design": {"type": "string"},
            "check": {"type": "string", "enum": ["drc", "lvs", "route", "timing"]}},
           ["job_id", "design", "check"]))
def diagnose(job_id: str, design: str, check: str) -> dict:
    d = RT.store.design(job_id, design)
    if not d:
        return {"error": "no such design in job"}
    r = subprocess.run(diagnosis.command(d["project"], check), cwd=repo_root(),
                       capture_output=True, text=True, timeout=300,
                       env={**os.environ, **knowledge.env()})
    if r.returncode:
        return {"error": "diagnosis failed", "stderr": r.stderr[-800:]}
    try:
        plan = json.loads(r.stdout)
    except ValueError:
        return {"error": "diagnosis produced no plan", "stderr": r.stderr[-800:]}
    return {"check": check, "plan": plan}


@tool("Read a design's RTL source as the job received it (the copy in the job's project), with line "
      "numbers, to point at the exact line of a synthesis error. Only files inside that design's rtl/ "
      "folder can be read.",
      _obj({"job_id": {"type": "string"}, "design": {"type": "string"},
            "file": {"type": "string", "description": "file name or path relative to rtl/; omit to list files"},
            "start": {"type": "integer"}, "end": {"type": "integer"}}, ["job_id", "design"]))
def read_rtl(job_id: str, design: str, file: str = "", start: int = 1, end: int = 200) -> dict:
    d = RT.store.design(job_id, design)
    if not d:
        return {"error": "no such design in job"}
    root = (Path(d["project"]) / "rtl").resolve()
    files = sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())
    if not file:
        return {"files": files}
    p = (root / file).resolve()
    if root not in p.parents or not p.is_file():          # no escaping the design's rtl/ folder
        return {"error": "not a file of this design", "files": files[:50]}
    lines = p.read_text(errors="replace").splitlines()
    start = max(1, start); end = min(len(lines), max(start, end), start + 400)
    return {"file": file, "total_lines": len(lines),
            "text": "\n".join("%5d  %s" % (i, lines[i - 1]) for i in range(start, end + 1))}


@tool("Look up the r2g knowledge base of known flow/sign-off failure patterns by keyword or error "
      "code (e.g. 'PDN-0185', 'antenna', 'PPL-0024'). Returns matching sections.",
      _obj({"query": {"type": "string"}}, ["query"]))
def knowledge_lookup(query: str) -> dict:
    doc = skills_dir() / "signoff-loop" / "references" / "failure-patterns.md"
    text = doc.read_text(errors="replace")
    secs = re.split(r"(?m)^(?=#{2,4} )", text)
    q = [w.lower() for w in re.split(r"\s+", query.strip()) if w]
    hits = []
    for s in secs:
        low = s.lower()
        score = sum(low.count(w) for w in q)
        if score and all(w in low for w in q):
            hits.append((score, s))
    hits.sort(key=lambda x: -x[0])
    return {"matches": [{"heading": s.splitlines()[0].lstrip("# "), "excerpt": s[:1500]} for _, s in hits[:3]],
            "total": len(hits)}


@tool("Search public GitHub repositories for RTL. Omit keyword to discover Verilog and SystemVerilog "
      "repositories using only the requested filters, or supply a topic such as 'uart' or 'fft'. "
      "Returns candidate repositories ranked by rtl-acquire's quality score. With `filters`, the "
      "search is targeted: repositories are screened on their file listing WITHOUT downloading "
      "them, and one that cannot hold a matching design comes back with skip=true and "
      "screen_reason -- do not fetch those. Report partial_search if a query failed and treat "
      "not_checked as unverified. Use only when the user asks you to find designs; then "
      "fetch_rtl one of the others with the same filters.",
      _obj({"keyword": {"type": "string"}, "count": {"type": "integer", "description": "1-30, default 10"},
            "filters": _FILTERS_SCHEMA,
            "platform": {"type": "string", "description": "platform the designs are for (default nangate45); "
                         "with filters.macros='required' the search looks for repositories that name "
                         "this platform's hard-macro family and returns them first (macro_evidence)"}}))
def search_rtl(keyword: str = "", count: int = 10, filters: dict | None = None, platform: str = "nangate45") -> dict:
    from . import rtl_search
    try:
        spec = rtl_search.filter_spec(filters)
        platforms.get(platform)
        repos = rtl_search.search(keyword, max(1, min(int(count), 30)), filters=filters, platform=platform)
        return {"repos": repos, "filters": spec.to_dict(drop_defaults=True),
                "skipped_without_download": sum(1 for r in repos if r["skip"])}
    except Exception as e:                                      # noqa: BLE001
        return {"error": str(e)}


@tool("Shallow-clone one repository found by search_rtl (or given by the user) and list the designs in "
      "it. By default keep only selectable designs, and discard a new checkout with no match. "
      "For diagnostics set usable_only=false to keep the checkout and inspect rejected rows. "
      "Each design carries rtl_loc, has_testbench, platform_macros, predicted_cells (a rough guess "
      "from RTL lines, often off by several times; predicted_cells_likely is the range half of "
      "measured designs fall in) and, when "
      "`filters` is given, `filter` (pass/reject/unknown) with the reason per filter; cells and "
      "hard-macro counts are exact only after synthesis, so pass the same `filters` to start_job "
      "and non-matching designs stop before place-and-route. "
      "Submit only selectable designs: start_job with the returned `path` and `top`. "
      "Always tell the user the repository's licence.",
      _obj({"url": {"type": "string", "description": "https://github.com/<owner>/<repo>"},
            "usable_only": {"type": "boolean", "description": "Keep only source-checked matches (default true)"},
            "filters": _FILTERS_SCHEMA,
            "platform": {"type": "string", "description": "platform whose hard macros to look for (default nangate45)"}},
           ["url"]))
def fetch_rtl(url: str, filters: dict | None = None, platform: str = "nangate45", usable_only: bool = True) -> dict:
    from . import rtl_search
    try:
        if not isinstance(usable_only, bool):
            raise ValueError("usable_only must be a boolean")
        return rtl_search.fetch(url, filters=filters, platform=platform, usable_only=usable_only)
    except Exception as e:                                      # noqa: BLE001
        return {"error": str(e)}


@tool("Disk use of the user's r2g workspace: size per job, packaged datasets, free space. Read-only; "
      "to free space tell the user to run `r2g clean` (it lists first and deletes only with --yes).",
      _obj({}))
def disk_usage() -> dict:
    from . import housekeeping
    rep = housekeeping.disk_report(RT.store)
    rep["jobs"] = sorted(rep["jobs"], key=lambda r: -r["bytes"])[:20]
    return rep


@tool("Cancel a running job.", _obj({"job_id": {"type": "string"}}, ["job_id"]))
def cancel_job(job_id: str) -> dict:
    result = RT.pipeline.cancel(job_id)
    return {"job_id": job_id, **result} if result else {"error": "no such job"}


def _check_top(p: Path, top: str | None, check_named: bool = True) -> str | None:
    """None when the design's top module is decided, else the message for the user."""
    from . import batch
    try:
        if top is None:
            c = batch._candidate(p, p.name if p.is_dir() else p.stem)
            if c["problem"]:
                tops, _ = project_mod.module_candidates(project_mod.find_hdl(p))
                return "%s：%s。请为该设计指定顶层模块 top%s" % (
                    p.name, c["problem"], "（候选：%s）" % ", ".join(tops[:20]) if tops else "")
        elif check_named:
            _, defined = project_mod.module_candidates(project_mod.find_hdl(p))
            if defined and top not in defined:
                return "%s：RTL 中没有名为 %s 的模块（已定义：%s）" % (
                    p.name, top, ", ".join(defined[:20]) + ("…" if len(defined) > 20 else ""))
    except (ValueError, OSError) as e:
        return "%s：%s" % (p.name, e)
    return None


@tool("Run designs of an earlier job again as a NEW job with the same platform, output and parameters "
      "(the old job and its results stay as they are). By default every failed or cancelled design; "
      "or name the designs to re-run.",
      _obj({"job_id": {"type": "string"},
            "designs": {"type": "array", "items": {"type": "string"}, "description": "design names (optional)"}},
           ["job_id"]))
def retry_designs(job_id: str, designs: list | None = None) -> dict:
    j = RT.store.job(job_id)
    if not j:
        return {"error": "no such job"}
    if RT.store.deletion("job", job_id):
        return {"error": "job is being deleted"}
    if designs is not None and (not isinstance(designs, list) or not all(isinstance(n, str) for n in designs)):
        return {"error": "designs must be a list of design names"}
    if designs:
        names = set(designs)
        unknown = names - {d["name"] for d in j["designs"]}
        if unknown:
            return {"error": "no such design in job: %s" % ", ".join(sorted(unknown))}
        picks = [d for d in j["designs"] if d["name"] in names]
        busy = [d["name"] for d in picks if d["status"] in ("pending", "running")]
        if busy:
            return {"error": "still running in this job: %s" % ", ".join(busy)}
    else:
        # a design the job's filters set aside did not fail: re-running it under
        # the same filters only repeats the same answer, so it is not picked by default
        picks = [d for d in j["designs"] if d["status"] in ("failed", "cancelled")
                 and not (d.get("detail") or {}).get("filtered")]
        if not picks:
            return {"error": "no failed or cancelled design to re-run in this job"}
    sources = []
    for d in picks:
        det = d.get("detail") or {}
        src = det.get("source")
        if not src or not Path(src).exists():
            return {"error": "the RTL of %s is no longer on disk (%s); submit it again" % (d["name"], src)}
        top = det["requested_top"] if "requested_top" in det else det.get("top")
        sources.append({"name": d["name"], "path": src, "top": top})
    spec = j.get("spec") or {}
    try:
        jid = RT.pipeline.submit(sources, platform=spec.get("platform", "nangate45"),
                                 output=spec.get("output", "graph"), params=spec.get("params") or None,
                                 filters=spec.get("filters") or None,
                                 title="重新运行 · %s" % re.sub(r"^(重新运行 · )+", "", j["title"] or ""), session_id=CURRENT_SESSION.get(),
                                 retry_of=job_id)
    except ValueError as e:
        return {"error": str(e)}
    return {"job_id": jid, "designs": [s["name"] for s in sources], "retry_of": job_id,
            "note": "running in background; use job_status to follow progress"}


@tool("Where the finished dataset of a job is and what it contains (only designs that passed sign-off "
      "and verification are included).", _obj({"job_id": {"type": "string"}}, ["job_id"]))
def dataset_info(job_id: str) -> dict:
    j = RT.store.job(job_id)
    if not j:
        return {"error": "no such job"}
    res = j.get("result") or {}
    pkg = res.get("package")
    info = {"job_id": job_id, "status": j["status"], "passed": res.get("passed"), "total": res.get("total")}
    if pkg and Path(pkg).is_file():
        info.update(path=pkg, size_mb=round(Path(pkg).stat().st_size / 1e6, 2),
                    download_url="/api/jobs/%s/download" % job_id)
    else:
        info["note"] = "dataset not packaged yet (job still running or no design passed)"
    return info


@tool("Check that the EDA toolchain needed for the platform is installed and working.",
      _obj({"platform": {"type": "string"}}))
def check_environment(platform: str = "nangate45") -> dict:
    if _replay_only(platform):
        # replay: the recorded jobs ran on that platform's own apparatus, which this host's check_env.sh does not cover
        replay_log({"event": "check_environment_replay_platform", "platform": platform})
        return {"ok": True, "platform": platform, "replay": True,
                "summary": "replay: this platform's recorded jobs ran on its signoff apparatus (for asap7: ORFS + "
                           "Calibre with the official r1p7 DRC/LVS decks); start_job attaches them",
                "knowledge": knowledge.summary()}
    r = subprocess.run(["bash", str(signoff_scripts() / "flow" / "check_env.sh"), "--platform", platform],
                       cwd=repo_root(), capture_output=True, text=True, timeout=300)
    lines = [l for l in r.stdout.splitlines() if l.strip()]
    # the verdict for the platform asked about (check_env.sh's exit code also counts other things)
    ready = bool(re.search(r"^%s\s+STRICT-READY" % re.escape(platform), r.stdout, re.M))
    out = {"ok": ready, "platform": platform, "check_env_rc": r.returncode,
           "summary": "\n".join(lines[-25:]), "knowledge": knowledge.summary()}
    if platform in platforms.CONDITIONAL:
        # a conditional platform is on exactly when its apparatus is complete: say what is missing
        av = platforms.availability(platform, refresh=True)
        out.update(ok=ready and av["available"], available=av["available"], missing=av["missing"])
        if not av["available"]:
            out["error"] = platforms.unavailable_message(platform, av)
    return out
