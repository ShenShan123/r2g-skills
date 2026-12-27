from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
import asap7_slew_trial as policy
from asap7_slew_render import trial_body
from engineer_executor import ASAP7_VERSION, ASAP7_PROFILE


def sample():
    manifest = dict(ASAP7_PROFILE, task='dev', paper_data=False, write_back=False,
                    engineer_executor=ASAP7_VERSION, expected_clock_period_ns=5,
                    immutable=dict(knobs=['CORNER']), initial_config={},
                    allowlist={policy.KNOB:dict(type='enum', values=['40', '20'])})
    probe = dict(design='dev', rc=0, status='MEASURED', counts=dict(inspect_driver_and_load=5),
                 evidence=dict(corner='SS', period_ps=5000, case='orfs20', plan_sha256='b'*64,
                               run_tag='RUN_one', hashes={'constraint.sdc':'c'*64}))
    live = dict(slew=73, setup=0, hold=0, cap=0, setup_ps=50, hold_ps=10)
    args = dict(scratch=True, live_corner='SS', attempted=(), binding=dict(input_sha256='a'*64,
                run_tag='RUN_one', plan_sha256='b'*64, sdc_sha256='c'*64))
    return manifest, probe, live, args


def test_render_scoped_action():
    manifest, probe, live, args = sample()
    platform = ('export DONT_USE_CELLS = dummy*\nexport DONT_USE_CELLS += abc*\n'
                'export MIN_ROUTING_LAYER ?= M1\nexport MIN_CLK_ROUTING_LAYER ?= M3\n'
                'export MAX_ROUTING_LAYER ?= M6\n')
    fast = 'set_global_routing_layer_adjustment $::env(MIN_ROUTING_LAYER)-$::env(MAX_ROUTING_LAYER) 0.37'
    d, script = trial_body(manifest,probe,live,platform_config=platform,fastroute=fast,**args)
    assert d['next_step']=='scratch_trial' and d['margin']==20
    assert not d['automatic_execution'] and not d['formal_launch_allowed'] and not d['write_back']
    assert script.index('set_dont_use {dummy* abc*}') < script.index('repair_design -verbose -slew_margin 20')
    assert script.index('check_placement') < script.index('measure_live after')
    assert 'M1-M6 -clock M3-M6' in script and 'M1-M6 0.37' in script
    with pytest.raises(ValueError):
        trial_body(manifest,probe,live,platform_config=platform.replace('abc*','a;exit'),fastroute=fast,**args)
    args['attempted']=[d['trial_id']]
    assert policy.propose(manifest,probe,live,**args)['next_step']=='review'
    args['binding']['input_sha256']='0'*64
    assert policy.propose(manifest,probe,live,**args)['next_step']=='scratch_trial'


@pytest.mark.parametrize('case', ['FF','unbound','timing','load','stale','task','sdc','pin','override',
                                  'immutable','formal','driver','missing','nostate','same','malformed'])
def test_decline(case):
    m, p, l, kw = sample()
    if case=='FF': kw['live_corner']='FF'
    if case=='unbound': kw['binding']['plan_sha256']=''
    if case=='timing': l['setup_ps']=1e39
    if case=='load': l['cap']=1
    if case=='stale': p['evidence']['run_tag']='RUN_wrong'
    if case=='task': p['design']='other'
    if case=='sdc': kw['binding']['sdc_sha256']='d'*64
    if case=='pin': p['counts']['UNKNOWN']=1
    if case=='override': m['initial_config'][policy.KNOB]='20'
    if case=='immutable': m['immutable']['knobs'].append(policy.KNOB)
    if case=='formal': kw['scratch']=False
    if case=='driver': p['counts']={}
    if case=='missing': l['hold_ps']=None
    if case=='nostate': p['status']='UNKNOWN'
    if case=='same': l['slew']=0
    if case=='malformed': m['allowlist'][policy.KNOB]['values'].append('5;exit')
    assert policy.propose(m,p,l,**kw)['next_step']!='scratch_trial'


def test_cost_and_scope():
    live = sample()[2]
    def decision(after, ok=True, area=True):
        return policy.follow_up(live,after,placement_and_incremental_route=ok,area_in_scope=area)['next_step']
    good = dict(live,slew=0)
    assert decision(good)=='verify_route_rcx_both_views'
    assert decision(dict(live,slew=5))=='diagnose_remaining_nets'
    for trial in [live,dict(good,hold_ps=-1),dict(good,cap=1),dict(good,slew=None)]:
        assert decision(trial)=='restore_and_review'
    assert decision(good,False)==decision(good,True,False)=='restore_and_review'
    row = dict(slew=0,cap=0,hold_count=0,setup_count=0,setup_ps=40,hold_ps=1,partial=0,coverage_warnings=[])
    pre = dict(SS=dict(row,slew=20),FF=row,router_errors=0)
    new = dict(pre,SS=row)
    assert policy.assess(pre,new,controls_matched=True)['next_step']=='stop_slew_trials'
    assert policy.assess(pre,dict(new,SS=dict(row,slew=5)),controls_matched=True)['residual']==0.25
    assert policy.assess(pre,new,controls_matched=False)['next_step']=='hold'
    for trial in [dict(new,router_errors=1),pre,dict(new,FF=dict(row,hold_count=1)),
                  dict(new,FF=dict(row,partial=1)),dict(new,FF=dict(row,slew=2))]:
        assert policy.assess(pre,trial,controls_matched=True)['next_step']=='review'
