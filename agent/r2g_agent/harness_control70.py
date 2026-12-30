"""One repair allowance and an append-only, partial-feedback structural journal.

The operator enrolls RTL families and seals the initial profile before the job.
A batch sees only completed purchases from older batches. No candidate, late
result or experiment can promote a setup-only release through this module.
The journal is local to a trusted controller, not an import format.
"""
from __future__ import annotations

from contextlib import closing, contextmanager, nullcontext
from contextvars import ContextVar
from copy import deepcopy
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import time

from . import harness_signoff64 as policy, rsi_evidence as ev
from .rsi_evidence import check


def options(env):
    """Read only host configuration. Do not create files on admission."""
    path = Path(env.get("R2G_STRUCTURAL_PROFILE", ""))
    expected = env.get("R2G_STRUCTURAL_DIGEST", "")
    profile = policy.inputs(path, expected)
    state = Path(env.get("R2G_STRUCTURAL_STATE", ""))
    batch = env.get("R2G_STRUCTURAL_BATCH", "")
    strategy = env.get("R2G_STRUCTURAL_STRATEGY", "fixed")
    baseline = env.get("R2G_STRUCTURAL_BASELINE", policy.KEYS[0])
    check(state.is_absolute() and state.resolve() == state and state.parent.is_dir()
          and state != path and re.fullmatch(r"[1-9][0-9]{0,6}", batch)
          and strategy in ("fixed", "observe", "adaptive", "frozen") and baseline in policy.KEYS,
          "invalid controller settings")
    check(len(set(profile["targets"].values())) == len(profile["targets"]),
          "duplicate target family")
    from . import harness_shadow92 as shadow
    return dict(profile=str(path), expected=expected, state=str(state), batch=int(batch),
                strategy=strategy, baseline=baseline, **shadow.options(env,strategy,baseline))


def _decision(ctx, history, strategy, baseline):
    # Keep the same cold start for both arms even when B is the strong baseline.
    if strategy == "fixed" or not history:
        return dict(key=baseline, reason="fixed" if strategy == "fixed" else "cold",
                    prefix=ev.digest([]), history=0)
    choice = policy.choose(ctx, history)
    if strategy == "observe":
        return dict(key=baseline, reason="observe", prefix=ev.digest(history),
                    history=len(history), advice=choice)
    return choice


def _price(cpu, calls):
    check(ev.number(cpu) and 0 <= cpu < 1.e10 and type(calls) is list, "invalid cost")
    ids = set()
    for c in calls:
        check(type(c["command_id"]) is str and re.fullmatch("[a-f0-9]{32}", c["command_id"])
              and c["command_id"] not in ids
              and c["complete"] is True and c["issues"] == []
              and type(c["rc"]) is int and ev.number(c["cpu"]) and c["cpu"] >= 0
              and ev.number(c.get("meter_cpu", 0)) and c.get("meter_cpu", 0) >= 0
              and abs(c.get("wait_cpu", c["cpu"]) - c["cpu"]) <= .001
              and ev.number(c["seconds"]) and c["seconds"] > 0, "invalid command charge")
        ids.add(c["command_id"])
    check(math.fsum(c["cpu"] + c.get("meter_cpu", 0) for c in calls) <= cpu + .01,
          "unpaid execution")
    return sorted(ids)


