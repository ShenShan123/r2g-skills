"""Public, task-local evidence. No history, scoring labels or execution authority."""
from hashlib import sha256
import json
import math
from pathlib import Path
import re

from bound_signoff import read_transition


def path_evidence(report, *, asap7=False):
    """One reported worst register path. Arc delays are rounded by OpenSTA."""
    block = next((b for b in report.split('Startpoint: ')[1:]
                  if 'Path Type: max' in b and 'slack (VIOLATED)' in b), '')
    launch, _, data = block.partition('data arrival time')
    # ASAP7 RVT flops can expose inverted QN. The platform FA emits SN, not SUM.
    launch_pin = r'/QN? \(DFF\w+_ASAP7_75t_R\)' if asap7 else r'/Q \(sky130_fd_sc_hd__\w+\)'
    cell = r'\((\w+)_ASAP7_75t_R\)' if asap7 else r'\(sky130_fd_sc_hd__(\w+)\)'
    buffers = ('BUFx',) if asap7 else ('buf_', 'clkbuf_')
    scale = .001 if asap7 else 1.
    q = re.search(launch_pin, launch)
    if not q or not data:
        return None
    arcs = re.findall(r'^\s*\d+\s+\S+\s+\S+\s+([0-9.]+)\s+\S+\s+[\^v] '
                      r'\S+/(\w+) '+cell, launch[q.end():], re.M)
    logic = sum(float(d) for d, pin, cell in arcs if not cell.startswith(buffers))
    sums = [float(d) for d, pin, cell in arcs if
            ((pin, cell) == ('SN', 'FAx1') if asap7 else pin == 'SUM' and cell.startswith('fa_'))]
    if not logic:
        return None
    endpoint=re.search(r'^Endpoint:\s+(\S+)',block,re.M)
    identity={}
    if endpoint and block.split():
        names=[re.sub(r'\[\d+\]', '[]', n) for n in (block.split()[0],endpoint.group(1))]
        # Re-size and buffering alone do not identify a new structural path.
        chain=[(pin, re.sub(r'x[0-9p]+f?$' if asap7 else r'_\d+$','',cell)) for _,pin,cell in arcs
               if not cell.startswith(buffers)]
        identity['registers']=[block.split()[0],endpoint.group(1)]
        identity['family']=sha256(json.dumps([names,chain]).encode()).hexdigest()
    return {**identity,'sum_arcs': len(sums), 'sum_delay_ns': round(sum(sums)*scale, 6 if asap7 else 3),
            'logic_delay_ns': round(logic*scale, 6 if asap7 else 3),
            'clock_tree_in_path': 'clkbuf_' in launch and 'clkbuf_' in data.split('data required time')[0]}


