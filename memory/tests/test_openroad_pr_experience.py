"""Upstream evidence never establishes authority or a local speedup."""
from hashlib import sha256
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import bound_signoff
import engineer_executor as ex
import engineer_options as opts

SLEW = 'R2G_ROUTE_SLEW_MARGIN'
CAP = 'R2G_ROUTE_CAP_MARGIN'
HEADER = 'OpenROAD 26Q2-1846-g49bd051a10 \n'
LIBS = ''.join('read_liberty /orfs/asap7/lib/NLDM/asap7sc7p5t_'+k+'_RVT_FF_nldm_211120.lib.gz\n'
               for k in ('AO','INVBUF','OA','SEQ','SIMPLE'))
LOG = HEADER + LIBS + 'estimate_parasitics -global_routing\nrepair_design -verbose\n'


def _offer(tmp_path, monkeypatch, *, route=LOG, finish=HEADER+LIBS, slew=2, cap=0,
           current='', origin='undefined', setting='', frozen=(), changed=False,
           manifest_corner='BC', loaded='BC', staged=True, current_cap=''):
    run=tmp_path/'backend/RUN_test'
    (run/'logs').mkdir(parents=True,exist_ok=True)
    (tmp_path/'reports').mkdir(exist_ok=True)
    (tmp_path/'constraints').mkdir(exist_ok=True)
    allowed={k:dict(type='enum',values=['10','20','40']) for k in (SLEW,CAP)}
    m=ex.configure(dict(ex.ASAP7_PROFILE,expected_clock_period_ns=5,allowlist=allowed,
        immutable=dict(knobs=list(frozen),files={}),initial_config={},routing_policy='explicit-hook-v1'))
    m['corner']=manifest_corner
    (tmp_path/'constraints/config.mk').write_text(setting)
    (run/'stage_log.jsonl').write_text('\n'.join(json.dumps(dict(stage=s,status=0))
        for s in ('cts','route','finish') if staged or s!='route'))
    val={SLEW:dict(origin=origin,value=current),CAP:dict(origin='undefined',value=current_cap),
        'CORNER':dict(origin='file',value=loaded),'CORNERS':dict(origin='undefined',value='')}
    data=json.dumps(dict(effective=val))
    (run/'effective-config.json').write_text(data)
    (run/'logs/5_1_grt.log').write_text(route)
    (run/'logs/6_report.log').write_text(finish)
    ppa=json.dumps(dict(summary=dict(timing=dict(max_slew_violations=slew,max_cap_violations=cap))))
    (tmp_path/'reports/ppa.json').write_text(ppa)
    obs=dict(status='MEASURED_SIGNOFF',run=run.name,failed_checks=['A8_drv_limits'])
    proof=dict(run=run.name,hashes={'ppa.json':sha256(ppa.encode()).hexdigest() if not changed else 'old',
          'effective-config.json':sha256(data.encode()).hexdigest()},config_sha256=sha256(setting.encode()).hexdigest())
    monkeypatch.setattr(bound_signoff,'read_transition',lambda *args:(obs,proof))
    v=dict(judged_run=run.name,envelope=dict(status='PASS'))
    return opts.asap7_timing_reference(tmp_path,m,v,{},tmp_path)


@pytest.mark.parametrize('slew,cap,keys',[(2,0,[SLEW]),(0,1,[CAP]),(3,4,[SLEW,CAP])])
def test_omitted_margin_needs_command_proof(tmp_path,monkeypatch,slew,cap,keys):
    note=_offer(tmp_path,monkeypatch,slew=slew,cap=cap)
    assert note and note['authority']=='optional_reference'
    assert note['options']==[dict(key=k,direction='increase',rerun_from='route') for k in keys]
    assert 'openroad-pr-8870' in note['source_ids'] and 'openroad-pr-9071' in note['source_ids']
    assert 'proposed_operation' not in note and 'https:' not in note['guidance']


@pytest.mark.parametrize('kwargs',[
    dict(route=''),dict(route=LOG+'repair_design -verbose\n'),dict(route=LOG.replace(' -global_routing',' -placement')),
    dict(finish=HEADER+LIBS.replace('_FF_', '_SS_')),dict(route=LOG.replace('_FF_', '_SS_')),
    dict(finish=''),dict(frozen=(SLEW,)),dict(changed=True),dict(loaded='WC'),dict(staged=False),
    dict(origin='file'),dict(setting='export '+SLEW+' = 10\n'),
    dict(route=LOG.replace('-verbose','-verbose -slew_margin 10')),dict(origin='undefined',current='10'),
    dict(route=LOG.replace('-verbose','-verbose -slew_margin')),
    dict(route=LOG.replace('-verbose','-verbose -not_a_flag 10')),
    dict(route=LOG.replace('49bd051a10','deadbeeeee')),dict(slew=0,cap=0),dict(slew=True),
])
def test_missing_wrong_or_stale_proof_never_assumes_zero(tmp_path,monkeypatch,kwargs):
    assert _offer(tmp_path,monkeypatch,**kwargs) is None


