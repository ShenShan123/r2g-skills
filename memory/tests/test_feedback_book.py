import sys
from pathlib import Path
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from tests.test_feedback_planner import fact, SCOPE
from feedback_book import Book


def test_atomic_excluded_snapshots_and_dedup(tmp_path):
    book=Book(tmp_path,SCOPE)
    a,b=fact('a'),fact('b',setup=1)
    add=lambda name,rows:book.commit(name,rows,validate=lambda _:True)
    first=add('one',[a])
    second=add('two',[b])
    assert first!=second and second==add('one',[a])==book.latest()
    assert book.snapshot(first,exclude='a')==[]
    assert book.snapshot(first,exclude='b')==[a]
    assert book.snapshot(second,exclude='a')==[b]
    with pytest.raises(ValueError):add('two',[a])
    with pytest.raises(ValueError):add('bad',[dict(a,group='b')])
    with pytest.raises(ValueError):book.commit('reject',[b],validate=lambda _:'UNKNOWN')
    assert book.latest()==second


def test_untrusted_or_tampered(tmp_path):
    book=Book(tmp_path,SCOPE)
    a=fact('a')
    with pytest.raises(ValueError):
        book.commit('bad',[dict(a,execution_authority=True)],validate=lambda _:True)
    rev=book.commit('good',[a],validate=lambda _:True)
    root=tmp_path/(rev+'.json')
    root.chmod(0o600)
    root.write_text(root.read_text().replace('good','bad'))
    with pytest.raises(ValueError):book.snapshot(rev,exclude='z')
