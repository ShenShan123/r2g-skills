"""Replay donor coverage from temporary, synthetic evidence only."""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
from asap7_feedback_coverage import verify_coverage, sha, read


def write(path, data):
    path.write_text(json.dumps(data))
    return sha(path)


@pytest.fixture
def donor(tmp_path):
    root = tmp_path/'A'
    root.mkdir()
    actions = dict(setup=dict(op='setup',margin=0), slew=dict(op='slew',slew=10,cap=0))
    task = dict(group='ip',period_ps=1000,odb='source',sdc='constraints',
                odb_hash=write(tmp_path/'source', 'start'),sdc_hash=write(tmp_path/'constraints','sdc'))
    definition = dict(tasks=dict(A=task),actions=actions,orders=[['slew','setup'],['setup','slew']])
    (tmp_path/'sha256').write_text(write(tmp_path/'registration.json',definition))
    index = dict(name='A',group='ip',root_odb=task['odb_hash'],strict='UNKNOWN',transitions=[])

    def step(tag, parent=None, failed=False):
        out = root/tag
        out.mkdir()
        action = actions[tag.split('-')[-1]] if parent else None
        pins = {'constraints':task['sdc_hash'],str(out/'constraint.sdc'):write(out/'constraint.sdc','sdc')}
        source = 'source'
        if parent:
            source = str(root/parent/'trial.odb')
            path = root/parent/'result.json'
            pins[str(path)] = sha(path)
            pins[source] = sha(Path(source))
        else:
            pins[source] = task['odb_hash']
        pins_file = write(out/'inputs.json',dict(files=pins,binding='b',source_odb=source,sdc='constraints'))
        view = dict(setup_ps=-1,setup_count=1,setup_tns_ps=-1,hold_ps=0,hold_count=0,
                    hold_tns_ps=0,slew=0,cap=0,rounded_area_um2=100)
        result = dict(name='A',out=str(out),action=action,binding='b',period_ps=1000,
                      strict='UNKNOWN',parent_sha256=pins[source] if parent else None,
                      artifacts={'inputs.json':pins_file,'constraint.sdc':task['sdc_hash']})
        if failed:
            result.update(status='UNKNOWN',error='timeout')
        else:
            result.update(status='MEASURED',area_ok=True,placement_ok=True,
                          metrics=dict(SS=view,FF=dict(view,cap=1)),
                          odb=str(out/'trial.odb'),odb_sha256=write(out/'trial.odb',tag))
        receipt = write(out/'result.json',result)
        if parent:
            index['transitions'].append(dict(parent=parent,trial=tag,action=action,
                                             status=result['status'],receipt=receipt))
        else:
            index['base'] = receipt
    step('start')
    step('slew','start',failed=True)
    step('setup','start')
    step('setup-slew','setup')
    write(root/'index.json',index)
    return root,definition


def test_failed_branch_stops_one_order_but_cap_requires_other_branch(donor):
    root,definition = donor
    assert verify_coverage(root.parent,definition) == {'A':sha(root/'index.json')}


@pytest.mark.parametrize('mutation',['omit_failure','omit_success','duplicate','wrong_parent','wrong_status',
                                      'wrong_action','wrong_proof','order','unindexed','artifact'])
def test_incomplete_or_relabelled_branch_rejected(donor,mutation):
    root,definition = donor
    path = root/'index.json'
    index = read(path)
    rows = index['transitions']
    if mutation == 'omit_failure':
        rows.pop(0)
    elif mutation == 'omit_success':
        rows.pop()
    elif mutation == 'duplicate':
        rows.append(rows[0])
    elif mutation == 'wrong_parent':
        rows[-1]['parent'] = 'start'
    elif mutation == 'wrong_status':
        rows[0]['status'] = 'MEASURED'
    elif mutation == 'wrong_action':
        rows[-1]['action'] = rows[1]['action']
    elif mutation == 'wrong_proof':
        rows[0]['receipt'] = rows[-1]['receipt']
    elif mutation == 'order':
        definition['orders'].pop()
        (root.parent/'sha256').write_text(write(root.parent/'registration.json',definition))
    elif mutation == 'unindexed':
        (root/'slew-setup').mkdir()
    else:
        (root/'slew/constraint.sdc').write_text('changed')
    write(path,index)
    with pytest.raises(ValueError):
        verify_coverage(root.parent,definition)


def test_updated_parent_receipt_must_still_match_child_inputs(donor):
    root,definition = donor
    parent = root/'setup/result.json'
    index = read(root/'index.json')
    index['transitions'][1]['receipt'] = write(parent,dict(read(parent),extra='changed'))
    write(root/'index.json',index)
    with pytest.raises(ValueError,match='wrong donor parent'):
        verify_coverage(root.parent,definition)