def capture(project, verdict, *, snapshot=None):
    """Bind the summary and its optional diagnostics to the judged run only."""
    project = Path(project)
    observed, proof = read_transition(project, verdict, snapshot=snapshot)
    out = {'proof': proof, 'facts': {}, 'messages': [], 'setup': False}
    if observed.get('status') != 'MEASURED_SIGNOFF':
        return out
    run = project/'backend'/observed['run']
    def read(rel):
        p = run/rel
        if not p.is_file() or not p.resolve().is_relative_to(run):
            return ''
        raw = p.read_bytes()
        proof['hashes'][rel] = sha256(raw).hexdigest()
        return raw.decode(errors='replace')
    from engineer_executor import asap7_contract
    manifest_path = project/'manifest.json'
    manifest = json.loads(manifest_path.read_bytes()) if manifest_path.is_file() else {}
    asap7 = asap7_contract(manifest)
    from pin_diagnosis import diagnose
    conflict = None if asap7 else diagnose(read, observed, proof)
    if conflict:
        pointer = Path(snapshot or project)/'backend/.r2g_signoff_run'
        if json.loads(pointer.read_bytes()).get('def_sha256') == proof['hashes'].get('results/6_final.def'):
            out['pin_conflict'] = conflict
        else:
            proof.pop('pin_pairs',None)
    # Same public log selection as the host, scoped to the verified layout.
    lines = read('flow.log').splitlines()
    for level, limit in [('ERROR', 8), ('WARNING', 6)]:
        hits = (s for s in lines if re.match(r'^\['+level+r' [A-Z]+-\d+\]', s))
        out['messages'].extend(list(dict.fromkeys(hits))[:limit])
    if 'A6_setup' not in observed['failed_checks'] or observed['setup_wns'] >= 0:
        return out
    out['setup'] = True
    report = read('reports_orfs/6_finish.rpt')
    path = path_evidence(report, asap7=asap7)
    if not path:
        return out
    for label, name in [('wns', 'setup_wns'), ('tns', 'setup_tns')]:
        vals = re.findall(r'^'+label+r' max\s+(-?\d+(?:\.\d+)?)\s*$', report, re.M)
        if len(vals) != 1 or abs(float(vals[0]) - observed[name]*(1000 if asap7 else 1)) > .005001:
            return out
    rows=list(map(json.loads, read('stage_log.jsonl').splitlines()))
    stages = {s['stage']: s['status'] for s in rows}
    if len(stages)==len(rows):
        out['stage_seconds']={s['stage']:s['elapsed_s'] for s in rows if s['status']==0
                              and type(s.get('elapsed_s')) in (int,float) and 0<=s['elapsed_s']<1e30}
    if stages.get('finish') != 0 or stages.get('cts') != 0:
        return out
    cfg = json.loads((run/'effective-config.json').read_bytes())['effective']
    if not any((cfg.get(k) or {}).get('value') for k in ('CORE_AREA','DIE_AREA','FLOORPLAN_DEF','FOOTPRINT')):
        out['utilization']=(cfg.get('CORE_UTILIZATION') or {}).get('value')
    synth, cts = read('logs/1_2_yosys.log'), read('logs/4_1_cts.log')
    facts = {'logic_ns': path['logic_delay_ns'], 'fa_sum_ns': path['sum_delay_ns'],
             'fa_sum_arcs': path['sum_arcs']}
    for setting, name in [('1', 'area'), ('0', 'speed')]:
        if ((cfg.get('ABC_AREA') or {}).get('value') == setting and
                f'Using ABC {name} script.' in synth and f'/abc_{name}.script ' in synth):
            facts['abc'] = name
    if (cfg.get('ADDER_MAP_FILE') or {}).get('value') and 'Executing EXTRACT_FA pass' in synth:
        facts['fa_pre_mapped'] = True
    margin = (cfg.get('SETUP_SLACK_MARGIN') or {}).get('value')
    if margin is not None and re.search(r'^repair_timing .*?-setup_margin '+re.escape(str(margin))+r'(\s|$)',cts,re.M):
        facts['cts_margin_ns'] = str(float(margin)/1000) if asap7 else str(margin)
        if 'RSZ-0062' in cts:
            facts['cts_setup_residual'] = True
    if (run/'executor.jsonl').is_file():
        from stage_priority import measured
        profile=None if asap7 else measured(run,observed,verdict)
        if profile:
            out['stage_profile']=profile
        from engineer_trials import read_facts
        read_facts(read,facts)
        if asap7 and 'dp_wns_ns' in facts:
            facts['dp_wns_ns'] /= 1000
        # The preamble can announce an ABC script that abc_new later replaces.
        if facts.get('mapped_with')=='abc_speed_gia_only.script':
            facts.pop('abc',None)
        if not asap7 and 'synth' in stages and facts.get('fa_pre_mapped') and 'R2G_ADDER_EXTRACTION ' in synth:
            netlist=read('results/1_2_yosys.v')
            count=len(re.findall(r'^\s*sky130_fd_sc_hd__ha_\d+\s+\S+\s*\(',netlist,re.M))
            if count:
                facts['mapped_half_adders']=count
        if 'synth' not in stages and (run/'resume_meta.json').is_file():
            from continuity import inherited_synth
            parent=inherited_synth(run)
            if parent:
                proof['inherited_synth']=parent
                facts.update(mapped_with=parent['receipt']['abc_script'],
                             abc_target_ps=parent['receipt']['ps'],abc_inherited=True)
            else:
                for k in ('abc','fa_pre_mapped','preopt_mul_operands_not_path_proof','booth_shapes_preopt'):
                    facts.pop(k,None)
                facts['abc_inherited']='UNKNOWN'
        if facts.get('booth_shapes_preopt'):
            from engineer_trials import path_multiplier,CANONICAL
            shape=path_multiplier(read(CANONICAL),path.get('registers'))
            if shape in facts['booth_shapes_preopt']:
                out['product_hint']=shape
    out.update(facts=facts, path=path, deficit_ns=-observed['setup_wns'])
    return out


