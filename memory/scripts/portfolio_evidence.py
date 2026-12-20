"""Advisory only. No external history writes, paid gate or native execution rights."""
import json
from pathlib import Path
import re
from hashlib import sha256

from bound_signoff import read_transition
from effective_actions import active, INVALID
from engineer_executor import ABC
from engineer_options import priority
from engineering_pack import PACK, args, number, short_list, family, donor_summary
from t2a_envelope import check_config, effective_config


def pressure(areas, gp_delta, history):
    """Compare growth on this netlist only. Never estimate savings after a remap."""
    try:
        ref, final, cap = (areas[k] for k in ('ref','final','cap'))
        growth = history['stdcell_growth_pct_vs_initial_floorplan_range']
        if (areas.get('ref_stage')!='initial_2_1_floorplan' or len(growth)!=2 or
                not all(map(number,[ref,final,cap,gp_delta,*growth])) or
                not (0<ref<final<=ref*(1+cap) and 0<gp_delta<=final and 0<=growth[0]<=growth[1])):
            return None
        # This is a transfer risk, not a prediction on the new netlist.
        if growth[1] <= cap*100:
            return None
        left = ref*(1+cap)-final
        share = min(1.,gp_delta/(final-ref))
        return dict(gpl_delta_um2=round(gp_delta,2), live_growth_um2=round(final-ref,2),
                    left_um2=round(left,2), dominance=round(share,5))
    except (KeyError, TypeError, ValueError):
        return None


def coupled_trial(memory, parents, *, rebind_only=False):
    """Only show a counterfactual option for an existing, supported remapping opportunity."""
    try:
        ctx = memory.base.repair_context
        if (not ctx['setup'] or not ctx.get('path') or
                memory.last['envelope']['status']!='PASS' or (memory.engineering_delegation.goal and not rebind_only)):
            return
        p = Path(memory.base.project)
        proof = ctx['proof']
        tag = proof['run']
        parent, = [o for o in parents if o['id']=='sky130hd_adder_mapping'
                   and o['run_tag']==tag and priority(o)>0 and args(o).get('set')=={'ADDER_MAP_FILE':''}]
        if (tag!=memory.last['judged_run'] or not ctx['facts'].get('fa_pre_mapped')
                or ctx['facts'].get('mapped_with')!='abc_area.script'
                or not active(p,p,proof)):
            return
        run = p/'backend'/tag
        raw = (run/'effective-config.json').read_bytes()
        if sha256(raw).hexdigest()!=proof['hashes']['effective-config.json']:
            return
        data = json.loads(raw)
        v = data['effective']
        if (data['status']!='PASS' or data['errors'] or v['GPL_TIMING_DRIVEN']['value']!='1'
                or v['GPL_TIMING_DRIVEN']['origin'] not in ('file','command line')
                or v['GPL_KEEP_OVERFLOW']['value']!='' or not v['ADDER_MAP_FILE']['value']):
            return
        log = run/'logs/3_3_place_gp.log'
        if not log.resolve().is_relative_to(run):
            return
        raw_log = log.read_bytes()
        text = raw_log.decode(errors='replace')
        cmd, = re.findall(r'^global_placement .+$', text, re.M)
        delta, = re.findall(r'\[INFO GPL-1013\] Total timing-driven delta area: ([-+0-9.]+) ',text)
        if '-timing_driven' not in cmd.split() or '-keep_resize_below_overflow' in cmd:
            return
        risk = pressure(memory.last['envelope']['area']['metrics']['stdcell'],
                        float(delta),memory.adder_evidence)
        if not risk:
            return
        name = 'remap_defer_resize'
        spec = PACK['actions'][name]
        edit = dict(spec['set'])
        cfg = effective_config((p/'constraints/config.mk').read_text())
        if (ctx.get('pin_conflict') and 'R2G_PIN_AVOID' in memory.manifest['allowlist']
                and not cfg.get('R2G_PIN_AVOID') and not v.get('R2G_PIN_AVOID',{}).get('value')):
            edit['R2G_PIN_AVOID']='1'
            spec=dict(spec, sources=spec['sources']+['ppl'],
                      when=spec['when']+' Recompute boundary pin exclusions.',
                      risk='Check pin capacity, full DRC, routed setup and area.')
        if (not set(edit)<=set(memory.manifest['allowlist']) or 'GPL_KEEP_OVERFLOW' in cfg or
                not check_config(memory.manifest,{**cfg,**edit},env=memory.base.env,project=p)['ok']):
            return
        return dict(id=name,source_ids=spec['sources'],risk=spec['risk'],current_match=spec['when'],
                    authority='optional_reference',verified_success_on_target=False,test_only=True,
                    run_tag=tag,pack=PACK['version'],
                    _binding=dict(current=proof['config_sha256'],proof=proof['hashes'],
                                  placement_log=sha256(raw_log).hexdigest(),pressure=risk,
                                  donors=donor_summary(memory.adder_evidence)),
                    proposed_operation=dict(operation='repair',arguments=dict(
                        set=edit,unset=[],rerun_from=spec['stage'],rationale=spec['when'])))
    except INVALID:
        return None


