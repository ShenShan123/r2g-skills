"""Task-local revalidation for verified reuse; never makes a repair executable."""
from hashlib import sha256
import json
from pathlib import Path

from bound_signoff import read_transition
from engineer_executor import audit
from t2a_runtime import _charged_recovery
from t2a_envelope import effective_config,check_config

INVALID=(OSError,ValueError,KeyError,TypeError,AttributeError,IndexError,ArithmeticError)


def digest(path):
    h=sha256()
    with path.open('rb') as f:
        for block in iter(lambda:f.read(1<<20),b''):
            h.update(block)
    return h.hexdigest()


def load(path):
    return json.loads(path.read_bytes())


def inherited_synth(run):
    """Only an explicit verified parent and identical synth artifacts can supply ABC facts."""
    try:
        meta=load(run/'resume_meta.json')
        link=meta['parent_lineage']['synth']
        tag=link['parent_run']
        src=run.parent/tag
        if (not tag.startswith('RUN_') or src.resolve()!=src or src.parent!=run.parent or src==run
                or meta['enforced'] is not True or meta['no_clean'] is not False
                or meta['from_stage'] not in ('floorplan','place','cts','route','finish')
                or 'synth' not in meta['reused_stages'] or link['verified'] is not True
                or link['source']!='recorded' or link['artifact']!='1_synth.odb'):
            return
        def rows(p):
            return list(map(json.loads,p.read_text().splitlines()))
        art,=[e for e in rows(src/'stage_artifact_manifest.jsonl') if e['stage']=='synth']
        if (art['status']!=0 or art['run_tag']!=tag or art['artifact']!=link['artifact']
                or any(art[k]!=meta[k] for k in ('platform','design','flow_variant','stage_contract_version'))
                or any(e['stage']=='synth' or e['toolchain']!=art['toolchain']
                       for e in rows(run/'stage_artifact_manifest.jsonl'))):
            return
        a,b=[load(p/'effective-config.json') for p in (src,run)]
        if (any(m['run_dir']!=str(p) or m['status']!='PASS' or m['errors'] for m,p in [(a,src),(b,run)])
                or any(a[k]!=b[k] for k in ('makefile_sha256','manifest_sha256','resolver_sha256'))
                or a['manifest_sha256']!=digest(run.parent.parent/'manifest.json')):
            return
        keys={'ABC_AREA','ABC_CLOCK_PERIOD_IN_PS','ADDER_MAP_FILE','SYNTH_HIERARCHICAL','R2G_USE_BOOTH',
              'R2G_FA_MODE','OPENROAD_HIERARCHICAL','SWAP_ARITH_OPERATORS','DESIGN_NAME','PLATFORM',
              'VERILOG_FILES','SDC_FILE'}
        if any(a['effective'][k]!=b['effective'][k] for k in keys):
            return
        odb='results/1_synth.odb'
        if any((p/odb).resolve()!=p/odb or digest(p/odb)!=art['sha256'] for p in (src,run)):
            return
        if not (link['parent_sha256']==link['sha256']==art['sha256']):
            return
        rec,=[r for r in rows(src/'executor.jsonl') if r['stage']=='synth']
        if rec!=audit('synth',{k:v['value'] for k,v in a['effective'].items()},src/'logs',src/'objects'):
            return
        for rel in ('logs/1_2_yosys.log','objects/'+rec['abc_script'],'results/1_1_yosys_canonicalize.rtlil'):
            if digest(src/rel)!=digest(run/rel):
                return
        return {'run':tag,'artifact_sha256':art['sha256'],'receipt':rec,
                'resume_sha256':digest(run/'resume_meta.json'),'parent_receipt_sha256':digest(src/'executor.jsonl')}
    except INVALID:
        return


def recovery_id(project,turn):
    return 'recovery:'+project.name+':'+turn


