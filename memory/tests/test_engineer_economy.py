"""Regression tests for synthesis early-stop and local, non-authorizing score changes."""
import json
from pathlib import Path
import sys
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import synth_guard as g
import stage_priority as scores
import t2_attempt_feedback as feedback


def write(path, obj):
    path.write_text(json.dumps(obj))


@pytest.fixture
def pair(tmp_path,monkeypatch):
    root=tmp_path/'p'
    work=tmp_path/'work'
    flow=tmp_path/'flow'
    for path in [root/'rtl',root/'constraints',flow/'scripts',flow/'platforms/sky130hd']:
        path.mkdir(parents=True)
    monkeypatch.setenv('WORK_HOME',str(work))
    monkeypatch.delenv('R2G_SYNTH_PARENT',raising=False)
    for file in (flow/'Makefile',flow/'or',flow/'ys',root/'manifest.json',root/'rtl/src.v',
                 root/'constraints/constraint.sdc',flow/'scripts/cts.tcl'):
        file.write_text('immutable')
    args=('sky130hd/top/test',flow,str(flow/'or'),str(flow/'ys'))
    results=work/'results'/args[0]
    def new(name,target):
        run=root/'backend'/name
        run.mkdir(parents=True)
        cfg=root/'constraints/config.mk'
        cfg.write_text(f'export CORE_UTILIZATION = 45\nexport {g.ABC} = {target}\n')
        settings={g.ABC:str(target),'CORE_UTILIZATION':'45','PLACE_DENSITY':'0.6',
                  'PLATFORM':'sky130hd','VERILOG_FILES':str(root/'rtl/src.v'),
                  'SDC_FILE':str(root/'constraints/constraint.sdc'),'VERILOG_INCLUDE_DIRS':str(root/'rtl')}
        write(run/'effective-config.json',dict(run_dir=str(run),errors=[],status='PASS',
              effective={k:dict(value=v) for k,v in settings.items()},makefile_sha256=g.sha(flow/'Makefile'),
              project_config_sha256=g.sha(cfg),manifest_sha256=g.sha(root/'manifest.json')))
        write(run/'r2g_action.json',dict(run_tag=name,action_id=name))
        write(run/'executor.jsonl',dict(stage='synth',commands=1,ps=target,abc_script='area'))
        return run
    def build(run):
        for d in g.DIRS:
            path=work/d/args[0]
            path.mkdir(parents=True)
            (path/'owner').write_text(run.name)
        for f in g.FILES:
            (results/f).write_text(f)
        write(run/'stage_artifact_manifest.jsonl',dict(stage='synth',status=0,run_tag=run.name,
              toolchain='pinned',artifact='1_synth.odb',sha256=g.sha(results/'1_synth.odb')))
    a=new('RUN_a',5000)
    build(a)
    g.guard('record',a,*args)
    (a/'stage_log.jsonl').write_text('\n'.join(json.dumps(dict(stage=k,status=0)) for k in g.STAGES))
    (a/'results').mkdir()
    pin=dict(run_tag=a.name,run_dir=str(a))
    for f in ('def','gds'):
        p=results/('6_final.'+f)
        p.write_text(f)
        pin[f+'_sha256']=g.sha(p)
    write(a.parent/'.r2g_signoff_run',pin)
    for file in results.iterdir():
        (a/'results'/file.name).write_bytes(file.read_bytes())
    monkeypatch.setenv('R2G_SYNTH_PARENT',a.name)
    b=new('RUN_b',4500)
    return b,args,results,build


def test_restore_exact_workspace_and_do_not_claim_acceptance(pair):
    b,args,results,build=pair
    g.guard('prepare',b,*args)
    assert not results.exists()
    build(b)
    g.guard('record',b,*args)
    assert g.receipt(b.parent.parent,b.name,'RUN_a')==b.name
    assert (results/'owner').read_text()=='RUN_a'
    assert (b/'results/owner').read_text()=='RUN_b'
    assert not (b/'results/6_final.gds').exists()
    assert not (b/'final').exists()
    assert g.load(b/'synth-match.json')['skipped']==list(g.STAGES[1:])
    with pytest.raises(ValueError):
        g.receipt(b.parent.parent,b.name,'RUN_other')


