"""Report remaining initial check families. Never used for acceptance or policy."""
import math

VERSION='initial-failed-checks-v1'


def unknown(reason):
    return dict(version=VERSION,status='UNKNOWN',reason=reason)


def valid_ns(x):
    return type(x) in (int,float) and math.isfinite(x) and abs(x)<1e30


def measure(row,final_wns):
    """Use the graded terminal run only. Report new failures outside the denominator."""
    status=row.get('status')
    if status not in ('ACCEPTED','NOT_ACCEPTED') or row.get('pair_ready') is not True:
        return unknown('no_qualified_terminal')
    try:
        q=row['qualification_observation']
        v=row['final']
        acc=v['acceptance']
        checks=acc['checks']
        envelope=v['envelope']
        area=envelope['area']
        if (not q['run_tag'] or q['run_tag']!=row['initial']['judged_run']
                or q['status']!='FAIL' or q['unknown_checks']!=[] or not q['failed_checks']
                or not v['judged_run'] or v['final_layout'] is not True
                or v['accepted'] is not (status=='ACCEPTED')
                or v.get('execution_recovery') not in (None,'VERIFIED')
                or acc['unknown']!=[] or len(checks)!=11
                or {k.split('_')[0] for k in checks}!={f'A{i}' for i in range(1,12)}
                or set(checks.values())-{'pass','fail'}
                or envelope['status'] not in ('PASS','FAIL') or area['unverified']!=[]):
            return unknown('incomplete_signoff')
        before=set(q['failed_checks'])
        after={k for k,result in checks.items() if result=='fail'}
        if (not before<=checks.keys() or sorted(after)!=sorted(acc['failed'])
                or v['accepted']!=(not after and envelope['status']=='PASS')):
            return unknown('inconsistent_checks')
        recorded=row.get('final_observation')
        if recorded is not None and (recorded['status']!='MEASURED_SIGNOFF'
                or recorded['run']!=v['judged_run'] or recorded['setup_wns']!=final_wns
                or set(recorded['failed_checks'])!=after):
            return unknown('terminal_binding')
        extra={'area:'+a['metric'] for a in area['violations']}
        if (envelope.get('config') or {}).get('ok') is False:
            extra.add('config')
        if extra and envelope['status']!='FAIL':
            return unknown('inconsistent_envelope')
        if envelope['status']=='FAIL' and not extra:
            extra.add('envelope')
        initial_wns=q['timing_ns']['setup_wns']
        if not valid_ns(initial_wns) or not valid_ns(final_wns):
            return unknown('unmeasured_timing')
        remaining=before & after
        return dict(version=VERSION,status='MEASURED',initial_run=q['run_tag'],final_run=v['judged_run'],
                    initial=sorted(before),remaining=sorted(remaining),cleared=sorted(before-after),
                    new=sorted((after-before)|extra),fraction=len(remaining)/len(before),
                    initial_wns_ns=initial_wns,final_wns_ns=final_wns,
                    setup_deficit_fraction=max(0.,-final_wns)/-initial_wns if initial_wns<0 else None)
    except (KeyError,TypeError,AttributeError,ValueError):
        return unknown('missing_or_invalid_evidence')
