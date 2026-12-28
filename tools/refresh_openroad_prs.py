"""Create a review-only OpenROAD PR inbox. Never fetch patches or edit the runtime.

Run from the maintenance tree before reviewing the next experiment. An offline
input is a JSON list of GitHub pull requests. Each run writes a fresh snapshot.
"""
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / 'memory/scripts/skill-catalog.json'
FEED = ROOT.parent / 'checks/openroad-pr-feed'
REPO = 'The-OpenROAD-Project/OpenROAD'
API = 'https://api.github.com/repos/' + REPO + '/pulls'
WEB = 'https://github.com/' + REPO + '/pull/'
# Triage labels only. A reviewer must check the underlying change and its tests.
HINTS = {
    'repair': r'\b(repair\w*|resiz\w*|rerout\w*|congestion|buffer\w*|antenna\w*|timing|hold|slew)\b',
    'diagnostic': r'\b(check\w*|drc|report\w*|warn\w*|error\w*|diagnos\w*|marker\w*|validation)\b',
    'performance': r'\b(fast\w*|speed\w*|perf\w*|cache\w*|index\w*|parallel\w*|runtime|memory|overhead)\b',
}


def reviewed(catalog):
    directions = defaultdict(set)
    for note in catalog['openroad_reviews'].values():
        for key in note['source_ids']:
            directions[key].add(note['kind'])
    for skill in catalog['skills']:
        for key in skill['source_ids']:
            directions[key].add('repair')
    return {int(k.split('-')[-1]): dict(source, directions=sorted(directions[k]))
            for k, source in catalog['sources'].items() if k.startswith('openroad-pr-')}


def normalize(pr):
    n = pr['number']
    url = pr.get('html_url') or pr.get('display_url')
    if type(n) is not int or n < 1 or url != WEB + str(n):
        raise ValueError('Expected an official OpenROAD PR')
    state = pr['state']
    merged = pr['merged_at'] is not None
    if state not in ('open', 'closed') or (merged and state != 'closed'):
        raise ValueError('Inconsistent merge state')
    # GitHub can supply a synthetic merge SHA for open PRs.
    head = pr.get('head_sha') or pr['head']['sha']
    ref = pr['merge_commit_sha'] if merged else head
    if not all(isinstance(v, str) and re.fullmatch('[0-9a-f]{40}', v) for v in (ref, head)):
        raise ValueError('Missing immutable PR identity')
    title = ' '.join(pr['title'].split())[:240]
    return dict(number=n, url=url, state='merged' if merged else state, ref=ref, head=head,
                title=title, updated_at=pr['updated_at'])


def fetch(suffix):
    request = Request(API + suffix, headers={'Accept': 'application/vnd.github+json',
                                            'User-Agent': 'TEHM-OpenROAD-review'})
    with urlopen(request, timeout=25) as response:
        return json.load(response)


def discover(sources, watch):
    rows = fetch('?state=all&sort=updated&direction=desc&per_page=100')
    if not isinstance(rows, list) or not rows:
        raise ValueError('No GitHub PRs returned')
    required = {n for n, s in sources.items() if s['reviewed_state'] == 'open'} | set(watch)
    for n in sorted(required - {pr['number'] for pr in rows}):
        pr = fetch('/' + str(n))
        if pr['number'] != n:
            raise ValueError('Unexpected watched PR identity')
        rows.append(pr)
    return rows


def snapshot(raw, catalog_bytes, origin):
    if not isinstance(raw, list) or not raw:
        raise ValueError('Empty or malformed PR feed')
    catalog = json.loads(catalog_bytes)
    sources = reviewed(catalog)
    items = {}
    for pr in raw:
        row = normalize(pr)
        n = row['number']
        if n in items:
            if any(items[n][k] != v for k,v in row.items()):
                raise ValueError('Conflicting versions for PR ' + str(n))
            continue
        previous = sources.get(n)
        if previous:
            same = (row['ref'],row['state']) == (previous['reviewed_ref'],previous['reviewed_state'])
            status = 'reviewed' if same else 'changed'
            row['reviewed_ref'] = previous['reviewed_ref']
            row['reviewed_directions'] = previous['directions']
        else:
            status = 'closed_unmerged' if row['state']=='closed' else 'new'
        hints = [kind for kind,pattern in HINTS.items() if re.search(pattern,row['title'],re.I)]
        items[n] = dict(row, status=status, title_hints=hints)
    return dict(schema='openroad-pr-inbox-v1', repo=REPO, scope=origin,
                catalog_revision=catalog['catalog_revision'], catalog_sha256=sha256(catalog_bytes).hexdigest(),
                kernel_scope='all_arms', automatic_execution=False, write_back=False,
                counts=dict(Counter(item['status'] for item in items.values())),
                unchecked_reviewed=sorted(sources.keys()-items.keys()),
                items=sorted(items.values(), key=lambda item:item['number']))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, help='offline JSON in place of the latest 100 PRs')
    parser.add_argument('--watch', type=int, nargs='+', default=[], help='additional PR numbers to fetch')
    args = parser.parse_args()
    if (args.input and args.watch) or any(n <= 0 for n in args.watch):
        parser.error('Watch positive PR numbers in online mode only')
    catalog = CATALOG.read_bytes()
    if args.input:
        raw = json.loads(args.input.read_bytes())
        origin = 'offline_selection'
    else:
        raw = discover(reviewed(json.loads(catalog)), args.watch)
        origin = 'latest_100_by_update_plus_watched'
    result = snapshot(raw, catalog, origin)
    FEED.mkdir(parents=True,exist_ok=True)
    path = FEED / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')+'.json')
    with path.open('x') as f:
        json.dump(result,f,indent=2,sort_keys=True)
        f.write('\n')
    print(path, result['counts'], 'unchecked', result['unchecked_reviewed'])


if __name__ == '__main__':
    main()
