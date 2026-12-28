"""Compile the audited ASAP7 margin study into a frozen, advisory-only index.

No hand-selected boundary cases, repeat votes, promoted rules or control-arm edits.
The source digests identify the specific development study, not a task policy.
"""
import csv
import math
from pathlib import Path

import feedback_coupling as paths
import feedback_planner as planner
from asap7_sta_audit import check, read, sha
from feedback_engineering import S, T, M, JOINT, features

STUDY = 'asap7-margin-20261228'
OLD = 'asap7-transfer-20261227'
SELECTIONS = {
    STUDY:'6590c311d99e5a066d8dea0862732de8473532635d127843bdca3b60b0b894f3',
    OLD:'fb4c301794c184a65dc94e3251c72eb97d380ac7f49c62a2bd80d2df113477ae',
}
PACK = 'efea1badb6e095b713dd98407c253523391aaf451eba6f5524d432f117ccfdab'
PAIRS = '5f2a7d3f72cdddd0a3561ec6cc14f563d7b02d03eb4a210b5533e6fb8496f5f7'
OPS = dict(S=S,T=T,M=M)


def identity(project):
    """Missing upstream ownership disables use. No inference from design names."""
    rtl = project['source_rtl']
    origins = project.get('origin')
    if not origins:
        dirs = {Path(f).parents[1] for f in rtl}
        if len(dirs)!=1:
            return None
        meta = dirs.pop()/'design_meta.json'
        if not meta.is_file():
            return None
        manifest = read(meta)
        if manifest['top']!=project['top']:
            return None
        origins = manifest.get('rtl_files')
    if not rtl or not origins:
        return None
    groups = set()
    for path in origins:
        parts = Path(path).parts
        if 'work' not in parts:
            return None
        suffix = parts[parts.index('work')+1:]
        if suffix and suffix[0]=='_downloads':
            suffix = suffix[1:]
        if len(suffix)<2:
            return None
        groups.add(suffix[0].casefold())
    return dict(design=project['design'],top=project['top'],groups=sorted(groups),
                rtl=sorted(set(rtl.values())))


def independent(a,b):
    return bool(a and b and a['groups'] and b['groups'] and a['rtl'] and b['rtl']
                and a['design']!=b['design'] and a['top']!=b['top']
                and set(a['groups']).isdisjoint(b['groups']) and set(a['rtl']).isdisjoint(b['rtl']))


def _row(path, expected=None):
    receipt = path/'result.json'
    if expected:
        check(sha(receipt)==expected,'unregistered source measurement')
    x = read(receipt)
    check(path==Path(x['out']) and x['strict']=='UNKNOWN' and x['write_back'] is False
          and not x['cost']['model_requests'],'incompatible source')
    check(all(sha(path/f)==h for f,h in x['artifacts'].items()),'source artifact drift')
    if x['status']=='MEASURED':
        check(sha(path/'trial.odb')==x['odb_sha256'],'source layout drift')
        planner.read_state(x)
    return x


def _trial(parent, action, path, expected=None):
    x = _row(path,expected)
    source = read(path/'inputs.json')
    check(x['binding']==parent['binding'] and x['action']==action and
          x['period_ps']==parent['period_ps'] and x['parent_sha256']==parent['odb_sha256']
          and source['source_odb']==parent['odb'] and source['files'][parent['odb']]==parent['odb_sha256']
          and source['files'][parent['out']+'/result.json']==sha(Path(parent['out'])/'result.json'),
          'wrong action or parent')
    return x


def _example(project,root,prefix,pair,proof):
    owner = identity(project)
    check(owner and len(owner['groups'])==1 and len(pair)==2,'ambiguous source group')
    check(all(math.isfinite(x['seconds']) and x['seconds']>0 for x in pair),'missing price')
    state = planner.read_state(root)
    check(state['area_ok'] and root['name'] and (set(state['deficits'])==JOINT if not prefix
          else set(state['deficits'])=={'SS.setup'} and state['deficits']['SS.setup'][0]<=state['period_ps']*.01),
          'outside reference domain')
    return dict(cluster=owner['groups'][0],owner=owner,layout=state['layout'],prefix=prefix,
                features=features(state,paths.observe(root['out'],root)),pair=pair,proof=proof)


