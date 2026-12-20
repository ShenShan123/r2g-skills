"""Exploratory 5 ns area/STA screen. No signoff, no memory admission and no model."""
import json
from pathlib import Path
import re
from hashlib import sha256
from trial_phases import next_pair
from engineer_options import CATALOG


def variants():
    items={s['id']:s['action']['config_edits'] for s in json.loads(CATALOG.read_bytes())['skills']
           if s['id'] in ('swap_arithmetic','extract_half','extract_full','booth_mul')
           and s.get('status')=='reference_only' and s.get('automatic_execution') is False}
    if len(items)!=4:
        raise ValueError('Mapping catalogue drift')
    edits={'base':{},'map_off':{'ADDER_MAP_FILE':''},**items}
    for name in ('extract_half','extract_full'):
        edits[name+'_speed']={**items[name],'ABC_AREA':'0'}
    return edits


def booth_variants():
    # Same 4500 ps state, Booth constant. Isolate FA selection and mapper.
    edits=variants()
    return {label:{**edits['booth_mul'], **delta} for label,delta in {
        'base':{}, 'map_off':edits['map_off'], 'extract_half':edits['extract_half'],
        'extract_full':edits['extract_full'], 'speed':{'ABC_AREA':'0'},
        'map_off_speed':{'ABC_AREA':'0','ADDER_MAP_FILE':''}}.items()}


def booth_validation():
    # Factorial, same retained timing edits in all four cells. Full signoff required.
    edits=variants()
    return {'base':{},'map_off':edits['map_off'],'booth':edits['booth_mul'],
            'booth_remap':{**edits['booth_mul'],**edits['map_off']}}


def measure(run):
    log=run/'logs/2_1_floorplan.json'
    data=json.loads(log.read_bytes(),object_pairs_hook=list)
    _,area=next_pair(data,'__design__instance__area__stdcell')
    _,ws=next_pair(data,'__timing__setup__ws')
    if any(type(x) not in (int,float) or not abs(x)<1e30 for x in (area,ws)) or area<=0:
        raise ValueError('Unmeasured floorplan')
    stat=run/'reports_orfs/synth_stat.txt'
    # Hierarchical per-module counts do not represent the top-level total.
    top=re.findall(r'Chip area for top module .*?:\s*([0-9.]+)',stat.read_text())
    totals=top or re.findall(r'Chip area for (?:top )?module .*?:\s*([0-9.]+)',stat.read_text())
    return dict(floorplan_area=area,setup_ns=ws,synthesis_area=float(totals[0]) if len(totals)==1 else None,
                hashes={p.name:sha256(p.read_bytes()).hexdigest() for p in (log,stat,run/'results/1_2_yosys.v')})


def render(rows):
    lines=['# Mapping screen · SKY130HD · 5 ns','',
           'Synthesis and floorplan only. No final timing, functional equivalence or repair verdict. '
           'All jobs start at the same retained checkpoint. Missing measurements remain unknown.','',
           '|Variant|Status|Synthesis µm²|Floorplan µm²|Setup WNS ns|Flows|Tools|Seconds|',
           '|---|---|---:|---:|---:|---:|---:|---:|']
    for row in rows:
        m=row.get('screen',{})
        c=row.get('costs',{})
        vals=[row['label'],row['status'],m.get('synthesis_area'),m.get('floorplan_area'),
              m.get('setup_ns'),c.get('flows'),c.get('tool_calls'),round(row['wall_s'],1) if 'wall_s' in row else None]
        lines.append('|'+'|'.join('—' if v is None else str(v) for v in vals)+'|')
    return lines


def check_stages(run, name, rc):
    """Accept only the two requested stage artifacts. Leave GDS gate and its rc intact."""
    if rc not in (0,1):
        raise ValueError('Tool failed')
    if rc:
        errors=[s for s in (run/'flow.log').read_text(errors='replace').splitlines() if s.startswith('ERROR:')]
        expected='ERROR: flow succeeded but expected ORFS GDS was absent or did not reach '+str(run/'final')+' '
        if len(errors)!=1 or not errors[0].startswith(expected):
            raise ValueError('Unexpected flow error')
    if json.loads((run/'r2g_action.json').read_bytes())['action_id']!=name:
        raise ValueError('Unowned screening run')
    stages=[('synth',0),('floorplan',0)]
    for file in ['stage_log.jsonl','stage_artifact_manifest.jsonl']:
        rows=list(map(json.loads,(run/file).read_text().splitlines()))
        if [(v['stage'],v['status']) for v in rows]!=stages:
            raise ValueError('Incomplete or additional stage')
    for r,artifact in zip(rows,['1_synth.odb','2_floorplan.odb']):
        path=run/'results'/artifact
        if (r['artifact']!=artifact or r['run_tag']!=run.name or r['flow_variant']!=name or
                not path.stat().st_size or sha256(path.read_bytes()).hexdigest()!=r['sha256']):
            raise ValueError('Stage artifact mismatch')


def audit_archive(root,output):
    from engineer_component_dev import read, digest, save, audit_run, require, ROOT
    reg=read(root/'registration.json')
    require(root!=ROOT and reg['screening_only'] and
            digest(root/'registration.json')==(root/'registration.sha256').read_text().strip(),'Registration')
    require(read(root/'state.json')['finished']==len(reg['jobs']),'Screen incomplete')
    for f,expected in reg['pins'].items():
        require(digest(root/f)==expected,'Screen inputs changed')
    rows=[]
    for job in reg['jobs']:
        name=job['name']
        project=root/'episodes'/name
        orig=read(root/'receipts'/(name+'.json'))
        require(orig['name']==name and orig['accounting']['passed'] and orig['costs']['requests']==0
                and orig['ledger_sha256']==digest(project/'reports/resource_ledger.jsonl'),'Accounting')
        row=dict(job,costs=orig['costs'],wall_s=orig['wall_s'],original=orig['status'],flow_rc=orig['flow_rc'])
        try:
            run,=(project/'backend').glob('RUN_*')
            check_stages(run,name,orig['flow_rc'])
            row.update(status='SCREENED',execution=audit_run(project,job),screen=measure(run))
        except (OSError,KeyError,ValueError) as exc:
            row.update(status='UNVERIFIED',error=str(exc))
        rows.append(row)
    output.mkdir()
    save(output/'audit.json',dict(archive=str(root),registration=digest(root/'registration.json'),
                                 audit_script_sha256=digest(Path(__file__)),rows=rows))
    lines=render(rows)
    lines[2:2]=['The full-flow wrapper required GDS after the requested floorplan endpoint. '
                'Original exit codes are preserved in audit.json. Only phase receipts were rechecked.', '']
    (output/'results.md').write_text('\n'.join(lines)+'\n')


if __name__=='__main__':
    import argparse
    cli=argparse.ArgumentParser()
    cli.add_argument('archive',type=Path)
    cli.add_argument('output',type=Path)
    opts=cli.parse_args()
    audit_archive(opts.archive.resolve(),opts.output.resolve())
