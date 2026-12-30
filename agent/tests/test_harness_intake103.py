"""The R103 intake model observes the first trial and can only advise."""
from copy import deepcopy

import pytest

from r2g_agent import harness_intake103 as h
from r2g_agent.rsi_evidence import digest


def history(n=32, hits=4):
    rows = [dict(proof=f"{i:064x}", first_cells=250 if i<hits else 8000, outside=i<hits,
                 net_changed=False, after_delta=dict(cells=0, area=5)) for i in range(n)]
    rows.append(dict(proof="f"*64, first_cells=10, outside=None))
    return dict(schema="r101-development-calibration-v1", rows=rows,
                total=dict(total=len(rows), paired=n))


def trial(cells, wns=-75.):
    return dict(status="ok", key=h.KEY, net="a"*64, period=125., after=dict(cells=cells, wns=wns))


@pytest.mark.parametrize("n,hits,enabled", [(31,4,False),(32,3,False),(32,4,True),(64,9,True)])
def test_support_counts_only_observed_pairs(n,hits,enabled):
    data = history(n,hits)
    before = deepcopy(data)
    assert h.fit(data) == dict(version="asap7-size-103", prefix=digest(before), support=n,
                               hits=hits, enabled=enabled)
    assert data == before


@pytest.mark.parametrize("patch", [dict(net_changed=True), dict(after_delta=dict(cells=1)),
                                    dict(outside=False)])
def test_even_one_unsafe_observation_disables_warning(patch):
    data = history(40,8)
    data["rows"][0].update(patch)
    model = h.fit(data)
    assert model["hits"] >= 4 and not model["enabled"]
    assert h.advise(model, trial(1), scale=.7) == "keep"


@pytest.mark.parametrize("patch", [dict(proof="f"*64), dict(proof="x"), dict(first_cells=True),
                                    dict(net_changed=0),dict(outside=1),dict(after_delta=dict(cells=0.))])
def test_malformed_comparisons_cannot_train(patch):
    data = history()
    data["rows"][0].update(patch)
    with pytest.raises(ValueError):
        h.fit(data)


@pytest.mark.parametrize("key", ["total","paired"])
def test_incomplete_history(key):
    data = history()
    data["total"][key] -= 1
    with pytest.raises(ValueError):
        h.fit(data)


@pytest.mark.parametrize("size,notice", [(499,"audit_extreme"),(500,"keep"),(999,"keep"),
                                          (1000,"keep"),(50001,"keep"),(100000,"keep"),
                                          (100001,"audit_extreme")])
def test_first_only_boundaries(size, notice):
    model, a = h.fit(history()), trial(size)
    before = deepcopy(a)
    assert h.advise(model,a,scale=.9) == notice
    assert a == before


@pytest.mark.parametrize("period,notice", [(99.99,"clock_scope"),(100.,"audit_extreme"),
                                            (3000.,"audit_extreme"),(3000.01,"clock_scope")])
def test_existing_clock_screen_precedes_warning(period, notice):
    assert h.advise(h.fit(history()),trial(1,125.-period/.7),scale=.7) == notice


@pytest.mark.parametrize("args", [dict(platform="nangate45"), dict(limits=(1000,20000))])
def test_other_population_is_out_of_scope(args):
    assert h.advise(h.fit(history()),trial(2),scale=1.05,**args) == "keep"


@pytest.mark.parametrize("patch", [dict(period=126.),dict(status="failed"),dict(net="x"),
                                    dict(key="other"),dict(after=dict(cells=3.,wns=0)),
                                    dict(after=dict(cells=4,wns=float("nan")))])
def test_unrecognized_first_trial_rejected(patch):
    with pytest.raises(ValueError):
        h.advise(h.fit(history()), dict(trial(1), **patch), scale=.9)


@pytest.mark.parametrize("scale", [True, .65, float("inf")])
def test_unauthorized_scale_rejected(scale):
    with pytest.raises(ValueError):
        h.advise(h.fit(history()), trial(1), scale=scale)
