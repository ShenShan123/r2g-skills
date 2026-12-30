"""Automatic development loop attached to the ordinary Pipeline.

The host enrolls eligible sources in advance. A submit request cannot grant
itself an experiment, edit the verification conditions or raise the budget.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
from contextvars import ContextVar
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
import sqlite3
import time

from . import (harness_branch50 as branch, harness_cycle50 as cycle,
               harness_intake32 as intake, harness_pipeline33 as native,
               harness_release50 as release, rsi_evidence as ev)
from .paths import r2g_home
from .rsi_evidence import check
from . import harness_strategy49 as pricing, harness_mechanism42 as mechanism, harness_review50 as review

_CURRENT = ContextVar('r2g_rsi50_attempt', default=None)
LOG = logging.getLogger(__name__)
RECOVERABLE = (OSError, ValueError, KeyError, TypeError, AttributeError, sqlite3.Error, OverflowError)


def scope_id(period_ps, *, targeted=False, challenge=False):
    package = Path(__file__).parent
    modules = ('harness_release50','harness_cycle50','harness_branch50','harness_runtime50',
               'harness_joint','harness_forge','harness_pipeline33','harness_guidance43',
               'harness_timing36','harness_promotion','harness_strategy49','rsi_evidence','pipeline',
               'harness_memory40','harness_physical','harness_intake32','harness_ledger39','harness_specialists29',
               'rsi_context','tools','subagents','harness_entry48','harness_mechanism42',
               'harness_review50','harness_joint42','harness_eco49','harness_macro45')
    if targeted:
        modules += ('harness_learning51',)
    if challenge:
        modules += ('harness_challenge59',)
    return ev.digest(dict(platform='asap7', period=float(period_ps), clock='fixed', macro_count=0,
        drc=branch.DRC, lvs=branch.LVS, corner='RVT_FF',model=os.getenv('R2G_RSI_MODEL_ID','bounded-v1'),
        modules={m:sha256((package/(m+'.py')).read_bytes()).hexdigest() for m in modules}))


class Runtime:
    def __init__(self):
        self.root = Path(os.environ.get('R2G_RSI_HOME') or r2g_home()/'rsi50').resolve()
        self.mode = os.environ['R2G_RSI_MODE']
        proposer = os.environ.get('R2G_RSI_PROPOSER', 'classic')
        check(proposer in ('classic', 'family51'), 'unsupported RSI proposer')
        self.targeted = proposer == 'family51'
        challenge = os.environ.get('R2G_RSI_CHALLENGE59', '0')
        check(challenge in ('0','1'), 'unsupported challenge policy')
        self.challenge = challenge == '1'
        check(self.mode in ('observe','auto'), 'unknown R2G_RSI_MODE')
        self.budget = float(os.environ.get('R2G_RSI_BUDGET_S','0'))
        self.sources = {}
        if self.mode == 'auto':
            check(ev.number(self.budget) and self.budget>0,'set an RSI quality-exploration budget in seconds')
            source = Path(os.environ['R2G_RSI_FAMILIES'])
            self.sources = cycle.enrolled(json.loads(source.read_bytes()))
        self.policy = 'rsi50-'+ev.digest([str(self.root),self.mode,self.sources,self.budget,
                                         scope_id(0,targeted=self.targeted,challenge=self.challenge)])

    @contextmanager
    def observe(self, pipe, jid, name, path, platform, output):
        attempt = Attempt(self,pipe,jid,name,path,platform,output)
        token = _CURRENT.set(attempt)
        done = False
        try:
            yield
            done = True
        finally:
            _CURRENT.reset(token)
            try:
                attempt.finish(done)
            except RECOVERABLE:
                LOG.exception('RSI delivery audit failed. No permission to promote')

    def after_signoff(self):
        task = _CURRENT.get()
        if task is not None:
            if task.preflight and task.preflight['kind']=='mixed':
                task.review_mixed()
                return
            task.after_signoff()

    def before_repair(self):
        task = _CURRENT.get()
        if task is None or self.mode!='auto':
            return
        from . import rtl_search
        try:
            detail = task.pipe.store.design(task.jid,task.name)['detail']
            task.preflight = review.before(task,detail,lambda:rtl_search.macro_catalog(task.platform))
            if task.preflight:
                task.pipe.store.set_design(task.jid,task.name,detail={'review50':task.preflight})
                task.repair_start = time.monotonic()
        except RECOVERABLE as exc:
            task.preflight = dict(kind='mixed',status='unverified_input',error=str(exc)[:120],auto_apply=False)
            task.pipe.store.set_design(task.jid,task.name,detail={'review50':task.preflight})

    def claim_mixed(self,pipe,jid,name,path,options):
        """Allow a separate operator-authorized attempt on a registered mixed task only.

        Such tasks never enter setup-only release voting, even on rejection.
        Keep their observations separate from the ordinary physical repair.
        """
        task = _CURRENT.get()
        if (self.mode!="auto" or task is None or task.host is not self or task.pipe is not pipe
                or task.jid!=jid or task.name!=name or task.path!=path or task.ticket is not None
                or options.get("scope")!="registered_mixed"):
            return False
        pre = task.preflight or {}
        if (pre.get("kind")!="mixed" or "original" not in pre or "structural_owner" in pre
                or not pre.get("family") or pre.get("job")!=jid):
            return False
        if native.observe(path)!=pre["original"]:
            return False
        pre["structural_owner"]=ev.digest(options)
        task.record["structural_owner"]=pre["structural_owner"]
        return True

    def command(self,stage,seconds):
        task = _CURRENT.get()
        if task is not None and stage in ('flow','signoff') and not task.ticket:
            task.calls.append(dict(stage=stage,wall=seconds))

    def advice(self,record,*,job=None):
        """Only the exact live guide, never job-provided prose or a trial."""
        if self.mode!='auto' or not record:
            return None
        try:
            ticket = record['ticket']
            if (ticket['role']!='active' or not ticket['version'] or
                    job is not None and ticket['job']!=job):
                return None
            parent = record['parent']
            scope = scope_id(record['period_ps'],targeted=self.targeted and record['period_ps']==125.,
                             challenge=self.challenge)
            if (scope!=record['scope'] or ev.digest(parent)!=ticket['parent']
                    or not (self.root/scope/'cycle.sqlite').is_file()):
                return None
            from .harness_admin50 import _Existing
            obj = _Existing(self.root,scope)
            with closing(obj.connect()) as db:
                db.execute('BEGIN')
                s = obj._read(db)
                if s['active']!=ticket['version'] or s['generation']!=ticket['generation']:
                    return None
                if s['pending'].get(ticket['id'])==ticket:
                    if record.get('delivered'):
                        return None
                else:
                    body = {k:v for k,v in record.items() if k not in ('outcome','transition')}
                    proof = ev.digest(body)
                    if proof not in s['receipts'] or proof!=record['outcome']['receipt']:
                        return None
                    obj._audit(db,s)
                    events = (json.loads(row[0]) for row in db.execute('SELECT body FROM journal'))
                    if not any(e['kind']=='finish' and e['ticket']==ticket
                               and e['outcome']==record['outcome'] for e in events):
                        return None
                if ev.digest(parent['metrics'])!=ticket['metrics']:
                    return None
                card = obj.load(db,s['active'])
                action = release.resolve(card,parent['metrics'],remaining_s=490)
                if action:
                    return dict(version=card['version'],guide=action['guide'])
        except RECOVERABLE:
            return None


class Attempt:
    def __init__(self, host, pipe, jid, name, path, platform, output):
        self.host, self.pipe, self.jid, self.name = host, pipe, jid, name
        self.path, self.platform, self.output = Path(path), platform, output
        self.started = time.monotonic()
        self.calls = []
        self.preflight = None
        self.ticket = self.result = self.action = None
        self.record = {'mode':host.mode, 'role':'observe'}

    def save(self, msg):
        self.pipe.store.set_design(self.jid,self.name,detail={'rsi50':self.record})
        self.pipe.store.event(self.jid,self.name,'repair','info','RSI · '+msg)

    def review_mixed(self):
        if 'original' not in self.preflight:
            return
        try:
            seconds=time.monotonic()-self.repair_start
            new=native.observe(self.path)
            ps=self.preflight['period_ps']
            proof=branch._signed(self.path,new,ps)
            group=[scope_id(ps),'mixed-review']
            if 'structural_owner' in self.preflight:
                group.append(self.preflight['structural_owner'])
            scope=ev.digest(group)
            obj=cycle.Cycle(self.host.root,scope=scope,budget_s=self.host.budget)
            result=review.compare(obj,self.preflight,new,proof,seconds)
        except RECOVERABLE as exc:
            result=dict(self.preflight,status='unverified_pair',error=str(exc)[:160])
        self.pipe.store.set_design(self.jid,self.name,detail={'review50':result})
        self.record.update(skipped='separate_joint_review')
        self.save('已复核混合违例，结果单独记账，不参与纯时序策略的版本切换')

    def prepare(self):
        detail = self.pipe.store.design(self.jid,self.name)['detail']
        acq = detail.get('acquisition') or {}
        size = detail.get('sizing') or {}
        count = acq.get('macro_count', (size.get('macros') or {}).get('count',
                       0 if size and detail.get('macros')==[] else None))
        if type(count) is not int or count!=0 or detail.get('resumed_after_start') or detail.get('restarts'):
            return 'ineligible_or_resumed'
        spec = self.pipe.store.job(self.jid)['spec']
        period = (spec.get('params') or {}).get('period_ns')
        if not ev.number(period) or period<=0:
            return 'not_fixed_clock'
        self.period = float(period)*1000
        parent = native.observe(self.path)
        m = parent['metrics']
        if not release._in_scope(m):
            return 'outside_setup_scope'
        hashes = sorted(parent['rtl'].values())
        family = self.host.sources.get(ev.digest([detail['top'],hashes]))
        if not family:
            return 'not_enrolled'
        signed = branch._signed(self.path,parent,self.period)
        self.initial = time.monotonic()-self.started
        self.parent = parent
        targeted = getattr(self.host,'targeted',False) and self.period==125.
        challenge = getattr(self.host,'challenge',False)
        scope = scope_id(self.period,targeted=targeted,challenge=challenge)
        self.cycle = cycle.Cycle(self.host.root,scope=scope,budget_s=self.host.budget,
                                 targeted=targeted,challenge=challenge)
        deadline = self.pipe._check_design_budget(self.jid,self.name)
        remaining = (max(0.,deadline-time.time()-(30 if self.output=='signoff' else 300))
                     if deadline else 980. if challenge else 490.)
        self.record.update(parent=parent,source=family,period_ps=self.period,scope=scope,
                           initial_s=self.initial,original=signed)
        self.record['diagnosis42'] = mechanism.stage(parent,remaining_s=remaining)
        x = pricing.ticket(self.jid,dict(family=family),parent,self.calls)
        pair = self.cycle.begin(family,hashes,m,job=[self.jid,self.name],price_input=x,
                                remaining_s=remaining,parent=ev.digest(parent),
                                signed_digest=ev.digest(signed) if challenge else None)
        if not pair:
            return 'already_seen_or_not_admitted'
        self.ticket, self.action = pair
        self.record.update(role=self.ticket['role'],ticket=self.ticket,action=self.action)
        return None

    def after_signoff(self):
        if self.host.mode!='auto' or self.platform!='asap7':
            return
        try:
            why = self.prepare()
        except RECOVERABLE as exc:
            self.record.update(skipped='unsupported_or_invalid', error=str(exc)[:200])
            self.save('保留原有签核结果，本次没有可核验的试验入口')
            return
        if why:
            self.record.update(skipped=why)
            self.save('保持原流程 · '+why)
            return
        if not self.action:
            self.save('记录尚未收敛的时序问题')
            return
        active = self.ticket['role']=='active'
        self.save(('试用已验证版本 ' if active else '隔离验证候选版本 ')+self.ticket['version'][:12])
        self.pipe._stage(self.jid,self.name,'repair','RSI · 验证布线与签核结果')
        if 'shadow59' in self.action:
            # Run first and always restore. Only the incumbent may request a
            # delivery permit. Cycle.end rechecks both proofs and the revision.
            shadow = self.action['shadow59']
            self.record['shadow59'] = branch.run(self.pipe,self.jid,self.name,self.path,self.parent,
                shadow['program'],limit_s=shadow['limit_s'],keep=False,period_ps=self.period)
            check(self.record['shadow59']['kept'] is False and native.observe(self.path)==self.parent,
                  'challenger did not restore the signed parent')
            self.pipe._check_cancel(self.jid)
            self.pipe._check_design_budget(self.jid,self.name)
        def still_active():
            selected = native.observe(self.path)
            check(native.decide(self.parent,self.parent,selected)['accepted'],'unconfirmed commitment')
            self.record['permit'] = self.cycle.authorize(self.ticket,ev.digest(selected))
            return bool(self.record['permit'])
        self.result = branch.run(self.pipe,self.jid,self.name,self.path,self.parent,
            self.action['program'],limit_s=self.action['limit_s'],keep=active,
            period_ps=self.period,keep_if_active=still_active)
        a = self.result
        check(a['parent']==self.ticket['parent'] and
              ev.digest({k:v for k,v in a.items() if k!='proof'})==a['proof'], 'unbound result')
        if a['verified']:
            check(a['hook']==self.action['files'][self.action['hook']], 'wrong executed script')
            verdict = native.decide(self.parent,self.parent,a['candidate'])
            check(all(a[k]==verdict[k] for k in verdict), 'unconfirmed branch decision')
        self.record['result'] = a
        if a['kept']:
            from .pipeline import signoff_verdict
            sign = signoff_verdict(self.path)
            check(sign['dual_clean'] and a['verified'] and a['accepted'] and
                  self.record['permit']==ev.digest([self.cycle.scope,self.ticket,ev.digest(a['candidate'])]),
                  'unverified replacement')
            self.pipe.store.set_design(self.jid,self.name,detail={'signoff':sign})
        self.save('采用改善后的版本' if a['kept'] else '已恢复原签核版本')

    def finish(self, normal):
        if not self.ticket:
            return
        t, a = self.ticket, self.result or {}
        selected = a.get('candidate') if a.get('kept') else self.parent
        delivered = False
        reason = None
        row = self.pipe.store.design(self.jid,self.name)
        if normal and row['status']=='passed':
            try:
                check(native.observe(self.path)==selected, 'different delivered layout')
                if self.output!='signoff':
                    self.record['dataset'] = verified_dataset(self.path,self.output,row['detail'],selected)
                delivered = True
            except RECOVERABLE as exc:
                reason = str(exc)[:180]
        else:
            reason = 'interrupted_or_failed_delivery'
        self.record.update(delivered=delivered, selected=selected['run'], reason=reason)
        outcome = dict(delivered=delivered,metrics=self.parent['metrics'],initial_s=self.initial,
            verified=a.get('verified',not self.action), accepted=a.get('accepted',False),
            gain=a.get('gain',0.),kept=a.get('kept',False),reason=reason or a.get('error') or a.get('risks'),
            charge_s=a.get('seconds',t['limit_s']), receipt=ev.digest(self.record))
        if self.cycle.challenge:
            outcome['wall_s59'] = time.monotonic()-self.started
            if self.action:
                outcome.update(primary59=a, parent59=self.parent)
                if 'shadow59' in t:
                    outcome['shadow59'] = self.record.get('shadow59')
        if a.get('verified') and not a['accepted']:
            outcome['conflict'] = dict(hook=t['hook'],program=self.action['program'],
                                      metrics=a['candidate']['metrics'])
        verdict = self.cycle.end(t,outcome)
        self.record.update(outcome=outcome, transition=verdict)
        self.save('本次裁决 · '+verdict['result'])


def verified_dataset(path, output, detail, selected):
    counts = detail.get('verify',{})
    passed,total = counts.get('passed'),counts.get('total')
    check(type(passed) is int and type(total) is int and 0<passed==total
          and not any(counts.get(k) for k in ('failed','failed_checks','skipped'))
          and output in ('graph','image') and detail.get('output','graph')==output, 'unverified dataset')
    snap = intake._snapshot(path,'asap7')
    check(snap['run']==selected['run'] and snap['gds']==selected['metrics']['gds'],
          'different dataset layout')
    proof = intake._verified(path,output,snap)
    check(proof['checks']==total,'different verification count')
    return proof
