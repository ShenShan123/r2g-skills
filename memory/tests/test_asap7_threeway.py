from pathlib import Path
import sys,json
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import asap7_threeway as policy
from engineer_executor import ASAP7_PROFILE,ASAP7_VERSION

MAN=dict(ASAP7_PROFILE,paper_data=False,write_back=False,engineer_executor=ASAP7_VERSION,
         expected_clock_period_ns=5,initial_config={},immutable=dict(knobs=['CORNER']),
         allowlist={k:{'type':'enum','values':['10','20','40']} for k in (policy.KNOB,policy.CAP)})
PUBLIC={'slew':10,'cap':10}
CHOICE={'next_step':'scratch_trial','corner':'SS','margin':10,'trial_id':'abc/SS/k/10',
        'drivers':13,'automatic_execution':False}
PRE=dict(slew=60,cap=0,hold_ps=20,setup_ps=60)


def test_grants_and_public_choice():
    assert policy.decode('{"op":"stop"}',MAN,PUBLIC) is None
    assert policy.decode('{"op":"public"}',MAN,PUBLIC)==PUBLIC
    assert policy.decode('{"op":"repair","slew":20,"cap":0}',MAN,PUBLIC)==dict(slew=20,cap=0)


@pytest.mark.parametrize('bad',['{"op":"public","op":"stop"}','{"op":"public","tcl":"x"}',
                               '{"op":"repair","slew":"10","cap":10}','[]',
                               '{"op":"repair","slew":40,"cap":true}',
                               '{"op":"repair","slew":40,"cap":33}'])
def test_reject_bad(bad):
    with pytest.raises(ValueError):
        policy.decode(bad,MAN,PUBLIC)


def test_bound_failure_changes_recommendation_only_for_same_state_and_action():
    def rec(**kwargs):
        event=dict(state='abc',restored=True,before=PRE,after=PRE,corner='SS',action=dict(slew=10,cap=0))
        return policy.recommend(CHOICE,MAN,PRE,'abc',[dict(event,**kwargs)])
    assert rec()['suggest']==dict(slew=20,cap=0)
    for kw in [dict(restored=False),dict(corner='FF'),dict(action=PUBLIC),
               dict(state='other'),dict(after=None),dict(before=dict(PRE,slew=0))]:
        assert rec(**kw)['suggest']==dict(slew=10,cap=0)
    assert rec(after=dict(PRE,hold_ps=-1)) is None
    assert rec(area_ok=False) is None
    assert policy.recommend(CHOICE,MAN,PRE,'other',[]) is None
    assert policy.recommend(dict(next_step='hold'),MAN,PRE,'abc',[]) is None
    assert policy.valid_action(MAN,20,0)==dict(slew=20,cap=0)


def test_request_is_blind_and_every_arm_can_adapt():
    prompt=[]
    for arm in policy.ARMS:
        v=policy.messages(arm,dict(MAN,task='redact'),dict(metrics={'SS':PRE,'FF':PRE}),
                          PRE,PUBLIC,dict(suggest=PUBLIC),[])
        assert 'redact' not in str(v)
        fields=json.loads(v[-1]['content'])
        assert ('engineering_reference' in fields)==(arm=='TEHM')
        assert ('recipe' in fields)==(arm=='RECIPE')
        fields.pop('engineering_reference',None)
        fields.pop('recipe',None)
        prompt.append((v[0],fields))
    assert prompt[0]==prompt[1]==prompt[2]
