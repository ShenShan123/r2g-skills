"""Public CLI and adversarial coverage of evidence-only proposals."""
import json
from hashlib import sha256
from pathlib import Path
import pytest
from r2g_agent import cli, harness_cycle50 as cycle, harness_admin50 as admin
from r2g_agent import harness_review50 as review, harness_runtime50 as runtime

def test_cli_catalog_matches_actual_staging_and_cannot_replace_a_file(tmp_path,monkeypatch,capsys):
    monkeypatch.setattr(cli, '_runtime',lambda:pytest.fail("must not start EDA"))
    src = tmp_path/'module.v'
    src.write_text('module test_top(input a, output b); assign b = a; endmodule\n')
    out = tmp_path/'pool.json'
    args=['rsi','catalog','--output',str(out),'--source','Demo-Group','test_top',str(src)]
    assert cli.main(args)==0
    assert json.loads(capsys.readouterr().out)['families']==1
    data=json.loads(out.read_bytes())
    assert data['demogroup']['hashes']==[sha256(src.read_bytes()).hexdigest()]
    assert str(src) not in out.read_text() and list(cycle.enrolled(data).values())==['demogroup']
    with pytest.raises(SystemExit):
        cli.main(args)
    assert data==json.loads(out.read_bytes())

def test_catalog_invalid_top_or_same_source_or_family(tmp_path):
    src = tmp_path/'top.v'
    src.write_text('module top(input clk, output y); assign y=clk; endmodule\n')
    for second in [('other','top',src),('f_o-o','top',src),('other','../top',src)]:
        with pytest.raises(ValueError):
            admin.catalog([('foo','top',src),second])
    with pytest.raises(ValueError):
        admin.catalog([])

def test_macro_is_a_separate_boundary(tmp_path):
    detail = dict(acquisition=dict(macro_count=2,masters={'mem':2},physical=[]))
    card = review.before(None,detail,lambda:dict(mem=dict(lef='mem.lef',lib='mem.lib')))
    assert not card['auto_apply'] and card['kind']=='macro'
    assert 'missing_macro_gds' in json.dumps(card)

def test_catalog_excludes_design_not_explicitly_enrolled(tmp_path,monkeypatch):
    monkeypatch.setenv('R2G_RSI_MODE','auto')
    monkeypatch.setenv('R2G_RSI_HOME',str(tmp_path))
    monkeypatch.setenv('R2G_RSI_BUDGET_S','0')
    with pytest.raises(ValueError):
        runtime.Runtime()
    monkeypatch.setenv('R2G_RSI_BUDGET_S','500')
    path = tmp_path/'empty.json'
    path.write_text('{}')
    monkeypatch.setenv('R2G_RSI_FAMILIES',str(path))
    with pytest.raises(ValueError):
        runtime.Runtime()
