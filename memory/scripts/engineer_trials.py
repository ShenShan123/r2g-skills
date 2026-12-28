"""Local, revocable trial references. Never add evidence to the rule store."""
import json
import re
import math
from pathlib import Path
from hashlib import sha256

from engineer_executor import VERSION
from engineer_options import CATALOG
import t2a_envelope as envelope


def multiplier_inventory(text):
    # Canonical operands, before optimization. Do not infer criticality, folding or equivalence.
    counts={'literal':0,'variable':0,'unknown':0}
    for cell in re.findall(r'^  cell \$mul .*?^  end$',text,re.M|re.S):
        ports=re.findall(r'^    connect \\([AB]) (.+)$',cell,re.M)
        if sorted(p for p,_ in ports)!=['A','B']:
            counts['unknown']+=1
        elif any(re.fullmatch(r"-?[0-9]+(?:'[01]+)?",v) for _,v in ports):
            counts['literal']+=1
        elif all('\\' in v or '$' in v for _,v in ports):
            counts['variable']+=1
        else:
            counts['unknown']+=1
    return counts


CANONICAL='results/1_1_yosys_canonicalize.rtlil'


def booth_shapes(text):
    """Yosys booth eligibility only, before folding. Never claim path membership."""
    shapes=set()
    for cell in re.findall(r'^  cell \$mul .*?^  end$',text,re.M|re.S):
        if not multiplier_inventory(cell)['variable']:
            continue
        params=re.findall(r'^    parameter \\([ABY])_WIDTH (\d+)$',cell,re.M)
        if sorted(x for x,_ in params)!=['A','B','Y']:
            continue
        widths=dict(params)
        a,b,y=(int(widths[k]) for k in 'ABY')
        if min(a,b)>=4 and y>=8:
            shapes.add((a,b,y))
    return [list(x) for x in sorted(shapes)]


def read_facts(read, facts):
    raw=read(CANONICAL)
    if raw:
        counts=multiplier_inventory(raw)
        if counts['variable'] and (shapes:=booth_shapes(raw)):
            facts['booth_shapes_preopt']=shapes
        if sum(counts.values()):
            facts['preopt_mul_operands_not_path_proof']=counts
    receipts=read('executor.jsonl')
    if not receipts:
        return
    rows=list(map(json.loads,receipts.splitlines()))
    for row in rows:
        if row['stage']=='synth':
            facts.update(abc_target_ps=row['ps'],mapped_with=row['abc_script'])
        if row['stage']=='cts':
            facts['early_timing_to_cts']=row['cts_input']=='3_6_place_repair_timing'
        if 'arithmetic_swaps' in row:
            facts['arithmetic_swaps']=row['arithmetic_swaps']
    dp=read('logs/3_5_place_dp.json')
    if dp:
        slacks=[v for k,v in json.loads(dp,object_pairs_hook=list) if k.endswith('__timing__setup__ws')]
        if len(slacks)==1 and type(slacks[0]) in (int,float) and abs(slacks[0])<1e30:
            facts['dp_wns_ns']=slacks[0]


def remaining_edits(required, cfg, live):
    """Omit satisfied settings only when the bound run confirms them."""
    pending = {}
    for key, value in required.items():
        actual = live(key)
        if actual == value:
            if key in cfg and cfg[key] != value:
                return {}
        elif cfg.get(key) == value:
            return {}
        else:
            pending[key] = value
    return pending


def confirmed_values(project, proof, raw):
    run = Path(project) / 'backend' / proof['run']
    try:
        payload = (run / 'effective-config.json').read_bytes()
        if (sha256(raw).hexdigest() != proof['config_sha256'] or
                sha256(payload).hexdigest() != proof['hashes']['effective-config.json']):
            return {}
        data = json.loads(payload)
        if data['status'] != 'PASS' or data['errors']:
            return {}
        return {k: v['value'] for k, v in data['effective'].items()
                if v.get('origin') in ('file', 'command line')}
    except (OSError, KeyError, ValueError, TypeError, AttributeError):
        return {}


