from pathlib import Path
import sys
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import engineer_portfolio_cohort as cohort


def test_no_same_design_repo_or_file():
    evidence={'A':dict(repository='a',hashes=['h'])}
    for i,repo,value in [('A','b','g'),('B','A/','g'),('B','b','h')]:
        with pytest.raises(ValueError):
            cohort.check_isolation(i,repo,{'rtl/source':value},evidence)
    cohort.check_isolation('B','b',{'rtl/source':'g'},evidence)


def test_initial_observation_requires_bound_timing_and_retains_drc():
    v=dict(final_layout=True,judged_run='R',acceptance=dict(checks={str(k):'fail' if k==2 else 'pass'
         for k in range(1,12)},failed=['2'],unknown=[]),envelope=dict(area=dict(metrics={},unverified=[]),
         status='PASS'),drc={'total_violations':7},lvs={},final_clk_period=5)
    timing=dict(setup_wns=1,hold_wns=1,setup_tns=0)
    first=cohort.observed(v,timing)
    assert first['drc']['total_violations']==7
    assert first!=cohort.observed(v,dict(timing,hold_wns=.5))
    with pytest.raises(ValueError):cohort.observed(v,dict(timing,setup_wns=1e39))
    v['acceptance']['unknown']=['8']
    with pytest.raises(ValueError):cohort.observed(v,timing)


def test_wrong_size_is_not_a_cohort(tmp_path):
    (tmp_path/'summary.csv').write_text('group,method,n,ids\nSKY100_three,TEHM,1,X\n')
    (tmp_path/'cells.csv').write_text('batch,arm\n')
    with pytest.raises(ValueError):cohort.roster(tmp_path)


def test_native_pairs_are_independent_of_residual_and_old_area_control(tmp_path, monkeypatch):
    monkeypatch.setattr(cohort,'ROOT',tmp_path)
    (tmp_path/'receipts').mkdir()
    (tmp_path/'controls').mkdir()
    jobs=[]
    ids=cohort.AREA_PAIR_IDS
    for i in ids:
        cohort.save(tmp_path/'controls'/(i+'.json'),{'controls':{'NB':{'residual':'0.5'},'TM0':{'residual':'0.2'}}})
        for label in ('NB','TEHM'):
            job=dict(id=i,name=i+'--'+label,label=label)
            jobs.append(job)
            r=dict(ended=True, pair_ready=True, status='NOT_ACCEPTED',
                   starting_signature={'error':'DPL-0036'} if i!=ids[1] else None,
                   repair_residual={'status':'UNKNOWN','reason':'missing_or_invalid_evidence'},
                   costs=dict(known_tokens=23,unknown_requests=0,requests=1,tool_calls=2,flows=3))
            if i==ids[0] and label=='TEHM':
                r.update(status='ACCEPTED')
            if i==ids[2] and label=='TEHM':
                r.update(status='TECHNICAL_STOP', costs={'known_tokens':42,'requests':2,'unknown_requests':1})
            cohort.save(tmp_path/'receipts'/(job['name']+'.json'),r)
    reg=dict(jobs=jobs,cohort=cohort.AREA_PAIR,initial_core_utilization_pct=80)
    cohort.report(reg,{},[],'done')
    result=cohort.read(tmp_path/'comparison.json')
    assert [p['id'] for p in result['matched_pairs']]==[ids[0]]
    assert result['paired_gains']==1 and result['paired_regressions']==0
    assert result['paired_R2G_residual'] is None and result['paired_TEHM_residual'] is None
    assert result['rows'][0]['R2G_residual'] is None
    a=result['arm_totals']['TEHM']
    assert a['measured']==2 and a['residual_measured']==0 and a['technical_stops']==1
    assert a['known_tokens']==88 and a['unknown_requests']==1 and a['missing_cost_rows']==1
    assert a['flows'] is None and a['tool_calls'] is None and a['requests']==4


def test_stock_mapping_only_on_unchanged_synthesis():
    from t2a_effective_config import stock_mapping
    base={'ABC_AREA':'1'}
    man=dict(initial_config=base,initial_mapping='table2-stock-area-v1')
    assert stock_mapping(man,base)
    assert stock_mapping(man,dict(base,CORE_UTILIZATION='25'))
    assert not stock_mapping({},base)
    for edit in [dict(ABC_AREA='0'),dict(ADDER_MAP_FILE=''),dict(ABC_CLOCK_PERIOD_IN_PS='5000'),
                 dict(R2G_FA_MODE='half'),dict(R2G_USE_BOOTH='1')]:
        assert not stock_mapping(man,{**base,**edit})


def test_unverified_stock_script_rejected(tmp_path):
    from engineer_executor import audit
    (tmp_path/'abc_area.script').write_text('map')
    (tmp_path/'1_2_yosys.log').write_text('R2G_STOCK_AREA bad')
    with pytest.raises(ValueError,match='Unverified'):
        audit('synth',dict(ABC_AREA='1',ABC_CLOCK_PERIOD_IN_PS='5'),tmp_path,tmp_path)
