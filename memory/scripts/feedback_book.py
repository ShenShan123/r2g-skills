"""Content-addressed append-only development outcomes for a feedback planner.

One revision per source episode. The host must re-derive each transition and
verify its raw evidence. Advisory evidence has no final acceptance authority.
"""
from pathlib import Path
import json
import os
import fcntl
import tempfile

from feedback_planner import check, digest, witnesses


def _publish(path, body, *, replace=False):
    with tempfile.NamedTemporaryFile(dir=path.parent,mode='w',delete=False) as f:
        f.write(json.dumps(body,sort_keys=True,allow_nan=False)+'\n')
        f.flush()
        os.fsync(f.fileno())
    os.chmod(f.name,0o400)
    if replace:
        os.replace(f.name,path)
    else:
        try:
            os.link(f.name,path)
        except FileExistsError:
            check(json.loads(path.read_text())==body,'content address collision')
        finally:
            os.unlink(f.name)


class Book:
    def __init__(self,path,scope):
        self.path=Path(path)
        self.path.mkdir(parents=True,exist_ok=True)
        self.head=self.path/'HEAD'
        self.scope=scope

    def read(self, revision):
        history=[]
        seen=set()
        while revision:
            check(isinstance(revision,str) and len(revision)==64 and
                  not set(revision)-set('0123456789abcdef') and revision not in seen,'invalid head')
            seen.add(revision)
            obj=json.loads((self.path/(revision+'.json')).read_text())
            check(obj['scope']==self.scope and digest(obj)==revision and
                  obj['admission']=='development_only','bad record')
            history.append(obj)
            revision=obj['previous']
        return history[::-1]

    def latest(self):
        return json.loads(self.head.read_text()) if self.head.exists() else None

    def commit(self, episode, facts, *, validate):
        check(episode and facts and all(x.get('scope')==self.scope and
              x.get('execution_authority') is False and x.get('strict')=='UNKNOWN'
              and validate(x) is True for x in facts),'unverified growth')
        with (self.path/'writer.lock').open('a') as f:
            fcntl.flock(f,fcntl.LOCK_EX)
            rev=self.latest()
            rows=self.read(rev)
            for item in rows:
                if item['episode']==episode:
                    check(item['facts']==facts,'relabelled episode')
                    return rev
            # Prevent conflicting owners across an immutable prefix.
            witnesses([x for row in rows for x in row['facts']]+facts,None,self.scope)
            obj=dict(previous=rev,episode=episode,scope=self.scope,
                     admission='development_only',facts=facts)
            new=digest(obj)
            _publish(self.path/(new+'.json'),obj)
            _publish(self.head,new,replace=True)
            return new

    def snapshot(self,revision,*,exclude):
        check(bool(exclude),'target group required')
        return witnesses([x for event in self.read(revision) for x in event['facts']],
                         exclude,self.scope)
