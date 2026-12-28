"""OpenROAD implementation notes. These never grant local execution or signoff."""
from hashlib import sha256
import json
import re
from pathlib import Path


def review(catalog, facts, revision):
    """Reviewed notes only. Every upstream binary change is a shared intervention."""
    notes = []
    for name, row in catalog['openroad_reviews'].items():
        if not row['requires'] or not all(facts.get(k) is True for k in row['requires']):
            continue
        sources = [catalog['sources'][k] for k in row['source_ids']]
        state = 'unverified_build'
        if revision == catalog['openroad_reviewed_revision']:
            if any(s['reviewed_state'] != 'merged' for s in sources):
                state = 'unmerged_at_review'
            elif all(s['in_reviewed_build'] is True for s in sources):
                state = 'included_in_reviewed_build'
            else:
                state = 'requires_separate_build'
        notes.append(dict(id=name,kind=row['kind'],reference=row['reference'],verify=row['verify'],
                          kernel_scope='all_arms', evidence='upstream_reference',
                          source_ids=row['source_ids'],build_status=state,automatic_execution=False))
    return notes


def _libs(log):
    """Only the registered, single-corner ASAP7 RVT NLDM BC profile."""
    names = re.findall(r'^\s*read_liberty\b([^\n]*)', log, re.M)
    groups = set()
    for arg in names:
        match = re.fullmatch(r'\s+(/\S+/asap7/lib/NLDM/asap7sc7p5t_(AO|INVBUF|OA|SEQ|SIMPLE)'
                             r'_RVT_FF_nldm_[0-9]+\.lib(?:\.gz)?)\s*', arg)
        if not match:
            return None
        groups.add(match[2])
    if len(groups) == len(names) == 5:
        return sorted(name.strip() for name in names)


def route_margins(route, finish, effective, config, revision):
    """Bind ORFS repair_design_helper's one logged invocation to its input values.

    The reviewed Resizer.tcl parse_margin_arg defaults to zero only if the
    corresponding flag is absent. An empty field alone proves nothing.
    """
    if (effective.get('CORNER',{}).get('value') != 'BC'
            or effective.get('CORNERS',{}).get('origin') != 'undefined'
            or effective['CORNERS'].get('value') != ''):
        return None
    if not _libs(route) or _libs(route) != _libs(finish):
        return None
    headers = [re.findall(r'^OpenROAD [^\s]+-g([0-9a-f]{10,40})\s*$', x, re.M) for x in (route,finish)]
    if len(headers[0]) != 1 or headers[0] != headers[1]:
        return None
    commands = [line.split() for line in route.splitlines() if line.strip()]
    hits = [i for i,cmd in enumerate(commands) if cmd[0] == 'repair_design']
    if len(hits) != 1:
        return None
    estimates = [cmd for cmd in commands[:hits[0]] if cmd[0]=='estimate_parasitics']
    if not estimates or estimates[-1] != ['estimate_parasitics','-global_routing']:
        return None
    command = commands[hits[0]]
    # Reject duplicates, extra flags and truncated lines instead of inferring defaults.
    if not re.fullmatch(r'repair_design -verbose(?: -cap_margin [0-9]+(?:\.[0-9]+)?)?'
                        r'(?: -slew_margin [0-9]+(?:\.[0-9]+)?)?(?: -match_cell_footprint)?',
                        ' '.join(command)):
        return None
    result = {}
    for kind in ('slew','cap'):
        key = 'R2G_ROUTE_'+kind.upper()+'_MARGIN'
        flag = '-'+kind+'_margin'
        info = effective.get(key) or {}
        if flag not in command:
            if (info.get('origin') != 'undefined' or info.get('value') != ''
                    or key in config or not revision.startswith(headers[0][0])):
                return None
            result[key] = 0.0
        else:
            value = command[command.index(flag)+1]
            if (info.get('origin') not in ('file','command line') or info.get('value') != config.get(key)
                    or info.get('value') != value or not 0 <= float(value) < 100):
                return None
            result[key] = float(value)
    return result


def drv_options(project, run, proof, config, manifest, catalog, allowed):
    """Called only after read_transition verifies the current measurement."""
    try:
        def bound(path):
            data = path.read_bytes()
            if path.resolve()!=path or sha256(data).hexdigest()!=proof['hashes'][path.name]:
                raise ValueError('unbound report')
            return json.loads(data)

        if (proof['run'] != run.name or proof['config_sha256'] !=
                sha256((project/'constraints/config.mk').read_bytes()).hexdigest()):
            return []
        metrics = bound(project/'reports/ppa.json')['summary']['timing']
        values = bound(run/'effective-config.json')['effective']
        paths = [run/'logs'/f for f in ('5_1_grt.log','6_report.log')]
        if any(p.resolve()!=p for p in paths):
            return []
        current = route_margins(paths[0].read_text(),paths[1].read_text(),values,config,
                                catalog['openroad_reviewed_revision'])
        if current is None:
            return []
        options = []
        for kind in ('slew','cap'):
            count = metrics['max_'+kind+'_violations']
            if type(count) not in (int,float) or not 0 <= count < 1e30 or not float(count).is_integer():
                return []
            knob = 'R2G_ROUTE_'+kind.upper()+'_MARGIN'
            spec = manifest['allowlist'].get(knob, {})
            if count and spec.get('type') == 'enum' and any(
                    current[knob] < float(v) < 100 and allowed(knob,v) for v in spec['values']):
                options.append(dict(key=knob,direction='increase',rerun_from='route'))
        return options
    except (OSError, KeyError, ValueError, TypeError, AttributeError, OverflowError):
        return []


def review_evidence(evidence):
    """Read explicit observations only. Callers provide no commands, tools or policies."""
    catalog = json.loads(Path(__file__).with_name('skill-catalog.json').read_bytes())
    facts = evidence.get('facts')
    if not isinstance(facts, dict) or not all(type(v) is bool or v is None for v in facts.values()):
        raise ValueError('Use boolean observations or null for unmeasured inputs')
    references = review(catalog, facts, evidence.get('openroad_revision'))
    ids = {key for row in references for key in row['source_ids']}
    return dict(catalog_revision=catalog['catalog_revision'], references=references,
                sources={key:catalog['sources'][key] for key in sorted(ids)},
                write_back=False, automatic_execution=False, local_speedup=None)


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='List applicable implementation notes offline')
    parser.add_argument('evidence', type=Path, help='JSON with openroad_revision and boolean facts')
    print(json.dumps(review_evidence(json.loads(parser.parse_args().evidence.read_bytes())), indent=2))