def rebound(project,verdict,kept,*,snapshot=None):
    """Reassess the new layout. Match the rollback transaction to the prior retained step."""
    from repair_context import capture
    try:
        if verdict.get('execution_recovery')!='VERIFIED' or verdict['envelope']['status']!='PASS':
            return
        turn=verdict['recovered_from_turn']
        if not turn.startswith('turn-') or not turn[5:].isdigit():
            return
        old=project/'reports/t2a-rollback'/turn
        if old.resolve()!=old:
            return
        prior=load(old/'backend/.r2g_signoff_run')['run_tag']
        entry=kept.get(prior)
        if not entry or prior==verdict['judged_run']:
            return
        prior_obs,proof=read_transition(project,entry['verdict'],snapshot=old,
                                       action_id=entry['journal_ref']['action_id'])
        if (prior_obs!=entry['attempt_observation'] or prior_obs['status']!='MEASURED_SIGNOFF'
                or entry['rolled_back'] is not False or not entry['partial_continuation']['retained']
                or any(entry['attempt_evidence']['hashes'][k]!=v for k,v in proof['hashes'].items())):
            return
        now,binding=read_transition(project,verdict,snapshot=snapshot,action_id=recovery_id(project,turn))
        new=project/'backend'/now['run']
        if (now!={**prior_obs,'run':now['run']} or now['area_violations']
                or proof['config_sha256']!=binding['config_sha256']
                or not _charged_recovery(project,new,0)
                or load(new/'cleanup.json')!={'from_stage':'','clean_all_rc':0,'status':'PASS'}):
            return
        config=effective_config(((snapshot or project)/'constraints/config.mk').read_text())
        if not check_config(load(project/'manifest.json'),config,project=project)['ok']:
            return
        past=capture(project,entry['verdict'],snapshot=old)
        active=capture(project,verdict,snapshot=snapshot)
        family=past['path']['family']
        if not family or family!=active['path']['family']:
            return
        return {'run':now['run'],'from':prior,'turn':turn,'family':family,
                'current_config':binding['config_sha256'],'current_run_evidence':binding['hashes'],
                'prior_run_evidence':proof['hashes']}
    except INVALID:
        return


def restoration_identity(project,turn,verdict,*,snapshot=None,pending_marker=None):
    """Full-signoff DEV only. A clean reflow must reproduce the saved physical state."""
    from effective_actions import active
    result=dict(turn=turn,status='UNKNOWN')
    try:
        old=project/'reports/t2a-rollback'/turn
        if not (turn.startswith('turn-') and turn[5:].isdigit() and old.resolve()==old):
            return result
        prior,a=read_transition(project,None,snapshot=old,verify_drc=True)
        if pending_marker is None:
            now,b=read_transition(project,verdict,snapshot=snapshot,verify_drc=True,
                                  action_id=recovery_id(project,turn))
        else:
            from bound_signoff import _read_pending_recovery
            if snapshot is not None:
                return dict(result,reason='snapshot_is_not_live_recovery')
            try:
                now,b=_read_pending_recovery(project,verdict,turn,pending_marker)
            except ValueError as exc:
                return dict(result,reason=str(exc))
        for side,obs in [('prior',prior),('recovery',now)]:
            if obs.get('status')!='MEASURED_SIGNOFF':
                return dict(result,side=side,reason=obs.get('reason','unmeasured'))
        left,right=[project/'backend'/x['run'] for x in (prior,now)]
        result.update(before=left.name,after=right.name)
        if (left==right or not _charged_recovery(project,right,0)
                or load(right/'cleanup.json')!={'from_stage':'','clean_all_rc':0,'status':'PASS'}):
            return dict(result,reason='ownership')
        states=[active(project,root,proof) for root,proof in ((old,a),(snapshot or project,b))]
        if not all(states):
            return dict(result,reason='unbound_inputs')
        artifacts={}
        for name in ('1_2_yosys.v','1_synth.odb','2_1_floorplan.odb','3_5_place_dp.odb','6_final.def'):
            paths=[root/'results'/name for root in (left,right)]
            if any(p.resolve()!=p or not p.stat().st_size for p in paths):
                return dict(result,reason='missing_artifact')
            artifacts[name]=[digest(p) for p in paths]
        changed=[name for name,(x,y) in artifacts.items() if x!=y]
        if states[0]!=states[1]:
            changed.append('bound_inputs_or_layout')
        if now!={**prior,'run':now['run']}:
            changed.append('measured_signoff')
        return dict(result,artifacts=artifacts,changed=changed,status='MISMATCH' if changed else 'MATCH')
    except INVALID as exc:
        return dict(result,reason=type(exc).__name__)
