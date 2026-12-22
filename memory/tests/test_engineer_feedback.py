import sys
from pathlib import Path
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from engineer_executor import restart, audit

@pytest.mark.parametrize('key',['SETUP_SLACK_MARGIN','TNS_END_PERCENT'])
def test_earliest_consumer(key):
    assert restart('route',{'unset':[key]})=='floorplan'
    assert restart('place',{'set':{key:'1'}})=='floorplan'
    assert restart('cts',{'set':{key:'1','R2G_USE_BOOTH':'1'}})=='synth'

def test_stale_floorplan(tmp_path):
    f=tmp_path/'2_1_floorplan.log'
    f.write_text('repair_timing -setup_margin 0 -repair_tns 100 -setup\n')
    for key,val in [('SETUP_SLACK_MARGIN','0.2'),('TNS_END_PERCENT','30')]:
        with pytest.raises(ValueError):
            audit('floorplan',{key:val},tmp_path,tmp_path)
    assert audit('floorplan',{'TNS_END_PERCENT':'100'},tmp_path,tmp_path)['TNS_END_PERCENT']=='100'

def test_gpl_feedback():
    from area_response import placement_response
    def point(i,scope=100,mode='default',delta=0):
        return dict(step=i,scope=scope,keep=mode,run=str(i),state='base',floorplan='fp',
                    netlist='net',common={'strategy':'a'},limit=95,wns=-1-delta,tns=-20-delta,
                    stages=dict(globalplace=[80-10*delta,-1],cts=[90-5*delta,-1],finish=[100+delta,-1-delta]))
    a,b,c=point(1),point(2,mode='defer',delta=1),point(3,27)
    trend=placement_response(c,[a,b,c])
    assert trend['review_only'] and trend['saved_um2']==-1 and trend['rebound_um2']==11
    assert trend['deltas']['finish']['setup_ns']==-1 and trend['weight']<1
    for k in ('scope','netlist','state','floorplan','common','limit','keep','run'):
        assert not placement_response(c,[a,{**b,k:a[k] if k in ('keep','run') else None}])
    assert not placement_response(a,[a,b,c])
    assert not placement_response(c,[a,dict(b,stages={})])

def test_bound_product():
    from engineer_trials import path_multiplier
    text=r'''  cell $mul $m
    parameter \A_WIDTH 8
    parameter \B_WIDTH 8
    parameter \Y_WIDTH 16
    connect \A \x
    connect \B \y
    connect \Y $p
  end
        assign $0\z[15:0] $p
'''
    pair=['x[4]$_DFF_P_', 'z[9]$_DFFE_PP_']
    assert path_multiplier(text,pair)==[8,8,16]
    assert not path_multiplier(text*2,pair)
    assert not path_multiplier(text,['a',pair[1]])
    assert not path_multiplier(text,[pair[0],'q[9]$_DFFE_PP_'])
    assert not path_multiplier(text.replace(r'\B \y',r'\B 1'),pair)


def test_cost_only_when_complete():
    from repair_planning import continuation_cost
    arg={'set':{'TNS_END_PERCENT':'5'},'rerun_from':'cts'}
    o={'proposed_operation':{'arguments':arg}}
    ctx=dict(stage_seconds=dict(synth=10,floorplan=10,place=10,cts=10,route=50,finish=10))
    assert continuation_cost(o,{},.5)==(.5,None)
    score,detail=continuation_cost(o,ctx,.5)
    assert detail['work_s_proxy']==90 and detail['rollback_extra_s_proxy']==100
    assert 0<score<.5 and continuation_cost(o,ctx,0)[0]==0
    arg['set']={'R2G_ROUTE_CAP_MARGIN':'5'}
    assert score<continuation_cost(o,ctx,.5)[0]


