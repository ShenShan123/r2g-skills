"""Offline v14 prompt tests. No provider or EDA calls."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
import compact_engineer_request as compact
from portfolio_card import PortfolioCard
from t2_agent_dispatch import IntegrityStop


def test_wire_view_only():
    rules = dict(A={'type':'enum','values':['', '0', '1']},
                 B={'type':'number','min':-.2,'max':0},
                 C={'type':'number','min':0,'max':2,'step':1},
                 D={'type':'rectangle'}, E=None)
    warn = compact._SKIPPED_LAYER
    warnings = [warn+'via', warn+'via', warn+'mcon', 'UNKNOWN', warn+'via2', warn+'a b']
    obs = dict(task_contract=dict(allowlist=rules, immutable_knobs=['A']),
               tool_messages=warnings, current_physical_failure={'status':'UNKNOWN'})
    feedback = json.dumps(dict(execution={'rolled_back':True,'reason':'a  b'}))
    transcript = [dict(role='assistant',content=feedback),
                  dict(role='user',content='{"execution": 1, "execution": 2}'),
                  dict(role='user',content='{"execution": 1.11111111111111111111}'),
                  dict(role='user',content=feedback)]
    original = deepcopy((obs,transcript))
    default = compact.messages('sky130hd',obs,transcript,'')
    assert json.loads(default[-1]['content'].split('\n')[1]) == obs
    assert default[1:-1] == transcript
    rendered = compact.messages('sky130hd',obs,transcript,'reference',economy=True)
    assert original == (obs,transcript)
    assert rendered[1:-2] == transcript[:-1]
    assert json.loads(rendered[-2]['content']) == json.loads(feedback)
    assert len(rendered[-2]['content']) < len(feedback)
    assert rendered[-1]['content'].endswith('\nSelected historical memory:\nreference')
    view = json.loads(rendered[-1]['content'].split('\n')[1])
    assert view['task_contract'] == dict(allowlist=dict(rules,A={'enum':['','0','1']},
                                                       B={'number_min_max':[-.2,0]}),immutable_knobs=['A'])
    assert view['tool_messages'] == [{'warning_per_layer':warn,'layers':['via','via','mcon']},*warnings[3:]]
    assert view['current_physical_failure'] == obs['current_physical_failure']


def test_both_cards_bound_in_order(tmp_path):
    cards = [dict(source='engineer_experience',tool_id='engineer-reference@'+n,
                  authority='optional_reference',set={'ABC_AREA':n},risk='UNKNOWN') for n in ('0','1')]
    m = PortfolioCard.__new__(PortfolioCard)
    m.base = SimpleNamespace(project=tmp_path)
    m.offers = {c['tool_id']:{} for c in cards}
    m.request_receipt = {'context_sha256':sha256(json.dumps(cards,sort_keys=True,separators=(',',':')).encode()).hexdigest()}
    events = []
    m.event = lambda k,v: events.append(v)
    def send(choices):
        obs = dict(available_repair_actions=[dict(source='public_r2g'),*choices])
        messages = compact.messages('sky130hd',obs,[],'',economy=True)
        (tmp_path/'p.try0.request.json').write_text(json.dumps(dict(messages=messages)))
        m.consume(messages,tmp_path/'p')
    send(cards)
    assert events[-1]['serialized_request_present']
    with pytest.raises(IntegrityStop):
        send(cards[::-1])
    with pytest.raises(IntegrityStop):
        send([cards[0],dict(cards[1],risk='none')])


def test_optional_consent():
    help_text = compact.delegation_help(7)
    for field in ('0..7','default 0=no grant','local_trials','local_goal','area_recovery',
                  'setup_progress','drv_recovery','setup_then_area','N=2','setup_then_compensate'):
        assert field in help_text
