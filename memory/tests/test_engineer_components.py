import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from engineer_trials import remaining_edits, confirmed_values
from engineer_component_dev import cells, ABC, MAP


def test_partial_and_conflicting_edits():
    required={'A':'1','B':'2'}
    assert remaining_edits(required,{'A':'1'},{'A':'1'}.get)=={'B':'2'}
    assert remaining_edits(required,{}, {'B':'2'}.get)=={'A':'1'}
    assert remaining_edits(required,{},required.get)=={}
    assert remaining_edits(required,{'A':'1'},{}.get)=={}
    assert remaining_edits(required,{'A':'1'},{'A':'0'}.get)=={}
    assert remaining_edits(required,{'A':'0'},{'A':'1'}.get)=={}


def test_read_bound_values(tmp_path):
    file=tmp_path/'backend/test/effective-config.json'
    file.parent.mkdir(parents=True)
    file.write_text(json.dumps(dict(status='PASS',errors=[],effective={'A':{'origin':'file','value':'1'}})))
    proof=dict(run='test',config_sha256=hashlib.sha256(b'cfg').hexdigest(),
               hashes={file.name:hashlib.sha256(file.read_bytes()).hexdigest()})
    assert confirmed_values(tmp_path,proof,b'cfg')=={'A':'1'}
    assert confirmed_values(tmp_path,proof,b'other')=={}
    file.write_text('{}')
    assert confirmed_values(tmp_path,proof,b'cfg')=={}


def test_component_matrix():
    m={'allowlist':{ABC:{'values':['4000','4500','5000']}}}
    for now,nxt,extra in [('5000','4500','early'),('4500','4000','map_speed')]:
        cases=cells(m,now,extra)
        assert len(cases)==6 and cases['base']=={}
        assert cases['target']=={ABC:nxt}
        assert cases['map']=={MAP:''}
        assert cases['map_target']==cases['target']|cases['map']
        assert cases['speed']=={'ABC_AREA':'0'}


def test_interaction_and_technical_gap():
    from engineer_component_review import interaction, effect
    assert effect({'status':'ACCOUNTING_FAILURE'}, {}) is None
    rows = {k:dict(setup_wns=n,setup_tns=n,stdcell=n)
            for k,n in [('map',0.2),('target',0.1),('map_target',0.25)]}
    assert interaction(rows)['setup_wns']==-0.05
    rows['target']=None
    assert interaction(rows) is None


def test_combo_preserves_bound_requirements_and_declines_stale_confirmation(tmp_path,monkeypatch):
    from types import SimpleNamespace
    import engineering_pack as pack
    from engineer_executor import VERSION
    config=tmp_path/'constraints/config.mk'
    config.parent.mkdir()
    config.write_text('export TNS_END_PERCENT = 100\n')
    run=tmp_path/'backend/r'
    (run/'logs').mkdir(parents=True)
    cts=run/'logs/4_1_cts.log'
    cts.write_text('repair_timing -repair_tns 100\n')
    ef=run/'effective-config.json'
    values={'TNS_END_PERCENT':dict(origin='file',value='100'),
            'ENABLE_PLACE_REPAIR_TIMING':dict(origin='file',value='0'),
            'GPL_TIMING_DRIVEN':dict(origin='file',value='1')}
    ef.write_text(json.dumps(dict(status='PASS',errors=[],effective=values)))
    proof=dict(run='r',config_sha256=hashlib.sha256(config.read_bytes()).hexdigest(),
               hashes={str(p.relative_to(run)):hashlib.sha256(p.read_bytes()).hexdigest() for p in [cts,ef]})
    ctx=dict(proof=proof,setup=True,path={'family':'path'},facts=dict(dp_wns_ns=-2,early_timing_to_cts=False))
    manifest=dict(engineer_executor=VERSION,platform='sky130hd',allowlist=dict(TNS_END_PERCENT={},ENABLE_PLACE_REPAIR_TIMING={},GPL_TIMING_DRIVEN={}))
    m=SimpleNamespace(manifest=manifest,last=dict(judged_run='r',envelope=dict(status='PASS')),
                      base=SimpleNamespace(project=tmp_path,repair_context=ctx))
    monkeypatch.setattr(pack,'check_config',lambda *a,**kw:dict(ok=True))
    item=dict(pack.PACK['actions']['focus_place_endpoints'])
    item['set']={**item['set'],'GPL_TIMING_DRIVEN':'1'}
    monkeypatch.setitem(pack.PACK['actions'],'focus_place_endpoints',item)
    option,=pack.bound_trials(m,[])
    assert option['_binding']['required_settings']==item['set']
    assert pack.args(option)['set']=={'TNS_END_PERCENT':'5','ENABLE_PLACE_REPAIR_TIMING':'1'}
    ef.write_text('{}')
    assert not list(pack.bound_trials(m,[]))


def test_mapping_screen():
    from mapping_screen import variants
    from engineer_executor import violations
    edits=variants()
    assert len(edits)==len(set(map(lambda e:json.dumps(e,sort_keys=True),edits.values())))==8
    assert edits['base']=={} and all(not list(violations(e)) for e in edits.values())
    assert not any(ABC in edit for edit in edits.values())


