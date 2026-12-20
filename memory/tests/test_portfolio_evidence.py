"""Only measured, state-bound evidence affects the two advisory slots."""
from pathlib import Path
import sys
from types import SimpleNamespace
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import portfolio_evidence as ev
from portfolio_card import PortfolioCard
from trial_selection import factors

areas=dict(ref=100,final=140,cap=.55,ref_stage='initial_2_1_floorplan')
donor={'stdcell_growth_pct_vs_initial_floorplan_range':[12,61]}


def opt(name,edit,dominance=None):
    return dict(id=name,authority='optional_reference',
                _binding={'pressure':dict(dominance=dominance)},
                proposed_operation=dict(arguments=dict(set=edit,unset=[],rerun_from='synth')))


def test_pressure_is_not_a_savings_estimate():
    assert ev.pressure(areas,30,donor)==dict(live_growth_um2=40,left_um2=15,gpl_delta_um2=30,dominance=.75)
    assert ev.pressure(areas,30,{}) is None
    assert ev.pressure(areas,30,{next(iter(donor)):[1,22]}) is None
    assert ev.pressure(dict(areas,ref_stage='unknown'),30,donor) is None
    assert ev.pressure(dict(areas,final=200),30,donor) is None
    assert ev.pressure(dict(areas,final=100),30,donor) is None
    for delta in [None,False,1e39,float('nan'),-5,0,141]:
        assert ev.pressure(areas,delta,donor) is None


@pytest.mark.parametrize('fraction,replace',[(.51,True),(.5,False),(.19,False),(None,False),(1.1,False)])
def test_pressure_changes_one_advisory_slot_only(fraction,replace):
    a=opt('sky130hd_adder_mapping',{'ADDER_MAP_FILE':''})
    joint=opt('remap_defer_resize',{'ADDER_MAP_FILE':'','GPL_KEEP_OVERFLOW':'0.0'},fraction)
    other=opt('early',{'ENABLE_PLACE_REPAIR_TIMING':'1'})
    history=(a,.1,'history')
    trial=(joint,.33,'trial')
    alternative=(other,.65,'trial')
    assert ev.suggestions([history,trial,alternative])==[joint if replace else a,other]
    assert ev.suggestions([trial,alternative])==[other]
    assert ev.suggestions([history,(joint,0,'trial')])==[a]
    assert ev.suggestions([(a,0,'history'),trial])==[]
    assert factors(joint,{'facts':{},'deficit_ns':2})['score']==0
    joint['authority']='other'
    assert ev.suggestions([history,trial])==[a]


def test_repeated_mapping_requires_both_outputs_and_abc_only():
    first=dict(step=1,edit={'ABC_AREA':'0'},netlist='v',layout='d',wns_delta_ns=-2.)
    second=dict(first,step=2,edit={'ABC_AREA':'0',ev.ABC:'4500'})
    label='same_netlist_and_def_steps'
    assert ev.warning([]) is None
    assert ev.warning([first,second])[label]==[1,2]
    for change in [dict(netlist='x'),dict(layout='y'),dict(edit={ev.ABC:'4500'})]:
        assert label not in ev.warning([first,dict(second,**change)])
    assert ev.discount(opt('lower',second['edit']),.8,[first])==.4
    assert ev.discount(opt('other',{ev.ABC:'4000'}),.8,[first])==.8
    assert ev.discount(opt('speed',first['edit']),.8,[first])==.8
    assert ev.failed_mapping(None,{'flow_launched':False}) is None


def test_rollback_feedback_scoped_to_validated_state(monkeypatch):
    import dynamic_card
    monkeypatch.setattr(dynamic_card.DynamicCard,'bind_repair_context',lambda *a:None)
    monkeypatch.setattr(ev,'active',lambda p,q,proof:proof.get('key'))
    m=PortfolioCard.__new__(PortfolioCard)
    m.base=SimpleNamespace(project='p')
    m.failed_mappings={'a':['x']}
    for key,value in [('a',['x']),('b',[]),(None,[])]:
        PortfolioCard.bind_repair_context(m,dict(setup=True,proof=dict(key=key)),{})
        assert m.state_warnings==value


def test_joint_card_uses_only_scoped_independent_donor_outcomes():
    from engineering_pack import forecast
    hist=dict(donor,independent_donor_designs=3,strict_pass=2,area_limit_rejection=1,
              setup_wns_gain_ns_range=[.68,.77])
    card={'id':'remap_defer_resize','_binding':{'pressure':{'gpl_delta_um2':50.}}}
    info=forecast(card,hist,3.0)
    assert info['joint_outcome']=='UNKNOWN' and 'donor_pass' not in info
    assert info['remap_alone_other_designs']['strict_pass']==2
    assert info['remap_alone_other_designs']['area_rejects']==1
    for bad in ({'strict_pass':True},{'area_limit_rejection':2},{'independent_donor_designs':1},
                {'setup_wns_gain_ns_range':[.7,None]}):
        assert 'remap_alone_other_designs' not in forecast(card,dict(hist,**bad))
