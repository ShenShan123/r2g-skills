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

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor

READ_ONLY = ("design_detail", "read_log", "diagnose", "knowledge_lookup", "read_rtl")
MAX_STEPS = 5
MAX_RESULT_CHARS = 6000
WORKERS = 4

SYSTEM = """You diagnose ONE failed design of an r2g RTL-to-GDS job, using read-only tools.
Find the root cause from the design's record and logs; do not guess. Start with design_detail, then read the log
of the stage that failed. Stop as soon as you can name the cause.
Answer with ONE JSON object and nothing else:
{"stage": "<failed stage>", "error_code": "<tool error code such as PDN-0185, or empty>",
 "cause": "<one sentence: what went wrong>", "evidence": "<a short line copied VERBATIM from a tool result>",
 "class": "<frontend_rtl | backend_flow | signoff_drc | signoff_lvs | dataset_check | tool_or_environment | unknown>",
 "next_step": "<one sentence: what would fix it, or that it needs a person>", "confidence": "high|medium|low"}"""


def _clip(obj) -> str:
    s = json.dumps(obj, ensure_ascii=False, default=str)
    return s if len(s) <= MAX_RESULT_CHARS else s[:MAX_RESULT_CHARS] + "...(truncated)"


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


def diagnose_one(adapter, tools_mod, job_id: str, design: str, max_steps: int = MAX_STEPS) -> dict:
    """One sub-agent: its own conversation, read-only tools, a checked verdict. Never raises."""
    specs = [t["spec"] for n, t in tools_mod.REGISTRY.items() if n in READ_ONLY]
    # Pre-load what every diagnosis starts with -- the design's record and the tail of the stage it failed in -- so
    # the sub-agent spends its calls on the cause, not on fetching (measured 2026-12-04: without this, 5 of 12
    # sub-agents used all their steps fetching and returned no verdict).
    seen = []
    detail = tools_mod.call("design_detail", {"job_id": job_id, "design": design})
    seen.append(_clip(detail))
    stage = (detail.get("detail") or {}).get("failed_stage") or detail.get("stage") or ""
    log = tools_mod.call("read_log", {"job_id": job_id, "design": design, "stage": str(stage), "lines": 80}) if stage else {}
    if log and "error" not in log:
        seen.append(_clip(log))
    else:
        log = {}
    intro = ("Job %s, design %s failed. Its record:\n%s\n\nTail of its %s log:\n%s\n\nDiagnose it; call a tool only "
             "if this is not enough." % (job_id, design, seen[0], stage or "(none)", log.get("log_tail", "(no log)")))
    messages = [{"role": "user", "content": intro}]
    usage, calls, t0 = [], 0, time.monotonic()
    verdict, error = None, None
    for step in range(max_steps):
        last = step == max_steps - 1
        if last:
            messages.append({"role": "user", "content": "No more tool calls. Answer now with the JSON object; "
                                                        "use confidence low if unsure."})
        text, tcalls, err = "", [], None
        for ev in adapter.stream(messages, [] if last else specs, SYSTEM):
            if ev["type"] == "text":
                text += ev["delta"]
            elif ev["type"] == "tool_call":
                tcalls.append(ev)
            elif ev["type"] == "usage":
                usage.append({k: v for k, v in ev.items() if k != "type"})
            elif ev["type"] == "error":
                err = ev["message"]
        calls += 1
        if err:
            error = err
            break
        messages.append({"role": "assistant", "content": text,
                         "tool_calls": [{"id": c["id"], "name": c["name"], "arguments": c["arguments"]} for c in tcalls]})
        if not tcalls or last:
            verdict = _parse(text)
            if verdict is None and step < max_steps - 2:
                messages.append({"role": "user", "content": "Answer with the JSON object only."})
                continue
            break
        for c in tcalls:
            args = dict(c["arguments"] or {}) if isinstance(c["arguments"], dict) else {}
            if c["name"] not in READ_ONLY:
                res = {"error": "not available to a diagnosis sub-agent"}
            else:
                args.update(job_id=job_id, design=design) if c["name"] != "knowledge_lookup" else None
                res = tools_mod.call(c["name"], args)
            body = _clip(res)
            seen.append(body)
            messages.append({"role": "tool", "tool_call_id": c["id"], "name": c["name"], "content": body})
    out = {"design": design, "model_calls": calls, "seconds": round(time.monotonic() - t0, 1), "usage": usage}
    if verdict is None:
        out.update(cause=None, grounded=False, error=error or "no verdict within %d steps" % max_steps)
        return out
    ev = _norm(str(verdict.get("evidence", "")))
    corpus = _norm(" ".join(_texts(b) for b in seen))
    out.update({k: verdict.get(k) for k in ("stage", "error_code", "cause", "evidence", "class", "next_step", "confidence")})
    out["grounded"] = bool(ev) and len(ev) >= 8 and ev in corpus
    return out


