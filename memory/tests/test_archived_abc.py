"""Signature and command validation must bind the original ORFS workspace."""
import hashlib
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
from engineer_executor import audit, ABC

STOCK = b'strash\ndch\nmap -B 0.9\ntopo\nstime -c\nbuffer -c\nupsize -c\ndnsize -c\n'
CFG = {'ABC_AREA':'1', ABC:'5', 'DESIGN_NAME':'unit', 'PLATFORM':'tech'}


def fixture(tmp_path):
    project = tmp_path/'case'
    run = project/'backend'/'RUN_x'
    (run/'logs').mkdir(parents=True)
    (run/'objects').mkdir()
    (run/'objects/abc_area.script').write_bytes(STOCK)
    work = project/'.orfs-work'
    work.symlink_to(tmp_path/'slot')
    (run/'results').mkdir()
    (run/'results/1_synth.odb').write_bytes(b'netlist')
    art = dict(stage='synth', status=0, run_tag='RUN_x', platform='tech', design='unit',
               flow_variant='case', artifact='1_synth.odb', sha256=hashlib.sha256(b'netlist').hexdigest(),
               artifact_path=str(tmp_path/'slot/results/tech/unit/case/1_synth.odb'))
    (run/'stage_artifact_manifest.jsonl').write_text(json.dumps(art)+'\n')
    cmd = work/'objects/tech/unit/case/abc_area.script'
    (run/'logs/1_2_yosys.log').write_text(
        'R2G_STOCK_AREA '+hashlib.sha256(STOCK).hexdigest()+f'\nabc -script {cmd} -D 5\n')
    return run


def test_verify_uses_original_invocation_and_frozen_contents(tmp_path):
    run=fixture(tmp_path)
    assert audit('synth', CFG,run/'logs',run/'objects')['stock_driver_arg']==5


@pytest.mark.parametrize('field',['script','path','wrong_run','duplicate','design','odb','artifact_path','variant'])
def test_ambiguous_or_unbound_history_is_refused(tmp_path,field):
    run=fixture(tmp_path)
    path=run/'stage_artifact_manifest.jsonl'
    art=json.loads(path.read_text())
    if field=='script':
        (run/'objects/abc_area.script').write_bytes(STOCK+b'\n')
    elif field=='path':
        log=run/'logs/1_2_yosys.log'
        log.write_text(log.read_text().replace('objects/tech/unit','objects/tech/other'))
    elif field=='wrong_run':art['run_tag']='RUN_y'
    elif field=='design':art['design']='other'
    elif field=='odb':(run/'results/1_synth.odb').write_bytes(b'tampered')
    elif field=='artifact_path':art['artifact_path']=str(tmp_path/'other/results/tech/unit/case/1_synth.odb')
    elif field=='variant':art['flow_variant']='other'
    path.write_text((json.dumps(art)+'\n')*(2 if field=='duplicate' else 1))
    with pytest.raises(ValueError):
        audit('synth',CFG,run/'logs',run/'objects')