def _order(folder,root,key,record):
    proof = record[key+'_proof']
    check(sha(folder/'order.json')==proof,'order evidence drift')
    result = read(folder/'order.json')
    first = _trial(root,OPS[key[0]],folder/'first')
    chain = [first]
    if result['edits']==2:
        chain.append(_trial(first,OPS[key[1]],folder/'second'))
    check(all(r['status']=='MEASURED' for r in chain) and result['edits']==len(chain),'incomplete order')
    retained = next(r for r in [root]+chain if r['out']==result['retained'])
    start = planner.read_state(root)
    end = planner.read_state(retained)
    residual = planner.residual(start,end)
    check(residual==result['residual'] and result['clear']==(end['area_ok'] and not end['deficits'])
          and int(record[key])==int(result['clear']),'unverified order')
    downside = (not end['area_ok'] or residual['new'] or retained==root
                or any(not r['area_ok'] for r in chain))
    return dict(outcome='regression' if downside else 'clear' if result['clear'] else 'partial',
                gain=1-residual['severity'],seconds=sum(r['cost']['wall_s'] for r in chain),
                peak=max([0.]+[planner.read_state(r)['area']/start['area']-1 for r in chain]),
                steps=len(chain),proof=proof)


def compile_study(base):
    """Read measured parents only during preparation. Runtime needs the small sealed index."""
    checks = base/'checks'
    archive = base/'runs'/(STUDY+'-r1')
    directory = checks/STUDY
    projects = {}
    for study,h in SELECTIONS.items():
        selection = checks/study/'inventory/selection.json'
        check(sha(selection)==h,'source identities changed')
        projects.update(read(selection)['projects'])
    pack = directory/'engineer-candidates.json'
    table = directory/'orders.csv'
    check(sha(pack)==PACK and sha(table)==PAIRS,'source study drift')
    src = read(pack)
    check(src['automatic_execution'] is False and src['write_back'] is False
          and src['strict']=='UNKNOWN' and src['paper_data'] is False,'wrong evidence grade')
    examples = []
    with table.open() as fp:
        for row in csv.DictReader(fp):
            if row['group'] not in ('P90','P95') or row['winner']=='unknown':
                continue
            n = row['design_id']
            home = (archive/'p90' if row['group']=='P90' else archive)/n
            root = _row(home/'root')
            check(root['name']==n and root['odb_sha256']==row['root_odb']
                  and root['period_ps']==int(row['period_ps']),'order baseline changed')
            pair = [_order(home/k,root,k,row) for k in ('ST','TS')]
            examples.append(_example(projects[n],root,[],pair,planner.digest(pair)))
    by_proof = {r['proof']:r for r in src['repair_examples']}
    for entry in src['paired']:
        n = entry['id']
        pair = []
        for key,action in [('zero',T),('two_hundred',M)]:
            rec = by_proof[entry[key]]
            check(rec['id']==n and rec['order']==entry['prefix'] and rec['order'] in ('ST','TS')
                  and not rec['execution_authority'] and not rec['admitted_positive']
                  and rec['parent_proof']==entry['pre'],'unexpected repair record')
            parent = _row(Path(rec['parent']),entry['pre'])
            check(parent['name']==n and parent['action']==OPS[rec['order'][-1]],'wrong prefix')
            trial = _trial(parent,action,Path(rec['trial']),entry[key])
            outcome = rec['outcome']
            growth = gain = 0.
            if trial['status']=='MEASURED':
                state = planner.read_state(parent)
                end = planner.read_state(trial)
                growth = max(0.,end['area']/state['area']-1)
                gain = 1-planner.residual(state,end)['severity']
                check(outcome==planner.transition(parent,parent,trial)['outcome'],'wrong effect')
            else:
                check(outcome=='UNKNOWN','missing result')
            pair.append(dict(outcome=outcome,peak=growth,gain=gain,steps=1,
                             seconds=trial['cost']['wall_s'],proof=entry[key]))
        prefix = [OPS[k] for k in entry['prefix']]
        examples.append(_example(projects[n],parent,prefix,pair,planner.digest(entry)))
    return dict(source=PACK,pairs=PAIRS,examples=examples,execution_authority=False)


def view(book, target, layout):
    if not target:
        return []
    check(book['source']==PACK and book['pairs']==PAIRS and book['execution_authority'] is False,
          'unregistered engineering evidence')
    return [x for x in book['examples'] if independent(target,x['owner']) and x['layout']!=layout]
