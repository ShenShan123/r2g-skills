"""Compile an observed ASAP7 policy into a reviewable, offline candidate.

The only editable program is an exact context match, an optional numeric
predicate and a choice from the controller's already-composed offers.  Python
and Tcl selectors return a recipe ID (or a complete combination), never a
command, Tcl hook or configuration edit.  The host never imports or sources
a generated file.  Snapshots are identified by a caller-pinned digest.  This
detects drift, not forged evidence.  The independent evaluator owns promotion.
"""
from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile

from .rsi_evidence import KNOWN, number

_FEATURES = frozenset({
    "endpoint_fraction", "wns_period", "area_ratio", "setup_remaining",
    "endpoints", "cell_delay_share", "overlap", "utilization",
    "path_sharing", "congestion", "hold_endpoints", "drc_before", "drc_after", "cells",
})
_SCHEMA = "r2g-asap7-candidate-v1"
_MANIFEST = "manifest.json"


def _json(obj) -> bytes:
    return (json.dumps(obj, allow_nan=False, sort_keys=True, ensure_ascii=False,
                       separators=(",", ":")) + "\n").encode()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _digest(value) -> bool:
    return isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value) is not None


def _action(value) -> bool:
    if not isinstance(value, str):
        return False
    names = value.split("+") if value else []
    return len(names) == len(set(names)) and set(names) <= KNOWN


def _validate(p, examples):
    required = {"platform", "context", "action", "parent", "evidence"}
    if not isinstance(p, dict) or not required <= p.keys() <= required | {"gate"}:
        raise ValueError("invalid candidate policy fields")
    if (p["platform"] != "asap7" or not isinstance(p["context"], str)
            or not p["context"].strip() or len(p["context"]) > 1024
            or not _action(p["action"]) or (p["parent"] != "" and not _digest(p["parent"]))):
        raise ValueError("invalid candidate scope, action or parent")
    gate = p.get("gate")
    if gate is not None and (
        not isinstance(gate, dict) or set(gate) != {"feature", "op", "threshold"}
        or not isinstance(gate["feature"], str) or gate["feature"] not in _FEATURES
        or gate["op"] not in ("le", "gt") or not number(gate["threshold"])
    ):
        raise ValueError("invalid candidate predicate")
    ids = p["evidence"]
    if (not isinstance(ids, list) or not all(map(_digest, ids))
            or len(set(ids)) != len(ids) or not isinstance(examples, list)):
        raise ValueError("invalid evidence")
    support = False
    seen = set()
    for e in examples:
        if (not isinstance(e, dict) or not {"case", "action", "outcome", "gain", "detail", "family"} <= e.keys()
                or not isinstance(e["case"], str) or not e["case"].strip()
                or not _action(e["action"]) or e["outcome"] not in ("positive", "negative")
                or e.get("platform", p["platform"]) != p["platform"]
                or e.get("context", p["context"]) != p["context"]
                or e["family"] not in ids or not number(e["gain"])
                or (e["outcome"] == "positive" and e["gain"] <= 0)):
            raise ValueError("invalid or unlinked observation")
        key = e["case"], e["action"]
        if key in seen:
            raise ValueError("duplicate case and action")
        seen.add(key)
        support |= e["outcome"] == "positive" and e["action"] == p["action"]
    if p["action"] and not support:
        raise ValueError("action lacks a linked positive observation")


def _scripts(p: dict) -> dict[str, bytes]:
    # Context is opaque data, never syntax. All remaining substitutions come
    # from the literal sets above or from a validated finite number.
    context = p["context"].encode().hex()
    action = p["action"]
    py_gate = tcl_gate = ""
    if g := p.get("gate"):
        feature = g["feature"]
        op = "<=" if g["op"] == "le" else ">"
        threshold = float(g["threshold"])
        py_gate = f'''    value = features.get("{feature}") if isinstance(features, dict) else None
    if type(value) not in (int, float) or not abs(value) <= {sys.float_info.max}:
        return ""
    if not float(value) {op} {threshold}:
        return ""
'''
        # Tcl treats 010 as octal and accepts Inf as a double. Only accept
        # decimal JSON numbers with finite binary64 values.
        tcl_gate = rf'''    if {{[catch {{dict get $features {feature}}} value]}} {{return ""}}
    if {{![regexp {{^-?(0|[1-9][0-9]*)(\.[0-9]+)?([eE][+-]?[0-9]+)?$}} $value]
        || abs(double($value)) == Inf || !(double($value) {op} {threshold})}} {{return ""}}
'''
    python = f'''"""ASAP7 offline proposal. Pass only whole, admissible actions."""


def propose(platform, context, offers, features=None):
    if platform != "asap7" or context != bytes.fromhex("{context}").decode():
        return ""
    if not isinstance(offers, (list, tuple)) or "{action}" not in offers:
        return ""
{py_gate}    return "{action}"
'''
    tcl = f'''# Tcl 8.6, read-only. Supply prevalidated offers as a list of whole actions.
proc r2g_rsi_propose {{platform context offers {{features {{}}}}}} {{
    if {{$platform ne "asap7" || [binary encode hex [encoding convertto utf-8 $context]] ne "{context}"}} {{return ""}}
    if {{[catch {{lsearch -exact $offers {{{action}}}}} pos] || $pos < 0}} {{return ""}}
{tcl_gate}    return "{action}"
}}
'''
    ast.parse(python)
    return {"selector.py": python.encode(), "selector.tcl": tcl.encode()}