def suggestions(rows):
    """Keep the original shortlist and substitute only an eligible parent slot.

    Different score lanes remain separate. A variant gets neither its parent's
    score nor automatic execution rights. When placement dominates the live
    growth, show the joint hypothesis in place of its single-edit parent.
    """
    name = 'remap_defer_resize'
    selected = short_list([r for r in rows if r[0]['id'] != name])
    variants = short_list([r for r in rows if r[0]['id'] == name and r[2] == 'trial'])
    if len(variants) != 1:
        return selected
    variant = variants[0]
    fraction = variant.get('_binding', {}).get('pressure', {}).get('dominance')
    if not number(fraction) or not .5 < fraction <= 1 or any(
            family(args(o)['set']) == family(args(variant)['set']) for o in selected):
        return selected
    return [variant if o['id']=='sky130hd_adder_mapping' else o for o in selected]


def failed_mapping(project, execution):
    """Recheck the archived before / rejected runs, including physical identity."""
    try:
        x = execution
        if (not x or x['flow_launched'] is not True or x['flow_rc']!=0 or
                x['rolled_back'] is not True or x['rerun_from']!='synth' or x['verdict']['accepted'] is not False
                or (x['applied'] or {}).get('unset')):
            return
        p = Path(project)
        snap = p/'reports/t2a-rollback'/f"turn-{int(x['sequence'])}"
        rejected = snap/'rejected'
        before, proof = read_transition(p,None,snapshot=snap,verify_drc=True)
        after, receipt = read_transition(p,x['verdict'],snapshot=rejected,
                         action_id=x['journal_ref']['action_id'],verify_drc=True)
        if (before['status']!='MEASURED_SIGNOFF' or after!=x['attempt_observation'] or
                after['status']!='MEASURED_SIGNOFF' or receipt['config_sha256']!=x['attempt_evidence']['config_sha256']
                or after['setup_wns']>before['setup_wns'] or 'A6_setup' not in before['failed_checks']):
            return
        state = active(p,snap,proof)
        edit = x['effective_delta']
        mapping = {k:edit[k] for k in (ABC,'ABC_AREA','ADDER_MAP_FILE') if k in edit}
        if not state or not mapping:
            return
        run = p/'backend'/after['run']
        values = json.loads((run/'effective-config.json').read_bytes())['effective']
        if any(str(values[k]['value'])!=str(value) for k,value in edit.items()):
            return
        result = dict(state=state,step=x['sequence'],edit=edit,
                      wns_delta_ns=round(after['setup_wns']-before['setup_wns'],5))
        for name,rel in [('netlist','results/1_2_yosys.v'),('layout','results/6_final.def')]:
            path = run/rel
            if not path.resolve().is_relative_to(run) or not path.stat().st_size:
                return
            result[name] = sha256(path.read_bytes()).hexdigest()
        return result
    except INVALID:
        return None


def warning(rows):
    if not rows:
        return
    last = rows[-1]
    note = dict(step=last['step'],wns_delta_ns=last['wns_delta_ns'],
                advice='Rolled back. Changing only ABC delay may repeat that result. Consider another mechanism.')
    for prev in rows[:-1]:
        changed = {k for k in set(prev['edit'])|set(last['edit']) if prev['edit'].get(k)!=last['edit'].get(k)}
        if (changed=={ABC} and prev['netlist']==last['netlist'] and prev['layout']==last['layout']):
            note.update(same_netlist_and_def_steps=[prev['step'],last['step']])
            break
    return note


def discount(option, score, rows):
    """Only demote an identical edit family repeated at another ABC target."""
    edit = args(option).get('set') or {}
    if ABC not in edit:
        return score
    rest = {k:v for k,v in edit.items() if k!=ABC}
    matches = sum({k:v for k,v in row['edit'].items() if k!=ABC}==rest for row in rows)
    return score/(1+matches)
