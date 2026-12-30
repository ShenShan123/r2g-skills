import json
from pathlib import Path
import os

import pytest
from r2g_agent import harness_hold122 as h


def row(key, n, area, *, tns=-5., ws=-1., hold=0):
    return dict(key=key, confirmed=True, applied=False, placement="p", parent="b",
                status="passed", inserted=[n],
                metrics={"cts__timing__setup__tns":tns, "cts__timing__hold__tns":hold,
                         "cts__timing__setup__ws":ws, "cts__timing__hold__ws":hold,
                         "cts__design__instance__area":area})


def test_conditions():
    a,b=row(h.ctl.CAP,9,12),row(h.ctl.HOLD,4,11,tns=-10)
    assert h.evaluate(a,b)==(True,-5)
    a.update(status="capacity_failed")
    assert h.evaluate(a,b)==(True,None)
    b.update(status="capacity_failed")
    assert h.evaluate(a,b)==(False,None)


@pytest.mark.parametrize("a,b",[
    (row(h.ctl.CAP,9,12),row(h.ctl.HOLD,4,11,hold=-.07)),
    (row(h.ctl.CAP,8,12),row(h.ctl.HOLD,4,11)),
    (row(h.ctl.CAP,9,12),row(h.ctl.HOLD,4,12)),
    (row(h.ctl.CAP,9,12,tns=0,ws=1),row(h.ctl.HOLD,4,11)),
])
def test_counterexample(a,b):
    assert h.evaluate(a,b)[0] is False


@pytest.mark.parametrize("change",[dict(parent="o"),dict(placement="other"),dict(applied=True),
                                  dict(confirmed=1),dict(inserted=[True]),dict(status="late")])
def test_untrusted(change):
    a,b=row(h.ctl.CAP,9,12),row(h.ctl.HOLD,4,11)
    b.update(change)
    with pytest.raises(ValueError):
        h.evaluate(a,b)


@pytest.mark.skipif(not os.getenv("R2G_R122_ROOT"),reason="needs real development archive")
def test_sealed_development_log(monkeypatch):
    root=Path(os.environ["R2G_R122_ROOT"])
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]/"experiments/rsi70"))
    import bind122
    import bind124
    doc=bind122.history(root/"portable")
    expected=json.loads((root/"locked122/challenge122.json").read_bytes())
    assert json.loads(json.dumps(doc))==expected and not doc["allow_promotion"] and not doc["applied"]
    assert doc["delta_setup_tns"]["Q00143"] < -3900
    assert doc["probes_cpu_s"]==197.16046599999999
    for name,body in bind122.bind(doc).items():
        assert body==(root/"locked122"/name).read_text()
    assert bind124.bind()==(root/"locked124/finish124.py").read_text()
    with pytest.raises(ValueError):
        bind122.bind(dict(doc, challenge=None))