@pytest.mark.parametrize('change',[*g.FILES,'clock','physical','hook','manifest','unknown','seed','tool'])
def test_changes_never_skip(pair,change,monkeypatch):
    b,args,results,build=pair
    g.guard('prepare',b,*args)
    build(b)
    if change=='physical':
        f=b/'effective-config.json'
        cfg=g.load(f)
        cfg['effective']['PLACE_DENSITY']['value']='0.7'
        write(f,cfg)
    elif change=='seed':
        monkeypatch.setenv('OR_SEED','999')
    elif change=='unknown':
        (b/'executor.jsonl').unlink()
    else:
        path={'clock':b.parent.parent/'constraints/constraint.sdc','hook':args[1]/'scripts/cts.tcl',
              'manifest':b.parent.parent/'manifest.json','tool':args[1]/'or'}.get(change,results/change)
        path.write_text('changed')
    g.guard('record',b,*args)
    assert not (b/'synth-match.json').exists()
    assert (results/'owner').read_text()=='RUN_b'


def test_missing_proof_cannot_park(pair):
    b,args,results,_=pair
    (b.parent/'RUN_a/synth-inputs.json').unlink()
    g.guard('prepare',b,*args)
    assert (results/'owner').read_text()=='RUN_a'
    assert not (results.parents[3]/('.tehm-prior-'+b.name)).exists()


def test_no_old_trial_feedback():
    rows=[dict(execution=dict(flow_launched=True,attempt_observation={})),
          dict(sequence=2,execution=dict(status='SYNTH_EQUIVALENT',reason='unchanged',rolled_back=True,
                                        flow_launched=True,effective_delta={},proposal='verbose'))]
    assert feedback.feedback(None,{},rows)==(None,None)
    assert 'proposal' not in feedback.history_row(rows[-1])['execution']


def test_ranking_moves_with_growth_and_slack_without_authorizing():
    rows={'2_1_floorplan':(80,-2.),'3_5_place_dp':(83,-2.),'3_6_place_repair_timing':(96,-.1),
          '4_1_cts':(96,-.1),'6_report':(99,-2.)}
    profile=dict(rows=rows,limit=100,run='a')
    ctx=dict(stage_profile=profile,proof=dict(run='a'))
    early=dict(proposed_operation=dict(arguments=dict(set={'ENABLE_PLACE_REPAIR_TIMING':'1'})))
    cts=dict(proposed_operation=dict(arguments=dict(set={'SETUP_SLACK_MARGIN':'.2'})))
    assert 0<scores.discount(early,ctx,.8)[0]<scores.discount(cts,ctx,.6)[0]
    rows['6_report']=(99,-.1)
    assert scores.discount(early,ctx,.8)[0]>scores.discount(cts,ctx,.6)[0]
    assert scores.discount(early,ctx,0.)==(0.,None)
    early['_binding']=dict(trial_run='b')
    assert scores.discount(early,ctx,.8)==(.8,None)


def test_owned_stage_profile_requires_consistent_finish(tmp_path):
    obs=dict(status='MEASURED_SIGNOFF',run=tmp_path.name,setup_wns=-1)
    area=dict(ref_stage='initial_2_1_floorplan',cap=.5,ref=75,final=90)
    v=dict(judged_run=tmp_path.name,envelope=dict(area=dict(metrics={'stdcell':area})))
    (tmp_path/'stage_log.jsonl').write_text('\n'.join(json.dumps(dict(stage=k,status=0)) for k in g.STAGES))
    write(tmp_path/'executor.jsonl',dict(stage='cts',cts_input='3_6_place_repair_timing'))
    (tmp_path/'logs').mkdir()
    for name in scores.STAGES:
        write(tmp_path/'logs'/(name+'.json'),{'s__design__instance__area__stdcell':90,'s__timing__setup__ws':-1})
    assert scores.measured(tmp_path,obs,v) is None
    write(tmp_path/'logs/3_6_place_repair_timing.json',{'s__design__instance__area__stdcell':85,'s__timing__setup__ws':-.3})
    assert len(scores.measured(tmp_path,obs,v)['rows'])==7
    obs['setup_wns']=-1.1
    assert scores.measured(tmp_path,obs,v) is None


