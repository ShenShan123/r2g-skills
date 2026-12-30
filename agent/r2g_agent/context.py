"""Context management for the chat loop: what the model is sent, as opposed to what is stored.

The stored conversation is never shortened (the UI shows it, and `usage` audits it). Before each
model call the loop asks for a *wire view* of it, built in two tiers:

1. **Old tool results become stubs.** Tool results dominate a long conversation (up to
   MAX_TOOL_RESULT_CHARS each, re-sent on every call). Once the full-length results pass
   `compact_at`, all but the newest few (`KEEP_RECENT`, `KEEP_SHARE`) are sent as a one-line stub (tool, arguments,
   the result's short scalar fields). The latest batch of tool replies stays whole until the model has
   had a chance to read it, even if the view exceeds the soft limit.
2. **Oldest turns are omitted.** If the view is still over `max_chars`, whole turns are left out
   from the oldest end, down to `OMIT_TO` of the limit, and the first turn that is sent starts with
   a digest of what was left out: the earlier requests and every job id they produced, so "the job
   from before" stays answerable through `job_status`.

Both tiers work in blocks and record their decision on the stored messages (`_compacted`,
`_omitted`), so the prefix the provider caches stays byte-identical between compactions. A view
rebuilt every call from a sliding window would change the prefix every call and pay full price
for the whole conversation each time (the lesson of the 2026-11 repair harness, run_bare.py).

Sizes are characters, not tokens: no tokenizer is shared by the supported providers, and for
mixed Chinese/JSON text a character is between a third of a token and one token, so the defaults
are sized for the worse case of a 128k-token model. `R2G_CONTEXT_COMPACT_CHARS` and
`R2G_CONTEXT_MAX_CHARS` override them (a local model with a small window needs smaller values).
"""
from __future__ import annotations

import json
import os
import re
from itertools import zip_longest

COMPACT_AT_CHARS = 60_000      # full-length tool results in the view before tier 1 fires
KEEP_RECENT = 4                # at most this many of the newest tool results stay whole after a compaction
KEEP_SHARE = 0.3               # ...and at most this share of the threshold (at least one always stays)
MAX_CHARS = 120_000            # the whole view before tier 2 fires
OMIT_TO = 0.6                  # tier 2 trims down to this share of the limit (hysteresis)
STUB_FIELD_CHARS = 80
STUB_CHARS = 400
JOB_ID = re.compile(r"\b\d{8}-[0-9a-f]{6}\b")      # jobs.JobStore.create_job: %m%d%H%M-<6 hex>
LOG_ERROR = re.compile(r"\[(?:ERROR|FATAL)\b|\b(?:ERROR|FATAL):|\b\w+Error:|\[FAIL\]")

STUB_NOTE = "[earlier tool result shortened to save context; call the tool again for the detail]"
OMIT_NOTE = "[earlier conversation omitted to save context]"


def _limit(env: str, default: int) -> int:
    try:
        v = int(os.environ.get(env, ""))
        return v if v > 0 else default
    except ValueError:
        return default


def limits() -> tuple[int, int]:
    return _limit("R2G_CONTEXT_COMPACT_CHARS", COMPACT_AT_CHARS), _limit("R2G_CONTEXT_MAX_CHARS", MAX_CHARS)


def _size(m: dict) -> int:
    n = len(m.get("content") or "")
    for tc in m.get("tool_calls") or []:
        n += len(json.dumps(tc.get("arguments") or {}, ensure_ascii=False)) + len(tc.get("name") or "")
    return n


def failure_fields(detail: dict) -> dict:
    """Keep evidence near the end of a large design record accessible to the model."""
    out = {k: detail[k] for k in ("failed_stage", "reason") if detail.get(k)}
    for key, fields in (("signoff", ("drc", "drc_violations", "lvs", "lvs_mismatches")),
                        ("verify", ("passed", "total", "failed_checks"))):
        row = detail.get(key)
        if isinstance(row, dict):
            out[key] = {k: row[k] for k in fields if k in row}
    attempts = detail.get("repair")
    if isinstance(attempts, list) and attempts and isinstance(attempts[-1], dict):
        out["last_repair"] = {k: attempts[-1][k] for k in ("strategy", "before", "after", "verdict")
                              if k in attempts[-1]}
    return out


