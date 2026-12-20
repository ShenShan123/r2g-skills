"""Exploratory 5 ns area/STA screen. No signoff, no memory admission and no model."""
import json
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


def measure(run):
    log=run/'logs/2_1_floorplan.json'
    data=json.loads(log.read_bytes(),object_pairs_hook=list)
    _,area=next_pair(data,'__design__instance__area__stdcell')
    _,ws=next_pair(data,'__timing__setup__ws')
    if any(type(x) not in (int,float) or not abs(x)<1e30 for x in (area,ws)) or area<=0:
        raise ValueError('Unmeasured floorplan')
    stat=run/'reports_orfs/synth_stat.txt'
    # Hierarchical per-module counts do not represent the top-level total.
    totals=re.findall(r'Chip area for (?:top )?module .*?:\s*([0-9.]+)',stat.read_text())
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
