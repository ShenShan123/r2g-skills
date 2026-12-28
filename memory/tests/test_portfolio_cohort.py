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


def test_bound_start_is_arm_independent_but_not_area_or_effective_input_blind(tmp_path):
    def case(arm,util='80',sdc=b'clock',area=10):
        p=tmp_path/arm
        (p/'constraints').mkdir(parents=True)
        path=p/'constraints/constraint.sdc'
        path.write_bytes(sdc)
        cfg=p/'constraints/config.mk'
        cfg.write_text(f'export SDC_FILE = {path}\n')
        run=p/'backend'/('RUN_'+arm)
        run.mkdir(parents=True)
        eff=run/'effective-config.json'
        manifest={'source_project':str(p),'initial_config_sha256':cohort.digest(cfg),
                  'initial_config':{'SDC_FILE':str(path)},
                  'immutable':{'files':{'constraints/constraint.sdc':'sha256:'+cohort.digest(path)}}}
        cohort.save(p/'manifest.json',manifest)
        cohort.save(eff,dict(status='PASS',errors=[],run_dir=str(run),
                    manifest_sha256=cohort.digest(p/'manifest.json'),project_config_sha256=cohort.digest(cfg),
                    effective={'CORE_UTILIZATION':{'value':util},'SDC_FILE':{'value':str(path)}}))
        proof={'proof':dict(run_dir=str(run)),'effective_config_sha256':cohort.digest(eff)}
        row=dict(initial_proof=proof,fresh_area=dict(core=area,die=12,stdcell=8))
        return cohort.start_identity(p,manifest,row)
    first=case('NB')
    assert first==case('TEHM')
    assert first!=case('other_area',area=11)
    assert first!=case('other_util',util='70')
    assert first!=case('other_sdc',sdc=b'other')
    with pytest.raises(ValueError):
        case('missing_area',area=None)


def test_no_eligible_pair_is_not_zero_gain_and_zero_loss(tmp_path,monkeypatch):
    monkeypatch.setattr(cohort,'ROOT',tmp_path)
    for d in ('controls','receipts'):(tmp_path/d).mkdir()
    i=cohort.AREA_PAIR_IDS[0]
    cohort.save(tmp_path/'controls'/(i+'.json'),{'controls':{}})
    jobs=[]
    for arm,area in [('NB',10),('TEHM',11)]:
        name=i+'--'+arm
        jobs.append(dict(id=i,label=arm,name=name))
        cohort.save(tmp_path/'receipts'/(name+'.json'),dict(ended=True,status='NOT_ACCEPTED',pair_ready=True,
            starting_signature={'error':'DPL-0036'},fresh_area=dict(core=area,die=12,stdcell=8)))
    cohort.report(dict(jobs=jobs,cohort=cohort.AREA_PAIR,initial_core_utilization_pct=80),{},[],'ENDED')
    r=cohort.read(tmp_path/'comparison.json')
    assert r['matched_n']==0 and r['paired_gains'] is None and r['paired_regressions'] is None


def test_historical_cohort_separates_measured_residual_and_technical_stop(tmp_path,monkeypatch):
    monkeypatch.setattr(cohort,'ROOT',tmp_path)
    for d in ('controls','receipts'):(tmp_path/d).mkdir()
    jobs=[]
    for i,(status,value) in enumerate([('NOT_ACCEPTED',None),('TECHNICAL_STOP',.4),('ACCEPTED',0)]):
        key=str(i)
        jobs.append(dict(id=key,label='TEHM',name=key))
        cohort.save(tmp_path/'controls'/(key+'.json'),{'controls':{'NB':{'residual':.2},'TM0':{'residual':.1}}})
        cohort.save(tmp_path/'receipts'/(key+'.json'),dict(ended=True,status=status,pair_ready=True,
                    repair_residual={'status':'MEASURED','fraction':value}))
    cohort.report(dict(jobs=jobs,cohort=cohort.VERSION),{},[],'ENDED')
    r=cohort.read(tmp_path/'comparison.json')
    assert r['measured']==2 and r['residual_measured']==1 and r['mean_residual']==0
    assert r['arm_totals']['TEHM']['technical_stops']==1 and r['rows'][1]['residual'] is None


