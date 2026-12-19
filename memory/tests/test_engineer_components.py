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
