"""Exercise the actual marked workspace lifecycle, not just saved snapshots."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import bound_signoff as B
import continuity as C
import t2a_runtime as T
from engineer_executor import VERSION


def put(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(value))


@pytest.mark.parametrize('fault',['none','wrong_owner','unpaid','stale_signoff','altered_odb',
                                  'replaced_marker','other_turn','duplicate_owner'])
def test_recover_with_live_marker(tmp_path,monkeypatch,fault):
    p=tmp_path.resolve()
    reports=p/'reports'
    marker=reports/'t2a-workspace-unsafe.json'
    pointer=p/'backend/.r2g_signoff_run'
    cfg=p/'constraints/config.mk'
    cfg.parent.mkdir()
    cfg.write_text('export X = 1\n')
    (p/'constraints/constraint.sdc').write_text('clock')
    (p/'rtl.v').write_text('module dut; endmodule')
    manifest=p/'manifest.json'
    put(manifest,dict(platform='sky130hd',engineer_executor=VERSION,expected_clock_period_ns=5,
                      immutable=dict(files={'rtl.v':'sha256:'+C.digest(p/'rtl.v')})))
    monkeypatch.setattr(B,'area_metrics',lambda run:{})
    monkeypatch.setattr(B,'check_area',lambda m,a:dict(unverified=[],violations=[],metrics={}))
    states={k:'pass' for k in T.ACCEPTANCE_CHECKS}
    states['A6_setup']='fail'
    timing=dict(setup_wns=-1,setup_tns=-4,setup_violation_count=2,hold_wns=.1,hold_tns=0,
                hold_violation_count=0,max_cap_violations=0,max_slew_violations=0)
    verdict=dict(judged_run='RUN_new',final_layout=True,accepted=False,
                 acceptance=dict(checks=states,failed=['A6_setup'],unknown=[]),
                 envelope=dict(status='PASS',area=dict(metrics={})))

    def install(tag):
        run=p/'backend'/tag
        for name in ('1_2_yosys.v','1_synth.odb','2_1_floorplan.odb','3_5_place_dp.odb','6_final.def','6_final.gds'):
            f=run/'results'/name
            f.parent.mkdir(parents=True,exist_ok=True)
            f.write_text(name)
        put(pointer,dict(run_tag=tag,run_dir=str(run),def_sha256=C.digest(run/'results/6_final.def')))
        put(run/'effective-config.json',dict(status='PASS',errors=[],run_dir=str(run),
            project_config_sha256=C.digest(cfg),manifest_sha256=C.digest(manifest)))
        put(reports/'ppa.json',dict(run_tag=tag,run_dir=str(run),summary=dict(timing=timing)))
        put(reports/'timing_check.json',dict(run_tag=tag,wns_ns=-1,tns=-4,clock_period_ns=5,tier='severe',
            provenance=dict(source='ppa_run_dir',run_tag=tag,run_dir=str(run),ppa_sha256=C.digest(reports/'ppa.json'))))
        put(reports/'signoff_gate.json',dict(mode='strict',blockers=[],checks=dict(report_binding=dict(
            status='bound',expected_run=tag,reports={'ppa.json':tag,'drc.json':tag}))))
        put(reports/'acceptance.json',dict(unknown=[],failed=['A6_setup'],checks={
            k:dict(result=v,detail=dict(timing,violations=0)) for k,v in states.items()}))
        layout=run/'results/6_final.gds'
        drc=dict(categories={},total_violations=0,exit_code=0,status='clean',drc_mode='full',
                 run_tag=tag,provenance=dict(run_dir=str(run)),gds_path=str(layout),
                 gds_sha256=C.digest(layout),deck_path=str(manifest),deck_sha256=C.digest(manifest))
        put(reports/'drc.json',drc)
        put(reports/'strict_signoff.json',dict(run_tag=tag,checks=dict(drc=drc)))
        return run

    install('RUN_old')
    snap=T.snapshot_state(p,1)
    T.restore(p,snap,execution_changed=True)
    seen=[]
    def run(cmd,env,*args):
        if cmd[0]!='bash':
            return 0
        folder=install('RUN_new')
        owner=env['R2G_ACTION_ID']
        assert owner==C.recovery_id(p,'turn-1')
        put(folder/'r2g_action.json',dict(action_id='wrong' if fault=='wrong_owner' else owner,run_tag=folder.name))
        put(folder/'cleanup.json',dict(from_stage='',clean_all_rc=0,status='PASS'))
        events=[dict(type='flow_run',component='rollback_recovery',run_dir=str(folder),rc=0)]
        if fault!='unpaid':
            events.insert(0,dict(type='budget_charge',resource='flows'))
        (reports/'resource_ledger.jsonl').write_text(''.join(json.dumps(e)+'\n' for e in events))
        if fault=='duplicate_owner':
            put(p/'backend/RUN_old/r2g_action.json',dict(action_id=owner,run_tag='RUN_old'))
        if fault=='stale_signoff':
            put(reports/'strict_signoff.json',dict(run_tag='RUN_old'))
        if fault=='altered_odb':
            (folder/'results/2_1_floorplan.odb').write_text('different')
        if fault=='other_turn':
            put(marker,dict(snapshot=str(snap.parent/'turn-2')))
        return 0

    def event(h,project,kind,data):
        if kind=='restoration_identity':
            assert marker.exists()
            assert B.read_transition(p,verdict)[0]['status']=='UNKNOWN'
            assert B.read_transition(p,verdict,action_id=C.recovery_id(p,'turn-1'))[0]['status']=='UNKNOWN'
            seen.append(data)
            if fault=='replaced_marker':
                put(marker,dict(snapshot=str(snap.parent/'turn-2')))
    monkeypatch.setattr(T,'event',event)
    h=SimpleNamespace(_ledger=lambda *a:(0,'{}'),FLOW=p,SKILL=p,CFG={'platform':'sky130hd'},
                      run=run,final_verdict=lambda *args:verdict,KILL_GRACE_S=15)
    result=T.recover_execution(h,p,dict(R2G_ENGINEER_EXECUTOR=VERSION,R2G_VERIFY_RESTORED_LAYOUT='1'))
    if fault=='none':
        assert result['execution_recovery']=='VERIFIED' and result['accepted'] is False
        assert seen[0]['status']=='MATCH' and not marker.exists()
        assert B.read_transition(p,verdict,verify_drc=True)[0]['status']=='MEASURED_SIGNOFF'
    else:
        assert result['execution_recovery']=='UNVERIFIED' and marker.exists()
        if fault in ('replaced_marker','other_turn'):
            assert json.loads(marker.read_bytes())==dict(snapshot=str(snap.parent/'turn-2'))
        elif fault=='altered_odb':
            assert seen[0]['status']=='MISMATCH' and '2_1_floorplan.odb' in seen[0]['changed']
        else:
            assert seen[0]['status']=='UNKNOWN'