def test_scope_rejects_cross_dispatch_and_wrong_labels():
    jobs=[dict(id=i,name=i+'--'+a,label=a) for i in cohort.AREA_PAIR_IDS for a in ('NB','TEHM')]
    cohort.cohort_scope(dict(cohort=cohort.AREA_PAIR,jobs=jobs))
    for scope,changed in [(cohort.VERSION,jobs),(cohort.AREA_PAIR,jobs[:-1]),
                          (cohort.AREA_PAIR,[*jobs[:-1],jobs[0]]),
                          (cohort.VERSION,[dict(id=f'C{i:05d}',label='NB',name=f'C{i:05d}--NB') for i in range(35)])]:
        with pytest.raises(ValueError):
            cohort.cohort_scope(dict(cohort=scope,jobs=changed))


def test_new_pair_requires_both_execution_identities():
    area=dict(core=10,die=11,stdcell=9)
    a=dict(starting_signature={'error':'GRT-0116'},fresh_area=area,
           starting_inputs=dict(fresh_area=area,inputs_sha256='a'*64))
    policy={'pairing_policy':'effective-inputs-and-floorplan-v1'}
    assert cohort._same_start(policy,a,dict(a))
    for wrong in [None,{},dict(a['starting_inputs'],inputs_sha256='b'*64)]:
        assert not cohort._same_start(policy,a,dict(a,starting_inputs=wrong))
    assert not cohort._same_start(policy,a,dict(a,starting_signature=None))
    assert not cohort._same_start(policy,a,dict(a,fresh_area=None))
    missing=dict(a,starting_inputs=None)
    assert not cohort._same_start(policy,missing,missing)


def test_tool_pins_must_belong_to_selected_flow_and_openroad(tmp_path):
    tools=tmp_path/'tools'
    pins={str(tools/name):'a'*64 for name in cohort.TOOL_INPUTS}
    assert cohort.tool_pins(pins,tools)==pins
    with pytest.raises(ValueError,match='tool'):
        cohort.tool_pins(pins,tmp_path/'other')
    pins.pop(next(iter(pins)))
    with pytest.raises(ValueError,match='tool'):
        cohort.tool_pins(pins,tools)


def test_copied_or_altered_receipt_cannot_create_a_gain(tmp_path,monkeypatch):
    monkeypatch.setattr(cohort,'ROOT',tmp_path)
    for d in ('receipts','ledgers','controls'):
        (tmp_path/d).mkdir()
    i=cohort.AREA_PAIR_IDS[0]
    cohort.save(tmp_path/'controls'/(i+'.json'),{'controls':{}})
    jobs=[dict(id=i,label=arm,name=i+'--'+arm) for arm in ('NB','TEHM')]
    reg=dict(jobs=jobs,cohort=cohort.AREA_PAIR,receipt_policy=cohort.RECEIPTS)
    for j in jobs:
        name=j['name']
        ledger=tmp_path/'ledgers'/(name+'.jsonl')
        ledger.write_text('{"type":"event"}\n')
        row=dict(j,project=str(tmp_path/'episodes'/name),ledger=str(ledger),
                 ledger_sha256=cohort.digest(ledger),accounting={'passed':True},
                 costs=dict(known_tokens=0,unknown_requests=0,requests=0,tool_calls=0,flows=0),
                 ended=True,pair_ready=True,status='NOT_ACCEPTED')
        cohort.save(tmp_path/'receipts'/(name+'.json'),row)
    receipt=tmp_path/'receipts'/(jobs[-1]['name']+'.json')
    for edits in ({},{'label':'NB'},{'ledger_sha256':'0'*64},{'costs':dict(row['costs'],tool_calls=999)},
                  {'costs':dict(row['costs'],known_tokens=999)},{'accounting':{'passed':False}}):
        cohort.save(receipt,{**row,'status':'ACCEPTED',**edits})
        cohort.report(reg,{},[],'ended')
        result=cohort.read(tmp_path/'comparison.json')
        assert result['paired_gains']==(None if edits else 1)
        if edits:
            assert result['rows'][1]['status']=='TECHNICAL_RECEIPT_ERROR'
            assert result['arm_totals']['TEHM']['technical_stops']==1
            assert result['rows'][1]['known_tokens']!=999
    # Both arms claiming the same wrong digest must also fail comparison.
    expected='a'*64
    for a,b,n in [(expected,expected,1),(expected,None,0),('b'*64,'b'*64,0)]:
        for j,h in zip(jobs,(a,b)):
            name=j['name']
            ledger=tmp_path/'ledgers'/(name+'.jsonl')
            case=dict(row,**j,project=str(tmp_path/'episodes'/name),ledger=str(ledger),
                      ledger_sha256=cohort.digest(ledger),toolchain_before=h,toolchain_after=h)
            cohort.save(tmp_path/'receipts'/(name+'.json'),case)
        cohort.report(dict(reg,shared_toolchain_sha256=expected),{},[],'ended')
        result=cohort.read(tmp_path/'comparison.json')
        assert result['matched_n']==result['shared_tool_pairs']==n
        assert result['arm_totals']['TEHM']['ended']==1
        assert result['toolchain_unverified']==([] if n else [i])
        assert result['tehm_minus_r2g']['flows']==(0 if n else None)


