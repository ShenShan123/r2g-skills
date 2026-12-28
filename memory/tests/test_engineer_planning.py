import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from engineer_executor import audit, restart
from pin_diagnosis import DECK, diagnose
from portfolio_card import eligible_for_goal
from repair_planning import order, plan, weigh
from trial_phases import remap_parent
import restored_signoff as restore

DEF = """UNITS DISTANCE MICRONS 1000 ;
DIEAREA ( 0 0 ) ( 5000 5000 ) ;
PINS 1 ;
 - p + NET p + DIRECTION OUTPUT + USE SIGNAL
 + PORT + LAYER met3 ( -400 -150 ) ( 400 150 ) + PLACED ( 4600 2000 ) N ;
END PINS
SPECIALNETS 1 ;
 - VSS ( PIN VSS ) + USE GROUND
 NEW met3 330 + SHAPE DRCFILL ( 2500 2000 ) ( 4100 2000 ) ;
END SPECIALNETS"""
XML = """<items><item><category>'m3.2'</category><values><value>edge-pair: (4.1,2;4.1,2.1)|(4.2,2;4.2,2.1)</value></values></item></items>"""


def detect(layout=DEF, db=XML, count=1, deck=DECK):
    return diagnose({'drc/6_drc.lyrdb':db, 'results/6_final.def':layout}.get,
                    dict(drc_counts={'m3.2':count}),dict(hashes=dict(drc_deck=deck)))


def test_pin_diagnosis():
    assert detect()['min_gap_um']==.1
    assert not detect(count=2)
    assert not detect(deck='other')
    assert not detect(db='malformed')
    assert not detect(db=XML.replace('4.2,2','3.5,2'))
    assert not detect(layout=DEF.replace('PLACED','FIXED'))
    assert not detect(layout=DEF.replace('4100','3700'))


def test_pin_execution_receipt(tmp_path):
    cfg={'R2G_PIN_AVOID':'1'}
    assert restart('cts',{'set':cfg})=='place'
    assert restart('route',{'unset':list(cfg)})=='place'
    assert restart('route',{'set':dict(cfg,ADDER_MAP_FILE='')})=='synth'
    p=tmp_path/'3_2_place_iop.log'
    p.write_text('R2G_PIN_EXCLUSIONS 1\nplace_pins -hor_layers met3 -ver_layers met2 -exclude left:3-4\n')
    assert audit('place',cfg,tmp_path,None)['pin_exclusions']==1
    p.write_text(p.read_text().replace('EXCLUSIONS 1','EXCLUSIONS 2'))
    with pytest.raises(ValueError):
        audit('place',cfg,tmp_path,None)


def card(name, **edit):
    return dict(id=name,run_tag='run',proposed_operation=dict(arguments=dict(set=edit)))


def test_conditional_sequence():
    ctx=dict(setup=True,deficit_ns=3.,facts=dict(fa_sum_arcs=4,fa_pre_mapped=True,fa_sum_ns=1.9))
    a=card('mapping',ADDER_MAP_FILE='')
    b=card('fine',SETUP_SLACK_MARGIN='0.2')
    assert order(ctx,[b,a],[],None)==[a,b]
    assert order(ctx,[b,a],[],'setup_progress')==[b,a]
    assert weigh(a,0,ctx)[0]==0
    assert 0 < weigh(b,.3,ctx)[0] < .3 < weigh(a,.3,ctx)[0]
    assert plan(ctx,[a],3)['optional_arguments']==dict(local_trials=2,local_goal='setup_then_area')
    assert plan(ctx,[a],3)['sum_path_proxy_only']['residual_if_sum_delay_removed_ns']==1.1
    assert 'optional_arguments' not in plan(ctx,[a],2)
    assert plan(ctx,[],3) is None
    ctx['facts']['fa_sum_arcs']=0
    assert plan(ctx,[a],3) is None
    assert order(ctx,[b,a],[],None)==[b,a]


def test_pin_ineligible_for_pure_setup_grant():
    pin=card('pin_spacing',R2G_PIN_AVOID='1')
    assert not eligible_for_goal(pin,'setup_progress','run')
    ctx=dict(pin_conflict=detect())
    assert weigh(card('density',CORE_UTILIZATION='12'),.5,ctx)[0]<.5
    assert 'optional_arguments' not in plan(ctx,[pin],10)


