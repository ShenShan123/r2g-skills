import json
from pathlib import Path
import sys
from hashlib import sha256

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from engineer_portfolio_review import collect


def test_terminal_only(tmp_path):
    path=tmp_path/'receipt'
    control=dict(area=dict(ref=5),signoff={'setup':-5})
    assert not collect(path,control)['comparable']
    path.write_text('{"status":"RUNNING"}')
    assert not collect(path,control)['comparable']
    ledger=tmp_path/'events'
    ledger.write_text('{"type":"llm_request"}\n')
    (tmp_path/'reports').mkdir()
    ppa=tmp_path/'reports/ppa.json'
    ppa.write_text('{"run_tag":"r","summary":{"timing":{"setup_wns":-1.2}}}')
    r=dict(project=str(tmp_path),status='NOT_ACCEPTED',accounting={'passed':True},pair_ready=True,
           fresh_area=control['area'],qualification_observation=control['signoff'],
           ledger=str(ledger),ledger_sha256=sha256(ledger.read_bytes()).hexdigest(),
           final=dict(judged_run='r',accepted=False),costs=dict(requests=1,known_tokens=5,
           flows=1,tool_calls=2,unknown_requests=0),token_usage=dict(llm_requests=1,
           total_tokens=5,measurement_complete=True))
    def check(**delta):
        path.write_text(json.dumps({**r,**delta}))
        return collect(path,control)
    assert check()['comparable']
    event=dict(type='engineering_card_choice',skill='joint',sequence=1,slot=2,choice='not_selected')
    ledger.write_text(ledger.read_text()+json.dumps(event)+'\n')
    r['ledger_sha256']=sha256(ledger.read_bytes()).hexdigest()
    assert check()['card_review']['choices'][0]['skill']=='joint'
    assert not check(pair_ready=False)['comparable']
    assert not check(status='TECHNICAL_STOP')['comparable']
    assert not check(ledger_sha256='x')['comparable']
    assert not check(token_usage={'measurement_complete':False})['comparable']
    assert not check(final=dict(judged_run='new',accepted=False))['comparable']


def test_card_review_preserves_exposure_and_consent_without_assuming_execution():
    from engineer_portfolio_review import card_review
    rows=card_review([dict(type='engineering_menu',offered=['hidden']),
                      dict(type='engineering_card_choice',skill='one',slot=1,choice='not_selected'),
                      dict(type='engineering_card_choice',skill='two',slot=2,choice='matching_edit'),
                      dict(type='engineering_goal_transition',goal='area_recovery',consent='setup_then_area')])
    assert [(r['skill'],r['choice']) for r in rows['choices']]==[('one','not_selected'),('two','matching_edit')]
    assert rows['transitions'][0]['consent']=='setup_then_area'


def test_rollback_area_is_not_live_and_unknown_is_not_zero():
    from engineer_portfolio_review import trial_result
    x=dict(flow_launched=True,flow_rc=0,rolled_back=True,
           attempt_observation=dict(run='trial',status='MEASURED_SIGNOFF',setup_wns=-.17),
           verdict=dict(judged_run='trial',envelope=dict(area=dict(metrics=dict(
               stdcell=dict(cap=.55,ref=100.,final=161.,ref_stage='initial_2_1_floorplan'))))))
    assert trial_result(x)==dict(disposition='回滚',area_delta=6.0)
    x['verdict']['judged_run']='restored'
    assert trial_result(x)['area_delta'] is None
    assert trial_result({})==dict(disposition='未核验',area_delta=None)


def residual_row():
    import t2a_runtime
    checks={key:'pass' for key in t2a_runtime.ACCEPTANCE_CHECKS}
    checks['A6_setup']='fail'
    return dict(status='NOT_ACCEPTED',pair_ready=True,initial=dict(judged_run='initial'),
        qualification_observation=dict(run_tag='initial',status='FAIL',unknown_checks=[],
            failed_checks=['A6_setup','A2_drc_full_deck'],timing_ns=dict(setup_wns=-4)),
        final=dict(accepted=False,judged_run='retained',final_layout=True,
            acceptance=dict(unknown=[],failed=['A6_setup'],checks=checks),
            envelope=dict(status='PASS',area=dict(violations=[],unverified=[]))),
        agent_run=dict(decisions=[dict(execution=dict(rolled_back=True,
             attempt_observation=dict(run='rejected',setup_wns=.1,failed_checks=[])))]))


