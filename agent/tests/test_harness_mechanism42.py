import pytest
from test_pipeline33 import snapshot
from test_timing36 import obs
from r2g_agent import (harness_mechanism42 as h, harness_audit42 as audit,
                      harness_timing36 as t, harness_pipeline33 as p)


def parent():
    x=snapshot()
    x["diagnosis"]["evidence"]={"wire_fraction":.12,"logic_depth":10}
    return x


def test_r37_default_unchanged():
    assert not p.ResidualClosurePipeline.cross42 and not p.EvolvingTimingPipeline.cross42
    assert p.MechanismPipeline.cross42
    assert h.stage(parent(),remaining_s=300)['action']=='speed'
    x=parent()
    x['diagnosis']['evidence']['wire_fraction']=.77
    assert h.stage(x,remaining_s=300)['action']=='probe'


@pytest.mark.parametrize("k,v",[('hold_tns',-1),('drc_violations',2),('setup_tns',0)])
def test_excluded(k,v):
    x=parent()
    if k=='setup_tns': x=snapshot(setup=0)
    elif k=='drc_violations':x=snapshot(drc=v)
    else:x["metrics"].update(hold_tns=v,hold_wns=v,hold_violating_endpoints=1)
    assert h.stage(x,remaining_s=300)['action'] is None


@pytest.mark.parametrize("budget",[None, float('inf'),-1,260])
def test_no_budget(budget):
    assert h.stage(parent(),remaining_s=budget)['action'] is None


def test_actions_and_order():
    x=parent();opts=h.options(x)
    assert len(opts)==4 and not set(opts.values())&set(t.programs(x['metrics']).values())
    a,b,ab,ba=opts.values()
    assert ab.index('repair_timing')<ab.index('repair_design')
    assert ba.index('repair_timing')>ba.index('repair_design')
    assert all(s.count('R2G_ECO_BEGIN')==1 and s.count('R2G_ECO_END')==1 for s in opts.values())
    assert a.count('detailed_placement')==1 and b.count('check_placement')==1
    r=dict(trials={k:dict(program=t.digest(s),rc=0,before=obs(),after=obs(-16+i),source='z')
                   for i,(k,s) in enumerate(opts.items())})
    r['plan']=t.choose(x['metrics'],r['trials'],targets=opts)
    val=h.interaction(x,r)
    assert val['delta']['BA']==pytest.approx(.1)
    assert not val['authorized']
    del r['trials'][h.PREFIX+'B']
    assert h.interaction(x,r)['delta']=={'AB':None,'BA':None}


def test_wrong_version_denied_before_inspection():
    with pytest.raises(ValueError):
        audit.compare({}, {}, version='x'*64)


def test_tcl_cannot_be_supplied_by_agent():
    x=parent()
    x['diagnosis']['recommendation']['script']='exec untrusted'
    assert h.options(x)==h.options(parent())
    assert all('exec' not in txt for txt in h.options(x).values())


def test_reject_wrong_scope_or_unobserved_control():
    source=parent()
    with pytest.raises(ValueError):
        audit._panel(source,dict(manifest=dict(context={}),trials={}),100.)
