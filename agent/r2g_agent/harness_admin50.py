"""Inspect local R50 journals and explicitly retire one exact release.

Neither command instantiates the runtime, creates a store or launches any job.
A withdrawal leaves pending charges, prior measurements and artifacts intact.
"""
from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import re

from . import harness_cycle50 as cycle, rsi_evidence as ev
from .rsi_evidence import check


def _home(root):
    if root is None:
        # paths.r2g_home() creates directories. Status must be read-only.
        root = os.getenv("R2G_RSI_HOME") or Path(os.getenv("R2G_HOME", Path.home()/".r2g"))/"rsi50"
    return Path(root).resolve()


class _Existing(cycle.Cycle):
    """Use Cycle's journal checks and transaction without the creating constructor."""

    def __init__(self, root, scope, *, write=False):
        check(type(scope) is str and ev.HEX.fullmatch(scope), "expected a complete scope ID")
        self.scope = scope
        self.root = root/scope
        self.db = self.root/"cycle.sqlite"
        check(not self.root.is_symlink() and not self.db.is_symlink() and self.db.is_file(),
              "unknown or linked RSI store")
        self.write = write

    def connect(self):
        mode = "rw" if self.write else "ro"
        db = sqlite3.connect(self.db.as_uri()+"?mode="+mode, uri=True, timeout=20, isolation_level=None)
        db.execute("PRAGMA trusted_schema=OFF")
        if not self.write:
            db.execute("PRAGMA query_only=ON")
        return db

    def _audit(self, db, state):
        """Check earlier links as well as the head before citing the last recorded budget."""
        previous = last = None
        count = 0
        for seq, raw, key in db.execute("SELECT seq, body, digest FROM journal ORDER BY seq"):
            last = json.loads(raw)
            count += 1
            check(type(last) is dict and last["scope"] == self.scope and last["seq"] == seq == count
                  and ev.digest(last) == key and last["previous"] == previous, "damaged event chain")
            previous = key
        check(count == state["transitions"] and not (state["active"] and state["trial"]),
              "invalid state or version pointers")
        if last is not None:
            check(ev.number(last["budget_s"]) and last["budget_s"] > 0, "invalid recorded budget")
        return last

    def inspect(self):
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            s = self._read(db)
            last = self._audit(db, s)
            version = s["active"] or s["trial"]
            artifact_ok = None
            if version:
                try:
                    self.load(db, version)
                    artifact_ok = True
                except (OSError, KeyError, TypeError, ValueError, OverflowError):
                    # Report damage, leave the decision to withdraw to the operator.
                    artifact_ok = False
            reserve = sum(map(cycle.challenge59.reserve, s["pending"].values()))
            budget = last["budget_s"] if last else None
            summary = dict(scope=self.scope, generation=s["generation"], active=s["active"], trial=s["trial"],
                        artifacts_verified=artifact_ok, observations=len(s["observations"]),
                        families=len(s["families"]), validated_hooks=sorted({w["hook"] for w in s["wins"]}),
                        issued=len(s["issued"]), blocked=len(s["blocked"]),
                        priced=len(s["prices"]), expired=len(s["expired"]),
                        pending=len(s["pending"]), spent_s=s["spent"], reserved_s=reserve,
                        budget_s=budget, available_s=max(0.,budget-s["spent"]-reserve) if last else None,
                        transitions=s["transitions"], last_result=last.get("result") if last else None)
            if "challenge59" in s:
                info = s["challenge59"]
                shadow = info["shadow"] or {}
                summary["challenge59"] = dict(challenger=shadow.get("version"),
                    validated_hooks=sorted(w["hook"] for w in shadow.get("wins", [])),
                    fallback=[f["version"] for f in info["fallback"]],
                    shadow_spent_s=info["billed_s"], rejected=len(info["rejected"]),
                    settled=info["settled"], initial_s=info["initial_s"],
                    settled_wall_s=info["settled_wall_s"],
                    residuals=len(info["residuals"]))
            return summary

    def retire(self, version, generation, reason):
        check(type(version) is str and ev.HEX.fullmatch(version) and type(generation) is int
              and generation >= 0, "expected complete version ID and nonnegative generation")
        check(type(reason) is str and 0 < len(reason.strip()) <= 300 and reason.isprintable(),
              "provide a short single-line reason")
        event = dict(kind="withdraw", version=version, generation=generation, reason=reason.strip())
        with self.transaction(event) as (db, s):
            last = self._audit(db, s)
            check(last and s["generation"] == generation and (s["active"] or s["trial"]) == version,
                  "scope has changed or version is not current. Check r2g rsi status")
            self.limit = last["budget_s"]
            event.update(result="withdrawn", role="active" if s["active"] else "trial")
            s["blocked"].append(dict(version=version, reason="manual_withdrawal", note=event["reason"]))
            s.update(active=None, trial=None, wins=[], generation=generation+1)
            cycle.challenge59.withdraw(s, event)
            outstanding = sum(t["version"] == version for t in s["pending"].values())
        return dict(result="withdrawn", scope=self.scope, version=version, role=event["role"],
                    generation=generation+1, pending_for_version=outstanding)


