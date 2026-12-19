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
    assert not check(pair_ready=False)['comparable']
    assert not check(status='TECHNICAL_STOP')['comparable']
    assert not check(ledger_sha256='x')['comparable']
    assert not check(token_usage={'measurement_complete':False})['comparable']
    assert not check(final=dict(judged_run='new',accepted=False))['comparable']