def test_attempt_guard_stops_before_extraction_and_charges_synthesis(pair,monkeypatch):
    from types import SimpleNamespace
    import t2_agent_runtime as runtime
    import bound_signoff
    import short_card_progress
    b,args,results,build=pair
    project=b.parent.parent
    (project/'reports').mkdir()
    cfg=project/'constraints/config.mk'
    after=cfg.read_bytes()
    before=after.replace(b'4500',b'5000')
    cfg.write_bytes(before)
    pre=dict(status='MEASURED_SIGNOFF',run='RUN_a',failed_checks=['A6_setup'])
    monkeypatch.setitem(sys.modules,'result_vector',SimpleNamespace(capture=lambda p:{}))
    monkeypatch.setattr(runtime.AV,'task_failure',lambda *a:('setup','setup',1))
    monkeypatch.setattr(bound_signoff,'read_transition',lambda *a:(pre,{}))
    monkeypatch.setattr(short_card_progress,'bind_timing',lambda p,v,*a:v)
    monkeypatch.setattr(short_card_progress,'measured_state',lambda *a:{})
    monkeypatch.setattr(runtime.T,'partial_execution_proof',lambda *a,**kw:None)
    monkeypatch.setattr(runtime.T,'candidate_execution_identity',lambda *a:None)
    monkeypatch.setattr(runtime.E,'check_config',lambda *a,**kw:dict(ok=True))
    monkeypatch.setattr(runtime.J,'begin',lambda *a:dict(action_id=b.name,
                        config_before=runtime.E.effective_config(cfg.read_text())))
    import subprocess,os
    ledger=[]
    account=Path(__file__).resolve().parents[2]/'r2g-skills/signoff-loop/scripts/flow/resource_ledger.py'
    log=project/'reports/resource_ledger.jsonl'
    def bill(op,*args):
        subprocess.run([sys.executable,account,op,project,*args],check=True,
                       env={'PATH':os.environ['PATH'],'R2G_LEDGER_PATH':str(log)})
    monkeypatch.setattr(runtime.T,'event',lambda h,p,k,r:ledger.append(k))
    def run(cmd,env,*a):
        bill('admit','--resource','flows','--amount','1')
        assert env['R2G_SYNTH_PARENT']=='RUN_a'
        g.guard('prepare',b,*args)
        build(b)
        g.guard('record',b,*args)
        assert (b/'synth-match.json').exists()
        bill('flow-run','--run-dir',b,'--rc','77')
        return 77
    def apply():
        cfg.write_bytes(after)
        return 'synth',{'set':{g.ABC:'4500'}}
    host=SimpleNamespace(SKILL=project,FLOW=project,CFG=dict(platform='sky130hd'),run=run)
    row=runtime.execute_candidate(host,project,{'R2G_INCREMENTAL_SIGNOFF':'1'},dict(engineer_executor='enabled'),
             '{}',{},1,{},native_apply=apply,current_verdict=dict(final_layout=True,accepted=False))
    assert row['flow_launched'] and row['rolled_back'] and row['status']=='SYNTH_EQUIVALENT'
    assert cfg.read_bytes()==before and ledger==['synthesis_equivalent']
    assert g.load(project/'reports/fix_log.jsonl')['verdict']=='unverified'
    assert not (project/'reports/t2a-workspace-unsafe.json').exists()

    charge,done=map(json.loads,log.read_text().splitlines())
    assert charge['resource']=='flows' and charge['amount']==1
    assert done['type']=='flow_run' and done['rc']==77 and not done['budget_stop']
