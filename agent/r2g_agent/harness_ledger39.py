"""Optional, local-only R39 evidence and development release journal.

Raw jobs keep their original semantics. The journal never edits a job, a
knowledge base or a policy. Only a whole attempt is billed; stage/arm costs
are observations within it. SHA digests detect changed files, not forgery
by an untrusted filesystem owner.
"""
from __future__ import annotations

from contextlib import closing, contextmanager, nullcontext
from copy import copy
from contextvars import ContextVar
from hashlib import sha256
import json
import logging
import math
from pathlib import Path
import sqlite3
import time
import uuid

from .rsi_evidence import HEX, digest, number as _finite

_LOG = logging.getLogger(__name__)
_CURRENT = ContextVar("r2g_receipts39", default=None)
_IDS = ("namespace", "job", "case", "attempt", "kind", "key")


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _json(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))


def intent(platform, output, *, clock="fixed", period_ps=None, macro_count=None,
           macro_gds=None, toolset=None, **extra):
    """A missing period means not measured yet, never permission to relax it."""
    _require(platform and output in ("signoff", "graph", "image", "rtl", "implementation")
             and clock in ("fixed", "search"), "unknown task or clock intent")
    _require(period_ps is None or (_finite(period_ps) and period_ps > 0), "invalid clock")
    _require((macro_count is None or type(macro_count) is int and macro_count >= 0)
             and (macro_gds is None or type(macro_gds) is bool), "invalid macro census")
    return dict(platform=platform, output=output, clock=clock, period_ps=period_ps,
                macro_count=macro_count, macro_gds=macro_gds, toolset=toolset, **extra)


def assess(spec, metrics, *, actual_period_ps=None, verify=None):
    """Three independent outcomes. None means evidence is incomplete, never a pass."""
    spec = intent(**spec)
    fixed = spec["clock"] == "fixed"
    requested = spec["period_ps"]
    clock_ok = None
    if _finite(actual_period_ps) and actual_period_ps > 0:
        if not fixed:
            clock_ok = True
        elif requested is not None:
            clock_ok = math.isclose(actual_period_ps, requested, abs_tol=1e-9, rel_tol=0)
    drc = metrics.get("drc_violations")
    lvs = metrics.get("lvs")
    dirty = (type(drc) is int and drc > 0 or metrics.get("drc") in ("fail", "failed", "violations")
             or lvs in ("fail", "failed", "mismatch", "mismatches"))
    clean = (type(drc) is int and drc == 0 and lvs == "clean"
             and metrics.get("drc", "clean") == "clean" and not metrics.get("drc_rules")
             and metrics.get("dual_clean", True) is True)
    dual = False if dirty else True if clean else None
    has_layout = all(isinstance(metrics.get(k), str) and HEX.fullmatch(metrics[k])
                     for k in ("gds", "report"))
    complete_macro = ((spec["macro_count"] == 0 and not metrics.get("blackboxed_macros"))
                      or (spec["macro_count"] and spec["macro_gds"] is True
                          and metrics.get("blackboxed_macros") == []))
    physical = dual if (has_layout and complete_macro) or dual is False else None

    values = [metrics.get(side+"_"+k) for side in ("setup", "hold")
              for k in ("wns", "tns", "violating_endpoints")]
    timing = None
    if any(_finite(x) and (x > 0 if i % 3 == 2 else x < 0) for i, x in enumerate(values)):
        timing = False
    elif (all(_finite(x) for x in values) and all(values[j] < 1e30 for j in (0, 3))
          and all(values[j] == 0 for j in (1, 4))
          and all(type(values[j]) is int and values[j] == 0 for j in (2, 5))):
        if clock_ok is True and metrics.get("constrained") is True:
            timing = True
    if clock_ok is False:
        timing = False

    delivery = "not_requested"
    if spec["output"] in ("graph", "image"):
        delivery = "unknown"
        if verify is not None:
            n, ok = verify.get("total"), verify.get("passed")
            if verify.get("failed_checks") or verify.get("failed") is True:
                delivery = "failed"
            elif type(n) is int and type(ok) is int and n > 0 and 0 <= ok <= n:
                delivery = "verified" if n == ok else "failed"
    return dict(clock_allowed=clock_ok, drc_lvs=dual, physical_pass=physical,
                timing_closed=timing, delivery_verified=delivery,
                partial_layout=(dual is True and physical is None))


