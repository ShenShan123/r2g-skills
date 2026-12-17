"""Portable checks for optional references, recoverable progress and contract guards."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
from engineer_options import key
from engineer_executor import configure
from short_card import ShortCard
from short_card_progress import decide
from t2_agent_dispatch import IntegrityStop
from t2_agent_runtime import decode
from trial_selection import choose
from t2a_envelope import check_config


@pytest.fixture
def offer(tmp_path):
    m = ShortCard.__new__(ShortCard)
    (tmp_path/'constraints').mkdir()
    cfg = tmp_path/'constraints/config.mk'
    cfg.write_text('export CORE_UTILIZATION = 20\n')
    m.manifest = configure(dict(platform='sky130hd', expected_clock_period_ns=5,
        allowlist={'ADDER_MAP_FILE':{'type':'enum','values':['']},
                   'CORE_UTILIZATION':{'type':'number','min':1,'max':100}}))
    manifest = tmp_path/'manifest.json'
    manifest.write_text(json.dumps(m.manifest))
    def apply(project, content, turn, manifest):
        assert turn == 't'
        args = json.loads(content)
        cfg.write_text(''.join(f'export {k} = {v}\n' for k,v in args['set'].items()))
        return args['rerun_from'],args
    host = SimpleNamespace(apply_llm=apply, executable_knobs=lambda x:x['allowlist'])
    m.base = SimpleNamespace(H=host,project=tmp_path,env={'R2G_TASK_MANIFEST':str(manifest)})
    m.last = {'judged_run':'RUN_1'}
    edit = {'OPENROAD_HIERARCHICAL':'1','SWAP_ARITH_OPERATORS':'1','ADDER_MAP_FILE':''}
    card = dict(id='trial',proposed_operation=dict(arguments=dict(set=edit,unset=[],rerun_from='synth')))
    m.binding = lambda c:'token'
    m.next_option = lambda:card
    move = key('synth',edit)
    m.offer = dict(tool_id='a',token='token',card=card,identity=move,state_key=m.presentation_key(move))
    m.reference_attempted=set()
    m.declined=set()
    m.reference_friction={}
    m.event=lambda *args:None
    return m,cfg,card


def test_reference_merge(offer):
    m,cfg,card=offer
    stage,applied=m.apply_reference_tool('a',{'CORE_UTILIZATION':'15'},'t')
    assert stage=='synth' and applied['set']==dict(card['proposed_operation']['arguments']['set'],CORE_UTILIZATION='15')
    assert 'ADDER_MAP_FILE' in cfg.read_text()


@pytest.mark.parametrize('edit',[{'R2G_FA_MODE':'half'},{'CLOCK_PERIOD':'3'},{'CORE_UTILIZATION':'101'}])
def test_conflict_no_write(offer,edit):
    m,cfg,_=offer
    original=cfg.read_bytes()
    assert m.apply_reference_tool('a',edit,'t')[0] is None
    assert cfg.read_bytes()==original
    with pytest.raises(IntegrityStop):
        m.apply_reference_tool('stale',edit,'t')


def test_explicit_decline_is_scoped(offer):
    m,cfg,card=offer
    m.decline_reference('a',1)
    assert not list(m.presentations([card])) and not m.reference_attempted
    m.last={'judged_run':'RUN_2'}
    assert list(m.presentations([card]))==[card]


def test_incomplete_proposal_is_unmeasured(offer):
    m,cfg,card=offer
    edited={'SWAP_ARITH_OPERATORS':'1','OPENROAD_HIERARCHICAL':'1'}
    assert not check_config(m.manifest,edited)['ok']
    m.note_preflight({'decision':dict(operation='repair',arguments=dict(set=edited,rerun_from='synth'))},
                     {'status':'CONSTRAINT_REJECTION'})
    option,=m.presentations([card])
    assert not m.reference_attempted and option['_preflight_count']==1
    assert 'ADDER_MAP_FILE' not in cfg.read_text()


@pytest.mark.parametrize('fault',['A8_drv_limits','A2_drc_full_deck'])
def test_setup_cannot_hide_new_failure(fault):
    before=dict(run_tag='start',checks={'A6_setup':'fail'},timing={'setup_wns':-1})
    after=dict(run_tag='next',checks={'A6_setup':'fail',fault:'fail'},timing={'setup_wns':-.1})
    assert not decide(before,after,rc=0,comparison=dict(regressions=[],unknowns=[]),
                      progress={},verdict={'envelope':{'status':'PASS'}})['retained']

def test_optional_override():
    raw={'operation':'tool','arguments':{'tool_id':'a','overrides':{'CORE_UTILIZATION':'15'}}}
    assert decode(json.dumps(raw), reference=True)==(raw,None)
    assert decode(json.dumps(raw))[1]  # no active reference


@pytest.mark.parametrize('v',[None,[],{},False,{'K':None},{'K':True},{'K':'1\nexport BAD=1'}])
def test_bad_parameters(v):
    raw={'operation':'tool','arguments':{'tool_id':'x','overrides':v}}
    assert decode(json.dumps(raw),reference=True)[1]


def test_soft_penalty_keeps_high_support():
    from engineer_options import select_next

    strong={'id':'strong','_rank':{'support':1.,'historical_gain':1.,'coverage':1.,'area_risk':0.},
            '_preflight_count':1}
    weak={'id':'weak','_rank':dict(strong['_rank'],support=.05)}
    assert select_next([weak,strong],set(),set())==strong
    opt={'id':'eligible','proposed_operation':{'arguments':{'set':{'R2G_FA_MODE':'half'},'rerun_from':'synth'}},
         '_preflight_count':1}
    ctx={'deficit_ns':1.,'facts':{'logic_ns':2.,'fa_sum_ns':2.}}
    chosen,ranking=choose([opt],None,ctx)
    assert chosen==opt and ranking[0]['score']==.5
    assert choose([opt],None,{})[0] is None
