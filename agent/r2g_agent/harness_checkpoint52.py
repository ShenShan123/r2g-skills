"""Opt-in research Pipeline: end the common prefix at the *first* signoff.

A signed, dirty checkpoint is usable for research, never a passing job.
No cross-design knowledge is updated while collecting common inputs.
"""
from __future__ import annotations

import math
import re
import resource
import time
from dataclasses import dataclass

from . import pipeline
from .rsi_evidence import check


def applied_period(sdc, requested):
    """Use the actual serialized clock before opening any repair budget."""
    periods = re.findall(rb"(?m)^create_clock -name core_clk -period (\d+(?:\.\d+)?) ", sdc)
    check(len(periods)==1 and len(re.findall(rb'(?m)^[ \t]*create_clock\b',sdc))==1
          and type(requested) in (int,float) and 50<=requested<=100000
          and abs(float(periods[0])-requested)<=min(.005,1e-7*requested+.00006),
          'final SDC period outside tolerance')
    return float(periods[0])


@dataclass(frozen=True)
class Limits:
    implementation: int = 6000
    signoff: int = 4500
    repair: int = 5400

    def __post_init__(self):
        if any(type(t) is not int or t <= 0 for t in (self.implementation, self.signoff, self.repair)):
            raise ValueError("expected positive whole seconds")

    @property
    def prefix_minutes(self):
        return math.ceil((self.implementation + self.signoff) / 60)


class PrefixClock:
    """One clock for implementation including retries, one for first signoff."""
    def __init__(self, limits):
        self.limits = limits
        self.phase = self.end = None

    def remaining(self, stage, now, requested=None):
        phase = "signoff" if stage == "signoff" else "implementation"
        if self.phase != phase:
            check(self.phase is None or self.phase == "implementation", "cannot reopen implementation")
            self.phase, self.end = phase, now + getattr(self.limits, phase)
        left = self.end - now
        if left <= 0:
            raise pipeline.DesignBudgetExpired()
        return min(requested, left) if requested is not None else left


def child_cpu():
    ru = resource.getrusage(resource.RUSAGE_CHILDREN)
    return ru.ru_stime + ru.ru_utime


class CheckpointPipeline(pipeline.Pipeline):
    """Single-use isolated worker. Keep CTS scratch and full design evidence."""
    def __init__(self, store, *, limits=Limits(), workers=1, cores=4, period_ps=125.):
        check(type(period_ps) in (int, float) and 50 <= period_ps <= 100000, "invalid clock")
        self.period_ps = period_ps
        super().__init__(store, workers=workers, cores_per_design=cores, ingest=False,
                         stage_timeout=limits.implementation, keep_intermediate=True,
                         retain_orfs=True)
        self.fixed_cores = True
        self.clock = PrefixClock(limits)
        self.calls = []
        self.first = None
        self._interruption_observer = self._record_interruption
        self._interrupt = None
        self._submitted = False

    def _record_interruption(self, invocation, snapshot):
        self._interrupt = dict(snapshot, execution_id=invocation)

    def submit(self, sources, **kw):
        check(not self._submitted and len(sources) == 1 and kw.get("output") == "signoff"
              and kw.get("platform") == "asap7", "one ASAP7 signoff per isolated worker")
        self._submitted = True
        return super().submit(sources, **kw)

    def _sh(self, jid, name, stage, cmd, project, env=None, timeout=None):
        start = time.monotonic()
        cpu = child_cpu()
        limit = self.clock.remaining(stage, start, timeout)
        self._interrupt = None
        rc = None
        try:
            rc = super()._sh(jid, name, stage, cmd, project, env=env, timeout=limit)
            return rc
        finally:
            self.calls.append(dict(stage=stage, phase=self.clock.phase, rc=rc, limit=limit,
                                   wall=time.monotonic()-start, cpu=child_cpu()-cpu))
            if self._interrupt:
                self.calls[-1]["interrupted_cpu"] = self._interrupt

    def _repair_after_signoff(self, jid, name, pdir, platform, v, *, defer_verdict=False):
        from . import harness_branch50 as branch, harness_pipeline33 as native
        self.first = {"verdict": v, "verified": False}
        try:
            check(self.calls[-1]["stage"] == "signoff" and self.calls[-1]["rc"] == 0,
                  "initial signoff command failed")
            parent = native.observe(pdir)
            receipt = branch._signed(pdir, parent, self.period_ps)
            sdc = pdir / "backend" / parent["run"] / "results" / "6_final.sdc"
            self.first["applied_ps"] = applied_period(branch.ph._read(sdc,parent["applied"]),self.period_ps)
            check(parent["metrics"]["drc_violations"] == v["drc_violations"]
                  and v["dual_clean"] == (v["drc_violations"] == 0), "verdict mismatch")
            self.first.update(parent=parent, signed=receipt, verified=True)
        except (OSError, KeyError, ValueError, TypeError, IndexError) as exc:
            self.first["error"] = repr(exc)[:300]
        usable = self.first["verified"]
        self.store.set_design(jid, name, detail={"first_signoff_verified": usable})
        if not usable or not v["dual_clean"]:
            self._fail(jid, name, "signoff", "已保存首次签核，待分支修复" if usable
                       else "首次签核证据不完整", v)
            return False
        return True
