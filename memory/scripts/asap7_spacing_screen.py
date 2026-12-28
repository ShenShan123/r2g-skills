"""Side-by-side raw M1 spacing markers. No signoff authority or full-deck substitution."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from xml.etree import ElementTree as ET
import argparse
import os
import subprocess
import time

from asap7_sta_audit import check, read, save, sha

DECK='dc78ccd8b2b30498f25ef885c2c28a9c2a565c38cb30a87460282c8a36c7765d'
PATCH='f5dbdcf7074e2c7871c8028aee7bbede711741aac762b00b2fcc67a5a194d860'
WRAPPER='6dbf630fc1b0394192d4c9824e873088b421f1aa0abdcff8db24be80b2799821'


def diagnostic(deck,patch):
    """Execute just the paired checks in one pass on unchanged layers."""
    check(sha(deck)==DECK and sha(patch)==PATCH,'Unreviewed rule source')
    src=ET.parse(deck).findtext('text').splitlines()
    def only(prefix):
        match,=[s for s in src if s.startswith(prefix)]
        return match
    begin=src.index('if $in_gds')
    end=src.index('verbose(true)')
    lines=src[:end+1]+[only('m1 = input('),only('m4 = input(')]
    for name in ['M1.S.2','M1.S.3']:
        line,=[s for s in src if s.startswith('m1.space') and name+' :' in s]
        lines.append(line.split('.output(')[0]+f'.output("base_{name}", "{name} original")')
    lines.append(only('m4.space(25.nm, projection).edges.with_angle(0).with_length(0..44.nm).output'))
    check(0<begin<end and all(s.startswith('#') or not s.strip() for s in src[:begin]),'Unsupported header')
    return '\n'.join(lines)+'\n'+patch.read_text()


def count(path):
    root=ET.parse(path)
    rows=root.findall('items/item')
    counts=Counter(r.findtext('category').strip("'") for r in rows)
    keys=['base_M1.S.2','base_M1.S.3','M1.S.2','M1.S.3','M4.S.5']
    check(set(counts)<=set(keys) and set(keys)<={e.findtext('name') for e in root.findall('categories/category')},
          'Unexpected report labels')
    return {k:counts[k] for k in keys}


def run(name,entry,plan,work):
    dest=work/name
    dest.mkdir()
    data=dict(name=name,scope='three-rule projection screen',formal_launch_allowed=False,
              model_requests=0,orfs_flows=0,paper_data=False,status='UNVERIFIED')
    start=time.monotonic()
    try:
        gds=Path(entry['path'])
        check(sha(gds)==entry['sha256'],'GDS mismatch')
        db=dest/'diagnostic.lyrdb'
        cmd=[plan['klayout'],'-zz','-rd','in_gds='+str(gds),'-rd','report_file='+str(db),
             '-r',str(work/'diagnostic.drc')]
        with (dest/'klayout.log').open('x') as f:
            rc=subprocess.run(cmd,cwd=dest,stdout=f,stderr=subprocess.STDOUT,timeout=900,
                              env=dict(os.environ,HOME=str(dest),TMPDIR=str(dest))).returncode
        check(rc==0 and sha(gds)==entry['sha256'] and sha(work/'diagnostic.drc')==plan['screen_sha256'],
              'Tool or binding failure')
        data.update(status='MEASURED',markers=count(db),gds_sha256=entry['sha256'],xml_sha256=sha(db))
    except Exception as exc:
        data.update(reason=str(exc))
    data['seconds']=round(time.monotonic()-start,3)
    save(dest/'receipt.json',data)
    print(data,flush=True)
    return data


def main(source,controls,work):
    report=read(controls)
    reg=read(source/'registration.json')
    check(sha(source/'registration.json')==(source/'registration.sha256').read_text().strip()
          and report['dbu_nm']==0.25 and report['qualification'] is False
          and report['candidate']['mismatches']=={} and report['tests']>0
          and report['original']['deck_sha256']==DECK and set(reg['jobs'])==set(report['inputs']),
          'Missing geometry controls or candidate mismatch')
    exe=Path(reg['tools'])/'tehm-toolchain/klayout/bin/klayout'
    binary=exe.with_suffix('.bin')
    deck=source/'orfs/flow/platforms/asap7/drc/asap7.lydrc'
    for name,job in reg['jobs'].items():
        entry=report['inputs'][name]
        actual,=(source/'episodes'/name/'backend').glob('RUN*/results/6_final.gds')
        check(Path(entry['path']).samefile(actual) and entry['dbu_nm']==report['dbu_nm'] and
              sha(binary)==job['pins'][str(binary)] and job['pins'][str(deck)]==DECK,'Input drift')
    check(sha(exe)==WRAPPER,'Tool wrapper drift')
    body=diagnostic(deck,Path(__file__).with_name('asap7_m1_spacing.drc'))
    work.mkdir(parents=True,exist_ok=False)
    script=work/'diagnostic.drc'
    script.write_text(body)
    plan=dict(klayout=str(exe),klayout_sha256=sha(binary),controls_sha256=sha(controls),source_sha256=DECK,
              fragment_sha256=PATCH,screen_sha256=sha(script),inputs=report['inputs'],formal_launch_allowed=False)
    save(work/'plan.json',plan)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(lambda i:run(i,report['inputs'][i],plan,work),sorted(report['inputs'],reverse=True)))
    check(all(x['status']=='MEASURED' for x in results),'See screen receipts')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    for key in ('source','controls','work'):
        parser.add_argument(key,type=Path)
    args=parser.parse_args()
    main(args.source.absolute(),args.controls.absolute(),args.work.absolute())
