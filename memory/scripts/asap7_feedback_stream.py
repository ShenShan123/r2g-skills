"""Opt-in, ordered, development-only learning over bound GRT trials.

A design starts with the previous sealed revision. Both memory methods
consume the same records. Only the predeclared TEHM writer contributes.
A rejected edit is attached to its real parent, never to the restored one.
"""
from pathlib import Path

from asap7_sta_audit import check, read, save, sha
from feedback_book import Book
from feedback_planner import digest, make_fact, read_state


def measured_facts(host, ctx, root, folder, episode, group, scope):
    """Rebuild every transition from the executed branch and retained layout."""
    parent = root
    verified = []
    host.verify_head(ctx, parent)
    for i, ev in enumerate(episode['events'], 1):
        if 'receipt' not in ev:
            check(not any(k in ev for k in ('cost','feedback','active_odb','attempt'))
                  and (ev.get('outcome') in ('duplicate_not_launched','invalid_decision')
                       or (i == len(episode['events']) and 'action' not in ev)), 'missing trial receipt')
            continue
        path = folder/f'edit-{len(verified)+1}'
        trial = read(path/'result.json')
        check(ev['i'] == i and ev['carried'] is False and path == host.ROOT/ev['receipt']
              and path.resolve() == path and trial['out'] == str(path) and trial['name'] == ctx.name
              and trial['action'] == ev['action'] and ev['action'] in host.MENU
              and trial['cost'] == ev['cost'] and parent['odb_sha256'] == ev['from_odb']
              and read(folder/f'feedback-{len(verified)+1}.json') == ev, 'wrong physical branch')
        host.verify_head(ctx, trial)
        src = read(path/'inputs.json')
        origin = Path(parent['out'])/'result.json'
        check(src['source_odb'] == parent['odb'] and src['files'][str(origin)] == sha(origin)
              and src['files'][parent['odb']] == parent['odb_sha256'], 'unbound trial input')
        fact = make_fact(group,scope,root,parent,trial,sha(path/'result.json'))
        check(ev['before'] == read_state(parent) and ev['attempt'] == read_state(trial)
              and ev['feedback'] == fact and ev['outcome'] == fact['measurement']['outcome'],
              'unverifiable feedback')
        if fact['measurement']['keep']:
            parent = trial
        check(ev['active_odb'] == parent['odb_sha256'] and ev['verified_retained'] is True
              and ev['active'] == read_state(parent)
              and ev['rolled_back'] is (not fact['measurement']['keep']), 'retained state drift')
        verified.append(fact)
    final = read_state(parent)
    check(episode['attempts'] == len(verified) <= host.LIMIT and episode['final'] == final
          and episode['status'] == ('RESIDUAL' if final['deficits'] else 'STAGE_CLEAR')
          and episode['final_odb'] == parent['odb_sha256']
          and set(folder.glob('edit-*')) == {folder/f'edit-{i+1}' for i in range(len(verified))},
          'incomplete trajectory')
    return verified


class Stream:
    def __init__(self, host, reg):
        self.host = host
        self.root = host.ROOT
        self.reg = reg
        self.order = reg['stream_order']
        check(self.order and self.order == sorted(reg['tasks']) and reg['write_back'] is False
              and reg['formal_launch_allowed'] is False and reg['carry_prior'] is False
              and reg['paper_data'] is False and reg['strict']=='UNKNOWN', 'not a development stream')
        self.book = Book(self.root/'journal',reg['scope'])

    def seed(self):
        pool = self.host.acquire()
        check(pool == read(self.root/'experience.json') and self.book.latest() is None, 'bad stream start')
        return self.book.commit('donors',pool,validate=lambda x: x in pool)

    def view(self, n, revision):
        """Refuse stale heads, future episodes, changed results or a missing negative."""
        position = self.order.index(n) if n is not None else len(self.order)
        check(revision and revision == self.book.latest(), 'stale or absent prefix')
        rows = self.book.read(revision)
        check(rows and rows[0]['episode'] == 'donors'
              and rows[0]['facts'] == read(self.root/'experience.json'), 'wrong donors')
        index = 1
        for source in self.order[:position]:
            seal = read(self.root/f'published-{source}.json')
            check(seal['parent'] == digest(rows[index-1]), 'nonchronological prefix')
            results = {a:sha(self.root/'episodes'/f'{source}-{a}'/'result.json') for a in self.host.ARMS}
            check(seal['results'] == results, 'prior outcomes changed')
            if seal['facts']:
                check(index < len(rows) and rows[index]['episode'] == source
                      and digest(rows[index]['facts']) == seal['facts']
                      and all(x['group'] == self.reg['tasks'][source]['design'] for x in rows[index]['facts']),
                      'unexpected source')
                index += 1
            check(seal['published'] == digest(rows[index-1]), 'wrong revision')
        check(index == len(rows), 'future episode in prefix')
        if n is not None:
            return self.book.snapshot(revision,exclude=self.reg['tasks'][n]['design'])

    def publish(self, n, revision):
        self.view(n,revision)
        host = self.host
        ctx = host.scene(read(host.INVENTORY)['projects'][n])
        root = host.verify_start(n,ctx)
        results = {}
        rows = None
        for arm in host.ARMS:
            folder = self.root/'episodes'/f'{n}-{arm}'
            path = folder/'result.json'
            episode = read(path)
            check(episode['arm'] == arm and episode['task'] == n and episode['context'] == ctx.binding
                  and episode['registration'] == sha(host.REG) and episode['prefix'] == revision
                  and episode['status'] in ('RESIDUAL','STAGE_CLEAR') and episode['strict'] == 'UNKNOWN'
                  and episode['write_back'] is False and episode['paper_data'] is False
                  and episode['formal_launch_allowed'] is False, 'unverified episode')
            results[arm] = sha(path)
            if arm == 'TEHM':
                rows = measured_facts(host,ctx,root,folder,episode,
                                      self.reg['tasks'][n]['design'],self.reg['scope'])
        check(rows is not None, 'missing writer')
        new = revision
        if rows:
            proofs = {x['proof']:x for x in rows}
            new = self.book.commit(n,rows,validate=lambda x: proofs.get(x['proof']) == x)
        save(self.root/f'published-{n}.json',dict(parent=revision,published=new,
             results=results,facts=digest(rows) if rows else None))
        return new
