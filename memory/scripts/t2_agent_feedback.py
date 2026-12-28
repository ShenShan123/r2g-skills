"""Task-local portfolio feedback. Only the active observation supplies current goals."""
import t2_attempt_feedback as attempts
from skill_observation import measured


def _current(observation):
    native = observation.get('current_physical_failure') or {}
    if native.get('status') == 'MEASURED_NATIVE_FAILURE':
        return dict(signoff='UNKNOWN', physical_failure=native['error'], stage=native['stage'])
    signoff = observation.get('current_signoff') or {}
    envelope = observation.get('task_quality_feedback') or {}
    result = dict(signoff=signoff.get('status', 'UNKNOWN'), envelope=envelope.get('status', 'UNKNOWN'))
    if signoff.get('unknown_checks'):
        result['unknown_checks'] = signoff['unknown_checks']
    if result['signoff'] == 'FAIL' and signoff.get('failed_checks'):
        result['failed_checks'] = signoff['failed_checks']
        wns = (signoff.get('timing_ns') or {}).get('setup_wns')
        if 'A6_setup' in result['failed_checks'] and measured(wns) and wns < 0:
            result['setup_gap_ns'] = -wns
    return result


def summarize(observation, records):
    """Index the transcript by sequence. Historical gains never override current checks."""
    out = {'current': _current(observation)}
    for row in records:
        seq = row['sequence']
        if row.get('status') == 'CATALOGUE_RETURNED':
            # The public catalogue can make several changes outside this transcript.
            out = dict(current=out['current'], catalogue_step=seq)
            continue
        x = row.get('execution') or {}
        status = x.get('status')
        if row.get('status') == 'REJECTED_DECISION' or x.get('flow_launched') is False:
            out.setdefault('not_executed', []).append(seq)
            continue
        if x.get('rolled_back') is True:
            out.setdefault('rolled_back', []).append(seq)
        if status == 'SYNTH_EQUIVALENT':
            out.setdefault('same_synthesis', []).append(seq)
            continue
        trial = x.get('attempt_observation') or {}
        partial = x.get('partial_continuation') or {}
        if status == 'UNVERIFIED' or trial.get('status') == 'UNKNOWN':
            out.setdefault('unverified', []).append(seq)
        elif trial.get('status') == 'MEASURED_SIGNOFF':
            verdict = x.get('verdict') or {}
            if (x.get('flow_launched') is not True or x.get('flow_rc') != 0 or verdict.get('technical_signoff')
                    or not trial.get('run') or trial['run'] != verdict.get('judged_run')):
                out.setdefault('unverified', []).append(seq)
                continue
            if (x.get('step_assessment') or {}).get('setup_effect') == 'setup_unchanged':
                out.setdefault('unchanged_setup', []).append(seq)
            if (status == 'RETAINED' and x.get('rolled_back') is False and partial.get('retained') is True
                    and trial['run'] == partial.get('post_run') and not partial.get('deteriorated_metrics')
                    and (partial.get('setup_advanced') is True or partial.get('drc_advanced') is True)):
                out.setdefault('retained_progress', []).append(seq)
    return out


def history_row(row):
    """Preserve measured feedback, omit duplicate requests and full receipts on other paths."""
    x = row.get('execution') or {}
    if x.get('step_assessment') or x.get('status') == 'SYNTH_EQUIVALENT':
        return attempts.history_row(row)
    if not x:
        return {k: row[k] for k in ('sequence', 'status', 'reason') if k in row}
    keep = ('status', 'reason', 'flow_launched', 'rolled_back', 'duplicate_of', 'effective_delta')
    summary = {k: x[k] for k in keep if k in x}
    if x.get('violations'):
        summary['violations'] = [{k: v[k] for k in ('kind', 'knob') if k in v} for v in x['violations']]
    return dict(sequence=row['sequence'], execution=summary)