def test_composite_identity():
    h={'effective-config.json':'cfg'}
    proof=dict(config_sha256='prior',hashes=h)
    b=dict(current='prior',pressure={'dominance':.8},placement_log='log',proof=h)
    parent=dict(id='remap_defer_resize',_binding=b)
    edits=dict(ADDER_MAP_FILE='',GPL_KEEP_OVERFLOW='0.0')
    assert remap_parent(parent,edits,proof)
    assert not remap_parent(dict(id='sky130hd_adder_mapping'),edits,proof)
    assert not remap_parent(parent,dict(edits,ABC_AREA='0'),proof)
    edits.update(R2G_PIN_AVOID='1')
    assert not remap_parent(parent,edits,proof)
    h.update({'results/6_final.def':'layout','drc/6_drc.lyrdb':'markers'})
    assert remap_parent(parent,edits,proof)
    assert not remap_parent(parent,edits,dict(proof,config_sha256='changed'))


def test_terminal_rollback(tmp_path,monkeypatch):
    p=tmp_path
    back=p/'backend'
    prior=back/'RUN_1'
    newer=back/'RUN_2'
    prior.mkdir(parents=True)
    newer.mkdir()
    (back/'.r2g_signoff_run').write_text(json.dumps(dict(run_tag='RUN_1',run_dir=str(prior),
                gds_sha256='same',def_sha256='same')))
    (newer/'r2g_action.json').write_text(json.dumps(dict(run_tag='RUN_2',action_id='a')))
    (p/'reports').mkdir()
    ledger=p/'reports/resource_ledger.jsonl'
    ledger.write_text(json.dumps(dict(type='synthesis_equivalent',prior='RUN_1',run='RUN_2',sequence=2)))
    x=dict(sequence=2,status='SYNTH_EQUIVALENT',rolled_back=True,flow_launched=True,
           flow_rc=77,journal_ref=dict(action_id='a'),synthesis_run='RUN_2')
    a=dict(last=dict(judged_run='RUN_1',final_layout=True,accepted=False),decisions=[dict(execution=x)])
    monkeypatch.setattr(restore,'digest',lambda f:'same')
    monkeypatch.setattr(restore,'terminal_status',lambda v:'NOT_ACCEPTED')
    monkeypatch.setattr(restore,'receipt',lambda *args:'RUN_2')
    monkeypatch.setattr(restore,'read_transition',lambda *a,**k:({'status':'MEASURED_SIGNOFF'},{}))
    assert restore.restored_failure(p,a)['accepted'] is False
    for k,v in [('flow_rc',0),('rolled_back',False),('synthesis_run','RUN_3')]:
        with pytest.raises(ValueError):
            restore.restored_failure(p,dict(a,decisions=[dict(execution={**x,k:v})]))
    with pytest.raises(ValueError):
        restore.restored_failure(p,dict(a,last=dict(a['last'],accepted=True)))
    (back/'RUN_3').mkdir()
    with pytest.raises(ValueError):
        restore.restored_failure(p,a)


def test_protected_combo_stays_advisory_and_can_be_declined():
    ctx=dict(setup=True,deficit_ns=3.,pin_conflict=detect(),
             facts=dict(fa_sum_arcs=4,fa_pre_mapped=True,fa_sum_ns=1.9))
    a=card('remap_defer_resize',ADDER_MAP_FILE='',GPL_KEEP_OVERFLOW='0.0',R2G_PIN_AVOID='1')
    b=card('pin_spacing',R2G_PIN_AVOID='1')
    assert order(ctx,[a],[(b,1.,'trial')],None)==[a,b]
    assert order(ctx,[a],[(b,0.,'trial')],None)==[a]
    assert order(ctx,[],[(b,0.,'trial')],None)==[]
    assert plan(ctx,[a,b],10)['optional']
    assert 'optional_arguments' not in plan(ctx,[b],10)
    assert 'SUM alone' in plan(ctx,[a],10)['if_retained']


def test_donor_range_is_not_a_prediction():
    from repair_planning import coverage
    donor = dict(independent_donor_designs=3,strict_pass=1,area_limit_rejection=2,
                 setup_wns_gain_ns_range=[.2,1.7],
                 stdcell_growth_pct_vs_initial_floorplan_range=[4,12])
    joint = card('joint',ADDER_MAP_FILE='',R2G_PIN_AVOID='1')
    details = coverage(joint,dict(deficit_ns=2,pin_conflict=detect()),donor)
    assert details['expected_gain_ns']=='UNKNOWN'
    assert details['pin_pairs_targeted']==1
    assert details['residual_at_best_donor_gain_ns']==.3
    donor['independent_donor_designs']=1
    assert 'residual_at_best_donor_gain_ns' not in coverage(joint,dict(deficit_ns=2),donor)
