"""Append-only neutral experience pool; derived execution authority is separate.

SQLite transactions serialize writers. Original units, labels, conflicting
variants and source roles are retained; neither path order nor recency resolves
an evidence conflict. This module does not run an Agent, EDA, or a verifier.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile

SCHEMA = 'tehm-experience-pool-v1'


def stable(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)


def sha(value):
    return hashlib.sha256(value if isinstance(value, bytes) else stable(value).encode()).hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat()


def atomic_json(path, value):
    path = Path(path)
    fd, tmp = tempfile.mkstemp(prefix='.' + path.name + '.', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as f:
            f.write(stable(value) + '\n'); f.flush(); os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def identity(unit):
    if not isinstance(unit.get('unit_id'), str) or not unit['unit_id']:
        raise ValueError('unit_id must be a nonempty string')
    if not isinstance(unit.get('identity'), dict) or not isinstance(unit.get('raw_row'), dict):
        raise ValueError('neutral unit requires identity and raw_row objects')
    scope = {k: unit['identity'].get(k) for k in ('design','platform','session','check','iter','ts')}
    # Missing identity is not permission to merge unrelated observations.
    complete = all(v is not None and v != '' for v in scope.values())
    key = {'scope': scope} if complete else {'incomplete_scope': scope, 'unit_id': unit['unit_id']}
    return 'experience:' + sha(key), scope


DDL = '''
CREATE TABLE IF NOT EXISTS pool_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS experiences(
 experience_id TEXT PRIMARY KEY, identity_json TEXT NOT NULL, created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS variants(
 variant_id TEXT PRIMARY KEY,experience_id TEXT NOT NULL REFERENCES experiences,
 unit_id TEXT NOT NULL,payload_json TEXT NOT NULL,raw_digest TEXT NOT NULL,
 label_digest TEXT NOT NULL,created TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS variants_experience ON variants(experience_id);
CREATE TABLE IF NOT EXISTS sources(
 source_id TEXT PRIMARY KEY,name TEXT NOT NULL,role TEXT NOT NULL,
 manifest_json TEXT NOT NULL,created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS occurrences(
 source_id TEXT NOT NULL REFERENCES sources,variant_id TEXT NOT NULL REFERENCES variants,
 metadata_json TEXT NOT NULL,PRIMARY KEY(source_id,variant_id));
CREATE TABLE IF NOT EXISTS events(
 seq INTEGER PRIMARY KEY,previous_hash TEXT NOT NULL,event_json TEXT NOT NULL,
 event_hash TEXT NOT NULL UNIQUE);
'''


class Pool:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.db = self.root / 'experience.sqlite'
        with self.connect() as c:
            c.executescript(DDL)
            c.execute('INSERT OR IGNORE INTO pool_meta VALUES (?,?)', ('schema', SCHEMA))
            if c.execute("SELECT value FROM pool_meta WHERE key='schema'").fetchone()[0] != SCHEMA:
                raise ValueError('unknown pool schema')

    @contextmanager
    def connect(self):
        c = sqlite3.connect(self.db, timeout=60)
        c.row_factory = sqlite3.Row
        c.execute('PRAGMA foreign_keys=ON')
        c.execute('PRAGMA journal_mode=WAL')
        c.execute('PRAGMA busy_timeout=60000')
        try:
            yield c
            c.commit()
        except BaseException:
            c.rollback()
            raise
        finally:
            c.close()

    @contextmanager
    def writer(self):
        with (self.root / 'writer.lock').open('a') as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)

    def ingest(self, *, name, role, units, inputs, metadata=None):
        """One atomic append. Replaying the same batch adds nothing.

        Input files are snapshotted into content-addressed objects. Source
        roles and verification metadata describe provenance; they never grant
        native execution approval. A contradictory copy remains inspectable.
        """
        if not name or not role or not isinstance(inputs, dict):
            raise ValueError('name, explicit source role and input hashes required')
        metadata = metadata or {}
        blobs = {}
        for p, expected in inputs.items():
            b = Path(p).read_bytes()
            if sha(b) != expected:
                raise ValueError('input changed: ' + str(p))
            blobs[expected] = b
        source = {'schema': SCHEMA, 'name': name, 'role': role, 'inputs': inputs,
                  'metadata': metadata, 'units_digest': sha(units)}
        sid = 'source:' + sha(source)
        # Validate the complete batch before writing any database rows.
        prepared = []
        for u in units:
            eid, scope = identity(u)
            payload = stable(u)
            prepared.append((u, eid, scope, 'variant:' + sha(u), payload))
        if len({v[3] for v in prepared}) != len(prepared):
            raise ValueError('duplicate variant in one source batch')
        with self.writer(), self.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            if c.execute('SELECT 1 FROM sources WHERE source_id=?', (sid,)).fetchone():
                return {'source_id': sid, 'status': 'ALREADY_PRESENT', 'new_experiences': 0,
                        'new_variants': 0, 'units': len(prepared)}
            objects = self.root / 'objects'; objects.mkdir(exist_ok=True)
            for h, b in blobs.items():
                p = objects / h
                if p.exists():
                    if sha(p.read_bytes()) != h:
                        raise ValueError('content-addressed object corrupted: ' + h)
                else:
                    p.write_bytes(b)
            before = c.execute('SELECT count(*) FROM experiences').fetchone()[0]
            vb = c.execute('SELECT count(*) FROM variants').fetchone()[0]
            c.execute('INSERT INTO sources VALUES (?,?,?,?,?)', (sid, name, role, stable(source), now()))
            for u, eid, scope, vid, payload in prepared:
                # An existing external ID with a different physical identity is
                # a producer error, not two unrelated experiences to silently keep.
                other = c.execute('SELECT DISTINCT experience_id FROM variants WHERE unit_id=?', (u['unit_id'],)).fetchall()
                if any(r[0] != eid for r in other):
                    raise ValueError('unit_id refers to conflicting physical identities: ' + u['unit_id'])
                c.execute('INSERT OR IGNORE INTO experiences VALUES (?,?,?)', (eid, stable(scope), now()))
                c.execute('INSERT OR IGNORE INTO variants VALUES (?,?,?,?,?,?,?)',
                          (vid, eid, u['unit_id'], payload, sha(u['raw_row']), sha(u.get('shared_label')), now()))
                c.execute('INSERT OR IGNORE INTO occurrences VALUES (?,?,?)',
                          (sid, vid, stable(metadata.get(u['unit_id'], {}))))
            receipt = {'source_id': sid, 'status': 'COMMITTED', 'units': len(prepared),
                       'new_experiences': c.execute('SELECT count(*) FROM experiences').fetchone()[0] - before,
                       'new_variants': c.execute('SELECT count(*) FROM variants').fetchone()[0] - vb,
                       'timestamp': now(), 'automatic_execution_authority': False}
            previous = c.execute('SELECT event_hash FROM events ORDER BY seq DESC LIMIT 1').fetchone()
            previous = previous[0] if previous else '0' * 64
            c.execute('INSERT INTO events(previous_hash,event_json,event_hash) VALUES (?,?,?)',
                      (previous, stable(receipt), sha([previous, receipt])))
            # Recheck source files inside the transaction: a moving producer
            # cannot commit a receipt for a different snapshot.
            for p, expected in inputs.items():
                if sha(Path(p).read_bytes()) != expected:
                    raise ValueError('input changed during import: ' + p)
        return receipt

    def records(self, c):
        for record in c.execute('SELECT * FROM experiences ORDER BY experience_id').fetchall():
            variants = c.execute('SELECT * FROM variants WHERE experience_id=? ORDER BY variant_id',
                                 (record['experience_id'],)).fetchall()
            occurrences = c.execute('''SELECT o.*,s.name,s.role FROM occurrences o JOIN sources s USING(source_id)
                JOIN variants v USING(variant_id) WHERE v.experience_id=? ORDER BY s.source_id,o.variant_id''',
                                    (record['experience_id'],)).fetchall()
            conflicting = len({v['raw_digest'] for v in variants}) > 1 or len({v['label_digest'] for v in variants}) > 1
            holds = []
            for v in variants:
                lab = json.loads(v['payload_json']).get('shared_label') or {}
                if lab.get('admitted') is False and lab.get('outcome_class') == 'admitted_positive':
                    holds.append('success_removed_but_old_positive_outcome_retained')
            yield {'experience_id': record['experience_id'], 'identity': json.loads(record['identity_json']),
                   'conflicting': conflicting, 'annotation_holds': sorted(set(holds)),
                   'variants': [{'variant_id': v['variant_id'], 'unit': json.loads(v['payload_json'])} for v in variants],
                   'sources': [{'source_id': o['source_id'], 'variant_id': o['variant_id'],
                                'name': o['name'], 'role': o['role'], 'metadata': json.loads(o['metadata_json'])}
                               for o in occurrences]}

    def _summary(self, c):
        from collections import Counter
        platforms, outcomes, roles = Counter(), Counter(), Counter()
        claims = conflicts = holds = 0
        for r in self.records(c):
            platforms[str(r['identity'].get('platform'))] += 1
            conflicts += r['conflicting']
            holds += bool(r['annotation_holds'])
            for role in {s['role'] for s in r['sources']}:
                roles[role] += 1
            if not r['conflicting']:
                label = r['variants'][0]['unit'].get('shared_label') or {}
                outcomes[str(label.get('outcome_class'))] += 1
                claims += label.get('admitted') is True
            else:
                outcomes['CONFLICTING_ANNOTATIONS_OR_RAW'] += 1
        return {'schema': SCHEMA, 'experiences': sum(platforms.values()),
                'variants': c.execute('SELECT count(*) FROM variants').fetchone()[0],
                'sources': c.execute('SELECT count(*) FROM sources').fetchone()[0],
                'conflicting_experiences': conflicts, 'platforms': dict(platforms),
                'annotation_hold_experiences': holds,
                'recorded_outcomes': dict(outcomes), 'recorded_admitted_labels': claims,
                'roles': dict(roles), 'admission_note': 'Original annotations, not new verification or executable authority.',
                'automatic_execution_authority': False}

    def summary(self):
        with self.connect() as c:
            return self._summary(c)

    def verify(self):
        with self.connect() as c:
            c.execute('BEGIN')
            return self._verify(c)

    def _verify(self, c):
        if c.execute('PRAGMA integrity_check').fetchone()[0] != 'ok' or c.execute('PRAGMA foreign_key_check').fetchall():
            raise ValueError('database integrity failure')
        previous = '0' * 64
        committed = {}
        for r in c.execute('SELECT * FROM events ORDER BY seq'):
            event = json.loads(r['event_json'])
            if r['previous_hash'] != previous or sha([previous, event]) != r['event_hash']:
                raise ValueError('broken event hash chain')
            sid = event.get('source_id')
            if (not sid or sid in committed or event.get('status') != 'COMMITTED'
                    or type(event.get('units')) is not int):
                raise ValueError('invalid or duplicate source event')
            committed[sid] = event['units']
            previous = r['event_hash']
        if c.execute('SELECT 1 FROM experiences e WHERE NOT EXISTS '
                     '(SELECT 1 FROM variants v WHERE v.experience_id=e.experience_id) LIMIT 1').fetchone():
            raise ValueError('experience has no variant')
        linked = set()
        for r in c.execute('SELECT * FROM variants'):
            unit = json.loads(r['payload_json'])
            if (unit.get('unit_id') != r['unit_id'] or 'variant:' + sha(unit) != r['variant_id']
                or identity(unit)[0] != r['experience_id']
                or sha(unit['raw_row']) != r['raw_digest'] or sha(unit.get('shared_label')) != r['label_digest']):
                raise ValueError('unit content changed')
            recorded = c.execute('SELECT identity_json FROM experiences WHERE experience_id=?',
                                 (r['experience_id'],)).fetchone()[0]
            if stable(identity(unit)[1]) != recorded:
                raise ValueError('stored physical identity changed')
        for p in (self.root/'objects').glob('*') if (self.root/'objects').exists() else []:
            if sha(p.read_bytes()) != p.name:
                raise ValueError('archived input corrupted')
        for r in c.execute('SELECT * FROM sources'):
            m = json.loads(r['manifest_json'])
            if ('source:' + sha(m) != r['source_id'] or m['name'] != r['name'] or m['role'] != r['role']):
                raise ValueError('source manifest or role changed')
            for expected in m['inputs'].values():
                if not (self.root/'objects'/expected).is_file():
                    raise ValueError('archived input missing')
            # v1 stores the source's ordered list digest. Its append-only
            # occurrences are inserted in exactly that order, not ID order.
            occurrences = c.execute('''SELECT o.metadata_json,v.unit_id,v.variant_id,v.payload_json
                FROM occurrences o JOIN variants v USING(variant_id)
                WHERE o.source_id=? ORDER BY o.rowid''',(r['source_id'],)).fetchall()
            if (committed.pop(r['source_id'], None) != len(occurrences)
                    or sha([json.loads(o['payload_json']) for o in occurrences]) != m['units_digest']):
                raise ValueError('source membership differs from committed batch')
            for o in occurrences:
                linked.add(o['variant_id'])
                if json.loads(o['metadata_json']) != m['metadata'].get(o['unit_id'], {}):
                    raise ValueError('source lineage metadata changed')
        if committed or len(linked) != c.execute('SELECT count(*) FROM variants').fetchone()[0]:
            raise ValueError('unlinked source event or variant')
        return {'passed': True, 'event_head': previous, **self._summary(c)}

    def snapshot(self):
        """Publish a consistent archive with an atomic HEAD; originals are untouched."""
        with self.writer(), self.connect() as c:
            c.execute('BEGIN')
            self._verify(c)
            rows = list(self.records(c)); summary = self._summary(c)
            versions = self.root/'snapshots'; versions.mkdir(exist_ok=True)
            content = ''.join(stable(r)+'\n' for r in rows).encode()
            version = 'snapshot-' + sha(content)[:24]
            out = versions/version
            if not out.exists():
                staging = Path(tempfile.mkdtemp(prefix='.staging-', dir=versions))
                try:
                    (staging/'experiences.jsonl').write_bytes(content)
                    (staging/'summary.json').write_text(stable(summary)+'\n')
                    # Use another read connection for backup while this one pins
                    # the archive's read transaction; writer.lock excludes writers.
                    with self.connect() as reader, sqlite3.connect(staging/'experience.sqlite') as dest:
                        reader.backup(dest)
                    manifest = {'schema': SCHEMA, 'version': version, 'created': now(), 'summary': summary,
                                'files': {name: sha((staging/name).read_bytes()) for name in
                                          ('experiences.jsonl','summary.json','experience.sqlite')}}
                    (staging/'manifest.json').write_text(stable(manifest)+'\n')
                    staging.rename(out)
                except BaseException:
                    # A partial private directory is never published as HEAD.
                    raise
            manifest = json.loads((out/'manifest.json').read_text())
            for name, expected in manifest['files'].items():
                if sha((out/name).read_bytes()) != expected:
                    raise ValueError('existing immutable snapshot changed')
            atomic_json(self.root/'HEAD.json', {'schema': SCHEMA, 'version': version, 'path': str(out),
                        'manifest_sha256': sha((out/'manifest.json').read_bytes()), 'experiences': len(rows)})
            return json.loads((self.root/'HEAD.json').read_text())

    def export(self, out, *, platform=None, target=None, exclude_roles=()):
        """Neutral retrieval/training view, not an automatic runtime binding.

        A target-aware export requires known lineage on both sides. Exact
        identities/hashes exclude self and relatives; names/author similarity
        are never used. Partial/unknown source identity is reported and held.
        """
        from collections import Counter
        out = Path(out)
        if out.exists():
            raise ValueError('never overwrite an export')
        if target is not None and (not target.get('design') or not target.get('source_group') or not target.get('ip_family')):
            raise ValueError('target design, verified source_group and ip_family are required')
        kept, dropped = [], []
        with self.writer(), self.connect() as c:
            c.execute('BEGIN')
            self._verify(c)
            for r in self.records(c):
                reason = None
                metadata = [s['metadata'] for s in r['sources']]
                groups = {m['source_group'] for m in metadata if m.get('source_group')}
                families = {m['ip_family'] for m in metadata if m.get('ip_family')}
                hashes = {h for m in metadata for h in m.get('rtl_hashes', [])}
                origins = {r['identity'].get('design')} | {m.get('source_design') for m in metadata}
                if r['conflicting']:
                    reason = 'conflicting_raw_or_label'
                elif r['annotation_holds']:
                    reason = 'inconsistent_admission_and_outcome'
                elif platform and r['identity'].get('platform') != platform:
                    reason = 'different_platform'
                elif set(exclude_roles) & {s['role'] for s in r['sources']}:
                    reason = 'excluded_source_role'
                elif target:
                    if target['design'] in origins or target['source_group'] in groups or target['ip_family'] in families:
                        reason = 'target_or_verified_source_lineage'
                    elif set(target.get('rtl_hashes', [])) & hashes:
                        reason = 'target_rtl_overlap'
                    elif len(groups) != 1 or len(families) != 1:
                        reason = 'unknown_or_conflicting_source_identity'
                if reason:
                    dropped.append({'experience_id': r['experience_id'], 'reason': reason})
                else:
                    # Equal raw/labels can have several equivalent capture views;
                    # deterministic archival view selection grants no new authority.
                    kept.append(r['variants'][0]['unit'])
            out.mkdir(parents=True)
            data = ''.join(stable(u)+'\n' for u in kept).encode()
            (out/'shared_units.jsonl').write_bytes(data)
            receipt = {'schema': SCHEMA, 'units': len(kept), 'units_sha256': sha(data),
                       'pool': str(self.root), 'platform': platform, 'target': target,
                       'excluded_roles': list(exclude_roles), 'dropped': dropped,
                       'drop_counts': dict(Counter(r['reason'] for r in dropped)),
                       'view': 'neutral_experience_archive', 'automatic_execution_authority': False,
                       'consumer_note': 'Rebuild and bind native views under their unchanged evidence gates.'}
            (out/'manifest.json').write_text(stable(receipt)+'\n')
        return receipt