class _Database:
    @contextmanager
    def _db(self):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db


class Ledger(_Database):
    """Append-only receipts for one local controller. Transactions span no external work."""

    def __init__(self, root):
        self.root = Path(root) / "ledger39"
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._transaction = None
        self.path = self.root / "evidence.sqlite"
        with self._db() as db:
            db.execute("CREATE TABLE IF NOT EXISTS receipts ("
                       "id TEXT PRIMARY KEY, kind TEXT NOT NULL, data TEXT NOT NULL, checksum TEXT NOT NULL)")
            db.execute("CREATE INDEX IF NOT EXISTS by_kind ON receipts(kind)")

    @contextmanager
    def offline_import(self):
        """Commit one sealed batch atomically. Never hold this across an EDA job."""
        _require(self._transaction is None, "nested import")
        with self._db() as db:
            target = copy(self)
            target._transaction = db
            yield target

    @staticmethod
    def _decode(rec):
        key, kind, data, checksum = rec
        row = json.loads(data)
        _require(digest(row) == checksum and row["evidence_id"] == key and kind == row["kind"]
                 and digest([row[k] for k in _IDS]) == key, "corrupt receipt")
        return row

    def _write(self, row):
        _require(all(type(row[k]) is str and row[k] for k in _IDS), "missing receipt identity")
        for k in ("seconds", "cpu"):
            value = row.get(k)
            _require(value is None or _finite(value) and value >= 0, "invalid "+k)
        key = digest([row[k] for k in _IDS])
        frozen = dict(row, billable=row["kind"] == "result", evidence_id=key)
        payload = _json(frozen)
        with self._db() if self._transaction is None else nullcontext(self._transaction) as db:
            item = db.execute("SELECT * FROM receipts WHERE id=?", (key,)).fetchone()
            if item:
                _require(_json(self._decode(item)) == payload, "conflicting receipt")
            else:
                db.execute("INSERT INTO receipts VALUES(?,?,?,?)",
                           (key, row["kind"], payload, digest(frozen)))
        return key

    def start(self, namespace, job, case, family, *, attempt="1", version="baseline",
              intent=None, **extra):
        if intent is not None:
            intent = _validate_intent(**intent)
        base = dict(namespace=namespace, job=job, case=case, family=family, attempt=attempt,
                    version=version)
        _require(all(isinstance(v, str) and v for v in base.values()), "invalid job context")
        session = _Session(self, base)
        session._append("start", "begin", dict(intent=intent, **extra))
        return session

    def events(self, kind=None):
        query = "SELECT * FROM receipts" + (" WHERE kind=?" if kind else "") + " ORDER BY rowid"
        with closing(sqlite3.connect(self.path, timeout=5)) as db:
            return [self._decode(row) for row in db.execute(query, (kind,) if kind else ())]

    def bill(self):
        data = self.events()
        results = [item for item in data if item["billable"]]
        def total(k):
            return math.fsum(i[k] for i in results) if all(i[k] is not None for i in results) else None
        return dict(attempts=len(results), unfinished=sum(r["kind"] == "start" for r in data)-len(results),
                    seconds=total("seconds"), cpu=total("cpu"))


_validate_intent = intent


class _Session:
    def __init__(self, ledger, base):
        self._ledger = ledger
        self._base = base

    def _append(self, kind, key, fields):
        _require(not (set(fields) & (set(self._base) | {"kind", "key", "billable", "evidence_id"})),
                 "reserved receipt field")
        row = dict(self._base, kind=kind, key=key, **fields)
        if kind == "arm" and "arm_version" in fields:
            row["version"] = fields["arm_version"]
        return self._ledger._write(row)

    def record(self, kind, key, **fields):
        _require(kind not in ("start", "result"), "use start/finish")
        return self._append(kind, key, fields)

    def finish(self, status, *, seconds, cpu=None, **fields):
        _require(isinstance(status, str) and status and seconds is not None, "missing terminal data")
        return self._append("result", "end", dict(status=status, seconds=seconds, cpu=cpu, **fields))