def test_swap_warning_overrides_reported_count(tmp_path):
    import pytest
    from engineer_executor import audit
    p=tmp_path/'2_1_floorplan.log'
    p.write_text('[INFO RSZ-0160] 5 swaps\n[WARNING ODB-0454] rejected')
    with pytest.raises(ValueError,match='swap rejected'):
        audit('floorplan',{'SWAP_ARITH_OPERATORS':'1'},tmp_path,tmp_path)


def test_booth_substudy_fixes_booth():
    from mapping_screen import booth_variants
    from engineer_executor import violations
    edits=booth_variants()
    assert len(edits)==6
    assert all(e['R2G_USE_BOOTH']=='1' and not list(violations(e)) for e in edits.values())


def test_floorplan_only_cannot_hide_errors(tmp_path):
    import pytest
    from mapping_screen import check_stages
    root=tmp_path/'RUN_example'
    (root/'results').mkdir(parents=True)
    (root/'r2g_action.json').write_text('{"action_id":"job"}')
    record=[]
    for stage,artifact in [('synth','1_synth.odb'),('floorplan','2_floorplan.odb')]:
        (root/'results'/artifact).write_bytes(stage.encode())
        record.append(json.dumps(dict(stage=stage,status=0,artifact=artifact,flow_variant='job',
            run_tag=root.name,sha256=hashlib.sha256(stage.encode()).hexdigest())))
    for filename in ('stage_log.jsonl','stage_artifact_manifest.jsonl'):
        (root/filename).write_text('\n'.join(record))
    log=root/'flow.log'
    line='ERROR: flow succeeded but expected ORFS GDS was absent or did not reach '+str(root/'final')+' (workspace=job)'
    log.write_text(line)
    check_stages(root,'job',1)
    with pytest.raises(ValueError):check_stages(root,'job',75)
    log.write_text('ERROR: floorplan failed\n'+line)
    with pytest.raises(ValueError):check_stages(root,'job',1)
    log.write_text(line)
    (root/'results/2_floorplan.odb').write_bytes(b'wrong')
    with pytest.raises(ValueError):check_stages(root,'job',1)


def test_booth_validation_is_factorial():
    from mapping_screen import booth_validation
    from engineer_executor import violations
    v=booth_validation()
    assert v=={'base':{},'map_off':{'ADDER_MAP_FILE':''},'booth':{'R2G_USE_BOOTH':'1'},
               'booth_remap':{'R2G_USE_BOOTH':'1','ADDER_MAP_FILE':''}}
    assert not any(list(violations(edit)) for edit in v.values())


def test_booth_recovery_needs_bound_operands_and_area(tmp_path):
    import engineering_pack as pack
    from engineer_trials import booth_shapes, CANONICAL
    raw=r"""  cell $mul $unit
    parameter \A_WIDTH 4
    parameter \B_WIDTH 5
    parameter \Y_WIDTH 8
    connect \A \left
    connect \B \right
  end"""
    assert booth_shapes(raw)==[[4,5,8]]
    for bad in (raw.replace('WIDTH 4','WIDTH 3'),raw.replace('WIDTH 8','WIDTH 7'),
                raw.replace(r'\left',"4'0010"),raw.replace(r'\A_WIDTH',r'\B_WIDTH'),
                raw.replace(r'\B ',r'\C ')):
        assert not booth_shapes(bad)
    src=tmp_path/CANONICAL
    src.parent.mkdir()
    src.write_text(raw)
    proof={'hashes':{CANONICAL:hashlib.sha256(src.read_bytes()).hexdigest()}}
    facts={'booth_shapes_preopt':booth_shapes(raw),'fa_pre_mapped':True,'fa_sum_arcs':3}
    conf={MAP:'platform'}
    def eligible(f=facts,c=conf,excess=12):
        return pack.booth_parent(f,dict(stdcell_excess=excess),c.get,tmp_path,proof)
    assert eligible()
    assert not eligible(excess=0)
    assert not eligible(dict(facts,fa_pre_mapped=False))
    assert not eligible(c=dict(conf,R2G_USE_BOOTH='1'))
    assert not eligible(c=dict(conf,SWAP_ARITH_OPERATORS='1'))
    src.write_text(raw+'\n')
    assert not eligible()


def test_joint_booth_has_no_timing_credit_without_parent():
    from trial_selection import factors
    from engineering_pack import PACK, forecast
    spec=PACK['actions']['remap_booth']
    o=dict(id='remap_booth',pack=PACK['version'],proposed_operation={'arguments':{'set':spec['set']}},
           _binding=dict(operand_source='digest',tradeoff=dict(wns_gain=1,stdcell_excess=12)))
    ctx=dict(facts=dict(booth_shapes_preopt=[[4,5,8]],logic_ns=5,fa_sum_ns=2),deficit_ns=2)
    assert factors(o,ctx)['score']==.5
    assert forecast(o,{})['joint_outcome']=='UNKNOWN'
    for k in ('wns_gain','stdcell_excess'):
        trade={**o['_binding']['tradeoff'],k:0}
        assert factors(dict(o,_binding=dict(operand_source='digest',tradeoff=trade)),ctx)['score']==0
    ctx['facts'].pop('booth_shapes_preopt')
    assert factors(o,ctx)['score']==0
