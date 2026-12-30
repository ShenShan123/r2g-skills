"""R47.2 development worker. A fixed safety policy surrounds a learned probe order."""
from __future__ import annotations

import logging
import sqlite3
import tempfile
import time
from pathlib import Path
from . import (harness_pipeline33 as native, harness_rescue47 as rescue,
               harness_experience47 as learn, rsi_evidence as ev)

VERSION = 'rsi-complement-47.2'
ERRORS = (OSError, ValueError, KeyError, TypeError, sqlite3.Error)


def identity(parent):
    return ev.digest(sorted(set(parent['rtl'].values())))


def schedule(state, history, context):
    """Freeze both branches of the early-stop decision before the first probe."""
    ev.check(set(state['options']) == {rescue.FULL, rescue.TIP}, 'require both alternatives')
    return [learn.decision(state, history, context, limit=n) for n in (1, 2)]


def explore(parent, ordinary, state, programs, history, context, measure):
    """The callback is the only way to obtain a new result. No visibility into unbought trials."""
    cards = schedule(state, history, context)
    trials = {}
    for card in cards:
        key = card['proposal']['buy'][-1]
        trials[key] = measure(key)
        choice = rescue.rankable(parent, ordinary, programs, trials)['selection']
        if choice:
            break
    receipt = dict(ticket=card, family=state['family'], macro_count=0, mode='complement',
                   schedule=[x['ticket'] for x in cards], trials=trials, version=VERSION)
    return choice, receipt


def replay_decision(record, programs, history, context):
    """Recompute the allowed prefix from paid data, including the stopping time."""
    r = record['rescue47']
    ticket = r['ticket']
    learn.validate(ticket, history, context)
    choice, expected = explore(record['physical'], record['cts_trials'], ticket['prefix'],
                               programs, history, context, r['trials'].__getitem__)
    ev.check(r == expected and record['refinement'] == choice, 'changed stopping rule')
    return choice


class LearningPipeline(native.ResidualClosurePipeline):
    """Isolated, single-worker opt-in. Missing enrollment leaves the R37 verdict intact."""
    rescue47 = True

    def __init__(self, store, *, memory, families):
        native.site()
        ev.check(isinstance(families, dict) and families and all(
            ev.HEX.fullmatch(k) and isinstance(v, str) and v and v == v.strip().casefold()
            for k, v in families.items()), 'explicit canonical family map required')
        self.families = dict(families)
        self.memory = learn.Experience(memory)
        self.worker_policy = VERSION + '-' + ev.digest([self.memory.context, self.families])
        super().__init__(store)

    def _explore(self, jid, name, path, parent, record, deadline):
        action, reason = super()._explore(jid, name, path, parent, record, deadline)
        if action or reason != 'no_safe_estimated_gain' or parent != record['original']:
            return action, reason
        family = self.families.get(identity(parent))
        if not family:
            return None, 'unregistered_family'
        count = self.store.design(jid, name)['detail'].get('acquisition', {}).get('macro_count')
        ordinary = record['cts_trials']
        reserve = 1.1 * record['estimated_route_and_drc_s'] + 30
        state, programs = rescue.complement(*rescue.prepare(
            path, parent, ordinary, family=family, macro_count=count, refinement=None,
            remaining=deadline-time.time(), reserve=reserve))
        if isinstance(state, str):
            return None, state
        bills = record['cost47'] = []
        def measure(key):
            def run(cmd, timeout):
                log = path/'agent_logs/repair.log'
                pos = log.stat().st_size if log.exists() else 0
                item = dict(action=key, rc=None)
                bills.append(item)
                start = time.monotonic()
                try:
                    item['rc'] = self._sh(jid, name, 'repair', cmd, path, timeout=timeout)
                finally:
                    item['seconds'] = time.monotonic()-start
                with log.open('rb') as f:
                    f.seek(pos)
                    return item['rc'], f.read(8*1024**2+1), item['seconds']
            with tempfile.TemporaryDirectory(dir='/dev/shm', prefix='r2g47-') as tmp:
                return rescue.measure(path, parent, ordinary, key, Path(tmp), run, cutoff=deadline-reserve)
        try:
            history = self.memory.read()
            if any(x['prefix']['family']==family or set(state['sources']).intersection(x['prefix']['sources'])
                   for x in history):
                return None, 'already_observed_family'
            record['budget47'] = learn.budget(state, history, record['estimated_route_and_drc_s'])
            reserve = record['budget47']['reserve_s']
            if deadline-time.time() < reserve+10:
                return None, 'insufficient_route_and_signoff_budget'
            choice, receipt = explore(parent, ordinary, state, programs, history,
                                       self.memory.context, measure)
        except ERRORS as err:
            record['unavailable47'] = str(err)[:180]
            return None, 'optional_probe_unavailable'
        if deadline-time.time() < reserve:
            return None, 'insufficient_route_and_signoff_budget'
        record['rescue47'] = receipt
        return choice, 'complementary_probe' if choice else 'no_safe_estimated_gain'

    def _programs(self, path, record):
        parent = record['physical']
        ev.check(self.families.get(identity(parent)) == record['rescue47']['family']
                 and self.memory.context == learn.scope(), 'worker changed')
        options = rescue.options(path, parent)
        return {k: options[k] for k in (rescue.FULL, rescue.TIP)}

    def _branch(self, jid, name, path, original, current, protected, action, out, *, refinement=None, limit=None):
        if refinement and refinement.startswith(rescue.PREFIX):
            start = time.monotonic()
            try:
                history = self.memory.read()
                choice = replay_decision(out, self._programs(path, out), history, self.memory.context)
                budget = learn.budget(out['rescue47']['ticket']['prefix'], history, out['estimated_route_and_drc_s'])
                ev.check(out['budget47'] == budget, 'changed reserve')
            except sqlite3.Error as exc:
                raise ValueError('memory unavailable') from exc
            ev.check(choice == refinement and limit is not None, 'unbound branch')
            limit -= time.monotonic()-start
            ev.check(limit >= 1.1 * budget['route_s'], 'route reserve exhausted')
        return super()._branch(jid, name, path, original, current, protected, action, out,
                               refinement=refinement, limit=limit)

    def _record_outcome(self, path, record):
        r = record['rescue47']
        programs = self._programs(path, record)
        choice = replay_decision(record, programs, self.memory.read(), self.memory.context)
        ev.check(not record.get('error') and (choice or record['timing_outcome']=='not_attempted'),
                 'incomplete optional trial')
        if choice:
            ev.check(record.get('stages47') == rescue.ROUTE_STAGES,
                     'missing physical lineage')
        event = learn.feedback(r['ticket'], record['physical'], record['cts_trials'],
                               programs, r['trials'], signed_record=record if choice else None)
        self.memory.append(event)
        return event['proof']

    def _repair_after_signoff(self, jid, name, pdir, platform, v):
        def annotate(note):
            try:
                self.store.set_design(jid, name, detail={'feedback47':note})
            except sqlite3.Error:
                logging.getLogger(__name__).warning('Unable to annotate optional R47 feedback', exc_info=True)
        annotate(None)
        ok = super()._repair_after_signoff(jid, name, pdir, platform, v)
        if ok:
            record = self.store.design(jid, name)['detail'][native.EVIDENCE]
            if record.get('rescue47'):
                try:
                    note = dict(proof=self._record_outcome(pdir, record))
                    cards = learn.propose(self.memory.read())
                    if cards:
                        note['proposals'] = cards
                except ERRORS as error:
                    note = dict(skipped=str(error)[:180])
                annotate(note)
        return ok
