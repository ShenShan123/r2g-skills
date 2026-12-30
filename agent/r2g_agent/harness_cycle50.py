"""Cross-task RSI for the ordinary R2G pipeline. The host owns the policy.

Transactions cover admission and publication, never EDA. Files can be
reconstructed from evidence. Local hashes detect damage, not a hostile owner.
"""
from __future__ import annotations
from contextlib import closing, contextmanager
from pathlib import Path
import json
import math
import sqlite3
import tempfile
import time
import uuid

from . import harness_memory40 as memory, harness_release50 as release, rsi_evidence as ev
from .rsi_evidence import check
from . import harness_entry48 as entry, harness_strategy49 as pricing
from . import harness_challenge59 as challenge59

LEASE_S = 24*3600


def validate_price(x, family, job, hashes, parent, m):
    if x is None:
        return
    check(isinstance(x,dict) and isinstance(x.get('mechanism'),str) and x['mechanism'].strip()
          and ev.number(x.get('cost')) and x['cost']>0,'invalid price')
    wanted = dict(case=job[0],family=family,sources=sorted(set(hashes)),original=parent,
        cost=x['cost'],symptom='timing',ceiling=.55,count=0,rules=[],layers=[],upper=False,
        mechanism=x['mechanism'],severity=-m['setup_tns']/m['setup_violating_endpoints'],
        wns=-m['setup_wns'],hold=m['hold_wns'],endpoints=m['setup_violating_endpoints'],area=m['area'])
    check(ev.digest(x)==ev.digest(wanted),'price differs from signed metrics')


def cohort_forecast(x, history):
    def project(t):
        return dict(case=t['case'],family=t['family'],sources=t['sources'],original=t['original'],
                    price=t['cost'],ceiling=t['ceiling'],symptom=t['symptom'])
    labels=[entry.label(project(r['input']),improved=r['hit'],seconds=r['seconds'],result=r['result'])
            for r in history if r['seconds']<=1500]
    return entry.predict(project(x),labels,'calibrated')


def encoded(value):
    return json.dumps(value, allow_nan=False, sort_keys=True, separators=(',', ':'))


def family_key(name):
    check(isinstance(name, str), 'unknown source family')
    name = ''.join(c for c in name.casefold() if c.isalnum())
    check(0 < len(name) <= 160, 'missing family')
    return name


def enrolled(data):
    """Enroll by physical source bytes and top, never by a submitted label."""
    check(isinstance(data, dict) and data, 'missing source catalog')
    by_key, families = {}, []
    for row in data.values():
        digests = row['hashes']
        check(isinstance(digests, list) and digests and isinstance(row['top'], str)
              and row['top'] and all(type(h) is str and ev.HEX.fullmatch(h) for h in digests),
              'invalid source enrollment')
        key = ev.digest([row['top'], sorted(digests)])
        check(key not in by_key, 'duplicate source')
        families.append(dict(evidence_id=key, family=family_key(row['family']), hashes=digests))
        by_key[key] = families[-1]['family']
    check(len(set(memory._aliases(families).values())) == len(families), 'overlapping source cohorts')
    return by_key


def release_plan(rows, iteration, available, *, targeted=False):
    card = release.propose(rows, iteration=iteration, targeted=targeted and iteration>0)
    time_limit = json.loads(card['files']['schedule.json'])['limit_s']
    group = dict(scope='asap7.rvt.ff', stage='signoff', mechanism='setup',
                 symptom='negative_tns', size='registered', voters={
                     r['family']:dict(negative=[r['receipt']],positive=[]) for r in rows})
    issue, = memory.agenda(dict(engineering={'setup':dict(group, failures=len(rows), ceiling_s=sum(
        r['seconds'] for r in rows))}, optimizer={}))
    proposal = memory.propose(group, layer='recipe', edit=card['version'],
        beneficiary='fixed clock setup', exceptions='hold, macros, DRC, changed clock or kit',
        expected='verified positive gain', controls=['signed original', 'fresh families'],
        stop='withdraw on a regression', cap_s=2*time_limit)
    gate = memory.admit(proposal, remaining_s=available, quality=True)
    return card, dict(issue=issue, proposal=proposal, admission=gate)


