"""Diagnosis sub-agents: explain many failed designs without filling the main conversation (2026-12-04).

When a batch fails, explaining it in the main chat means one design_detail + read_log (+ diagnose) per design,
each result up to 12 k characters, all re-sent on every later call of the turn. A sub-agent instead diagnoses ONE
design in its own short conversation, with the read-only tools only, and returns a compact verdict; the main
conversation receives the verdicts, grouped by cause.

A verdict is a claim, so it is checked before it is returned: `evidence` must be text that appears verbatim in a
tool result the sub-agent actually received (or the verdict is marked `grounded: false`), and `stage` must be a
stage the design's record names. Sub-agents cannot change anything: they have no tool that writes, submits or
deletes. Every model call they make is reported to the caller (`usage`) so the session's cost ledger stays complete.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor

from . import context

READ_ONLY = ("design_detail", "read_log", "diagnose", "knowledge_lookup", "read_rtl")
MAX_STEPS = 5
MAX_RESULT_CHARS = 6000
WORKERS = 4

SYSTEM = """You diagnose ONE failed design of an r2g RTL-to-GDS job, using read-only tools.
Use the preloaded failure record and log first. Request additional evidence only when needed.
Quote this design's record or failed-stage log, never a general recipe. Do not guess.
Answer with ONE JSON object and nothing else:
{"stage": "<failed stage>", "error_code": "<tool error code such as PDN-0185, or empty>",
 "cause": "<one sentence: what went wrong>", "evidence": "<a short line copied VERBATIM from a tool result>",
 "class": "<frontend_rtl | backend_flow | signoff_drc | signoff_lvs | dataset_check | tool_or_environment | unknown>",
 "next_step": "<one sentence: what would fix it, or that it needs a person>", "confidence": "high|medium|low"}"""


def from_record(row: dict) -> dict | None:
    """Report an observed terminal check, never infer a physical root cause from it."""
    det = row.get("detail") or {}
    stage = det.get("failed_stage")
    reason = det.get("reason")
    if (row.get("status") != "failed" or det.get("filtered") or not isinstance(reason, str)
            or not reason or stage != row.get("stage")):
        return None
    if reason == "内部错误：database is locked" and stage:
        kind = "tool_or_environment"
        step = "Check concurrent database writers and retry after the lock clears."
    elif stage == "verify":
        report = det.get("verify") or {}
        if not isinstance(report, dict):
            return None
        passed, total, checks = (report.get(k) for k in ("passed", "total", "failed_checks"))
        if (type(passed) is not int or type(total) is not int or not 0 <= passed < total
                or not isinstance(checks, list) or not checks or not isinstance(checks[0], str)
                or not checks[0].strip() or not reason.startswith(
                    f"数据集校验未通过：{passed}/{total}，未通过项：{checks[0]}")):
            return None
        kind = "dataset_check"
        step = "Inspect the failed verifier checks and their input reports."
    elif stage == "repair":
        signoff = det.get("signoff") or {}
        if not isinstance(signoff, dict) or signoff.get("dual_clean") is not False:
            return None
        drc, lvs = signoff.get("drc"), signoff.get("lvs")
        if ((drc, lvs) == ("stuck", "clean") and reason == "修复后仍未双清：DRC stuck，LVS clean"
                and signoff.get("drc_violations") is None and signoff.get("lvs_mismatches") == 0):
            # An explicit stop in the latest DRC attempt explains why the loop
            # stopped. It says nothing about the physical violation count.
            history = det.get("repair")
            if not isinstance(history, list):
                return None
            last = next((r for r in reversed(history) if isinstance(r, dict) and r.get("check") == "drc"), {})
            if last.get("verdict") != "stop_stuck":
                return None
            return dict(design=row["name"], stage=stage, source="record", cause=reason,
                        evidence=reason, grounded=True, model_calls=0, error_code="stop_stuck",
                        next_step="DRC count unknown. Check the signoff log for the reason before changing the layout.",
                        **{"class": "tool_or_environment"})
        if (drc, lvs) not in (("fail", "clean"), ("clean", "fail")):
            return None
        key = "drc_violations" if drc == "fail" else "lvs_mismatches"
        count = signoff.get(key)
        if (type(count) is not int or count <= 0 or reason != f"修复后仍未双清：DRC {drc}，LVS {lvs}"
                or signoff.get("lvs_mismatches" if drc == "fail" else "drc_violations") != 0):
            return None
        kind = "signoff_drc" if drc == "fail" else "signoff_lvs"
        step = "Inspect the final violation report and last repair attempt."
    else:
        return None
    return dict(design=row["name"], stage=stage, source="record", cause=reason[:240],
                evidence=reason[:240], grounded=True, model_calls=0, next_step=step,
                **{"class": kind})


def from_log(row, tail):
    """Recognise a single, explicit tool error corroborated by the terminal record."""
    det = row.get("detail") or {}
    stage = det.get("failed_stage")
    reason = det.get("reason") or ""
    if row.get("status") != "failed" or det.get("filtered") or not tail:
        return None
    if stage == row.get("stage") == "repair":
        # Two missing reports alone are ambiguous. Require explicit, matching
        # import failures in BOTH extractors in the same bounded log window.
        so = det.get("signoff")
        if (not isinstance(so, dict) or so.get("dual_clean") is not False
                or any(so.get(k) != "missing" for k in ("drc", "lvs"))
                or any(so.get(k) is not None for k in ("lvs_mismatches", "drc_violations"))
                or reason != "修复后仍未双清：DRC missing，LVS missing"):
            return None
        traces = re.findall(
            r'^Traceback \(most recent call last\):\n  File "[^"\n]*/extract_(drc|lvs)\.py", line \d+, in <module>\n'
            r"    import report_io\nModuleNotFoundError: No module named 'report_io'$", tail, re.M)
        if set(traces) != {"drc", "lvs"} or len(traces) != tail.count("Traceback (most recent call last):"):
            return None
        return dict(design=row["name"], stage=stage, source="log", grounded=True, model_calls=0,
                    cause="DRC and LVS report extractors both failed to import report_io. Signoff is unknown.",
                    evidence="ModuleNotFoundError: No module named 'report_io'", error_code="ModuleNotFoundError",
                    next_step="Check the bundled helper and re-extract both reports against the original layout.",
                    **{"class": "tool_or_environment"})
    # Pipeline._image_dataset executes verification in graph.log and records
    # failed_stage=verify. Require both the image verifier and matching checks.
    if row.get("stage") == "graph" and stage == "verify":
        failures = re.findall(r"^\s*\[FAIL\]\s+(\S+)", tail, re.M)
        if (not failures or "ERROR: image verifier failed" not in tail
                or reason != "图像数据集未通过（status=invalid），未通过项：" + "；".join(failures)):
            return None
        return dict(design=row["name"], stage=stage, source="log", cause=reason[:240],
                    grounded=True, evidence="[FAIL] " + failures[0], model_calls=0,
                    next_step="Review the failed image consistency checks against the net and pin reports.",
                    **{"class": "dataset_check"})
    if stage not in ("flow", "synth") or row.get("stage") != stage:
        return None
    errors = [line.strip() for line in tail.splitlines()
              if re.search(r"\[ERROR [A-Z]+-\d+\]|\bERROR:", line) and not line.startswith("ERROR: Stage '")]
    if len(errors) != 1:
        return None
    line = errors[0]
    code = ""
    if stage == "flow":
        match = re.fullmatch(r"\[ERROR (PPL-0024)\] Number of IO pins \((\d+)\) exceeds maximum number "
                             r"of available positions \((\d+)\)\..*", line)
        if not match or not reason.startswith("布局布线失败") or int(match[2]) <= int(match[3]):
            return None
        code = match[1]
        step = "Check pin placement constraints and available boundary tracks."
    else:
        msg = line.partition("ERROR:")[2].strip()
        if (not reason.startswith("综合失败") or not msg.startswith(
                ("Can not open file ", "Can't open include file ", "syntax error, unexpected "))
                or msg[:30] not in reason):
            return None
        step = "Check the reported source location and required input files."
    return dict(design=row["name"], stage=stage, source="log", cause=line[:220], error_code=code,
                evidence=line[:220], grounded=True, model_calls=0, next_step=step,
                **{"class": "frontend_rtl" if stage == "synth" else "backend_flow"})


def diverse_order(designs, rows):
    """Round robin across signatures; only the queue order is shared."""
    groups = {}
    for name in designs:
        row = rows[name]
        reason = (row.get("detail") or {}).get("reason") or ""
        key = (signature(row), tuple(re.findall(r"\b[A-Z]{2,}-\d+\b", reason)))
        groups.setdefault(key, deque()).append(name)
    order = []
    while len(order) < len(designs):
        order.extend(q.popleft() for q in groups.values() if q)
    return order


class Observations:
    """Read the exact same record/log once per design per batch, including model retries."""
    def __init__(self, tools):
        self.tools = tools
        self.REGISTRY = tools.REGISTRY
        self.reads = {}

    def call(self, name, args):
        if name not in ("design_detail", "read_log"):
            return self.tools.call(name, args)
        key = (name, json.dumps(args, sort_keys=True, ensure_ascii=False))
        if key not in self.reads:
            self.reads[key] = self.tools.call(name, args)
        return self.reads[key]

    def _inputs(self, job_id, design):
        detail = self.call("design_detail", {"job_id": job_id, "design": design})
        stage = (detail.get("detail") or {}).get("failed_stage") or detail.get("stage") or ""
        image = (stage == "verify" and detail.get("stage") == "graph"
                 and str((detail.get("detail") or {}).get("reason", "")).startswith("图像数据集未通过"))
        log = self.call("read_log", {"job_id": job_id, "design": design,
                                     "stage": "graph" if image else str(stage), "lines": 80}) if stage else {}
        return detail, stage, log

    def preload(self, job_id, design):
        detail, stage, log = self._inputs(job_id, design)
        return _clip(detail), stage, (log.get("log_tail") or "")[-MAX_RESULT_CHARS:]

    def cache_key(self, job_id, design):
        data = json.dumps(self._inputs(job_id, design), ensure_ascii=False, sort_keys=True, default=str)
        return (job_id, design, hashlib.sha256(data.encode()).hexdigest())


def _clip(obj) -> str:
    return context.tool_body(obj, MAX_RESULT_CHARS)


def _parse(text: str) -> dict | None:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return None
    try:
        v = json.loads(m.group(0))
        return v if isinstance(v, dict) else None
    except ValueError:
        return None


def _texts(body: str) -> str:
    """The plain text inside a tool-result body (JSON strings decoded; a clipped body read as raw text)."""
    try:
        obj = json.loads(body)
    except ValueError:
        return body.encode().decode("unicode_escape", "ignore") if "\\n" in body else body
    out = []
    def walk(x):
        if isinstance(x, str):
            out.append(x)
        elif isinstance(x, dict):
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
        else:
            out.append(str(x))
    walk(obj)
    return "\n".join(out)


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def lighter(adapter):
    """The same model for sub-agents, with the provider's deep-thinking switched off when R2G_DIAG_THINKING=0.
    A sub-agent answers a narrow question from pre-loaded context; whether thinking pays for itself there is
    measured, not assumed (experiments/diagnosis_subagents_20261204)."""
    import copy, dataclasses, os
    mc = getattr(adapter, "mc", None)
    if os.environ.get("R2G_DIAG_THINKING", "1") != "0" or mc is None or not getattr(mc, "thinking", False):
        return adapter
    sub = copy.copy(adapter)
    sub.mc = dataclasses.replace(mc, thinking=False)
    return sub


def _investigate(adapter, tools_mod, job_id, design, max_steps, should_stop, grant=None):
    """Yield between model invocations. Each design retains its private context."""
    specs = [t["spec"] for n, t in tools_mod.REGISTRY.items() if n in READ_ONLY]
    # Pre-load what every diagnosis starts with -- the design's record and the tail of the stage it failed in -- so
    # the sub-agent spends its calls on the cause, not on fetching (measured 2026-12-04: without this, 5 of 12
    # sub-agents used all their steps fetching and returned no verdict).
    if not isinstance(tools_mod, Observations):
        tools_mod = Observations(tools_mod)
    record, stage, tail = tools_mod.preload(job_id, design)
    seen = [_texts(record)]
    used_extra = False
    if tail:
        seen.append(tail)
    intro = ("Job %s, design %s failed. Its record:\n%s\n\nTail of its %s log:\n%s\n\nDiagnose it; call a tool only "
             "if this is not enough." % (job_id, design, record, stage or "(none)", tail or "(no log)"))
    messages = [{"role": "user", "content": intro}]
    usage, calls, t0 = [], 0, time.monotonic()
    verdict, error = None, None
    for step in range(max_steps):
        if step:
            yield dict(design=design, model_calls=calls, usage=usage, grounded=False,
                       deferred=True, error="model_call_budget")
        if should_stop and should_stop():
            error = "cancelled"
            break
        last = step == max_steps - 1
        answer_only = last or (grant is not None and grant["last_chance"])
        if answer_only:
            messages.append({"role": "user", "content": "No more tool calls. Answer now with the JSON object; "
                                                        "use confidence low if unsure."})
        text, tcalls, err = "", [], None
        # One ledger entry per invocation, including interrupted streams or missing usage.
        counter = {"usage_reported": False}
        done = False
        try:
            for ev in adapter.stream(messages, [] if answer_only else specs, SYSTEM):
                if should_stop and should_stop():
                    err = "cancelled"
                    break
                if ev["type"] == "text":
                    text += ev["delta"]
                elif ev["type"] == "tool_call":
                    if not (isinstance(ev.get("name"), str) and ev["name"]
                            and isinstance(ev.get("id"), str) and ev["id"]
                            and isinstance(ev.get("arguments"), dict)):
                        err = "malformed tool call"
                        continue
                    tcalls.append(ev)
                elif ev["type"] == "usage":
                    counter.update(usage_reported=True)
                    counter.update({k: v for k, v in ev.items() if k != "type"})
                elif ev["type"] == "done":
                    done = True
                elif ev["type"] == "error":
                    err = ev["message"]
        except Exception as exc:
            # Keep peer verdicts without echoing a provider response or credentials.
            err = "model stream failed (%s)" % type(exc).__name__
        counter["stream_complete"] = bool(done and not err and counter.get("stream_complete", True))
        usage.append(counter)
        calls += 1
        if err or not counter["stream_complete"]:
            error = err or "incomplete model stream"
            break
        if tcalls and answer_only and not last:
            # Every remaining slot already belongs to a different design. There
            # will be no follow-up to consume these potentially expensive reads.
            error = "model_call_budget"
            break
        messages.append({"role": "assistant", "content": text,
                         "tool_calls": [{"id": c["id"], "name": c["name"], "arguments": c["arguments"]} for c in tcalls]})
        if not tcalls or last:
            verdict = _parse(text)
            if verdict is not None and not (verdict.get("stage") and verdict.get("cause")):
                verdict = None
            if verdict is None and step < max_steps - 2:
                messages.append({"role": "user", "content": "Answer with the JSON object only."})
                continue
            break
        for c in tcalls:
            if should_stop and should_stop():
                break
            args = dict(c["arguments"] or {}) if isinstance(c["arguments"], dict) else {}
            if c["name"] not in READ_ONLY:
                res = {"error": "not available to a diagnosis sub-agent"}
            else:
                args.update(job_id=job_id, design=design) if c["name"] != "knowledge_lookup" else None
                if c["name"] not in ("design_detail", "read_log") or (
                        c["name"] == "read_log" and (args.get("stage") != stage or args.get("lines", 60) not in (60, 80))):
                    used_extra = True
                res = tools_mod.call(c["name"], args)
            body = _clip(res)
            if body == record or (c["name"] == "read_log" and tail and res.get("log_tail")
                                  and res["log_tail"] in tail):
                body = '{"note":"Already present in your initial record or log. Cite it directly."}'
            elif "error" not in res and (c["name"] == "design_detail" or
                                       (c["name"] == "read_log" and args.get("stage") == stage)):
                seen.append(_texts(body))
            messages.append({"role": "tool", "tool_call_id": c["id"], "name": c["name"], "content": body})
    out = {"design": design, "model_calls": calls, "seconds": round(time.monotonic() - t0, 1), "usage": usage}
    if verdict is None:
        out.update(cause=None, grounded=False, error=error or "no verdict within %d steps" % max_steps)
        return out
    ev = _norm(str(verdict.get("evidence", "")))
    out.update({k: str(verdict.get(k) or "") for k in ("stage", "error_code", "cause", "evidence", "class", "next_step", "confidence")})
    code = out["error_code"].strip()
    out["grounded"] = bool(stage and stage == out["stage"] and len(ev) >= 8
                           and any(ev in _norm(text) and (not code or code in text) for text in seen))
    if (out["grounded"] and not used_extra and out["confidence"] in ("high", "medium")
            and all(u["stream_complete"] for u in usage)):
        out["_reusable"] = True
    return out


def _advance(conversation):
    try:
        return next(conversation)
    except StopIteration as finished:
        return finished.value


def diagnose_one(adapter, tools_mod, job_id: str, design: str, max_steps: int = MAX_STEPS,
                 should_stop=None) -> dict:
    conversation = _investigate(adapter, tools_mod, job_id, design, max_steps, should_stop)
    result = _advance(conversation)
    while result.get("deferred"):
        result = _advance(conversation)
    return result


def diagnose_many(adapter, tools_mod, job_id: str, designs: list[str], workers: int = WORKERS,
                  should_stop=None, max_model_calls=None) -> list[dict]:
    """Spend a shared budget one call at a time, without racing worker threads for the last slot."""
    names = list(dict.fromkeys(designs))
    if not names:
        return []
    workers = min(WORKERS, max(1, workers), len(names))
    if workers == 1 and max_model_calls is None:
        out = []
        for d in names:
            if should_stop and should_stop():
                break
            out.append(diagnose_one(adapter, tools_mod, job_id, d, should_stop=should_stop))
        return out
    remaining = MAX_STEPS * len(names) if max_model_calls is None else max_model_calls
    # Update the grant between waves, while no workers are executing.
    grant = {"last_chance": False}
    queue = deque((d, _investigate(adapter, tools_mod, job_id, d, MAX_STEPS, should_stop, grant)) for d in names)
    results = {}
    with ThreadPoolExecutor(workers) as pool:
        while queue and remaining > 0 and not (should_stop and should_stop()):
            grant["last_chance"] = remaining <= len(queue)
            wave = [queue.popleft() for _ in range(min(workers, len(queue), remaining))]
            for (d, chat), v in zip(wave, pool.map(_advance, [item[1] for item in wave])):
                results[d] = v
                remaining -= 1
                if v.get("deferred"):
                    queue.append((d, chat))
    for d, chat in queue:
        chat.close()
        if d in results and should_stop and should_stop():
            results[d]["error"] = "cancelled"
    return [results[d] for d in names if d in results]


_NUM = re.compile(r"\d+")


def signature(detail: dict) -> str:
    """Recorded failure signature of a design: failed stage + its reason with file names and numbers taken out
    (the same normalisation job_status uses to summarise a big batch)."""
    det = detail.get("detail") or {}
    msg = re.sub(r"^[^：:]*(失败|failed)[：:]", "", det.get("reason") or "")
    msg = re.sub(r"[^\s：:]+\.s?vh?[^：:]*[：:]", "", msg)
    return "%s|%s" % (det.get("failed_stage") or detail.get("stage") or "?", _NUM.sub("N", msg)[:80])


def _applies(verdict: dict, design_text: str) -> bool:
    """An error code alone can cover several different failures."""
    ev = _norm(str(verdict.get("evidence") or ""))
    code = str(verdict.get("error_code") or "").strip()
    # A signature or the bare "[ERROR XYZ-1234]" prefix cannot justify propagation.
    detail = re.sub(r"^\[?(?:ERROR|FATAL|WARN(?:ING)?)\b", "", ev, flags=re.I)
    if code:
        detail = detail.replace(code, "")
    return bool(verdict.get("_reusable") and verdict.get("grounded") and verdict.get("confidence") == "high"
                and len(re.findall(r"\w", detail)) >= 8 and ev in _norm(design_text)
                and (not code or code in design_text))


def diagnose_grouped(adapter, tools_mod, job_id: str, designs: list[str], workers: int = WORKERS,
                     should_stop=None, max_model_calls=None) -> list[dict]:
    """One sub-agent per group of designs with the same recorded failure signature; its verdict is carried over
    to the other members whose own record or log shows the same error, and every member it does not fit gets its
    own sub-agent. Accuracy does not rest on the grouping: a carried-over verdict is checked against that design."""
    texts, groups = {}, {}
    for d in designs:
        if should_stop and should_stop():
            break
        det = tools_mod.call("design_detail", {"job_id": job_id, "design": d})
        stage = (det.get("detail") or {}).get("failed_stage") or det.get("stage") or ""
        log = tools_mod.call("read_log", {"job_id": job_id, "design": d, "stage": str(stage), "lines": 80}) if stage else {}
        texts[d] = _texts(_clip(det)) + "\n" + (log.get("log_tail") or "")
        groups.setdefault(signature(det), []).append(d)
    reps = [m[0] for m in groups.values()]
    first = {v["design"]: v for v in diagnose_many(
        adapter, tools_mod, job_id, reps, workers, should_stop, max_model_calls)}
    out, retry = [], []
    for sig, members in groups.items():
        rv = first.get(members[0])
        if rv is None:
            continue
        out.append(dict(rv, group_size=len(members)))
        for m in members[1:]:
            if rv.get("cause") and _applies(rv, texts[m]):
                out.append({**{k: rv.get(k) for k in ("stage", "error_code", "cause", "evidence", "class", "next_step",
                                                       "confidence")}, "design": m, "carried_from": rv["design"],
                            "grounded": bool(rv.get("grounded")), "model_calls": 0, "seconds": 0.0, "usage": []})
            else:
                retry.append(m)
    if max_model_calls is not None:
        max_model_calls -= sum(v["model_calls"] for v in first.values())
    out += diagnose_many(adapter, tools_mod, job_id, retry, workers, should_stop, max_model_calls)
    order = {d: i for i, d in enumerate(designs)}
    return sorted(out, key=lambda v: order.get(v["design"], 1e9))


def group(verdicts: list[dict]) -> list[dict]:
    """Group verdicts by (class, stage, error code): what the main conversation is shown first."""
    groups: dict[tuple, dict] = {}
    for v in verdicts:
        # Separate different verifier items and keep uncertain claims out of confirmed groups.
        item = v.get("cause", "").partition("未通过项：")[-1].split("；")[0] if (
            v.get("source") == "record" and v.get("stage") == "verify") else ""
        key = (v.get("class") or "unknown", v.get("stage") or "?", v.get("error_code") or "",
               item, v.get("grounded", False))
        g = groups.setdefault(key, {"grounded": key[4], "class": key[0], "stage": key[1], "error_code": key[2], "count": 0,
                                    "designs": [], "example_cause": v.get("cause"), "example_evidence": v.get("evidence"),
                                    "next_step": v.get("next_step")})
        g["count"] += 1
        g["designs"].append(v["design"])
    return sorted(groups.values(), key=lambda g: -g["count"])
