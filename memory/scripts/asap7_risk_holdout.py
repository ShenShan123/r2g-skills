"""Reserve IP-disjoint candidate RTL without running EDA or using outcome labels."""
import argparse
from collections import Counter
import csv
import hashlib
import json
from pathlib import Path
import re
import sqlite3

def experiment_root(script):
    """Resolve both runtime/memory/scripts and runs/NAME/code/memory/scripts."""
    code = Path(script).resolve().parents[2]
    if code.name == 'runtime':
        return code.parent
    if code.name == 'code' and code.parents[1].name == 'runs':
        return code.parents[2]
    raise ValueError('not a maintenance tree or a frozen experiment')


RTL = Path.home()/'RTL/test'
SEED = 'asap7-risk-20261228-v1'
NAMES = {'registration.json','selection.json','protocol.json','roster.json','state.json',
         'results.json','review.json','history-review.json','tasks.json','cases.json','inventory.json'}
INPUT = re.compile(r'^[a-zA-Z_]\w*$')
ID = re.compile(rb'(?<![a-zA-Z0-9])C[0-9]{5}(?![0-9])')
COMMENT = re.compile(rb'//[^\n]*|/\*.*?\*/',re.S)
MODULE = re.compile(rb'\bmodule\s+([a-zA-Z_]\w*)')
RISING = re.compile(rb'\bposedge\s+([a-zA-Z_]\w*)')
BANDS = [(6000,24000),(24000,80000),(80000,600000)]
PER_BAND = 8


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read(path):
    return json.loads(path.read_bytes())


def require(test,msg):
    if not test:
        raise ValueError(str(msg))


def canon(x):
    return re.sub('[^a-z0-9]','',x.lower().removesuffix('.git'))


def identity(row):
    return {('owner',canon(row['owner'].split('/')[-1])),
            ('repository',canon(row['repository_url'].split('/')[-1])),
            ('design',row['design_id']),('top',canon(row['top_module'])),
            ('fingerprint',row['structural_fingerprint']),
            *(('rtl',u['sha256']) for u in row['source_units'])}


def source(path,expected):
    content=path.read_bytes()
    require(digest(content)==expected,path)
    return COMMENT.sub(b' ',content)


def modules(content):
    return {('top',canon(m.decode())) for m in MODULE.findall(content)}


def historical(base):
    """Scan only for historical identifiers, never branch on results."""
    from asap7_engineering import identity as identify
    files=[p for p in (base/'runs').glob('*/*.json') if p.name in NAMES]
    inventories=sorted((base/'checks').glob('asap7-*/inventory/index.json'))
    files+=inventories+list((base/'checks').glob('asap7-*/inventory/selection.json'))
    files+=[base/'checks/asap7-threeway-20261227/native/sources.json']
    used=set()
    index={}
    for p in sorted(files):
        b=p.read_bytes()
        ids=sorted({k.decode() for k in ID.findall(b)})
        index[str(p.relative_to(base))]=dict(sha=digest(b),ids=ids)
        used.update(ids)
    db=base/'pool/experience.sqlite'
    require(not Path(str(db)+'-wal').exists(),'take a consistent pool snapshot first')
    sha=digest(db.read_bytes())
    con=sqlite3.connect(db.as_uri()+'?mode=ro&immutable=1',uri=True)
    try:
        names={json.loads(s)['design'] for s, in con.execute('select identity_json from experiences')}
    finally:
        con.close()
    require(sha==digest(db.read_bytes()),'pool changed')
    used.update(n for n in names if ID.fullmatch(n.encode()))
    index['pool/experience.sqlite']=dict(sha=sha,designs=sorted(names))
    keys={('top',canon(n)) for n in names}
    for group in ('secworks','alexforencich','verilog-ethernet','verilog-axis','picorv32',
                  'opencores','freecores','riscv','ibex','lowrisc','i2c','des'):
        keys.update((k,canon(group)) for k in ('owner','repository'))
    rows={}
    for p in inventories:
        for key,r in read(p)['projects'].items():
            src=r['source_rtl']
            keys.update([('top',canon(r['top'])),('top',canon(r['design']))])
            for path,h in src.items():
                keys.add(('rtl',h))
                keys.update(modules(source(Path(path),h)))
            groups=(identify(r) or {}).get('groups',[])
            for group in groups:
                keys.update((k,canon(group)) for k in ('owner','repository'))
            rows[key]=dict(top=r['top'],groups=groups,design=r['design'],source_rtl=src)
    require(len(rows)>=42,'missing ASAP7 history')
    return used,index,keys,rows


def load(test):
    root=test/'rtl-certified-handoff-0002'
    inputs=[root/'metadata/INVENTORY.jsonl',root/'metadata/PROVENANCE.jsonl',
            test/'inventory_sky130hd.csv',test/'split_frozen.json']
    inventory,provenance=[{r['handoff_id']:r for r in map(json.loads,p.open())} for p in inputs[:2]]
    require(inventory.keys()==provenance.keys(),'mismatched release')
    families=read(inputs[3])['families']
    with inputs[2].open() as stream:
        for r in csv.DictReader(stream):
            cid=r['design'].split('__')[0]
            item=inventory[cid]
            require(item['name']==r['design'] and families[r['family']]==r['split'],cid)
            item.update(split=r['split'],clock=r['clock_port'] if r['clock_kind']=='real' else None)
    for cid,r in inventory.items():
        p=provenance[cid]
        require(all(r[k]==p[k] for k in ('design_id','repository_url','source_dir','commit_sha')),cid)
        r.update(source_units=p['source_units'],binding=p['pinned_binding'])
    return root,inventory,{str(p):digest(p.read_bytes()) for p in inputs}