def path_change(before, after):
    a,b=[(c or {}).get('path') or {} for c in (before,after)]
    if a.get('family') and b.get('family') and a['family']!=b['family']:
        return {'sum_arcs':[a['sum_arcs'],b['sum_arcs']],
                'instruction':'Worst path changed. Reassess on the active path and keep retained edits.'}


def enrich(observation, context):
    if not context:
        return
    knobs = observation.get('config_knobs')
    if isinstance(knobs, dict):
        for key in ('VERILOG_INCLUDE_DIRS','VERILOG_FILES','SDC_FILE'):
            knobs.pop(key, None)
    observation['tool_messages'] = context['messages']
    if context['facts']:
        observation['worst_setup_path'] = dict(context['facts'])


def _core_inputs(context, verdict):
    area=((verdict or {}).get('envelope') or {}).get('area') or {}
    core=(area.get('metrics') or {}).get('core') or {}
    try:
        now=float((context or {})['utilization'])
        final,ref,cap=(float(core[k]) for k in ('final','ref','cap'))
        if not (0<now<=100 and final>0 and ref>0 and cap>=0):
            return
        bound=ref*(1+cap)
        floor=now*final/bound
        if all(math.isfinite(v) for v in (bound,cap,final,ref,floor)) and floor>0:
            return now,final,ref,cap,floor
    except (ValueError,KeyError,TypeError,ArithmeticError):
        return


def area_preview(context, verdict):
    """Show the same estimate before a manual edit or a tool choice."""
    data=_core_inputs(context,verdict)
    if data:
        now,final,ref,cap,floor=data
        return {'current_pct':now,'min_whole_pct':math.ceil(floor),
                'cap_pct':round(cap*100,1),
                'basis':'CORE_UTILIZATION only. Estimated core = current core * current_pct / target_pct. Netlist changes invalidate estimate. Verify actual area.'}


def area_forecast(context,verdict,edits):
    if not edits or set(edits)!={'CORE_UTILIZATION'}:
        return
    data=_core_inputs(context,verdict)
    if not data:
        return
    now,final,ref,cap,floor=data
    try:
        target=float(edits['CORE_UTILIZATION'])
        if not 0<target<=100:
            return
        estimate=now*final/target
        growth=100*(estimate/ref-1)
        if math.isfinite(estimate) and math.isfinite(growth):
            return {'estimated_growth_pct':round(growth,1),'estimated_core_um2':round(estimate,2),
                    'cap_pct':round(100*cap,1),'over_cap':target<floor,
                    'basis':'fixed netlist estimate only'}
    except (TypeError,ValueError,ArithmeticError):
        return


def annotate_public_tools(actions, context, verdict):
    """A first-order estimate, never a reason to suppress a public option."""
    for action in actions:
        if action.get('unset') or action.get('rerun_from')!='floorplan':
            continue
        forecast=area_forecast(context,verdict,action.get('set'))
        if forecast and forecast['over_cap']:
            action['core_area_risk']=forecast


def local_block(context, edits):
    """Additional abstention only. Explicit agent choices remain available."""
    if not context or not context['setup']:
        return None
    f = context['facts']
    if edits.get('ADDER_MAP_FILE') == '' and not (f.get('fa_pre_mapped') and f.get('fa_sum_arcs',0)>=2):
        return 'no_verified_mapped_adder_chain'
    if len(edits)==1 and 'ABC_AREA' in edits:
        if 'abc' not in f:
            return 'unknown_active_abc_script'
        if str(edits['ABC_AREA']) == {'area':'1','speed':'0'}[f['abc']]:
            return 'same_active_abc_script'
        if (f.get('fa_pre_mapped') and f['fa_sum_arcs'] and
                f['logic_ns']-f['fa_sum_ns'] < context['deficit_ns']):
            return 'limited_nonadder_delay_advisory_only'
    return None
