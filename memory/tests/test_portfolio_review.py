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