def rtl_bytes(root,r):
    return b'\n'.join(source(root/r['source_dir']/u['path'],u['sha256']) for u in r['source_units'])


def eligible(r):
    return (r.get('split')=='heldout' and r.get('clock') and INPUT.fullmatch(r['clock'])
            and r['frontend_route']=='verilog-native' and r['binding']=='PINNED_GIT_TREE'
            and INPUT.fullmatch(r['top_module']) and r['structural_fingerprint']
            and r['source_units'] and all(u['language']=='verilog' and u['path'].endswith('.v')
                    and re.fullmatch(r'[\w./-]+',u['path']) and '..' not in Path(u['path']).parts
                    and not Path(u['path']).is_absolute() for u in r['source_units']))


def make_candidate(root,r):
    text=rtl_bytes(root,r)
    edges=set(RISING.findall(text))
    if (r['top_module'].encode() not in MODULE.findall(text) or r['clock'].encode() not in edges
            or b'\x60include' in text):
        return 'static_check'
    doc=root/r['directory']/'DESIGN.json'
    design=read(doc)
    require(design['handoff_id']==r['handoff_id'] and design['top_module']==r['top_module'],doc)
    if design['defines'] or design['modifications']!='None (unmodified upstream bytes)':
        return 'build_context'
    mapping={u['path']:u['sha256'] for u in r['source_units']}
    require({x['path']:x['sha256'] for x in design['source_files']}==mapping,doc)
    files={str(root/r['source_dir']/x['path']):x['sha256'] for x in design['source_files']}
    size=sum(Path(f).stat().st_size for f in files)
    band=next((i for i,(a,b) in enumerate(BANDS) if a<=size<b),None)
    if band is None:
        return 'size'
    return dict(design=r['name'],top=r['top_module'],clock=r['clock'],source_rtl=files,
                repository_url=r['repository_url'],owner=r['owner'],revision=r['commit_sha'],
                fingerprint=r['structural_fingerprint'],band=band,rtl_bytes=size,
                design_json=str(doc),design_sha256=digest(doc.read_bytes()),
                modules=sorted(v for k,v in modules(text)),observed_posedges=sorted(x.decode() for x in edges))


def reserve(root,inventory,blocked):
    selected={}
    reserves=[]
    held=set()
    log={}
    count=Counter()
    for cid in sorted(inventory,key=lambda k:digest((SEED+':'+k).encode())):
        r=inventory[cid]
        if not eligible(r):
            log[cid]='ineligible'
            continue
        keys=identity(r)
        if keys & blocked:
            log[cid]='history'
            continue
        project=make_candidate(root,r)
        if isinstance(project,str):
            log[cid]=project
            continue
        keys.update(('top',m) for m in project['modules'])
        if keys & blocked:
            log[cid]='module_overlap'
        elif keys & held:
            log[cid]='within_holdout'
        elif count[project['band']]>=PER_BAND:
            log[cid]='band_full'
            reserves.append((cid,project,keys))
        else:
            held.update(keys)
            count[project['band']]+=1
            selected[cid]=project
            log[cid]='reserved'
    # Static strata can be sparse. Fill the remaining places in the original
    # seed order before any qualification and recheck all conflicts.
    for cid,project,keys in reserves:
        if len(selected)>=PER_BAND*len(BANDS):
            break
        if keys & held:
            log[cid]='within_holdout'
            continue
        held.update(keys)
        selected[cid]=project
        log[cid]='reserved_fill'
    return selected,log


def build(base,test=RTL):
    root,inventory,inputs=load(test)
    registered,history,blocked,prior=historical(base)
    used=sorted(registered & inventory.keys())
    for cid in used:
        r=inventory[cid]
        blocked.update(identity(r))
        if r['frontend_route'].startswith('verilog'):
            blocked.update(modules(rtl_bytes(root,r)))
    selected,log=reserve(root,inventory,blocked)
    audit=dict(historical_inputs=history,certified_inputs=inputs,registered=used,
               unmatched_codes=sorted(registered-inventory.keys()),prior_asap=prior,
               unknown_asap_origin=sorted(k for k,v in prior.items() if not v['groups']),
               historical_keys=sorted(blocked),disposition=log)
    selection=dict(protocol=SEED,requested=PER_BAND*len(BANDS),bands=BANDS,projects=selected,
                   qualified=False,design_order=list(selected),historical_baseline='external SKY130HD',
                   counts=dict(Counter(log.values())),status='RESERVED_NOT_QUALIFIED',signoff='UNKNOWN',
                   source_sha=digest(Path(__file__).read_bytes()),audit_sha=digest(encode(audit)))
    return selection,audit


def encode(obj):
    return (json.dumps(obj,sort_keys=True,indent=2)+'\n').encode()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory',type=Path)
    parser.add_argument('--rtl',type=Path,default=RTL,help='root of the certified RTL inventory')
    parser.add_argument('--check',action='store_true',help='recompute every source and compare')
    args=parser.parse_args()
    base=experiment_root(__file__)
    require(args.directory.resolve().is_relative_to((base/'checks').resolve()),'use a new checks directory')
    selection,audit=build(base,args.rtl.resolve())
    for name,obj in [('audit.json',audit),('selection.json',selection)]:
        path=args.directory/name
        if args.check:
            require(path.read_bytes()==encode(obj),f'drift: {path}')
        else:
            args.directory.mkdir(parents=True,exist_ok=True)
            with path.open('xb') as f:
                f.write(encode(obj))
    print(len(selection['projects']),selection['counts'],digest(encode(selection)))


if __name__=='__main__':
    main()
