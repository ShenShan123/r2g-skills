"""Offline SS evidence only. No EDA or model required."""
from pathlib import Path
import json
import sys

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from feedback_coupling import from_reports, inline, observe, sha


@pytest.fixture
def sample():
    metrics=dict(slew=1,cap=1,instances=9,setup_count=3,hold_count=0,
                 setup_ps=-5.,setup_tns_ps=-10.,hold_ps=10.,hold_tns_ps=0.)
    row=dict(status='MEASURED',placement_ok=True,binding='test',odb_sha256='layout',metrics={'SS':metrics})
    log=""" time 1ps
 capacitance 1fF
worst slack max -5
worst slack min 10
DRV view 1 1 3 0 9
tns max -10
tns min 0
max slew
Pin Limit Slew Slack
drv/Y 320 340 -20 (VIOLATED)

max capacitance
Pin Limit Cap Slack
in/A 10 20 -10 (VIOLATED)

FEEDBACK_DONE
"""
    checks=[]
    for i,slack in enumerate((-5,-3,-2)):
        end=f'cell{i}/D'
        pin='drv/Y' if i<2 else 'sink/A'
        checks.append(dict(type='check',path_type='max',path_group='core_clk',
            startpoint=pin,endpoint=end,slack=slack*1e-12,source_path=[
                dict(instance=pin.split('/')[0],pin=pin,net='net1',slew=(340 if i==0 else 260)*1e-12),
                dict(instance=f'cell{i}',pin=end,net='net2',slew=1e-12)]))
    bindings={'drv/Y':dict(net='net1',driver='drv'),'in/A':dict(net='net3',driver='cell0')}
    return row,log,dict(checks=checks),bindings


@pytest.mark.parametrize('change', ['valid','wrong_clock','not_port','unbound','wrong_edge'])
def test_output_endpoint_requires_bound_top_level_port(sample,change):
    row,log,data,bindings=sample
    r=data['checks'][0]
    r.update(type='output_delay',target_clock='core_clk',endpoint='data[0]')
    r['source_path'][-1].update(instance='',pin='data[0]')
    bindings['data[0]']=dict(net='net2',driver='drv')
    if change=='wrong_clock':r['target_clock']='other'
    if change=='not_port':r['source_path'][-1]['instance']='cell'
    if change=='unbound':del bindings['data[0]']
    if change=='wrong_edge':r['path_type']='min'
    assert from_reports(*sample)['status']==('MEASURED' if change=='valid' else 'UNKNOWN')


def test_distinguish_transition_pin_shared_net_driver_and_other_edge(sample):
    result=from_reports(*sample)
    assert result['status']=='MEASURED' and result['endpoints']==3
    assert result['checks']['SS.slew']==dict(pins=2,nets=3,drivers=2,edge=1,other_edge=1,indirect=1)
    assert result['checks']['SS.cap']==dict(pins=0,nets=0,drivers=1,edge=0,other_edge=0,indirect=1)
    assert 'cell0' not in json.dumps(result) and 'drv/Y' not in json.dumps(result)


def test_missing_bindings_do_not_prove_absence(sample):
    result=from_reports(*sample[:3])
    slew=result['checks']['SS.slew']
    cap=result['checks']['SS.cap']
    assert slew['pins']==2 and slew['nets']==3 and slew['drivers']=='UNKNOWN'
    assert cap['pins']==0 and cap['drivers']==cap['nets']==cap['indirect']=='UNKNOWN'


def test_rounded_edge_and_missing_capacitance_stay_unknown(sample):
    row,log,data,bindings=sample
    data['checks'][0]['source_path'][0]['slew']=320e-12
    log=log.replace('in/A','drv/Y')
    result=from_reports(row,log,data,bindings)
    assert result['checks']['SS.slew']['edge']=='UNKNOWN'
    assert result['checks']['SS.slew']['other_edge_min']==1
    assert result['checks']['SS.cap']['pins']==2 and result['checks']['SS.cap']['edge']=='UNKNOWN'
    for c in data['checks'][:2]:
        c['source_path'][0]['capacitance']=20e-15
    assert from_reports(row,log,data,bindings)['checks']['SS.cap']['edge']==2


@pytest.mark.parametrize('change',['time','cap','limit','table','count','slack','tns','duplicate','pin','map','marker'])
def test_bad_inputs_fail_closed(sample,change):
    row,log,data,bindings=sample
    paths=data['checks']
    if change=='time':log=log.replace('1ps','1ns')
    if change=='cap':log=log.replace('1fF','1pF')
    if change=='limit':log=log.replace('320','420')
    if change=='table':log=log.replace('max slew','max capacitance')
    if change=='count':row['metrics']['SS']['setup_count']=4
    if change=='slack':paths[0]['slack']=-.1
    if change=='tns':paths[2]['slack']=-1e-12
    if change=='duplicate':paths[2]=paths[1]
    if change=='pin':paths[2]['source_path'][-1]['pin']='unrelated'
    if change=='map':bindings['drv/Y']['net']='different'
    if change=='marker':log=log.removesuffix('FEEDBACK_DONE\n')
    result=from_reports(row,log,data,bindings)
    assert result['status']==result['checks']['SS.slew']['pins']=='UNKNOWN'


def test_no_setup_no_paths_needed(sample):
    row,log,_,_=sample
    row['metrics']['SS'].update(setup_count=0,setup_ps=1,setup_tns_ps=0)
    log=log.replace('1 1 3 0 9','1 1 0 0 9').replace('max -5','max 1').replace('max -10','max 0')
    assert from_reports(row,log,None)['status']=='NOT_APPLICABLE'


def test_observe_sealed_sidecars_and_layout(sample,tmp_path):
    row,log,paths,_=sample
    d=tmp_path
    (d/'trial.odb').write_bytes(b'layout')
    (d/'SS.log').write_text(log)
    (d/'SS.tcl').write_text(inline()+'\nputs FEEDBACK_DONE\n')
    (d/'inputs.json').write_text(json.dumps(dict(binding='test')))
    (d/'SS.receipt.json').write_text(json.dumps(dict(command=['openroad','SS.tcl'],rc=0,
        inputs_verified=True,script_sha256=sha(d/'SS.tcl'),log_sha256=sha(d/'SS.log'))))
    (d/'joint-paths.json').write_text(json.dumps(paths))
    (d/'joint-bindings.tsv').write_text('drv/Y\tnet1\tdrv\nin/A\tnet3\tcell0\nEND\n')
    row.update(out=str(d),odb=str(d/'trial.odb'),odb_sha256=sha(d/'trial.odb'),
               artifacts={p.name:sha(p) for p in d.iterdir() if p.suffix!='.odb'})
    (d/'result.json').write_text(json.dumps(row))
    assert observe(d,row)['status']=='MEASURED'
    for p in d.iterdir():
        original=p.read_bytes()
        p.write_bytes(original+b'!')
        assert observe(d,row)['status']=='UNKNOWN'
        p.write_bytes(original)