class DevelopmentVersions(_Database):
    """Development bindings only. No authorization to publish or execute.

    A trusted host supplies an independently pinned decision and the revision
    seen before the review. Rejected drafts are kept only as review evidence.
    Existing workspaces remain read-only. No format shares another's HEAD.
    """

    def __init__(self, root):
        self.root = Path(root) / "ledger39"
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = self.root / "versions.sqlite"
        with self._db() as db:
            db.execute("CREATE TABLE IF NOT EXISTS docs"
                       "(bucket TEXT, hash TEXT, data TEXT NOT NULL, PRIMARY KEY(bucket,hash))")
            db.execute("CREATE TABLE IF NOT EXISTS bindings"
                       "(scope TEXT PRIMARY KEY, revision TEXT NOT NULL, candidate TEXT)")


    @staticmethod
    def _get(db, bucket, key):
        item = db.execute("SELECT data FROM docs WHERE bucket=? AND hash=?", (bucket, key)).fetchone()
        _require(item, "missing "+bucket)
        doc = json.loads(item[0])
        _require(digest(doc) == key, "changed "+bucket)
        return doc

    @classmethod
    def _put(cls, db, bucket, doc):
        key = digest(doc)
        db.execute("INSERT OR IGNORE INTO docs VALUES(?,?,?)", (bucket, key, _json(doc)))
        cls._get(db, bucket, key)
        return key

    def archive(self, kind, source, *, expected):
        """Import verified metadata. A legacy pointer is never an active binding."""
        if kind == "workspace":
            from .harness_workspace import load
            history, head = load(source, audit=True)
            _require(expected == head, "different old workspace")
            doc = {"head": head, "rows": history.rows, "events": history.events}
        elif kind == "review38":
            from .harness_cycle38 import current
            doc = current(source, expected)
            _require(doc is not None, "empty old review")
        elif kind == "model":
            doc = json.loads(Path(source).read_bytes())
            _require(digest(doc) == expected, "different old model")
        else:
            raise ValueError("unknown archive")
        with self._db() as db:
            return self._put(db, "archive."+kind, doc)

    def draft(self, scope, payload):
        _require(isinstance(scope, dict) and scope and isinstance(payload, dict) and payload,
                 "empty version scope or payload")
        with self._db() as db:
            return self._put(db, "candidate", dict(scope=scope, payload=payload))

    @classmethod
    def _binding(cls, db, scope):
        row = db.execute("SELECT revision,candidate FROM bindings WHERE scope=?", (digest(scope),)).fetchone()
        if row is None:
            return dict(revision="", candidate=None, payload=None)
        rev, candidate = row
        event = cls._get(db, "binding", rev)
        review = cls._get(db, "review", event["review"])
        _require(event["scope"] == scope and event["active"] == candidate
                 and review["previous"] == event["previous"] and review["scope"] == digest(scope),
                 "changed binding")
        payload = None
        if candidate is not None:
            proposal = cls._get(db, "candidate", candidate)
            _require(proposal["scope"] == scope, "incompatible binding")
            payload = proposal["payload"]
        return dict(revision=rev, candidate=candidate, payload=payload)

    def pin(self, scope):
        """Returns a detached snapshot. A new tool/model/scope must qualify separately."""
        with self._db() as db:
            return self._binding(db, scope)

    def review(self, decision, *, expected_digest):
        """Consume a *host* verdict. Edits cannot approve themselves.

        Only development_only can change the available version. Rollback
        retires it, restoring the previous approved, non-retired candidate.
        """
        _require(expected_digest == digest(decision)
                 and decision.get("production_authorized") is False, "unsealed decision")
        status = decision["status"]
        _require(status in ("development_only", "defer", "reject", "rollback"), "invalid verdict")
        key = decision["candidate"]
        with self._db() as db:
            draft = self._get(db, "candidate", key)
            scope = draft["scope"]
            pin = self._binding(db, scope)
            previous = pin["revision"]
            if previous and self._get(db, "binding", previous)["review"] == expected_digest:
                return pin
            _require(decision["previous"] == previous and decision["scope"] == digest(scope),
                     "stale or incompatible review")
            active = pin["candidate"]
            if status == "development_only":
                receipts = decision.get("receipts")
                _require(decision.get("blocked") == [] and decision.get("missing") == []
                         and isinstance(receipts, list) and receipts and
                         all(isinstance(x, str) and HEX.fullmatch(x) for x in receipts)
                         and len(set(receipts)) == len(receipts)
                         and all(decision.get("gates", {}).get(k, {}).get("passes") is True
                                 for k in ("selection", "holdout")), "incomplete review")
                _require(not db.execute("SELECT 1 FROM docs WHERE bucket='retired' AND hash=?",
                                        (key,)).fetchone(), "retired candidate")
                active = key
            elif status == "rollback":
                _require(active == key, "can only withdraw the pinned policy")
                self._put(db, "retired", draft)
                tip = previous
                active = None
                while tip:
                    event = self._get(db, "binding", tip)
                    prior = event["active"]
                    if prior and not db.execute("SELECT 1 FROM docs WHERE bucket='retired' AND hash=?",
                                                (prior,)).fetchone():
                        active = prior
                        break
                    tip = event["previous"]
            else:
                _require(key != active, "a regressing active candidate requires rollback")
                if status == "reject":
                    self._put(db, "retired", draft)
            review = self._put(db, "review", decision)
            revision = self._put(db, "binding", dict(scope=scope, previous=previous, review=review, active=active))
            db.execute("INSERT OR REPLACE INTO bindings VALUES(?,?,?)", (digest(scope), revision, active))
            return self._binding(db, scope)