def _playbook(p: dict, examples: list) -> bytes:
    # Indented blocks prevent Markdown, HTML, links and directives in an
    # observation from taking effect in a rendered review.
    lines = [
        "# ASAP7 repair proposal", "",
        "Offline candidate. Keep the current plan if any condition fails.",
        "Preserve the earlier verified layout and check the final signoff independently.", "",
        "## Scope and action", "",
        "    " + _json(p["context"]).decode().rstrip(),
    ]
    if g := p.get("gate"):
        op = "<=" if g["op"] == "le" else ">"
        lines.append(f'    {g["feature"]} {op} {g["threshold"]}')
    lines += ["    " + (p["action"] or "Keep current plan"), ""]
    for label, title in (("positive", "Positive observations"), ("negative", "Counterexamples")):
        lines.extend(["## " + title, ""])
        rows = [e for e in examples if e["outcome"] == label]
        for e in rows:
            lines.extend([
                f'    {_json(e["case"]).decode().rstrip()}    gain {e["gain"]:+.6g}    family {e["family"][:12]}',
                "    " + (e["action"] or "Current plan"),
                "    " + _json(e["detail"]).decode().rstrip(), "",
            ])
        if not rows:
            lines += ["No cases recorded.", ""]
    lines += ["## Previous snapshot", "", p["parent"] or "Unmodified baseline", ""]
    return "\n".join(lines).encode()


def _render(policy, examples):
    _validate(policy, examples)
    files = _scripts(policy)
    files["playbook.md"] = _playbook(policy, examples)
    manifest = dict(schema=_SCHEMA, policy=policy, examples=examples,
                    files={name: _sha(data) for name, data in files.items()})
    files[_MANIFEST] = _json(manifest)
    return files


def _scope(p):
    return p["platform"], p["context"]


def verify_candidate(root, digest: str) -> dict:
    """Verify the entire recorded chain and regenerate all candidate bytes."""
    root = Path(root)
    result = None
    while True:
        if not _digest(digest) or root.is_symlink():
            raise ValueError("invalid candidate reference")
        path = root / digest
        record = path / _MANIFEST
        if path.is_symlink() or record.is_symlink() or not record.is_file():
            raise ValueError("missing or linked candidate snapshot")
        data = record.read_bytes()
        if _sha(data) != digest:
            raise ValueError("manifest digest mismatch")
        manifest = json.loads(data)
        if not isinstance(manifest, dict) or manifest.get("schema") != _SCHEMA:
            raise ValueError("unknown candidate format")
        p = manifest.get("policy")
        expected = _render(p, manifest.get("examples"))
        if (set(file.name for file in path.iterdir()) != set(expected)
                or any((path / name).is_symlink() or not (path / name).is_file()
                       or (path / name).read_bytes() != content for name, content in expected.items())):
            raise ValueError("snapshot differs from regenerated candidate")
        if result is None:
            result = dict(digest=digest, parent=p["parent"], path=str(path), status="candidate",
                          files=manifest["files"], policy=p)
        elif _scope(p) != _scope(result["policy"]):
            raise ValueError("parent scope mismatch")
        digest = p["parent"]
        if not digest:
            return result


def build_candidate(root, policy: dict, examples: list[dict]) -> dict:
    """Publish a complete candidate in its own directory. Never update a live pointer."""
    root = Path(root)
    if root.is_symlink():
        raise ValueError("linked candidate root")
    files = _render(policy, examples)
    if policy["parent"]:
        previous = verify_candidate(root, policy["parent"])
        if _scope(previous["policy"]) != _scope(policy):
            raise ValueError("parent scope mismatch")
    digest = _sha(files[_MANIFEST])
    target = root / digest
    root.mkdir(parents=True, exist_ok=True)
    if not target.exists() and not target.is_symlink():
        with tempfile.TemporaryDirectory(dir=root, prefix=".staging-") as scratch:
            for name, data in files.items():
                (Path(scratch) / name).write_bytes(data)
            try:
                Path(scratch).rename(target)
            except OSError:
                # A concurrent publisher can only win if the resulting
                # snapshot passes the same full verification below.
                if not target.is_dir():
                    raise
    return verify_candidate(root, digest)


def rollback(root, digest: str) -> dict:
    """Return a verified previous reference, leaving both snapshots intact."""
    parent = verify_candidate(root, digest)["parent"]
    if parent:
        return verify_candidate(root, parent)
    return {"status": "baseline", "digest": "", "parent": "", "policy": {"action": ""}}


def propose(root, digest: str, platform: str, context: str, offers, features=None) -> str:
    """Evaluate data only. An empty result leaves the controller's plan intact."""
    if digest == "":
        return ""
    p = verify_candidate(root, digest)["policy"]
    if (_scope(p) != (platform, context) or not isinstance(offers, (list, tuple))
            or p["action"] not in offers):
        return ""
    if g := p.get("gate"):
        value = features.get(g["feature"]) if isinstance(features, dict) else None
        if not number(value) or (float(value) <= float(g["threshold"])) != (g["op"] == "le"):
            return ""
    return p["action"]
