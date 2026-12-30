"""Exact relocation witness for attributed Yosys exports. Never rewrites either file.

This is an extra invariant before an independent equivalence check. It is
insufficient on its own for admitting a candidate or skipping verification.
"""
from hashlib import sha256
import re

from .rsi_evidence import check

_ATTRIBUTE = re.compile(rb' *\(\* src = "([^"\\\r\n]+)" \*\)\n')
_RANGE = re.compile(rb":[0-9]+\.[0-9]+-[0-9]+\.[0-9]+")


def witness(old, new, pairs):
    """Only pinned absolute filenames in complete standalone src lines may differ."""
    check(type(old) is bytes and type(new) is bytes and 0 < max(len(old),len(new)) <= 128*2**20
          and type(pairs) in (tuple,list) and 0 < len(pairs) <= 256, "invalid relocation")
    mapping={}
    for source,dest in pairs:
        for p in (source,dest):
            check(type(p) is str and re.fullmatch(r"/[a-zA-Z0-9_+./-]+\.v", p)
                  and not set(p.split("/")[1:]) & {"",".",".."}, "invalid mapping path")
        check(source!=dest and source.encode() not in mapping and dest.encode() not in mapping.values(),
              "ambiguous mapping")
        mapping[source.encode()]=dest.encode()
    check(not set(mapping).intersection(mapping.values()), "overlapping roots")
    counts=dict.fromkeys(mapping,0)
    differences=0
    left=old.splitlines(keepends=True)
    right=new.splitlines(keepends=True)
    check(len(left)==len(right) and left, "different line counts")
    for a,b in zip(left,right):
        if a==b:
            continue
        ma,mb=_ATTRIBUTE.fullmatch(a),_ATTRIBUTE.fullmatch(b)
        check(ma and mb, "non-source change")
        locs=ma[1].split(b"|")
        for i,loc in enumerate(locs):
            path,_,tail=loc.partition(b":")
            if path in mapping:
                check(_RANGE.fullmatch(b":"+tail), "unverified source location")
                locs[i]=mapping[path]+b":"+tail
                counts[path]+=1
        check(a[:ma.start(1)]+b"|".join(locs)+a[ma.end(1):]==b, "unregistered attribute change")
        differences+=1
    check(differences>0 and all(counts.values()),"unused relocation")
    return dict(lines=len(left),differences=differences,counts=list(counts.values()),
                old=sha256(old).hexdigest(),new=sha256(new).hexdigest())