def test_repair_residual_uses_final_not_best_trial():
    from repair_residual import measure
    r=residual_row()
    m=measure(r,-1)
    assert m['remaining']==['A6_setup'] and m['cleared']==['A2_drc_full_deck']
    assert m['fraction']==.5 and m['setup_deficit_fraction']==.25
    assert measure(r,-6)['setup_deficit_fraction']==1.5
    final=r['final']
    final['acceptance']['checks'].update(A6_setup='pass',A8_drv_limits='fail')
    final['acceptance']['failed']=['A8_drv_limits']
    m=measure(r,0)
    assert m['fraction']==0 and m['new']==['A8_drv_limits']
    assert m['setup_deficit_fraction']==0
    final['acceptance']['checks']['A8_drv_limits']='pass'
    final['acceptance']['failed']=[]
    final['envelope'].update(status='FAIL',area=dict(violations=[dict(metric='stdcell')],unverified=[]))
    assert measure(r,0)['new']==['area:stdcell']
    final.update(accepted=True,envelope=dict(status='PASS',area=dict(violations=[],unverified=[])))
    r['status']='ACCEPTED'
    assert measure(r,.1)['remaining']==[]


def test_residual_missing_evidence_never_means_zero():
    from repair_residual import measure
    for s in ('TECHNICAL_STOP','RUNNING','ACCOUNTING_FAILURE'):
        assert measure(dict(residual_row(),status=s),0)['status']=='UNKNOWN'
    r=residual_row()
    r['final_observation']=dict(run='different')
    assert measure(r,-1)['status']=='UNKNOWN'
    r=residual_row()
    for val in (None,1e39,float('nan')):
        assert measure(r,val)['status']=='UNKNOWN'
    r['qualification_observation']['failed_checks']=[]
    assert measure(r,-1)['status']=='UNKNOWN'
    r=residual_row()
    r['final']['acceptance']['unknown']=['A6_setup']
    assert measure(r,-1)['status']=='UNKNOWN'


def test_collect_residual_is_paired_and_checked_against_receipt(tmp_path):
    from repair_residual import measure
    from engineer_portfolio_review import residual_table
    r=residual_row()
    ppa=tmp_path/'reports/ppa.json'
    ppa.parent.mkdir()
    ppa.write_text(json.dumps(dict(run_tag='retained',summary=dict(timing=dict(setup_wns=-1)))))
    ledger=tmp_path/'ledger'
    ledger.write_text('{"type":"llm_request"}\n')
    r.update(project=str(tmp_path),ledger=str(ledger),ledger_sha256=sha256(ledger.read_bytes()).hexdigest(),
             fresh_area={'stdcell':150},accounting=dict(passed=True),
             token_usage=dict(measurement_complete=True,llm_requests=1,total_tokens=8),
             costs=dict(requests=1,known_tokens=8,unknown_requests=0,flows=1,tool_calls=2))
    control=dict(area=r['fresh_area'],signoff={k:v for k,v in r['qualification_observation'].items() if k!='run_tag'})
    path=tmp_path/'receipt.json'
    r['repair_residual']=measure(r,-1)
    path.write_text(json.dumps(r))
    row=collect(path,control)
    assert row['comparable'] and row['repair_residual']==r['repair_residual']
    assert '1/2（50.0%）|A6_setup|无|25.0%' in residual_table({'ip':{'TEHM':row}})[-1]
    r['repair_residual']['fraction']=0
    path.write_text(json.dumps(r))
    result=collect(path,control)
    assert not result['comparable'] and result['repair_residual']['status']=='UNKNOWN'
