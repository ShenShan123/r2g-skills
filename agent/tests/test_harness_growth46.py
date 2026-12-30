import pytest
from r2g_agent import harness_learning46 as learn, harness_cycle46 as cycle, rsi_evidence as ev

def case(i, *, won=False, safe=False, scope='unproductive'):
    pre=learn.prefix(family='family'+str(i),source='design'+str(i),
                     state='retained' if won else scope,first_s=3.,improved=won,reserve_s=5.,budget_s=8.)
    return pre,dict(family=pre['family'],source=pre['source'],verified=True,
                    receipt=ev.digest(str(i)),extra_s=4.,gain=.1 if safe else 0.,rescued=safe)

def study():
    return learn.evaluate({'a':[case(1),case(2),case(3,safe=True),case(4,won=True)]})

def test_no_unpaid_observation():
    p,a=zip(*(case(i,safe=i==2) for i in range(4)))
    seen=[]
    def oracle(source):
        seen.append(source)
        return a[int(source[-1])]
    result=learn.run(p,oracle,method='adaptive',batch_size=2)
    assert seen==['design0','design1']
    assert result['history'][2]['rescued'] is None
    assert result['history'][1]['proposal']['supporting']==0
    assert result['history'][3]['proposal']['supporting']==2
    assert result['summary']['seconds']==20.

def test_prohibit_leakage():
    p,_=case(0)
    with pytest.raises(TypeError): learn.propose(dict(p,score=0),[],method='fixed')
    with pytest.raises(ValueError):learn.run([p,p],None,method='single')
    with pytest.raises(ValueError):learn.evaluate({'one':[case(0)],'two':[case(0)]})

@pytest.mark.parametrize('key,value',[('verified',False),('gain',1),('extra_s',8),('source','other'),('family','other')])
def test_invalid_oracle(key,value):
    p,x=case(2)
    with pytest.raises(ValueError):learn.run([p],lambda s:dict(x,**{key:value}),method='search')

def test_budget_not_invented():
    p,_=case(0)
    q=dict(p,budget_s=5)
    assert not learn.propose(q,[],method='search')['buy']
    assert not learn.propose(case(1,won=True)[0],[],method='search')['buy']

def test_guard_revised_only_from_audit():
    test=study()
    assert test['streams']['a']['adaptive']['missed']==['design3']
    patch=learn.revise(test)
    result=learn.reassess([case(1),case(2),case(3,safe=True)],patch,expected=patch['digest'])
    assert result['rows'][2]['decision']=='known_miss'
    assert result['summary']['rescued']==1 and result['audit_subset_s']==4.
    assert not result['skip_authorized']
    with pytest.raises(ValueError):
        learn.reassess([case(1)],dict(patch,errors={}),expected=patch['digest'])

def test_materialize_and_quarantine(tmp_path):
    v=cycle.render(study(),evaluator='rules')
    h=ev.digest(v)
    result=cycle.store(tmp_path,v,expected=h)
    assert not result['active'] and result['stable'] is None
    assert result==cycle.store(tmp_path,v,expected=h)
    with pytest.raises(ValueError): cycle.store(tmp_path,dict(v,production_authorized=True),expected=h)
    path=tmp_path/'proposals'/h/'SKILL.md'
    assert 'design3' in path.read_text()
    path.write_text('edited')
    with pytest.raises(ValueError):cycle.store(tmp_path,v,expected=h)


def test_auditor_does_not_peek_inside_batch():
    stream=[case(1),case(2),case(3,safe=True),case(4)]
    test=learn.evaluate({'p':stream})
    patch=learn.revise(test)
    data=learn.reassess(stream,patch,expected=patch['digest'])
    assert [x['proposal']['supporting'] for x in data['rows']]==[0,0,2,2]
    assert data['paid_head']==test['streams']['p']['search']['head']
    assert data['summary']==test['streams']['p']['search']['summary']
    stream[1][1]['receipt']=stream[0][1]['receipt']
    with pytest.raises(ValueError): learn.reassess(stream,patch,expected=patch['digest'])


@pytest.mark.parametrize('change',['prior','tail','recharged'])
def test_reject_edited_audit(change):
    test=study()
    search=test['streams']['a']['search']
    if change=='prior':search['history'][0]['state']='uncertain'
    if change=='tail':search['history'][-1]['receipt']='x'
    if change=='recharged':search['history'][1]['extra_s']+=1
    with pytest.raises(ValueError):
        learn.revise(test)


def test_fixed_support_matches_actual_evidence_across_states():
    data=learn.evaluate({'a':[case(1),case(2),case(3,scope='uncertain')]})
    fixed=data['streams']['a']['fixed']['history']
    a=fixed[2]['proposal']
    assert a['reason']=='repeated_null' and a['supporting']==2
    assert a['predicted_cost_s']==4 and a['evidence']==[x['receipt'] for x in fixed[:2]]
    assert not data['streams']['a']['adaptive']['history'][2]['proposal']['evidence']
