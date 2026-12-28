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


def test_shared_margin_renderer():
    from asap7_slew_render import render_action
    m, p, live, args = sample()
    platform = ('export DONT_USE_CELLS = dummy*\nexport DONT_USE_CELLS += abc*\n'
                'export MIN_ROUTING_LAYER ?= M1\nexport MIN_CLK_ROUTING_LAYER ?= M3\n'
                'export MAX_ROUTING_LAYER ?= M6\n')
    fast = 'set_global_routing_layer_adjustment $::env(MIN_ROUTING_LAYER)-$::env(MAX_ROUTING_LAYER) 0.37'
    sources = dict(platform_config=platform, fastroute=fast)
    _, patch = trial_body(m, p, live, **args, **sources)
    assert render_action(m, 20, **sources) == patch
    assert render_action(m, 40, **sources) == patch.replace('slew_margin 20', 'slew_margin 40')
    for margin in [10, 0, -1, 20.0, True, '20', '20;exit']:
        with pytest.raises(ValueError):
            render_action(m, margin, **sources)
    for override in ['export MIN_ROUTING_LAYER = M3', 'DONT_USE_CELLS = other*']:
        with pytest.raises(ValueError):
            render_action(m, 20, platform_config=platform+override, fastroute=fast)
    with pytest.raises(ValueError):
        render_action(m, 20, platform_config=platform, fastroute=fast+'\n'+fast)
    for attr in [dict(paper_data=True), dict(formal_launch_allowed=True), dict(write_back=True),
                 dict(initial_config=dict(CORNER='WC')), dict(require_execution_binding=False),
                 dict(initial_config={policy.KNOB: '40'}), dict(immutable=dict(knobs=[policy.KNOB]))]:
        with pytest.raises(ValueError):
            render_action(dict(m, **attr), 20, **sources)


def test_reject_contradictory_probe():
    m, p, live, args = sample()
    nets = [dict(net=str(i), priority='inspect_driver_and_load') for i in range(5)]
    assert policy.propose(m, dict(p, nets=nets), live, **args)['next_step'] == 'scratch_trial'
    for attr in [dict(nets=nets[:-1]), dict(nets=nets[:1]*5), dict(rc=False), dict(write_back=True),
                 dict(automatic_execution=True), dict(formal_launch_allowed=True), dict(paper_data=True),
                 dict(counts=dict(p['counts'], unexpected=1)), dict(counts=dict(p['counts'], UNKNOWN=False))]:
        assert policy.propose(m, dict(p, **attr), live, **args)['next_step'] != 'scratch_trial'


def coverage(slew, total):
    row = dict(cap=0, setup_count=0, hold_count=0, setup_ps=40, hold_ps=1, partial=0,
               coverage_warnings=[], inputs=12, outputs=3, async_pins=0, rr_ps=40, ir_ps=50,
               ro_ps=42, io_ps=None, setup_tns_ps=0, hold_tns_ps=0, unannotated=total)
    return dict(total=total, partial=0, other_loads=0, wire_count=0,
                routing=dict(sha={'routed.odb': 'a'*64, 'routed.spef': 'b'*64},
                             router_errors=0, rounded_area_um2=800),
                metrics=dict(SS=dict(row, slew=slew), FF=dict(row, slew=0)))


def test_verified_comparison():
    pre = coverage(20, 7)
    new = coverage(0, 11)
    result = policy.assess_verified(pre, new, controls_matched=True)
    assert result['next_step'] == 'stop_slew_trials' and result['area_and_signoff_review_required']
    assert result['residual'] == 0 and not result['formal_launch_allowed'] and not result['write_back']
    assert policy.assess_verified(pre, coverage(5, 0), controls_matched=True)['residual'] == 0.25
    assert policy.assess_verified(pre, new, controls_matched=False)['next_step'] == 'hold'


@pytest.mark.parametrize('location,field,value', [
    ('', 'other_loads', 1), ('', 'partial', 1), ('', 'wire_count', 1), ('', 'total', 50),
    ('routing', 'sha', {}), ('routing', 'router_errors', 2), ('routing', 'rounded_area_um2', float('nan')),
    ('SS', 'unannotated', 1), ('FF', 'setup_tns_ps', -0.1), ('SS', 'hold_tns_ps', None),
    ('FF', 'inputs', 11), ('SS', 'async_pins', 1), ('FF', 'io_ps', 10), ('FF', 'ro_ps', None),
    ('SS', 'rr_ps', -1), ('FF', 'coverage_warnings', ['incomplete']), ('SS', 'setup_ps', float('inf')),
    ('FF', 'slew', 1), ('SS', 'hold_count', 1)
])
def test_verified_rejects_either_side(location, field, value):
    for index in (0, 1):
        pair = coverage(20, 7), coverage(0, 11)
        bad = pair[index]
        target = bad['metrics'][location] if location in ('SS', 'FF') else bad[location] if location else bad
        target[field] = value
        result = policy.assess_verified(*pair, controls_matched=True)
        assert result['next_step'] == 'review' and 'residual' not in result


def test_require_complete_probe_on_registered_task(tmp_path):
    import asap7_platform as ap
    (tmp_path/'rtl').mkdir()
    (tmp_path/'rtl/main.v').write_text('module main(input clk); endmodule')
    (tmp_path/'constraints').mkdir()
    (tmp_path/'constraints/constraint.sdc').write_text(ap.one_clock('main', 'clk', 5, legacy_u80=True))
    manifest = ap.manifest(tmp_path, 'main', 'clk', 5, 80, legacy_u80=True)
    _, p, live, args = sample()
    p.update(design=manifest['task'], write_back=False, automatic_execution=False,
             formal_launch_allowed=False, paper_data=False,
             nets=[dict(net=str(i), priority='inspect_driver_and_load') for i in range(5)])
    assert policy.propose(manifest, p, live, **args)['next_step'] == 'scratch_trial'
    for key in ('automatic_execution', 'nets', 'formal_launch_allowed', 'paper_data', 'write_back'):
        stripped = {k: v for k, v in p.items() if k != key}
        assert policy.propose(manifest, stripped, live, **args)['next_step'] != 'scratch_trial'
    manifest['initial_config']['SDC_FILE'] = '/other.sdc'
    assert policy.propose(manifest, p, live, **args)['next_step'] != 'scratch_trial'
