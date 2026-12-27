from pathlib import Path
import sys
import json
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from tests.test_feedback_planner import p, choose, state, fact, A, B, SCOPE
import asap7_feedback_dev as dev


def test_tie_eligible_at_entry_not_authority_to_repeat():
    pool=[fact(g,setup=4) for g in ('A','B')]
    parent=state('target')
    current=state('child',setup=5,parent=parent)
    event=p.make_fact('target', SCOPE, parent, parent, current, p.digest(current))
    assert choose(pool)['route']=='local'
    new=choose(pool,state=p.read_state(current),past=[event])
    assert new['route']=='assisted' and new['ranking'][0]['prior_partial_without_repeat_evidence']
    assert not new['ranking'][0]['sufficient']


def test_allow_actual_supported_repeat_after_revalidation():
    pool=[]
    for g in ('a','b'):
        x=state(g)
        y=state(g+'a',setup=4,parent=x)
        z=state(g+'b',setup=0,parent=y)
        pool.extend([p.make_fact(g,SCOPE,x,x,y,p.digest(y)),p.make_fact(g,SCOPE,x,y,z,p.digest(z))])
    x=state('target')
    y=state('targeta',setup=4,parent=x)
    recent=p.make_fact('target',SCOPE,x,x,y,p.digest(y))
    assert choose(pool,state=p.read_state(y),past=[recent])['route']=='local'


@pytest.mark.parametrize('text',['{"index":-1}','{"index":1,"index":0}','{"index":true}',
                                  '{"index":20}', '{"stop":1}', '{"index":1,"run":"x"}'])
def test_closed_menu(text):
    with pytest.raises(ValueError):
        dev.decode(text)


def test_numeric_only_agent_input():
    item=state('design-should-not-be-sent', private='secret', path='/private')
    body=json.dumps(dev.messages(item,[],dict(route='solve'),2))
    assert 'secret' not in body and '/private' not in body and 'design-should-not' not in body
    assert dev.decode('{"index":1}')==dev.MENU[1] and dev.decode('{"stop":true}') is None
    for hint in ({},dict(hint={'action':A})):
        assert 'JSON' in dev.messages(item,[],hint,2)[0]['content']