def status(*, root=None, scope=None):
    """List stores without exposing any RTL, signed data, prompt text or task IDs."""
    base = _home(root)
    if scope is not None:
        ids = [scope]
    else:
        ids = sorted(p.name for p in base.iterdir() if ev.HEX.fullmatch(p.name)) if base.exists() else []
    return dict(scopes=[_Existing(base, key).inspect() for key in ids])


def withdraw(*, scope, version, generation, reason, root=None):
    return _Existing(_home(root), scope, write=True).retire(version, generation, reason)


def _command(args):
    try:
        if args.operation_name == "status":
            result = status(root=args.root, scope=args.scope)
        else:
            result = withdraw(root=args.root, scope=args.scope, version=args.version,
                              generation=args.generation, reason=args.reason)
    except sqlite3.Error as exc:
        raise ValueError(f"cannot access existing RSI journal ({exc})") from exc
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    return 0


def catalog(sources):
    """Reproduce the ordinary frontend staging, including safe filename and
    source fixes. No original RTL, source location or EDA result is exported.
    """
    from . import harness_reuse33 as cache, project
    rows = {}
    for family,top,path in sources:
        check(re.fullmatch('[A-Za-z_][A-Za-z0-9_]*',top),'invalid top module')
        key = cycle.family_key(family)
        check(key not in rows,'use one representative per family')
        src = Path(path).resolve(strict=True)
        with tempfile.TemporaryDirectory(prefix='r2g-enroll-') as tmp:
            staging = Path(tmp)/'staged'
            meta = project.create(src,staging,'asap7',top=top)
            check(meta['top']==top and not meta['macros'],'unsupported top or hard macro')
            hashes = sorted(cache.file_digest(p) for p in (staging/'rtl').rglob('*') if p.is_file())
            rows[key] = dict(top=top,family=family,hashes=hashes)
    cycle.enrolled(rows)
    return rows


def _catalog(args):
    rows = catalog(args.source)
    with args.output.open('x',encoding='utf-8') as f:
        json.dump(rows,f,ensure_ascii=False,indent=2,sort_keys=True)
        f.write('\n')
    print(json.dumps(dict(catalog=str(args.output),families=len(rows),digest=ev.digest(rows))))
    return 0


def add_cli(cmds, run):
    enroll = cmds.add_parser("catalog", help="用已授权的本地开发 RTL 生成独立家族清单，不启动 EDA")
    enroll.add_argument("--source",action="append",nargs=3,required=True,metavar=("FAMILY","TOP","PATH"))
    enroll.add_argument("--output",type=Path,required=True,help="新建清单，供 R2G_RSI_FAMILIES 使用")
    enroll.set_defaults(fn=run, operation=_catalog)
    view = cmds.add_parser("status", help="只读核验 RSI 版本、验证记录和已用预算")
    remove = cmds.add_parser("withdraw", help="撤回当前候选或生效版本，保留已产生的记录和在途账单")
    for parser in (view, remove):
        parser.add_argument("--root", type=Path, help="RSI 工作目录，默认读取 R2G_RSI_HOME")
        parser.add_argument("--scope", required=parser is remove, help="status 返回的完整 scope 标识")
        parser.set_defaults(fn=run, operation=_command)
    remove.add_argument("--version", required=True, help="status 中 active 或 trial 的完整版本标识")
    remove.add_argument("--generation", type=int, required=True, help="status 返回的当前 generation，防止误撤新版")
    remove.add_argument("--reason", required=True, help="撤回原因，将写入本地审计日志")