def empty_state():
    return dict(active=None, trial=None, generation=0, observations=[], families=[], sources=[],
                source_keys={}, prices=[], expired=[], permits={},
                wins=[], blocked=[], spent=0., pending={}, issued=[], receipts=[], layouts=[], transitions=0)


def priced_action(state, card, metrics, remaining_s, x):
    """Refine a version's upper bound with measured comparable payments.

    A forecast cannot add a retry or remove a check. A pessimistic classifier
    alone never vetoes a design. Exclude the target's family even on replay.
    """
    if not x:
        return release.resolve(card,metrics,remaining_s=remaining_s), None
    history = [row for row in state['prices'] if row['input']['family']!=x['family']
               and not set(x['sources']).intersection(row['input']['sources'])]
    risk = pricing.risk(x,history)
    risk['cohort'] = cohort_forecast(x,history)
    action = release.resolve(card,metrics,remaining_s=490)
    if action and len(risk['neighbors'])>=2:
        predicted = max(risk['price'],x['cost']*risk['cohort']['price_ratio'])
        action['limit_s'] = min(action['limit_s'],max(180,math.ceil(2*predicted+60)))
    if action and action['limit_s']>remaining_s:
        action = None
    return action, risk


def expire(state, now):
    """Conservatively bill abandoned work and invalidate its generation."""
    lost = []
    for key,ticket in list(state['pending'].items()):
        if now-ticket['started'] < LEASE_S:
            continue
        del state['pending'][key]
        state['permits'].pop(key,None)
        lost.append(key)
        state['expired'].append(key)
        state['spent'] += challenge59.reserve(ticket)
        if 'shadow59' in ticket:
            state['challenge59']['billed_s'] += ticket['shadow59']['limit_s']
        if ticket['version'] and ticket['generation']==state['generation']:
            state['blocked'].append(dict(version=ticket['version'],reason='lease_expired',
                                         family=ticket['family']))
            state.update(active=None, trial=None, wins=[], generation=state['generation']+1)
    return lost