def _signed_result(project, platform):
    """Use the manifest's own run. No scanning for a plausible last report."""
    from .harness_intake32 import _snapshot
    from .harness_physical import _read
    path = Path(project)
    snap = _snapshot(path, platform)
    proof = json.loads(_read(path/"reports/signoff_manifest.json", snap["manifest"]))
    lvs = json.loads(_read(path/"reports/lvs.json", proof["reports"]["lvs.json"]["sha256"]))
    clock = json.loads(_read(path/"reports/timing_check.json",
                            proof["reports"]["timing_check.json"]["sha256"]))
    unit = clock["time_unit_ns"]
    period = clock.get("clock_period")
    metrics = dict(snap["metrics"], gds=snap["gds"], report=snap["manifest"],
                   blackboxed_macros=lvs.get("blackboxed_macros"),
                   setup_wns=clock["wns"], hold_wns=clock["hold_wns"],
                   constrained=clock["tier"] != "unconstrained", time_unit_ns=unit)
    if Path(snap["run"]).name == snap["run"]:
        sta_file = path/"backend"/snap["run"]/"logs/6_report.json"
        if sta_file.is_file():
            try:
                sta = json.loads(_read(sta_file))
                if all(sta.get("finish__timing__"+side+"__"+tag) == metrics[side+"_"+k]
                       for side in ("setup", "hold") for tag, k in (("ws", "wns"), ("tns", "tns"))):
                    for side in ("setup", "hold"):
                        metrics[side+"_violating_endpoints"] = sta.get(
                            "finish__timing__drv__"+side+"_violation_count")
                    metrics.update(area=sta.get("finish__design__instance__area__stdcell"),
                                   power=sta.get("finish__power__total"),
                                   leakage=sta.get("finish__power__leakage__total"))
            except (ValueError, OSError, TypeError):
                pass  # Per-endpoint counts and PPA remain unknown.
    return metrics, (period * unit * 1000 if _finite(period) else None), snap["sdc"]