@pytest.mark.parametrize('value,arg,expect',[('10','10',True),('10','20',False),('10','10 -slew_margin 10',False),
    ('40','40',False),('10','nan',False),('10','10 -cap_margin 5',False)])
def test_explicit_margin_binds_config_and_effective_command(tmp_path,monkeypatch,value,arg,expect):
    note=_offer(tmp_path,monkeypatch,current=value,origin='file',setting='export '+SLEW+' = '+value+'\n',
                route=LOG.replace('-verbose','-verbose -slew_margin '+arg))
    assert bool(note)==expect


def test_reviewed_catalog_sources_and_authority():
    from openroad_pr_experience import review
    import re
    catalog=json.loads(opts.CATALOG.read_bytes())
    sources=catalog['sources']
    for item in [*catalog['skills'], *catalog['openroad_reviews'].values()]:
        assert set(item['source_ids']) <= sources.keys()
    for key,source in sources.items():
        if not key.startswith('openroad-pr-'):
            continue
        assert source['url']=='https://github.com/The-OpenROAD-Project/OpenROAD/pull/'+key.split('-')[-1]
        assert source['reviewed_state'] in ('open','merged')
        assert re.fullmatch('[0-9a-f]{40}',source['reviewed_ref'])
        if source['in_reviewed_build']:
            assert source['reviewed_state']=='merged'
    for name,row in catalog['openroad_reviews'].items():
        facts=dict.fromkeys(row['requires'],True)
        out=review(catalog,facts,catalog['openroad_reviewed_revision'])
        assert [note['id'] for note in out]==[name]
        assert row['kind'] in ('repair','diagnostic','performance')
        assert out[0]['kernel_scope']=='all_arms' and out[0]['evidence']=='upstream_reference'
        assert all(x['automatic_execution'] is False and 'proposed_operation' not in x for x in out)
        for key in facts:
            assert not review(catalog,dict(facts,**{key:'UNKNOWN'}),None)
        assert review(catalog,facts,None)[0]['build_status']=='unverified_build'


def test_performance_review_never_routes_on_external_reports_or_detail_route():
    from openroad_pr_experience import review
    catalog=json.loads(opts.CATALOG.read_bytes())
    revision=catalog['openroad_reviewed_revision']
    facts=dict(detailed_route=True,klayout=True,gdscheck=True,saved_odb=True,fresh_process=True,timed_check=True)
    assert not review(catalog,facts,revision)
    notes=review(catalog,dict(facts,standalone_check_drc=True,router_zero=True,
                              same_routed_input=True,standalone_nonzero=True),revision)
    by_id={note['id']:note for note in notes}
    assert by_id['standalone_tile_index']['build_status']=='unmerged_at_review'
    assert by_id['standalone_marker_disagreement']['build_status']=='requires_separate_build'
    assert '2.43' not in json.dumps(notes)
    assert review(catalog,{'global_route_repair_design':True,'buffer_insertion_measured':True},
                  revision)[0]['build_status']=='included_in_reviewed_build'


def test_tool_notes_do_not_grant_execution_or_imply_local_speedup():
    from openroad_pr_experience import review_evidence
    with pytest.raises(ValueError):
        review_evidence(dict(facts=dict(standalone_check_drc='true')))
    out=review_evidence(dict(facts=dict(routed_slew_violation=True,repair_corner_missing=None)))
    assert not out['references'] and not out['sources']
    out=review_evidence(dict(facts=dict(routed_slew_violation=True,repair_corner_missing=True)))
    assert [r['id'] for r in out['references']]==['different_timing_corner']
    assert set(out['sources'])=={'openroad-pr-2769','openroad-pr-8870','openroad-pr-9071'}
    assert not out['automatic_execution'] and not out['write_back'] and out['local_speedup'] is None


def test_no_inference_from_unsupported_flags_or_iteration_totals():
    from openroad_pr_experience import review_evidence
    revision=json.loads(opts.CATALOG.read_bytes())['openroad_reviewed_revision']
    facts=dict(timing_constraints_verified=True,failing_path_group_measured=True,
               repair_timing_path_group_supported=False,drt_stubborn_tiles=True,
               same_routed_input=True,standalone_check_drc=True,metal_spacing_marker=True,
               routing_report_disagrees=True)
    result=review_evidence(dict(facts=facts,openroad_revision=revision))
    assert set(result['sources'])=={'openroad-pr-11698'}
    assert result['references'][0]['build_status']=='requires_separate_build'
    assert not result['automatic_execution']