def diagnose_many(adapter, tools_mod, job_id: str, designs: list[str], workers: int = WORKERS,
                  should_stop=None) -> list[dict]:
    """Diagnose designs in parallel, one sub-agent each; stops starting new ones once should_stop() is true."""
    out = []
    with ThreadPoolExecutor(max(1, workers)) as ex:
        futs = []
        for d in designs:
            if should_stop is not None and should_stop():
                break
            futs.append(ex.submit(diagnose_one, adapter, tools_mod, job_id, d))
        for f in futs:
            out.append(f.result())
    return out


_NUM = re.compile(r"\d+")


def signature(detail: dict) -> str:
    """Recorded failure signature of a design: failed stage + its reason with file names and numbers taken out
    (the same normalisation job_status uses to summarise a big batch)."""
    det = detail.get("detail") or {}
    msg = re.sub(r"^[^：:]*(失败|failed)[：:]", "", det.get("reason") or "")
    msg = re.sub(r"[^\s：:]+\.s?vh?[^：:]*[：:]", "", msg)
    return "%s|%s" % (det.get("failed_stage") or detail.get("stage") or "?", _NUM.sub("N", msg)[:80])


def _applies(verdict: dict, design_text: str) -> bool:
    """A group verdict carries over to another member only if that member's own record/log shows the same error:
    its error code, or a distinctive part of its evidence line."""
    code = str(verdict.get("error_code") or "").strip()
    if code and len(code) >= 4 and code.lower() not in ("none", "n/a", "unknown") and code in design_text:
        return True
    ev = _norm(str(verdict.get("evidence") or ""))
    ev = _NUM.sub("", ev)[:60].strip()
    return len(ev) >= 15 and ev in _NUM.sub("", _norm(design_text))


def diagnose_grouped(adapter, tools_mod, job_id: str, designs: list[str], workers: int = WORKERS,
                     should_stop=None) -> list[dict]:
    """One sub-agent per group of designs with the same recorded failure signature; its verdict is carried over
    to the other members whose own record or log shows the same error, and every member it does not fit gets its
    own sub-agent. Accuracy does not rest on the grouping: a carried-over verdict is checked against that design."""
    texts, groups = {}, {}
    for d in designs:
        det = tools_mod.call("design_detail", {"job_id": job_id, "design": d})
        stage = (det.get("detail") or {}).get("failed_stage") or det.get("stage") or ""
        log = tools_mod.call("read_log", {"job_id": job_id, "design": d, "stage": str(stage), "lines": 80}) if stage else {}
        texts[d] = _texts(_clip(det)) + "\n" + (log.get("log_tail") or "")
        groups.setdefault(signature(det), []).append(d)
    reps = [m[0] for m in groups.values()]
    first = {v["design"]: v for v in diagnose_many(adapter, tools_mod, job_id, reps, workers, should_stop)}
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
    out += diagnose_many(adapter, tools_mod, job_id, retry, workers, should_stop)
    order = {d: i for i, d in enumerate(designs)}
    return sorted(out, key=lambda v: order.get(v["design"], 1e9))


def group(verdicts: list[dict]) -> list[dict]:
    """Group verdicts by (class, stage, error code): what the main conversation is shown first."""
    groups: dict[tuple, dict] = {}
    for v in verdicts:
        key = (v.get("class") or "unknown", v.get("stage") or "?", v.get("error_code") or "")
        g = groups.setdefault(key, {"class": key[0], "stage": key[1], "error_code": key[2], "count": 0,
                                    "designs": [], "example_cause": v.get("cause"), "example_evidence": v.get("evidence"),
                                    "next_step": v.get("next_step")})
        g["count"] += 1
        g["designs"].append(v["design"])
    return sorted(groups.values(), key=lambda g: -g["count"])