def test_recovery_fails_closed(tmp_path,monkeypatch):
    import continuity as c
    import effective_actions
    monkeypatch.setattr(effective_actions,'active',lambda *a:'state')
    def read(p,v,**kw):
        return dict(status='MEASURED_SIGNOFF',run='old' if kw.get('snapshot') else 'new'),{}
    monkeypatch.setattr(c,'read_transition',read)
    monkeypatch.setattr(c,'_charged_recovery',lambda *a:True)
    monkeypatch.setattr(c,'load',lambda p:dict(from_stage='',clean_all_rc=0,status='PASS'))
    for tag in ('old','new'):
        out=tmp_path/'backend'/tag/'results'
        out.mkdir(parents=True)
        for f in ('1_2_yosys.v','1_synth.odb','2_1_floorplan.odb','3_5_place_dp.odb','6_final.def'):
            (out/f).write_text('original')
    def verify():
        return c.restoration_identity(tmp_path,'turn-1',{})
    assert verify()['status']=='MATCH'
    (out/'2_1_floorplan.odb').write_text('changed')
    assert verify()['changed']==['2_1_floorplan.odb']
    (out/'6_final.def').unlink()
    assert verify()['status']=='UNKNOWN'


def test_soft_downgrade_preserves_choice():
    from trial_selection import factors
    from portfolio_card import eligible_for_goal
    ctx={'deficit_ns':1}
    residual=dict(goal='area_recovery',gain_ns=.5,lever='placement',coverage=.8)
    o=dict(id='probe',_binding=dict(residual=residual,trial_run='r',proof='p',current='c',restoration='bound'),
           proposed_operation=dict(arguments=dict(set={'GPL_KEEP_OVERFLOW':'0.0'})))
    before=factors(o,ctx)['score']
    assert eligible_for_goal(o,'area_recovery','r')
    residual.update(review_only=True,response={'weight':.4})
    assert 0<factors(o,ctx)['score']<before
    assert not eligible_for_goal(o,'area_recovery','r')


def test_layer_stack():
    for k in ('MIN_ROUTING_LAYER','MAX_ROUTING_LAYER','ROUTING_LAYER_ADJUSTMENT'):
        assert restart('route',{'config_edits':{k:'changed'}})=='floorplan'
        assert restart('synth',{'unset':[k]})=='synth'
    assert restart('route',{'set':{'R2G_ROUTE_CAP_MARGIN':'10'}})=='route'


def test_stage_contrast(monkeypatch,tmp_path):
    import stage_priority as st
    def measured(run,*a,**kw):
        data={'a':{'4_1_cts':(90,-2),'6_report':(93,-1)},
              'b':{'3_5_place_dp':(76,-4),'4_1_cts':(80,-1),'6_report':(95,-2)}}
        return dict(run=run.name,hashes={},limit=100,rows=data[run.name])
    monkeypatch.setattr(st,'measured',measured)
    out=st.contrast(tmp_path,{'run':'a'},{},{'run':'b'},{})
    assert out['area_savings_lost'] and out['setup_gain_lost']
    assert list(out['deltas'])==['4_1_cts','6_report']
    assert out['final_headroom_um2']==5
    assert st.contrast(tmp_path,{'run':'a'},{},{'run':'a'},{})['status']=='UNKNOWN'


def test_product_requires_bound_endpoints_and_pressure():
    from trial_selection import factors
    from repair_planning import weigh
    shape=[16,16,32]
    ctx=dict(facts=dict(logic_ns=3,fa_sum_ns=1,fa_sum_arcs=2,fa_pre_mapped=True,
                        booth_shapes_preopt=[shape]),setup=True,deficit_ns=2)
    o=dict(id='booth_mul',_binding=dict(product_hint=shape),
           proposed_operation=dict(arguments=dict(set={'R2G_USE_BOOTH':'1'})))
    assert factors(o,ctx)['score']==0
    ctx['product_hint']=shape
    score=factors(o,ctx)['score']
    assert 0<score<weigh(o,score,ctx)[0]<=1
    o['proposed_operation']['arguments']['set']['ADDER_MAP_FILE']=''
    o['_binding']['tradeoff']=dict(placement_budget=dict(excess=30,coverage=.1))
    assert 0<weigh(o,score,ctx)[0]<score
