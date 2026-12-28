"""Missing deck coverage must survive even a wholly green synthetic signoff bundle."""
import importlib.util
import json
from pathlib import Path

SKILLS = Path(__file__).resolve().parents[2]

def imported(name, path):
    spec=importlib.util.spec_from_file_location(name, SKILLS / path)
    mod=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_deck_scope_survives_override_and_clean_reports(tmp_path,monkeypatch):
    monkeypatch.setenv('R2G_ALLOW_UNSUPPORTED_PLATFORM','1')
    acc=imported('scope_acceptance','signoff-loop/scripts/reports/acceptance_check.py')
    (tmp_path/'manifest.json').write_text(json.dumps(dict(platform='asap7',sta_time_unit='1ps')))
    rep=tmp_path/'reports'
    rep.mkdir()
    for name in ('lvs','drc'):
        (rep/(name+'.json')).write_text('{"status":"clean", "total_violations":0}')
    (rep/'signoff_gate.json').write_text('{"checks":{"antenna":{"status":"clean"}}}')
    out=acc.evaluate(tmp_path,5)
    assert not out['accepted']
    for key in ('A2_drc_full_deck','A3_lvs','A5_antenna'):
        assert key in out['unknown'] and key not in out['failed']
        assert out['checks'][key]['detail']['reason']
    assert out['checks']['A2_drc_full_deck']['detail']['violations']==0
    assert out['platform_scope']['strict_ready'] is False


def test_unsupported_platform_cannot_be_graph_pass(tmp_path,monkeypatch):
    gate=imported('scope_graph','def-graph/scripts/flow/signoff_gate.py')
    run=tmp_path/'backend/RUN_1'
    run.mkdir(parents=True)
    (run/'run-meta.json').write_text('{"platform":"asap7"}')
    for name,status in dict(drc='clean',lvs='clean',route='clean',timing='met',orfs='complete',
                           binding='bound',report_binding='bound',artifact_digest='bound',
                           task_provenance='complete',antenna='clean').items():
        monkeypatch.setattr(gate,'_check_'+name,lambda *a,value=status:{'status':value})
    assert gate.evaluate(str(tmp_path),str(run))['status']!='pass'
    (run/'run-meta.json').write_text('{"platform":"sky130hd"}')
    assert gate.evaluate(str(tmp_path),str(run))['status']=='pass'