def test_tool_counts_use_strict_log_only_for_unmetered_calls(tmp_path):
    log=tmp_path/'eval_arm.log'
    log.write_text('[strict-signoff] drc\n[strict-signoff] lvs\n')
    events=[dict(type='checker_run',source='strict_signoff'),dict(type='checker_run',source='other'),
            dict(type='tool_call')]
    counts=cohort.tool_counts(events,log)
    assert counts['tool_calls']==4 and counts['legacy_strict_checker_calls_reconstructed']==1


def test_rollback_alone_and_unverified_results_are_not_observed_regressions():
    def attempt(n,*reasons):
        return dict(sequence=n,flow_launched=True,rolled_back=True,
                    comparison=dict(regressions=list(reasons),unknowns=[]))
    events=[dict(type='repair_candidate',**attempt(1)),
            dict(type='engineering_local_candidate',execution=attempt(2,'area','wns')),
            dict(type='memory_candidate',execution=dict(attempt(3),status='UNVERIFIED')),
            dict(type='repair_candidate',flow_launched=False)]
    report=cohort.attempt_evidence(events,{})
    assert report['harmful_observed']==report['harm_unknown']==1
    assert report['rolled_back']==report['launched']==3
    assert cohort.attempt_evidence([], {})['harmful_observed'] is None
    assert cohort.attempt_evidence(events[2:],{})['harmful_observed'] is None
    assert cohort.attempt_evidence(events+[events[0]],{}) is None


def test_native_regression_survives_unmeasured_downstream_checks():
    event=dict(type='repair_candidate',sequence=2,flow_launched=True,status='FAILED_NATIVE',
               comparison=dict(unknowns=['drc:unmeasured_post'],regressions=['orfs_regression:complete->fail']))
    result=cohort.attempt_evidence([event],{})
    assert result['harmful_observed']==result['incomplete_comparisons']==1
    assert result['harm_unknown']==0


def test_isolation_recheck_requires_bound_prior_and_both_arms():
    design=cohort.AREA_PAIR_IDS[0]
    jobs=[dict(id=design,label=label,name=design+'--'+label) for label in ('NB','TEHM')]
    reg=dict(jobs=jobs,cohort=cohort.AREA_PAIR,initial_core_utilization_pct=80)
    with pytest.raises(ValueError):
        cohort.cohort_scope(reg)
    receipt=dict(design=design,reason='shared_design_config',source_registration_sha256='f'*64)
    reg['isolation_recheck']=receipt
    cohort.cohort_scope(reg)
    assert cohort.paired_ids(reg)==(design,)
    for bad in [dict(reg,jobs=jobs[:1]),dict(reg,jobs=jobs*2),dict(reg,initial_core_utilization_pct=70),
                dict(reg,isolation_recheck=dict(receipt,design='unknown')),
                dict(reg,isolation_recheck=dict(receipt,design=cohort.AREA_PAIR_IDS[-1])),
                dict(reg,isolation_recheck=dict(receipt,source_registration_sha256='')),
                dict(reg,isolation_recheck=dict(receipt,reason='selective_rerun'))]:
        with pytest.raises(ValueError):
            cohort.cohort_scope(bad)
