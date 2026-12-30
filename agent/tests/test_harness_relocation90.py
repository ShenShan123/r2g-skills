import pytest
from r2g_agent.harness_relocation90 import witness

A=b'  (* src = "/old/to.v:2.1-10.20|/keep.v:1.1-2.2" *)\nwire \\a ;\n'
B=A.replace(b"/old/",b"/new/")
RULE=[("/old/to.v","/new/to.v")]


def test_only_attribute():
    x=witness(A,B,RULE)
    assert x["differences"]==1 and x["lines"]==2 and x["counts"]==[1] and x["old"]!=x["new"]


@pytest.mark.parametrize("change",[B+b"\n",B.replace(b"wire",b"reg"),B.replace(b"2.1",b"2.2"),
   B.replace(b"keep",b"new"),B.replace(b"src",b"src2"),B.replace(b"*)",b"*) wire x;"),
   B.lstrip(),B.replace(b"new",b"xxx"),B.replace(b"\n",b"\r\n"),A])
def test_reject(change):
    with pytest.raises(ValueError): witness(A,change,RULE)


@pytest.mark.parametrize("rule",[[],RULE*2,RULE+[("/unused/x.v","/unused2/x.v")],
  RULE+[("/new/to.v","/extra/to.v")],[("/../x.v","/new/to.v")],[("/old/to.v","/new/x.v")]])
def test_bad_rule(rule):
    with pytest.raises(ValueError): witness(A,B,rule)


def test_no_paths_in_logic():
    with pytest.raises(ValueError):
        witness(A+b'assign c = "/old/to.v";\n',B+b'assign c = "/new/to.v";\n',RULE)