class _Observer:
    """One actual Pipeline invocation. UUID changes only on an actual re-execution."""
    def __init__(self, root, pipeline, jid, name, project, platform, output, top):
        spec = pipeline.store.job(jid)["spec"]
        detail = pipeline.store.design(jid, name)["detail"]
        params = spec.get("params") or {}
        period = params.get("period_ns")
        policy = spec.get("worker_policy") or "baseline"
        # The ordinary API has no frequency-search mode. Even binned
        # defaults are pinned to the chosen period once sizing is complete.
        self.spec = intent(platform, output, period_ps=float(period)*1000 if period else None,
                           filters=spec.get("filters", {}), params=params, toolset={"worker": policy})
        self.store, self.jid, self.name, self.project = pipeline.store, jid, name, Path(project)
        origin = next((s for s in spec.get("sources", []) if s.get("path") == detail.get("source")), {})
        family = detail.get("family") or origin.get("family") or "unknown"
        self.session = Ledger(root).start("pipeline", jid, name, family,
            attempt=uuid.uuid4().hex, version=policy, intent=self.spec, top=top,
            parent_job=spec.get("retry_of"), source_id=detail.get("acquisition_key"),
            resumed=bool(detail.get("resumed_after_start") or detail.get("restarts")))
        self.started = time.monotonic()
        self.frozen = False
        self.initial_sdc = None
        self.recorded_commands = 0

    def lock_inputs(self):
        if self.frozen:
            return
        detail = self.store.design(self.jid, self.name)["detail"]
        sizing = detail.get("sizing") or {}
        acq = detail.get("acquisition") or {}
        macros = sizing.get("macros") or {}
        count = acq.get("macro_count")
        if count is None:
            count = macros.get("count", 0 if sizing and detail.get("macros") == [] else None)
        views = acq.get("physical")
        masters = acq.get("masters") or macros.get("masters")
        have_gds = (set(masters) <= set(views)) if masters and isinstance(views, list) else None
        period = sizing.get("period_ns")
        if self.spec["period_ps"] is None and _finite(period):
            self.spec["period_ps"] = period*1000
        self.spec.update(macro_count=count, macro_gds=have_gds)
        file = self.project/"constraints/constraint.sdc"
        if file.is_file() and not file.is_symlink():
            self.initial_sdc = sha256(file.read_bytes()).hexdigest()
        self.session.record("inputs", "sized", intent=self.spec, sdc=self.initial_sdc,
                            cells=sizing.get("cells"), masters=masters, testbench=acq.get("has_testbench"))
        self.frozen = True

    def checkpoint(self):
        d = self.store.design(self.jid, self.name)["detail"]
        self.session.record("checkpoint", "before_ingest", signoff=d.get("signoff"),
                            repair_count=len(d.get("repair") or ()),
                            verification_pending=self.spec["output"] in ("graph", "image"))

    def finish(self):
        seconds = time.monotonic()-self.started
        job = self.store.design(self.jid, self.name)
        detail = job["detail"]
        verified = detail.get("verify") if job["status"] == "passed" else None
        if detail.get("failed_stage") in ("graph", "verify"):
            verified = {"failed": True}
        metrics = dict(detail.get("signoff") or {})
        record = detail.get("rsi33") or {}
        period = sdc = None
        # An earlier attempt's clean files cannot certify a failed rerun.
        if self.frozen and (job["status"] == "passed" or detail.get("failed_stage") in ("graph", "verify")):
            try:
                metrics, period, sdc = _signed_result(self.project, self.spec["platform"])
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                pass
        if detail.get("macro_scope", {}).get("signoff_supported") is False:
            self.spec["macro_gds"] = False
            metrics.pop("gds", None)
        checks = assess(self.spec, metrics, actual_period_ps=period, verify=verified)
        if not sdc or not self.initial_sdc or self.initial_sdc != sdc:
            checks["timing_closed"] = False if (sdc and self.initial_sdc) else None
        self.session.finish(job["status"], seconds=seconds, stage=job["stage"],
                            wall_scope="attempt_including_queue", metrics=metrics, outcome_checks=checks,
                            reason=detail.get("failed_stage"), applied_sdc=sdc, period_ps=period,
                            action=record.get("refinement"), outcome=record.get("timing_outcome"),
                            selected=record.get("selected"), receipt=digest(record) if record else None,
                            completed_commands=self.recorded_commands)


def _optional(method, *args, **kwargs):
    try:
        return method(*args, **kwargs)
    except Exception as exc:
        # Recording must not change an ordinary design's verdict, or mask a
        # cancellation / worker exception. Never write raw commands to logs.
        _LOG.warning("R39 evidence incomplete (%s)", type(exc).__name__)
        return None


@contextmanager
def observing(*args):
    observer = _optional(_Observer, *args)
    token = _CURRENT.set(observer)
    try:
        yield
    finally:
        _CURRENT.reset(token)
        if observer:
            _optional(observer.finish)


def observe_stage(stage):
    obs = _CURRENT.get()
    if obs:
        if stage == "flow":
            _optional(obs.lock_inputs)
        elif stage == "ingest":
            _optional(obs.checkpoint)


def observe_command(invocation, stage, command, seconds, rc):
    obs = _CURRENT.get()
    if obs:
        # Never ingest arbitrary argv, shell text or filesystem paths.
        executable = Path(str(command[0])).name
        if len(command) > 1 and str(command[1]).endswith((".sh", ".py")):
            executable = Path(str(command[1])).name
        stored = _optional(obs.session.record, "stage", invocation, stage=stage,
                           command=executable, seconds=seconds, cpu=None, rc=rc)
        if stored:
            obs.recorded_commands += 1