def transition(state, receipt, limit, *, targeted=False):
    """Only a completed delivery can teach. Late evidence remains billable."""
    ticket = state['pending'].pop(receipt['id'])
    granted = state['permits'].pop(receipt['id'],None)
    state['spent'] += receipt['charge_s']
    role, ver = ticket['role'], ticket['version']
    result = 'recorded'
    healthy = receipt['delivered']
    if ver and state['generation'] != ticket['generation']:
        if granted and receipt['kept'] and healthy:
            return 'authorized_before_withdrawal', None
        return 'stale', None
    if (not ticket['repeat'] and ticket['pricing'] and ver and receipt['verified']
            and healthy and receipt['charge_s']>0):
        row = dict(input=ticket['pricing'], hit=receipt['accepted'], seconds=receipt['charge_s'],
                   gain=receipt['gain'], result=receipt['receipt'])
        state['prices'].append(dict(row,proof=ev.digest(row)))
    if role in ('trial', 'active'):
        win = (healthy and receipt['accepted'] and receipt['verified'] and receipt['gain'] > 0
               and 0 < receipt['charge_s'] <= ticket['limit_s']
               and receipt['kept'] == (role == 'active'))
        if not win:
            state['blocked'].append(dict(version=ver, receipt=receipt['receipt'],
                reason=receipt['reason'] or 'not_improved', family=ticket['family']))
            state.update(active=None, trial=None, wins=[], generation=state['generation']+1)
            result = 'rollback' if role == 'active' else 'rejected'
        elif role == 'trial':
            state['wins'].append(dict(family=ticket['family'], evidence=receipt['receipt'],
                                     hook=ticket['hook'], gain=receipt['gain']))
            result = 'validated'
            outstanding = any(t['version']==ver for t in state['pending'].values())
            validated = {v['hook'] for v in state['wins']}
            if validated == {'candidate.tcl','critical.tcl'} and not outstanding:
                state.update(active=ver, trial=None, generation=state['generation']+1)
                result = 'promoted'
        else:
            result = 'retained'
    if healthy and not ticket['repeat'] and receipt.get('metrics') and receipt['verified']:
        state['observations'].append(dict(family=ticket['family'], receipt=receipt['receipt'],
            metrics=receipt['metrics'], seconds=receipt['initial_s']))
        if receipt.get('conflict') and (not targeted or (
                role in ('trial','active') and not receipt['accepted']
                and release.usable_conflict(dict(state['observations'][-1],conflict=receipt['conflict']),
                                            ticket.get('hook')))):
            state['observations'][-1]['conflict'] = receipt['conflict']
    if (role=='learn' and healthy and not state['trial'] and not state['active']
            and len(state['observations'])>=2 and len(state['blocked'])<release.ITERATIONS):
        rows = state['observations']
        if targeted and state['blocked']:
            # Expiry, an administrative withdrawal or an identical layout is
            # billable but does not justify changing any physical parameters.
            rows = [r if release.usable_conflict(r) else
                    {k:v for k,v in r.items() if k!='conflict'} for r in rows]
            if not any(r.get('conflict') and r['receipt']==state['blocked'][-1].get('receipt')
                       for r in rows):
                return 'deferred', None
        try:
            card, audit = release_plan(rows, len(state['blocked']), limit-state['spent'],
                                       targeted=targeted)
        except (ValueError, KeyError, TypeError, ArithmeticError):
            # Invalid evidence must not roll back accounting of a finished job.
            if not targeted:
                raise
            return 'proposal_invalid', None
        if audit['admission']['state']=='trial_eligible':
            check(card['version'] not in state['issued'], 'reissued release')
            if 'challenge59' in state and not challenge59.register_trial(state,card):
                return 'suppressed_duplicate', None
            state.update(trial=card['version'], generation=state['generation']+1)
            state['issued'].append(card['version'])
            return 'proposed', (card, audit)
        return 'deferred', None
    return result, None