def outcome(parent, ps, key, record, calls, *, restored, apply):
    """Reproduce the structural verdict; do not trust a proposer-supplied score."""
    from . import (harness_audit52 as audit, harness_portfolio52 as port,
                   harness_equivalence56 as lec, harness_probe36 as probe)
    r = record
    status = r["status"]
    check(type(restored) is bool and type(apply) is bool and
          r["applied"] is (not restored) and
          (restored or (apply and status == "eligible")), "unverified rollback")
    if key is None:
        check(status == "skipped" and not calls, "unpaid skip")
        return "skipped", None, None
    check(r["key"] == key and key in policy.KEYS and r["pins"] == "both"
          and not r.get("lab65") and "search" not in r and r["source"] == ev.digest(parent)
          and r["period"] == ps, "action does not match parent")
    offset = 0
    check("split86" in r or not ("area86" in r or "route86" in r or "host92" in r),
          "orphaned area decision")
    if "split86" in r:
        from . import harness_area86
        offset = harness_area86.contract(parent,r,calls,apply)
        if status=="forecast_stop":
            return status,None,None
    stages = [a["stage"] for a in calls[offset:]]
    check(stages and any(stages == (["flow", "equivalence56"] + ["signoff"]*i +
                                     ["recheck52"])[:len(stages)] for i in (1, 2, 3)),
          "invalid execution order")
    if status == "failed":
        check(bool(r.get("error")), "unexplained failure")
        return "failed", None, None
    check(not r.get("error") and calls[-1]["rc"] == 0 and all(
        c["rc"] == 0 or (c["stage"] == calls[i+1]["stage"] == "signoff" and c["rc"] == 125)
        for i, c in enumerate(calls[:-1])), "unsuccessful command")
    screen = r["screen"]
    obs = screen["observed"]
    check(all(ev.number(x) for x in obs.values()) and all(obs[k] > 0 for k in
          ("area", "power", "leakage")), "invalid route observations")
    risks = sorted(set(port.joint.timing_risks(parent["metrics"], obs)))
    check(screen["risks"] == risks and ev.HEX.fullmatch(screen["sta"])
          and screen["run"] != parent["run"], "bad route screen")
    if status == "screened":
        check(risks and stages == ["flow"] and r["reasons"] == risks,
              "not an early rejection")
        return "screened", None, None
    check(not risks and stages[-1] == "recheck52" and status in ("eligible", "rejected"),
          "missing physical evidence")
    y = r["candidate"]
    proof = r["equivalence"]
    orig, final = r["original_clock"], r["candidate_clock"]
    check(proof["method"] == "yosys-dff-cut-sat56" and proof["status"] == "equivalent"
          and proof["yosys"] == lec.YOSYS and proof["kit"] == probe.timing.digest(probe.KIT)
          and proof["mapped"] == r["mapped"] and len(r["mapped"]) == 2
          and all(ev.HEX.fullmatch(h) for h in r["mapped"])
          and orig["run"] == parent["run"] and final["run"] == y["run"]
          and orig["period_ps"] == final["period_ps"] == ps
          and orig["clock_port"] == final["clock_port"]
          and orig["paths"] > 0 and final["paths"] > 0, "unbound netlist or clock")
    before = r["before"]
    check(before["run"] == parent["run"] and before["gds"] == parent["metrics"]["gds"]
          and before["report"] == parent["metrics"]["report"] and before["lvs"] == "CORRECT"
          and before["drc"] == parent["metrics"]["drc_violations"]
          and r["signed"]["edges_ps"] == before["edges_ps"] and screen["run"] == y["run"]
          and screen["sta"] == y["sta"] and all(y["metrics"][k] == v for k, v in obs.items()),
          "inconsistent signed parent or route")
    audit.signed(y, r["signed"], r["audit"], period_ps=ps)
    decision = port.compare(parent, parent, y)
    verdict = r["verdict"]
    check(r["decision"] == decision and decision["accepted"] is (status == "eligible")
          and verdict["drc_violations"] == y["metrics"]["drc_violations"]
          and verdict["lvs"] == "clean" and verdict["lvs_mismatches"] == 0
          and verdict["dual_clean"] is (not verdict["drc_violations"]), "invalid final decision")
    if decision["accepted"]:
        return "accepted", decision["gain"], decision["closed"]
    return "rejected", 0., False