def trials(project,manifest,context,combos,retained,*,snapshot=None,adaptive=False):
    if manifest.get('engineer_executor')!=VERSION or not context or not context.get('setup'):
        return
    run=context['proof']['run']
    raw=(Path(snapshot or project)/'constraints/config.mk').read_bytes()
    cfg=envelope.effective_config(raw.decode())
    values=confirmed_values(project,context['proof'],raw)
    facts=context['facts']
    entries={e['id']:e for e in json.loads(CATALOG.read_text())['skills']
             if e.get('executor')==VERSION and e.get('status')=='reference_only' and
                e.get('automatic_execution') is False and e['platform']==manifest['platform']
                and e['action']['kind']=='config_delta'}

    def make(name,why,bind):
        entry=entries[name]
        action=entry['action']
        required=action['config_edits']
        edits=remaining_edits(required,cfg,values.get)
        if (not edits or not set(required)<=set(manifest['allowlist'])
                or not envelope.check_config(manifest,{**cfg,**edits},project=project)['ok']):
            return
        if edits != required:
            bind=dict(bind,required_settings=required,effective_config=context['proof']['hashes']['effective-config.json'])
        yield dict(id=name,authority='optional_reference',run_tag=run,source_ids=entry['source_ids'],
            verified_success_on_target=False,current_match=why,risk=entry['risk'],test_only=True,
            _binding=bind,proposed_operation={'operation':'repair','arguments':dict(
                set=edits,unset=[],rerun_from=action['rerun_from'],rationale=entry['reference'])})

    # Both evidence paths re-open the trial; a structure seed is never a GPL edit.
    # There is NO gain evidence for a new implementation. Keep exploration separate.
    for combo,phases in combos:
        structural=combo.get('kind')=='remap_tradeoff'
        resize=combo.get('proposed_operation',{}).get('arguments',{}).get('set')
        if (combo['run_tag']!=run or (not structural and resize!=
                {'ADDER_MAP_FILE':'','GPL_TIMING_DRIVEN':'0'}) or not facts.get('fa_pre_mapped')
                or facts.get('fa_sum_arcs',0)<2):
            continue
        balance=phases.get('after_tap_um2')
        if balance is None or not math.isfinite(balance):
            continue
        why='Remapping improved setup but exceeded area and was rolled back. '
        bind=combo['_binding']
        if bind.get('preserve'):
            # A combined rejection is not evidence for a single-edit parent.
            # Only bound_trials can re-apply the complete parent configuration.
            continue
        geometry=bool(set(combo.get('limits',[])) & {'core','die'})
        profile=(bind.get('tradeoff') or {}).get('growth') or {}
        broaden=adaptive and profile.get('stage') in ('mapping_and_taps','downstream_growth')
        if balance<0 or geometry or broaden:
            if balance<0:
                why+='Floorplan plus taps exceed the stdcell cap. '
            if geometry:
                why+='Core or die also exceeded its cap. '
            why+='Test alternate mapping from restored inputs and recheck all areas.'
            yield from make('swap_arithmetic',why,bind)
            yield from make('extract_half',why,bind)
            if adaptive and profile and facts.get('mapped_half_adders',0)>0:
                yield from make('extract_full',why,bind)
            if facts.get('preopt_mul_operands_not_path_proof',{}).get('variable',0)>0:
                hint=context.get('product_hint') if adaptive else None
                product=bind
                if hint:
                    rtl=Path(project)/'backend'/run/CANONICAL
                    if (rtl.resolve()==rtl and rtl.is_file() and
                            sha256((data:=rtl.read_bytes())).hexdigest()==context['proof']['hashes'].get(CANONICAL)
                            and path_multiplier(data.decode(errors='replace'),context['path'].get('registers'))==hint):
                        product=dict(bind,product_hint=hint,operand_sha256=context['proof']['hashes'][CANONICAL])
                        why='After area rejection, test Booth alone on a product matching the worst path endpoints.'
                yield from make('booth_mul',why,product)
        if balance>=0 and not geometry and not structural:
            yield from make('defer_gpl_resize',why+'GPL resizing increased area.',bind)
    # A retained and observed setup improvement, with remaining slack deficit.
    if run in retained and facts.get('logic_ns',0)>0:
        why='Setup improved on this retained run but still fails. Preserve previous edits. '
        bind={'run':run,'proof':context['proof']['hashes']}
        if facts.get('early_timing_to_cts') is False and facts.get('dp_wns_ns',0)<0:
            yield from make('pre_cts_setup',why+'Detailed placement also violated setup.',bind)
        if facts.get('abc_target_ps')==5000 and facts.get('mapped_with') in ('abc_area.script','abc_speed.script'):
            yield from make('abc_internal_target',why+'The last mapping target was 5000 ps.',bind)


def path_multiplier(text, registers):
    """Unique pre-opt product connecting the reported register families.
    This is a structural hint, not mapped-netlist causality or execution authority.
    """
    if not registers or len(registers)!=2:
        return
    names=[re.fullmatch(r'([a-zA-Z_]\w*)(?:\[\d+\])?\$_\w+',n) for n in registers]
    if not all(names):
        return
    source,sink=[m[1] for m in names]
    hits=[]
    for cell in re.findall(r'^  cell \$mul .*?^  end$',text,re.M|re.S):
        widths=booth_shapes(cell)
        if not widths:
            continue
        operands=re.findall(r'^    connect \\[AB] (.+)$',cell,re.M)
        wires=[set(re.findall(r'\\(\w+)',v)) for v in operands]
        output=re.findall(r'^    connect \\Y (\S+)$',cell,re.M)
        if (len(output)!=1 or not all(len(w)==1 for w in wires)
                or {source} not in wires):
            continue
        if re.search(r'^\s*assign \$\d+\\'+re.escape(sink)+r'\[\d+:\d+\] '
                     +re.escape(output[0])+r'$',text,re.M):
            hits.append(widths[0])
    return hits[0] if len(hits)==1 else None
