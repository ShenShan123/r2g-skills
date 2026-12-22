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