class MeasuredProcess(subprocess.Popen):
    """Pipeline waits on its own PID, never process-global RUSAGE_CHILDREN.

    wait4 measures the child and children it reaped. Interrupted or externally
    reaped processes do not supply complete CPU labels.
    """
    cpu_s = None

    def _try_wait(self, wait_flags):
        try:
            pid, status, usage = os.wait4(self.pid, wait_flags)
        except ChildProcessError:
            return self.pid, 0
        if pid:
            self.cpu_s = usage.ru_utime + usage.ru_stime
        return pid, status


def _encoded(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))


def _decode(raw, digest):
    data = json.loads(raw)
    check(ev.digest(data) == digest, "journal checksum mismatch")
    return data


class Controller:
    """A separate database for each frozen operator configuration, except batch."""
    process = MeasuredProcess

    def __init__(self, opts):
        self.opts = deepcopy(opts)
        self.state = Path(opts["state"])
        self.batch = opts["batch"]
        self.scope = ev.digest({k: v for k, v in opts.items() if k != "batch"})
        self.profile = policy.inputs(Path(opts["profile"]), opts["expected"])
        check(opts["key"] == "control70" and opts["pins"] == "both"
              and opts["baseline"] in policy.KEYS and type(opts["apply"]) is bool
              and opts["strategy"] in ("fixed", "observe", "adaptive", "frozen")
              and type(self.batch) is int and self.batch > 0 and type(opts["seconds"]) is int
              and 5 <= opts["seconds"] <= 12000, "invalid operator")
        self._window = ContextVar("repair_window", default=None)
        self._ticket = ContextVar("active_ticket", default=None)
        self._preview92 = ContextVar("area_preview", default=None)
        if "area92" in opts:
            from . import harness_shadow92 as shadow
            check(not opts["apply"] and opts["strategy"]=="fixed"
                  and opts["baseline"]==shadow.area.RULE["key"]
                  and opts["area92"]["version"]==shadow.load(opts["area92"])["proof"],
                  "invalid area operator")
        with self._db() as db:
            # Refuse to initialize over an unrelated database.
            tables = {x[0] for x in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not tables:
                db.execute("CREATE TABLE config70 (scope TEXT PRIMARY KEY, batch INTEGER)")
                db.execute("INSERT INTO config70 VALUES (?,0)", (self.scope,))
                db.execute("CREATE TABLE windows (id TEXT PRIMARY KEY, deadline REAL)")
                db.execute("CREATE TABLE trials (id TEXT PRIMARY KEY, batch INTEGER, request TEXT, "
                           "pin TEXT, result TEXT, proof TEXT)")
                db.execute("CREATE TABLE commands (id TEXT PRIMARY KEY, job TEXT, ticket TEXT, "
                           "charge TEXT, proof TEXT)")
            else:
                self._current(db)
            db.execute("CREATE TABLE IF NOT EXISTS evidence70 "
                       "(id TEXT PRIMARY KEY, body TEXT)")

    @contextmanager
    def _db(self):
        p = self.state
        check(p.is_absolute() and p.resolve() == p and p != Path(self.opts["profile"])
              and (not p.exists() or (p.is_file() and p.stat().st_nlink == 1)), "unsafe state")
        with closing(sqlite3.connect(p, timeout=10)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def _current(self, db):
        check(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='config70'").fetchone(),
              "foreign controller database")
        rows = db.execute("SELECT scope,batch FROM config70").fetchall()
        check(len(rows) == 1 and rows[0][0] == self.scope, "operator profile changed")
        return rows[0][1]

    @contextmanager
    def window(self, jid, name):
        """All repair paths, including fallback, share one restart-stable deadline."""
        tag = ev.digest([jid, name])
        with self._db() as db:
            self._current(db)
            db.execute("INSERT OR IGNORE INTO windows VALUES(?,?)",
                       (tag, time.time() + self.opts["seconds"]))
            until, = db.execute("SELECT deadline FROM windows WHERE id=?", (tag,)).fetchone()
        token = self._window.set((jid, name, until))
        try:
            yield
        finally:
            self._window.reset(token)

    def cutoff(self, jid, name, end):
        w = self._window.get()
        if w is None:
            return end
        check(w[:2] == (jid, name), "wrong design budget")
        return w[2] if end is None else min(w[2], end)

    def charge(self, jid, name, stage, command_id, elapsed, cpu_s, rc, stopped):
        tag = ev.digest([jid, name])
        data = dict(stage=stage, command_id=command_id, seconds=elapsed, cpu=cpu_s, rc=rc,
                    complete=bool(stopped and rc not in (None, 124) and cpu_s is not None),
                    issues=[])
        if self._preview92.get() is not None:
            from . import harness_shadow92 as shadow
            shadow.charge(data,self._preview92.get(),self._ticket.get())
        with self._db() as db:
            self._current(db)
            db.execute("INSERT INTO commands VALUES(?,?,?,?,?)",
                       (command_id, tag, self._ticket.get(), _encoded(data), ev.digest(data)))

    def commands(self, jid, name, ticket=None):
        """All ordinary commands, or only the commands for this structural purchase."""
        sql = "SELECT charge,proof FROM commands WHERE job=?"
        args = [ev.digest([jid, name])]
        if ticket:
            sql += " AND ticket=?"
            args.append(ticket)
        with self._db() as db:
            self._current(db)
            return [_decode(*row) for row in db.execute(sql+" ORDER BY rowid", args)]

    def _rows(self, db):
        for tag, batch, body, pin, raw, proof, evidence in db.execute(
                "SELECT id,batch,request,pin,result,proof,body FROM trials LEFT JOIN evidence70 USING(id) "
                "ORDER BY batch,json_extract(request,'$.context.family'),id"):
            request = _decode(body, pin)
            check(tag == request["id"] and batch == request["batch"] and
                  request["scope"] == self.scope, "changed reservation")
            check((raw is None) == (proof is None) == (evidence is None), "partial result")
            settled = _decode(raw, proof) if raw is not None else None
            if settled is not None:
                check(settled["ticket"] == pin, "receipt belongs to different ticket")
                _decode(evidence, settled["evidence"])
            yield request, settled

    def _history(self, rows, batch=None):
        batch = self.batch if batch is None else batch
        prefix = [] if self.opts["strategy"] == "fixed" else list(self.profile["history"])
        if self.opts["strategy"] in ("observe", "adaptive"):
            for req, result in rows:
                if req["batch"] < batch and result and result["usable"]:
                    key = req["choice"]["key"]
                    paid = {key: result["paid"]} if key else {}
                    prefix.append(dict(context=req["context"], paid=paid))
        policy.validate(prefix)
        return prefix

    def history(self):
        with self._db() as db:
            self._current(db)
            return deepcopy(self._history(list(self._rows(db))))

    def receipts(self):
        with self._db() as db:
            self._current(db)
            return list(self._rows(db))

    def audit(self):
        """Rebuild each paid prefix and recompute verdicts without launching tools.

        Reports structural cost only. Controller.commands also includes baseline
        and fallback work, and must not be added to this subtotal.
        """
        with self._db() as db:
            self._current(db)
            rows = list(self._rows(db))
            policy.validate(self.profile["history"] +
                            [dict(context=req["context"], paid={}) for req, _ in rows])
            seen, costs = set(), []
            for req, result in rows:
                hist = self._history(rows, req["batch"])
                ctx = req["context"]
                choice = _decision(ctx, hist, self.opts["strategy"], self.opts["baseline"])
                check(choice == {k:v for k,v in req["choice"].items() if k not in ("profile","source")}
                      and req["choice"]["profile"] == self.opts["expected"]
                      and self.profile["targets"].get(ev.digest(ctx["rtl"])) == ctx["family"],
                      "choice cannot be reproduced")
                if result is None:
                    continue
                record, = db.execute("SELECT body FROM evidence70 WHERE id=?", (req["id"],)).fetchone()
                raw = _decode(record, result["evidence"])
                r, parent, calls = raw["record"], raw["parent"], raw["calls"]
                paid = result["paid"]
                check(paid["receipt"] == ev.digest(r) and req["choice"]["source"] == ev.digest(parent)
                      and r["signoff64"] == req["choice"] and ctx == policy.context(
                          ctx["family"], parent["rtl"].values(), parent["metrics"], req["period"]),
                      "evidence or parent context drift")
                ids = sorted(x["command_id"] for x in calls)
                check(ids == result["commands"] and not seen.intersection(ids), "repeated command")
                seen.update(ids)
                saved = [_decode(*v) for v in db.execute(
                    "SELECT charge,proof FROM commands WHERE ticket=? ORDER BY rowid", (req["id"],))]
                check(not saved or saved == calls, "pipeline commands differ")
                if paid["cpu_s"] is not None:
                    costs.append(paid["cpu_s"])
                if paid["status"] == "interrupted":
                    check(not result["usable"], "interrupted ticket voted")
                    continue
                from . import harness_shadow92 as shadow
                shadow.verify(self,req,r,calls,saved)
                _price(paid["cpu_s"], calls)
                derived = outcome(parent, req["period"], choice["key"], r, calls,
                                  restored=raw["restored"], apply=self.opts["apply"])
                check(derived == (paid["status"], paid["gain"], paid["closed"])
                      and result["usable"] == (result["on_time"] and paid["status"]!="forecast_stop"),
                      "invalid outcome")
            return dict(trials=len(rows), pending=sum(x is None for _, x in rows),
                        usable=sum(bool(x and x["usable"]) for _, x in rows),
                        commands=len(seen), unknown_costs=len(rows)-len(costs), cpu_s=math.fsum(costs))

    def begin(self, jid, name, parent, period, deadline, *, top=None):
        """Reserve once, close earlier batches, and freeze the decision before execution."""
        check(ev.number(deadline) and all(type(v) is str and v for v in (jid, name)),
              "unbound design")
        profile = policy.inputs(Path(self.opts["profile"]), self.opts["expected"])
        check(profile == self.profile, "changed enrollment")
        if "area92" in self.opts:
            from . import harness_shadow92 as shadow
            shadow.load(self.opts["area92"])
        files = sorted(set(parent["rtl"].values()))
        family = profile["targets"].get(ev.digest(files))
        check(family, "unregistered RTL")
        ctx = policy.context(family, files, parent["metrics"], period)
        tag = ev.digest([jid, name])
        with self._db() as db:
            check(self._current(db) <= self.batch, "stale batch")
            rows = list(self._rows(db))
            check(all(tag != req["id"] and family != req["context"]["family"]
                      and not set(files).intersection(req["context"]["rtl"]) for req, _ in rows),
                  "duplicate trial, family or RTL")
            policy.validate(profile["history"] + [dict(context=ctx, paid={})])
            history = self._history(rows)
            choice = _decision(ctx, history, self.opts["strategy"], self.opts["baseline"])
            choice.update(source=ev.digest(parent), profile=self.opts["expected"])
            deadline = min(deadline, time.monotonic()+self.opts["seconds"])
            window = db.execute("SELECT deadline FROM windows WHERE id=?", (tag,)).fetchone()
            if window:
                deadline = min(deadline, time.monotonic()+window[0]-time.time())
            check(time.monotonic() + 2 < deadline, "repair budget expired")
            req = dict(id=tag, scope=self.scope, batch=self.batch, context=ctx, choice=choice,
                       period=period, top=top, started=time.time(), deadline=deadline,
                       allowance=deadline-time.monotonic())
            db.execute("UPDATE config70 SET batch=?", (self.batch,))
            db.execute("INSERT INTO trials VALUES (?,?,?,?,NULL,NULL)",
                       (tag, self.batch, _encoded(req), ev.digest(req)))
        return Ticket(self, req, deepcopy(parent))

    def _bind(self, req):
        with self._db() as db:
            check(req["batch"] == self._current(db) and time.monotonic() < req["deadline"],
                  "stale dispatch")
            claim = db.execute("INSERT OR IGNORE INTO evidence70(id) SELECT id FROM trials "
                               "WHERE id=? AND pin=? AND result IS NULL", (req["id"], ev.digest(req)))
            check(claim.rowcount == 1, "duplicate or unknown dispatch")

    def _settle(self, req, paid, ids, evidence, *, eligible=True):
        """Late work is charged but cannot change the prefix or gain publication permission."""
        key = req["choice"]["key"]
        with self._db() as db:
            current = self._current(db)
            row = db.execute("SELECT pin,result,proof FROM trials JOIN evidence70 USING(id) "
                             "WHERE id=?", (req["id"],)).fetchone()
            check(row and row[0] == ev.digest(req), "missing or changed ticket")
            pin, raw, proof = row
            if paid["status"] != "interrupted":
                from . import harness_shadow92 as shadow
                saved = [_decode(*item) for item in db.execute(
                    "SELECT charge,proof FROM commands WHERE ticket=? ORDER BY rowid", (req["id"],))]
                shadow.verify(self,req,evidence["record"],evidence["calls"],saved)
            if raw is not None:
                prior = _decode(raw, proof)
                check(prior["ticket"] == pin and prior["paid"] == paid and prior["commands"] == ids
                      and prior["evidence"] == ev.digest(evidence),
                      "conflicting completion")
                return prior
            used = set(ids)
            for _, old in self._rows(db):
                check(not old or (not used.intersection(old["commands"]) and
                      old["paid"]["receipt"] != paid["receipt"]), "duplicate charge")
            if key and eligible:
                policy.validate([dict(context=req["context"], paid={key: paid})])
            db.execute("UPDATE evidence70 SET body=? WHERE id=?", (_encoded(evidence), req["id"]))
            duration = math.fsum(c["seconds"] for c in evidence["calls"])
            on_time = (time.monotonic() <= req["deadline"] and req["batch"] == current
                       and duration <= req["allowance"]+.1)
            result = dict(ticket=pin, paid=paid, commands=ids, usable=bool(on_time and eligible),
                          evidence=ev.digest(evidence), on_time=on_time)
            db.execute("UPDATE trials SET result=?,proof=? WHERE id=?",
                       (_encoded(result), ev.digest(result), req["id"]))
            return result


class Ticket:
    def __init__(self, controller, request, parent):
        self.controller, self.request, self.parent = controller, request, parent

    @property
    def key(self):
        return self.request["choice"]["key"]

    @property
    def deadline(self):
        return self.request["deadline"]

    def bind(self, record):
        check(record.get("applied", False) is False and
              not any(k in record for k in ("signoff64", "lab65", "search", "candidate")),
              "nonempty decision slot")
        self.controller._bind(self.request)
        record.update(signoff64=deepcopy(self.request["choice"]), status="skipped", applied=False)

    def interrupt(self, record, calls):
        check(all(all(x is None or (ev.number(x) and x>=0)
                      for x in (c["cpu"],c.get("meter_cpu",0))) for c in calls),
              "invalid partial price")
        paid = dict(status="interrupted", gain=None, closed=None, cpu_s=None,
                    observed_cpu_s=math.fsum((c["cpu"] or 0)+(c.get("meter_cpu") or 0)
                                             for c in calls), receipt=ev.digest(record))
        if calls and all(c["complete"] and c["cpu"] is not None and c.get("meter_cpu",0) is not None
                         for c in calls):
            paid["cpu_s"] = paid["observed_cpu_s"]
        evidence = dict(parent=self.parent, calls=calls, record=record, restored=None)
        result = self.controller._settle(self.request, paid,
                                         sorted(c["command_id"] for c in calls), evidence, eligible=False)
        return dict(paid, ticket=result["ticket"], usable=False, on_time=result["on_time"])

    def finish(self, record, *, cpu_s, calls, receipt, restored):
        check(self.request["choice"] == record["signoff64"] and ev.digest(record) == receipt and
              ev.digest(self.parent) == self.request["choice"]["source"], "changed evidence")
        ids = _price(cpu_s, calls)
        if self.request["top"] and "equivalence" in record:
            check(record["equivalence"]["top"] == self.request["top"], "wrong top")
        status, gain, closed = outcome(self.parent, self.request["period"], self.key, record,
                                       calls, restored=restored, apply=self.controller.opts["apply"])
        paid = dict(status=status, gain=gain, closed=closed, cpu_s=cpu_s, receipt=receipt)
        evidence = dict(parent=self.parent, calls=calls, record=record, restored=restored)
        result = self.controller._settle(self.request, paid, ids, evidence,eligible=status!="forecast_stop")
        return dict(paid, ticket=result["ticket"], usable=result["usable"], on_time=result["on_time"])


def ordinary(pipe, worker, jid, name, top, path, options, deadline, record):
    """Run under the existing JobStore claim. A second reversible boundary
    protects an applied layout until the controller also accepts the receipt.
    """
    from . import harness_portfolio52 as port, harness_structural55 as structural
    ctl = pipe._control70
    check(ctl.opts == options, "wrong host authority")
    parent = port.native.observe(path)
    if parent["metrics"]["setup_tns"] >= 0:
        return
    raw = port.ph._read(path/"constraints/constraint.sdc", parent["sdc"])
    period, = re.findall(rb"^set _per ([0-9]+(?:\.[0-9]+)?)\s*$", raw, re.M)
    ps = float(period)
    port.branch._signed(path, parent, ps)
    if options.get("scope") == "registered_mixed":
        files = sorted(parent["rtl"].values())
        family = pipe._rsi50.sources.get(ev.digest([top, files]))
        check(family and family == ctl.profile["targets"].get(ev.digest(sorted(set(files)))),
              "inconsistent family enrollment")
    ticket = ctl.begin(jid, name, parent, ps, deadline, top=top)
    ticket.bind(record)
    token = ctl._ticket.set(ticket.request["id"])
    try:
        guard = port.native.reversible(path) if options["apply"] else nullcontext()
        with guard as keep:
            if ticket.key:
                extra = {}
                if "area92" in options:
                    from . import harness_shadow92 as shadow
                    if worker is pipe:
                        worker=structural._DesignWorker(pipe,jid,name,top,path)
                    worker,extra = shadow.prepare(ticket,worker,path,record)
                structural.execute(worker, jid, top, path, deadline=ticket.deadline, record=record,
                                   key=ticket.key, pins="both", apply=options["apply"], **extra)
            calls = ctl.commands(jid, name, ticket.request["id"])
            live = port.native.observe(path)
            check(live == (record["candidate"] if record["applied"] else parent),
                  "layout changed during settlement")
            pipe._check_cancel(jid)
            pipe._check_design_budget(jid, name)
            if ticket.key and (not calls or any(not c["complete"] for c in calls)):
                # A timeout without a complete wait4 bill is not a free trial.
                record["control70"] = ticket.interrupt(record, calls)
            else:
                record["control70"] = ticket.finish(
                    record, cpu_s=math.fsum(c["cpu"] for c in calls),
                    calls=calls, receipt=ev.digest(record), restored=not record["applied"])
            if record["applied"] and record["control70"]["usable"]:
                keep.append(True)
            elif record["applied"]:
                record.update(applied=False, status="failed", error="late or unmetered trial")
        if not record["applied"]:
            check(port.native.observe(path) == parent, "controller restoration failed")
    except BaseException:
        # A failed or interrupted attempt never gets another allowance. If the
        # journal itself is unavailable the pending reservation remains visible.
        if "control70" not in record:
            try:
                record["control70"] = ticket.interrupt(
                    record, ctl.commands(jid, name, ticket.request["id"]))
            except (OSError, ValueError, sqlite3.Error):
                pass
        raise
    finally:
        ctl._ticket.reset(token)
