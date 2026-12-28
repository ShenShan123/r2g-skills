"""Static reservation must reject aliases, evidence drift and duplicated IP."""
from pathlib import Path
import sys
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import asap7_risk_holdout as h


def test_maintenance_and_frozen_roots(tmp_path):
    for code in ('runtime','runs/new-check/code'):
        assert h.experiment_root(tmp_path/code/'memory/scripts/study.py')==tmp_path
    with pytest.raises(ValueError):
        h.experiment_root(tmp_path/'legacy/memory/scripts/study.py')


def sample(n):
    return dict(owner=f'github.com/team{n}',repository_url=f'https://github.com/team{n}/chip{n}',
                design_id=f'd_{n}',top_module=f'core{n}',structural_fingerprint=f'v1:{n}',
                source_units=[dict(language='verilog',path='rtl/unit.v',sha256=str(n))],
                split='heldout',clock='clk',frontend_route='verilog-native',binding='PINNED_GIT_TREE')


@pytest.mark.parametrize('field,value',[
    ('owner','github.com/TE-am_1'),('repository_url','https://github.com/elsewhere/CHIP_1.git'),
    ('design_id','d_1'),('top_module','CORE_1'),('structural_fingerprint','v1:1'),
    ('source_units',[dict(sha256='1')])])
def test_seen_identity_alias(field,value):
    assert not (h.identity(sample(1)) & h.identity(sample(2)))
    assert h.identity(sample(1)) & h.identity(dict(sample(2),**{field:value}))


def test_static_eligibility():
    row=sample(1)
    assert h.eligible(row)
    assert not h.eligible(dict(row,split='dev'))
    assert not h.eligible(dict(row,clock=None))
    assert not h.eligible(dict(row,binding='unknown'))
    assert not h.eligible(dict(row,source_units=[dict(language='verilog',path='../other.v')]))


def test_tamper(tmp_path):
    src=tmp_path/'a.v'
    s=b'module block; // module fake\nendmodule'
    src.write_bytes(s)
    assert h.modules(h.source(src,h.digest(s)))=={('top','block')}
    src.write_bytes(s+b'\n')
    with pytest.raises(ValueError):
        h.source(src,h.digest(s))


def test_order_and_size_only(monkeypatch):
    rows={str(i):sample(i) for i in range(32)}
    monkeypatch.setattr(h,'make_candidate',lambda root,r:dict(band=0,modules=[r['top_module']]))
    selected,log=h.reserve(None,rows,{('top','core1')})
    assert len(selected)==h.PER_BAND*len(h.BANDS) and log['1']=='history'
    assert list(log.values()).count('reserved_fill')==h.PER_BAND*(len(h.BANDS)-1)
    for r in rows.values():
        r.update(status='fail',wns=-999)
    assert h.reserve(None,dict(reversed(rows.items())),{('top','core1')})==(selected,log)
    monkeypatch.setattr(h,'make_candidate',lambda root,r:dict(band=0,modules=['same']))
    assert len(h.reserve(None,rows,set())[0])==1
    assert not h.reserve(None,rows,{('top','same')})[0]
