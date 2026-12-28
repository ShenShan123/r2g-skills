"""Source-held-out response diagnostics. Offline only. No execution authority.

Inputs consist of one pre-action feature dict per state and a separately bound
outcome. A fold removes all linked origins before transformations or calibration.
The deletion envelope is a sensitivity analysis, not a coverage guarantee.
"""
from collections import Counter, defaultdict
import math
from statistics import mean

from asap7_sta_audit import check


def partitions(identities):
    """Transitive closure across repositories, IP, top, RTL and physical aliases."""
    groups = []
    for key, tokens in sorted(identities.items()):
        check(tokens and all(tokens), 'unbound source')
        merged = set(tokens)
        members = {key}
        keep = []
        for tags, keys in groups:
            if merged.isdisjoint(tags):
                keep.append((tags, keys))
            else:
                merged |= tags
                members |= keys
        groups = keep + [(merged, members)]
    return {key: min(keys) for _, keys in groups for key in keys}


def balanced(labels, values):
    check(len(labels)==len(values) and labels, 'empty or unmatched metric')
    buckets = defaultdict(list)
    for label, value in zip(labels, values):
        buckets[label].append(value)
    return mean(mean(v) for v in buckets.values())


def _predict(training, targets, fields, binary):
    """Ridge with identity penalty on standardized slopes. No learned threshold."""
    import numpy as np
    sizes = Counter(row['origin'] for row in training)
    check(sizes and targets, 'empty fold')
    weights = np.array([1/(len(sizes)*sizes[r['origin']]) for r in training])
    y = np.array([r['value'] for r in training], dtype=float)
    check(np.all(np.isfinite(y)) and (not binary or set(y) <= {0.,1.}), 'unmeasured outcome')
    baseline = float(weights @ y)
    preds = np.full(len(targets), baseline)
    if fields:
        def matrix(rows):
            a = np.array([[r['x'][f] for f in fields] for r in rows], dtype=float)
            check(not np.isinf(a).any(), 'nonfinite feature')
            return a
        x = matrix(training)
        test = matrix(targets)
        complete = np.isfinite(x)
        denom = weights @ complete
        avg = weights @ np.where(complete,x,0.) / np.where(denom>0,denom,1.)
        x = np.where(complete,x-avg,0.)
        sd = np.sqrt(weights @ (x*x))
        usable = sd > 1.e-12
        if usable.any():
            x = x[:,usable] / sd[usable]
            # Missing values map to the training mean, not a zero violation.
            test = (test[:,usable]-avg[usable])/sd[usable]
            test = np.where(np.isnan(test),0.,test)
            gram = x.T @ (x * weights[:,None])
            coeff = np.linalg.solve(gram+np.eye(gram.shape[0]), x.T @ (weights*(y-baseline)))
            preds += test @ coeff
    if binary:
        preds = np.clip(preds,0.,1.)
    return [float(p) for p in preds],baseline


def deletion_intervals(training, targets, fields):
    """Nested deletion by origin, with max within-origin error and a 10% tail.

    Calibrate continuous contrasts only. Rank zero gives an unbounded interval.
    No calibration row, feature transform or target is reused across the split.
    """
    origins = sorted({r['origin'] for r in training})
    check(not set(origins).intersection(r['origin'] for r in targets), 'calibration leak')
    rank = (len(origins)+1)//10
    if rank == 0:
        return [(None,None)]*len(targets)
    lows, highs = [[] for _ in targets], [[] for _ in targets]
    for group in origins:
        inner = [r for r in training if r['origin']!=group]
        held = [r for r in training if r['origin']==group]
        preds,_ = _predict(inner,held+targets,fields,False)
        radius = max(abs(r['value']-p) for r,p in zip(held,preds))
        for i,p in enumerate(preds[len(held):]):
            lows[i].append(p-radius)
            highs[i].append(p+radius)
    return [(sorted(a)[rank-1],sorted(b)[-rank]) for a,b in zip(lows,highs)]


def evaluate(rows, fields, *, binary=False, intervals=False):
    """Every response is held out. Exploratory points never enter any fit."""
    check(not (binary and intervals), 'no binary probability intervals')
    check(len({r['key'] for r in rows})==len(rows),'duplicate state')
    results = []
    for group in sorted({r['origin'] for r in rows}):
        test = [r for r in rows if r['origin']==group]
        train = [r for r in rows if r['origin']!=group and r['fit']
                 and r['value'] is not None]
        sources = sorted({r['origin'] for r in train})
        if len(sources) >= 2:
            predictions, baseline = _predict(train,test,fields,binary)
        else:
            predictions, baseline = [None]*len(test),None
        bounds = (deletion_intervals(train,test,fields) if intervals
                  else [(None,None)]*len(test))
        for row,pred,(lo,hi) in zip(test,predictions,bounds):
            results.append(dict(key=row['key'],origin=group,fit=row['fit'],value=row['value'],
                                prediction=pred,constant=baseline,low=lo,high=hi,
                                train_origins=sources,
                                event_origins=(len({r['origin'] for r in train if r['value']==1})
                                               if binary else None)))
    return results


def metrics(results, binary):
    known = [r for r in results if r['fit'] and r['value'] is not None]
    usable = [r for r in known if r['prediction'] is not None]
    groups = [r['origin'] for r in usable]
    def error(k):
        loss = [abs(r['value']-r[k])**(2 if binary else 1) for r in usable]
        return balanced(groups,loss) if loss else None
    finite = [r for r in usable if r['low'] is not None and r['high'] is not None]
    return dict(states=len(known),scored=len(usable),origins=len(set(groups)),
                events=sum(r['value'] for r in known) if binary else None,
                event_origins=len({r['origin'] for r in known if r['value']==1}) if binary else None,
                metric='Brier' if binary else 'MAE',baseline=error('constant'),model=error('prediction'),
                bounded=len(finite),covered=sum(r['low']<=r['value']<=r['high'] for r in finite),
                decisive=sum(r['low']>0 or r['high']<0 for r in finite))