class Cycle:
    def __init__(self, root, *, scope, budget_s, targeted=False, challenge=False):
        check(type(targeted) is bool, "invalid proposer")
        check(type(challenge) is bool, "invalid challenge policy")
        self.challenge = challenge
        self.targeted = targeted
        check(ev.HEX.fullmatch(scope) and ev.number(budget_s) and budget_s > 0, 'invalid scope or budget')
        self.root = Path(root)/scope
        self.scope, self.limit = scope, float(budget_s)
        self.root.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.db = self.root/'cycle.sqlite'
        with closing(self.connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS journal(
                  seq INTEGER PRIMARY KEY, body TEXT NOT NULL, digest TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS state(id INTEGER PRIMARY KEY, data TEXT NOT NULL, digest TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS releases(version TEXT PRIMARY KEY, bundle TEXT NOT NULL);
            """)
            db.execute('INSERT OR IGNORE INTO state VALUES(1,?,?)',
                       (encoded(empty_state()), ev.digest(empty_state())))

    def connect(self):
        return sqlite3.connect(self.db, timeout=20, isolation_level=None)

    def _read(self,db):
        raw, digest = db.execute('SELECT data,digest FROM state WHERE id=1').fetchone()
        state = json.loads(raw)
        check(ev.digest(state)==digest, 'damaged cycle state')
        last = db.execute('SELECT seq,body,digest FROM journal ORDER BY seq DESC LIMIT 1').fetchone()
        if last:
            check(json.loads(last[1])['scope']==self.scope and last[0]==state['transitions'] and ev.digest(json.loads(last[1]))==last[2]
                  and json.loads(last[1])['state']==digest, 'stale release pointer')
        else:
            check(state==empty_state(), 'unbound initial state')
        return state

    @contextmanager
    def transaction(self, event):
        with closing(self.connect()) as db:
            db.execute('BEGIN IMMEDIATE')
            state = self._read(db)
            if hasattr(self, 'challenge'):  # administrative withdrawals have no worker policy
                challenge59.bind(self, state)
            yield db, state
            state['transitions'] += 1
            last = db.execute('SELECT digest FROM journal ORDER BY seq DESC LIMIT 1').fetchone()
            digest = ev.digest(state)
            item = dict(event, ts=time.time(), state=digest, scope=self.scope,
                        previous=last[0] if last else None, seq=state['transitions'], budget_s=self.limit)
            db.execute('INSERT INTO journal VALUES(?,?,?)',(item['seq'],encoded(item),ev.digest(item)))
            db.execute('UPDATE state SET data=?,digest=? WHERE id=1',(encoded(state),digest))
            db.execute('COMMIT')

    def snapshot(self):
        with closing(self.connect()) as db:
            db.execute('BEGIN')
            return self._read(db)

    def _save(self, db, card):
        release.verify(card)
        folder = self.root/card['version']
        if not folder.exists():
            with tempfile.TemporaryDirectory(dir=self.root) as tmp:
                for k,v in card['files'].items():
                    (Path(tmp)/k).write_bytes(v.encode())
                Path(tmp).rename(folder)
        db.execute('INSERT INTO releases VALUES(?,?)',(card['version'],encoded(card)))
        self.load(db,card['version'])

    def load(self, db, version):
        check(ev.HEX.fullmatch(version), 'invalid pointer')
        record = db.execute('SELECT bundle FROM releases WHERE version=?',(version,)).fetchone()
        check(record, 'missing version')
        card = release.verify(json.loads(record[0]),expected=version)
        folder = self.root/version
        check(not folder.is_symlink() and set(p.name for p in folder.iterdir())==set(release.FILES),
              'unexpected artifacts')
        for k in release.FILES:
            p = folder/k
            check(not p.is_symlink() and p.is_file() and p.stat().st_size<=65536
                  and p.read_bytes()==card['files'][k].encode(), 'changed release artifact')
        return card

    def begin(self, family, hashes, metrics, *, job, remaining_s, parent, price_input=None,
              signed_digest=None):
        family = family_key(family)
        check(release._in_scope(metrics) and hashes and all(ev.HEX.fullmatch(k) for k in hashes)
              and ev.HEX.fullmatch(parent) and ev.number(remaining_s), 'unqualified observation')
        event = dict(kind='start', job=job, family=family, parent=parent, remaining_s=remaining_s)
        validate_price(price_input,family,job,hashes,parent,metrics)
        if self.challenge:
            check(type(signed_digest) is str and ev.HEX.fullmatch(signed_digest),
                  'missing original signoff binding')
        with self.transaction(event) as (db, s):
            now = time.time()
            previous = s['active']
            event.update(reaped=expire(s,now),checked_at=now)
            if self.challenge and previous and not s['active']:
                challenge59.restore(self,db,s,event)
            repeat = bool(s['active'] and s['source_keys'].get(family)==sorted(hashes)
                          and not any(t['family']==family for t in s['pending'].values()))
            if not repeat and (family in s['families'] or set(hashes).intersection(s['sources'])
                    or any(metrics[k] in s['layouts'] for k in ('gds','report'))):
                event.update(result='not_independent')
                return None
            ver = s['active'] or s['trial']
            action = forecast = None
            role = 'learn'
            if ver:
                role = 'active' if s['active'] else 'trial'
                try:
                    card = self.load(db, ver)
                except (ValueError, OSError, TypeError, KeyError) as exc:
                    s['blocked'].append(dict(version=ver, reason='damaged_release', family=family))
                    s.update(active=None, trial=None, wins=[], generation=s['generation']+1)
                    event.update(result='quarantined', version=ver, error=type(exc).__name__)
                    if self.challenge and role=='active':
                        challenge59.restore(self,db,s,event)
                    return None
                action, forecast = priced_action(s,card,metrics,remaining_s,price_input)
                if action and role=='trial' and (
                    any(w['hook']==action['hook'] for w in s['wins']) or
                    any(t['version']==ver and t['hook']==action['hook'] for t in s['pending'].values())):
                    event.update(result='already_covered',version=ver,hook=action['hook'])
                    return None
                reserve = sum(map(challenge59.reserve, s['pending'].values()))
                if not action or action['limit_s']+reserve+s['spent']>self.limit:
                    event.update(result='abstain', version=ver)
                    return None
            ticket = dict(id=uuid.uuid4().hex, role=role, version=ver, parent=parent, family=family,
                repeat=repeat, pricing=price_input, forecast=forecast,
                generation=s['generation'], limit_s=action['limit_s'] if action else 0,
                hook=action['hook'] if action else None, job=job, hashes=sorted(hashes),metrics=ev.digest(metrics), started=time.time())
            if self.challenge:
                ticket['original59'] = signed_digest
                if role=='active':
                    action = challenge59.attach(self,db,s,event,ticket,action,card,metrics,remaining_s)
            if not repeat:
                s['source_keys'][family] = sorted(hashes)
                s['layouts'].extend([metrics['gds'],metrics['report']])
                s['families'].append(family)
                s['sources'].extend(sorted(hashes))
            s['pending'][ticket['id']] = ticket
            event.update(ticket=ticket, result=role, plan=ev.digest(action))
            return ticket, action

    def authorize(self,ticket,layout):
        """Serialize commitment of one already verified layout with withdrawals.

        Subsequent withdrawal cannot give that layout a vote. Authorization
        cannot be reused for another job, another route or another generation.
        """
        check(ticket['role']=='active' and ev.HEX.fullmatch(layout),'invalid commitment')
        event = dict(kind='authorize',ticket=ticket,layout=layout)
        with self.transaction(event) as (db,s):
            key = ticket['id']
            check(s['pending'].get(key)==ticket and key not in s['permits'],'invalid reservation')
            if s['generation']!=ticket['generation'] or s['active']!=ticket['version']:
                event.update(result='superseded')
                return None
            self.load(db,s['active'])
            permit = ev.digest([self.scope,ticket,layout])
            s['permits'][key] = permit
            event.update(result='authorized',permit=permit)
            return permit

    def end(self, ticket, outcome):
        event = dict(kind='finish', ticket=ticket, outcome=outcome)
        check(all(type(outcome[k]) is bool for k in ('delivered','accepted','verified','kept'))
              and ev.number(outcome['gain']) and 0 <= outcome['gain'] <= 1
              and (not outcome['accepted'] or outcome['verified'] and outcome['gain']>0)
              and (not outcome['kept'] or outcome['accepted'] and ticket['role']=='active')
              and ev.digest(outcome['metrics'])==ticket['metrics']
              and ev.number(outcome['charge_s'])
              and outcome['charge_s']>=0 and ev.number(outcome['initial_s']) and outcome['initial_s']>0
              and ev.HEX.fullmatch(outcome['receipt']), 'invalid outcome')
        with self.transaction(event) as (db, s):
            check(s['pending'].get(ticket['id'])==ticket, 'unknown or stale ticket')
            check(outcome['receipt'] not in s['receipts'], 'reused evidence')
            s['receipts'].append(outcome['receipt'])
            if self.challenge:
                outcome, incumbent = challenge59.prepare(self,db,s,event,ticket,outcome)
            result, draft = transition(s,dict(outcome,id=ticket['id']),self.limit,
                                       targeted=self.targeted)
            if self.challenge:
                result = challenge59.advance(self,db,s,event,ticket,outcome,result,incumbent)
            if draft:
                card, audit = draft
                self._save(db, card)
                event.update(version=card['version'], admission=audit)
            event.update(result=result)
            verdict = dict(result=result, active=s['active'], trial=s['trial'], spent=s['spent'],
                           generation=s['generation'], blocked=len(s['blocked']))
            if self.challenge:
                verdict.update(challenge59=event.get('challenge59'),
                               shadow_charge_s=event.get('shadow_charge_s', 0))
            return verdict