def diagnosis_tail(log: str, limit: int = 1800) -> str:
    """One contiguous excerpt around the last explicit failure, or the tail.

    Preserve literal text for quote verification. A long shutdown banner
    must not hide the error. Subsequent read_log calls retain their full view.
    """
    if len(log) <= limit:
        return log
    last = None
    for match in LOG_ERROR.finditer(log):
        last = match
    if last is None or last.start() >= len(log) - limit:
        return log[-limit:]
    start = max(0, last.start() - min(200, limit // 4))
    return log[start:start + limit]


def _local_scan_body(obj: dict, limit: int, encode) -> str:
    # Direct API callers retain all verdicts. The chat needs totals, one
    # concrete example per cause and names to investigate, not 700 copies
    # of the same evidence. Interleave these lists so a long one cannot
    # crowd out the rest. Counts always refer to the full scan.
    keys = ("groups", "unresolved", "unconfirmed")
    summary = {k: obj[k] for k in ("job_id", "failed", "diagnosed", "subagent_model_calls",
                                   "unchecked_count", "next_cursor", "local_scan")}
    summary.update(truncated=True, group_count=len(obj["groups"]), reused=obj["dispatch"]["reused"],
                   unresolved_count=len(obj["unresolved"]), unconfirmed_count=len(obj["unconfirmed"]))
    overview = dict(summary, groups=[], unresolved=[], unconfirmed=[])
    room = limit - len(encode(overview))
    if room < 0:
        for small in (summary, {"truncated": True}):
            if len(encode(small)) <= limit:
                return encode(small)
        return "{}"
    for row in zip_longest(*(obj[k] for k in keys)):
        if room < 2:
            break
        for key, item in zip(keys, row):
            if item is None:
                continue
            if key == "groups":
                item = dict(item)
                item["example_design"] = item.pop("designs")[0]
                if item.get("example_evidence") == item.get("example_cause"):
                    item.pop("example_evidence", None)
            separator = 2 if overview[key] else 0  # JSON list separator
            cost = len(encode(item)) + separator
            if key == "groups" and cost > room:
                item = {k: item[k] for k in ("class", "stage", "error_code", "count", "grounded") if k in item}
                cost = len(encode(item)) + separator
            if cost <= room:
                overview[key].append(item)
                room -= cost
    return encode(overview)


def tool_body(obj, limit: int) -> str:
    """Clip oversized results without cutting off the error at the end of a stage log."""
    def encode(value):
        return json.dumps(value, ensure_ascii=False, default=str)

    # Unchecked names recur on every subsequent page. Keep the full list
    # available to direct API callers, but only send the model its current work.
    diagnosis = isinstance(obj, dict) and "verdicts" in obj and "groups" in obj
    if diagnosis and obj.get("local_scan") and obj["failed"] > 12:
        return _local_scan_body(obj, limit, encode)
    if diagnosis and obj.get("unchecked_count", 0) > 40 and "not_diagnosed" in obj:
        obj = dict(obj, truncated=True, not_diagnosed_count=len(obj["not_diagnosed"]))
        del obj["not_diagnosed"]
    body = encode(obj)
    if len(body) <= limit:
        return body
    if diagnosis:
        # Never cut the list of failures halfway through a JSON object. Preserve
        # the names needing follow-up even if the examples do not fit.
        summary = {k: v for k, v in obj.items() if k not in ("groups", "verdicts")}
        summary.update(truncated=True, unconfirmed=[v["design"] for v in obj["verdicts"]
                                                   if not v.get("grounded")])
        if "not_diagnosed" in summary and summary.get("unchecked_count"):
            summary["not_diagnosed_count"] = len(summary.pop("not_diagnosed"))
        for fields in (None, ("class", "stage", "error_code", "count", "designs", "grounded"),
                       ("class", "stage", "error_code", "count", "grounded"), ("stage", "count", "grounded")):
            groups = obj["groups"]
            if fields:
                groups = [{k: g[k] for k in fields if k in g} for g in groups]
            body = encode(dict(summary, groups=groups))
            if len(body) <= limit:
                return body
        # Even one design name or model error can exceed the wire budget.
        # Never send a partial name or an unusable fragment of a cursor.
        core = {k: summary[k] for k in ("job_id", "failed", "diagnosed", "subagent_model_calls",
                                       "unchecked_count", "next_cursor") if k in summary}
        core.update(truncated=True, group_count=len(obj["groups"]),
                    unresolved_count=len(summary.get("unresolved", [])),
                    unconfirmed_count=len(summary["unconfirmed"]))
        followup = dict(core, unresolved=summary.get("unresolved", []), unconfirmed=summary["unconfirmed"])
        for small in (followup, core, {"truncated": True, "next_cursor": summary.get("next_cursor")}, {"truncated": True}):
            body = encode(small)
            if len(body) <= limit:
                return body
        return "{}"
    if isinstance(obj, dict) and isinstance(obj.get("log_tail"), str):
        tail = obj["log_tail"]
        # JSON escaping can make the same text much longer on the wire.
        n = min(len(tail), limit)
        while n > 0:
            body = encode({"stage": obj.get("stage"), "truncated": True, "log_tail": tail[-n:]})
            if len(body) <= limit:
                return body
            n = min(n - 1, n * (limit - 64) // len(body))
    if isinstance(obj, dict) and isinstance(obj.get("detail"), dict) and "design" in obj:
        core = {k: obj[k] for k in ("design", "status", "stage") if k in obj}
        core.update(truncated=True, detail=failure_fields(obj["detail"]))
        events = obj.get("events") or []
        if isinstance(events, list):
            for n in (5, 1, 0):
                body = encode(dict(core, events=events[-n:] if n else []))
                if len(body) <= limit:
                    return body
        # The failure itself can be oversized (a many-thousand-item verifier
        # list, a long error line or an entire report in a repair attempt).
        # Keep the terminal check counts and bound the samples individually.
        detail = core["detail"]
        if "verify" in detail and isinstance(detail["verify"].get("failed_checks"), list):
            checks = detail["verify"]["failed_checks"]
            verifier = detail["verify"]
            verifier["failed_check_count"] = len(checks)
            if len(encode(checks[:1])) <= STUB_FIELD_CHARS:
                verifier["failed_checks"] = checks[:1]
            else:
                verifier.pop("failed_checks")
        if "last_repair" in detail:
            detail["last_repair"] = {k: v for k, v in detail["last_repair"].items()
                                     if not isinstance(v, (dict, list)) and len(encode(v)) <= STUB_FIELD_CHARS}
        reason = detail.pop("reason", "")
        for size in (512, 80, 0):
            if size and isinstance(reason, str) and reason:
                half = size // 2
                detail["reason"] = reason if len(reason) <= size else reason[:half] + "..." + reason[-half:]
            else:
                detail.pop("reason", None)
            body = encode(core)
            if len(body) <= limit:
                return body
        for small in (dict(core, detail={"failed_stage": detail.get("failed_stage")}), {"truncated": True}):
            body = encode(small)
            if len(body) <= limit:
                return body
        return "{}"
    return (body[:max(0, limit - 14)] + "...(truncated)")[:limit]


def stub(m: dict, call: dict | None) -> str:
    """One line standing in for a tool result: which call it was and its short scalar fields."""
    args = json.dumps((call or {}).get("arguments") or {}, ensure_ascii=False)[:160]
    body = m.get("content") or ""
    try:
        obj = json.loads(body)
    except ValueError:
        obj = None
    if isinstance(obj, dict):
        keep = {}
        # Shortening the head of a log usually preserves startup chatter.
        # Name the last explicit error in this window without inferring its cause.
        if isinstance(obj.get("log_tail"), str):
            tail = obj["log_tail"]
            error = next((s.strip() for s in reversed(tail.splitlines()) if LOG_ERROR.search(s)), "")
            if error:
                keep["last_error_in_tail"] = error[:STUB_FIELD_CHARS]
            keep["log_tail"] = "..." + tail[-STUB_FIELD_CHARS:] if len(tail) > STUB_FIELD_CHARS else tail
        if isinstance(obj.get("detail"), dict):
            keep.update(failure_fields(obj["detail"]))
            if isinstance(keep.get("reason"), str):
                keep["reason"] = keep["reason"][:STUB_FIELD_CHARS]
        for k, v in obj.items():
            if k == "log_tail" and k in keep:
                continue
            if isinstance(v, (str, int, float, bool)) or v is None:
                keep[k] = v if not isinstance(v, str) or len(v) <= STUB_FIELD_CHARS else v[:STUB_FIELD_CHARS] + "..."
            elif isinstance(v, (list, dict)):
                keep[k] = "<%d items>" % len(v)
        head = json.dumps(keep, ensure_ascii=False)
    else:
        head = body[:240].replace("\n", " ")
    short = ("%s %s(%s) -> %s" % (STUB_NOTE, m.get("name"), args, head))[:STUB_CHARS + len(STUB_NOTE)]
    return short if len(short) < len(body) else body


def _calls(messages: list[dict]) -> dict:
    return {tc["id"]: tc for m in messages if m.get("role") == "assistant" for tc in m.get("tool_calls") or []}


def _turn_starts(messages: list[dict]) -> list[int]:
    return [i for i, m in enumerate(messages) if m.get("role") == "user"]


def _digest(dropped: list[dict]) -> str:
    asks = [(m.get("content") or "").strip().replace("\n", " ")[:80] for m in dropped if m.get("role") == "user"]
    jobs: list[str] = []
    for m in dropped:
        if m.get("role") == "tool":
            for j in JOB_ID.findall(m.get("content") or ""):
                if j not in jobs:
                    jobs.append(j)
    lines = [OMIT_NOTE, "Earlier requests in this conversation: " + " | ".join(a for a in asks[-12:] if a)]
    if jobs:
        lines.append("Job ids they produced (use job_status / design_detail for their state): " + ", ".join(jobs[-40:]))
    return "\n".join(lines)


def plan(messages: list[dict]) -> bool:
    """Decide, and record on the stored messages, what later views shorten. True if anything changed.

    Called once per model call, before `view`. Idempotent between compactions.
    """
    compact_at, max_chars = limits()
    changed = False
    live = [m for m in messages if not m.get("_omitted")]
    full = [m for m in live if m.get("role") == "tool" and not m.get("_compacted")]
    # The loop appends all replies to one assistant message before calling the
    # model again. Neither tier may stub that trailing, as-yet unseen batch.
    pending = set()
    for m in reversed(live):
        if m.get("role") != "tool":
            break
        pending.add(id(m))
    calls = _calls(live)
    # A small model can overflow after only two results. Never replace a short result
    # with a longer stub, or count an incompressible result towards the next trigger.
    def saving(m):
        return len(m.get("content") or "") - len(stub(m, calls.get(m.get("tool_call_id"))))

    total = sum(_size(m) for m in full)
    if len(full) > 1 and total > compact_at:
        full = [m for m in full if saving(m) > 0]
        total = sum(_size(m) for m in full)
    if len(full) > 1 and total > compact_at:
        # keep the newest results whole, but only up to KEEP_SHARE of the threshold: what is kept is
        # the headroom before the next compaction, and a compaction that fires every other call
        # rewrites the cached prefix every other call
        keep, kept_chars = 0, 0
        for m in reversed(full):
            kept_chars += len(m.get("content") or "")
            if keep >= KEEP_RECENT or (keep >= 1 and kept_chars > compact_at * KEEP_SHARE):
                break
            keep += 1
        for m in full[:len(full) - keep]:
            if id(m) not in pending:
                m["_compacted"] = True
                changed = True
    size = view_size(messages)
    if size > max_chars:
        starts = [i for i in _turn_starts(messages) if not messages[i].get("_omitted")]
        # leave out whole turns from the oldest end (a turn = a user message and everything up to
        # the next one, so a tool call is never separated from its result); the newest turn is always sent
        for nxt in starts[1:]:
            for m in messages[:nxt]:
                if not m.get("_omitted"):
                    m["_omitted"] = True
                    changed = True
            size = view_size(messages)
            if size <= max_chars * OMIT_TO:
                break
    # If a single turn is still too large, shorten its tools oldest first. User
    # instructions and call/result pairs stay intact, so this remains a soft limit.
    if size > max_chars:
        for m in full:
            if id(m) in pending or m.get("_omitted") or m.get("_compacted"):
                continue
            delta = saving(m)
            if delta > 0:
                m["_compacted"] = True
                changed = True
                size -= delta
                if size <= max_chars:
                    break
    return changed


def view_size(messages: list[dict]) -> int:
    return sum(_size(w) for w in view(messages))


def view(messages: list[dict]) -> list[dict]:
    """The conversation as the model is sent it. Never mutates `messages`."""
    calls = _calls(messages)
    dropped = [m for m in messages if m.get("_omitted")]
    out: list[dict] = []
    digest = _digest(dropped) if dropped else None
    for m in messages:
        if m.get("_omitted"):
            continue
        w = {k: v for k, v in m.items() if not k.startswith("_")}
        if m.get("role") == "tool" and m.get("_compacted"):
            w["content"] = stub(m, calls.get(m.get("tool_call_id")))
        if digest and m.get("role") == "user":
            w["content"] = digest + "\n\n" + (w.get("content") or "")
            digest = None
        out.append(w)
    return out
