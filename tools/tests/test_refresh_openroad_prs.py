import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import refresh_openroad_prs as feed


def pr(n=12997, **edits):
    return {**dict(number=n, html_url=feed.WEB+str(n), title='Timing repair report and speed',
                   updated_at='2026-12-10T01:00:00Z', state='open', merged_at=None,
                   head={'sha':'1'*40}, merge_commit_sha='2'*40, body='untrusted text'), **edits}


def test_public_observations_cannot_promote_content_or_fake_a_merge():
    catalog=feed.CATALOG.read_bytes()
    src=feed.reviewed(json.loads(catalog))
    assert set(src[8870]['directions'])=={'repair','diagnostic'}
    assert src[12997]['directions']==['performance']
    item=pr(head={'sha':src[12997]['reviewed_ref']})
    result=feed.snapshot([item,item,pr(90000),pr(90001,state='closed')],catalog,'test')
    assert result['counts']==dict(reviewed=1,new=1,closed_unmerged=1)
    assert set(result['items'][1]['title_hints'])=={'repair','diagnostic','performance'}
    assert result['items'][0]['ref']==item['head']['sha']
    assert not result['write_back'] and not result['automatic_execution']
    assert 'untrusted text' not in json.dumps(result)
    assert feed.CATALOG.read_bytes()==catalog
    for change in (pr(),pr(state='closed'),pr(state='closed',merged_at='2026-12-26T10:25:00Z')):
        assert feed.snapshot([change],catalog,'test')['counts']=={'changed':1}


@pytest.mark.parametrize('rows',[[],[pr(),pr(head={'sha':'a'*40})],[pr(html_url='https://example.com/pull/12997')],
                                 [pr(head={'sha':'main'})],[pr(merged_at='2026-12-26T00:00:00Z')],
                                 [pr(state='closed',merged_at='2026-12-26T00:00:00Z',merge_commit_sha=None)]])
def test_invalid_data_fails_before_publication(rows):
    with pytest.raises(ValueError):
        feed.snapshot(rows,feed.CATALOG.read_bytes(),'test')


def test_known_open_pr_followed_outside_window(monkeypatch):
    def fake(suffix):
        if suffix.startswith('?'):
            return [pr(99999)]
        return pr(int(suffix[1:]))
    monkeypatch.setattr(feed,'fetch',fake)
    assert [x['number'] for x in feed.discover({12997:dict(reviewed_state='open')},[99999])]==[99999,12997]
