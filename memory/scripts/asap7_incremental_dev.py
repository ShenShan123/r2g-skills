"""Held-out advisory playback on the ASAP7 stage DEV fixtures. Offline only.

History comes from an earlier controlled measurement. For each target only
the other IPs may supply prior effects. The prior *local* FF control is used
for the separate rollback test. A new GRT invocation costs one real tool job.
"""
from pathlib import Path
import os
import re
import sys

import asap7_threeway_backend as E
from asap7_episode_memory import Effect, plan, transition, measured_effect
from asap7_sta_audit import check, read, save, sha
from asap7_threeway_dev import validate, digest

lineage = E.native/'lineage.json'
out = E.root/'learning-check'


def identity():
    review = read(lineage)
    ids = review['identities']
    check(set(ids)==set(E.designs) and all(sha(Path(k))==h for k,h in
          review['source_evidence_sha256'].items()), 'unverified identity')
    groups = {}
    for n,row in ids.items():
        check(set(row['retained_by_historical_fold'])==set(ids)-{n}
              and row['source_odb_sha256']==sha(E.inputs(n)['odb']), 'bad exclusion')
        groups[n]=row['verified_ip_key'].split('#')[0]
    check(len(set(groups.values()))==len(ids),'same source group')
    return groups


def scope(ctx):
    i=E.inputs(ctx['manifest']['task'])
    tech={k:sha(v) for k,v in i.items() if k.startswith('lib_') or k in (
        'platform','rcx','binary','setrc','suppressions')}
    tech['fastroute']=sha(E.platform/'fastroute.tcl')
    m=ctx['manifest']['initial_config']
    return digest([tech, {k:m[k] for k in ('CORNER','LIB_MODEL','ASAP7_USE_VT','PLATFORM')},
                   ctx['probe']['evidence']['period_ps'],'SS_slew_only_driver_load',
                   'orfs20', 'incremental_GRT_then_FF_DRT_and_SS_FF_RCX'])


def logs(d,label,n,proof):
    f=d/(label+'.receipt.json')
    receipt=read(f)
    raw=d/(label+'.log')
    t=d/(label+'.tcl')
    check(receipt['name']==n and receipt['inputs_verified'] and receipt['rc']==0 and
          receipt['log_sha256']==sha(raw) and receipt['script_sha256']==sha(t)
          and receipt['command'][0]==str(E.inputs(n)['binary']), 'bad execution proof')
    proof[str(f)]=sha(f)
    return raw.read_text()


def origin(ctx,corner,group):
    """Regenerate the action from the manifest. Bind the edit to the measured views."""
    n=ctx['manifest']['task']
    folder='fast-control' if corner=='FF' else 'r1'
    d=E.here/folder/n
    i=E.inputs(n)
    r=read(d/'result.json')
    h=sha(d/'trial.odb')
    state=ctx['binding']['input_sha256']
    proof={str(d/'result.json'):sha(d/'result.json'),str(d/'trial.odb'):h}
    check(read(d/'inputs.json')==E.identify(n) and sha(d/'constraint.sdc')==sha(i['sdc'])
          and h==r['odb_sha256'], 'changed measurement')
    margin=r['margin'] if corner=='FF' else read(d/'choice.json')['margin']
    action=dict(slew=margin,cap=0)
    body=E.init(n,corner,i['odb'])+E.metrics+E.patch(ctx['manifest'],action,
        platform_config=i['platform'].read_text(),fastroute=(E.platform/'fastroute.tcl').read_text())
    t=logs(d,'trial',n,proof)
    check((d/'trial.tcl').read_text()==body and 'TRIAL_DONE' in t,'changed trial')
    if corner=='FF':
        other=logs(d,'cross',n,proof)
        check((d/'cross.tcl').read_text()==E.init(n,'SS',d/'trial.odb')+E.metrics+
              '\nestimate_parasitics -global_routing\nmeasure_live baseline\nputs CROSS_DONE\n'
              and 'CROSS_DONE' in other and E.counts(other,'baseline')==ctx['baseline']
              and E.counts(t,'before')==E.counts(t,'after')==r['FF_before']==r['FF_after']
              and r['SS_before']==r['SS_after']==ctx['baseline'], 'not an FF no-op')
        return Effect(group,scope(ctx),state,digest(proof),corner,margin,0,'no_progress',0,0,0,0),proof
    check(E.counts(t,'before')==r['before']==ctx['baseline'] and E.counts(t,'after')==r['after']
          and E.follow_up(r['before'],r['after'],placement_and_incremental_route=True,
                 area_in_scope=E.area_ok(ctx,r['after']['rounded_area_um2']))['next_step']
              =='verify_route_rcx_both_views','not eligible')
    post=E.here/'post/repair'/n
    c=E.here/'coverage'/n/'repair'
    if not c.exists():
        c=E.here/'coverage/repair'
    check(read(post/'plan.json')['start_sha256']==h and
          sha(post/'constraint.sdc')==sha(i['sdc']), 'wrong downstream')
    route=logs(post,'route',n,proof)
    control=(E.here/'post/control'/n/'route.tcl').read_text()
    check((post/'route.tcl').read_text()==control.replace(str(i['odb']),str(d/'trial.odb'))
          and 'DETAIL_DONE' in route, 'unmatched routing')
    signals={k:logs(post,k,n,proof) for k in ('SS','FF')}
    job=dict(E.p['jobs'][n],odb=str(post/'routed.odb'),spef=str(post/'routed.spef'))
    check(all((post/(k+'.tcl')).read_text()==E.tcl(job,E.p['libraries'][k])
              for k in signals),'STA inputs')
    cv=logs(c,'coverage',n,proof)
    check(all(sha(Path(k))==v for k,v in read(c/'coverage.receipt.json')['input_sha256'].items()),
          'coverage drift')
    verified=E.verify(signals['SS'],signals['FF'],cv,post/'routed.spef')
    trial=read(E.here/'coverage/summary.json')['cases'][n]['repair']
    dist=trial['routing']
    check(all(trial[k]==v for k,v in verified.items()) and
          all(E.parse(raw,'orfs20')==trial['metrics'][k] for k,raw in signals.items()) and
          all(sha(post/k)==v for k,v in dist['sha'].items()) and
          re.findall('^DRT_ERRORS ([0-9]+)$',route,re.M)==[str(dist['router_errors'])] and
          [float(x) for x in re.findall(r'^Design area ([.0-9]+) um\^2',route,re.M)]
          ==[dist['rounded_area_um2']],'unverified effects')
    fact=measured_effect(group,scope(ctx),state,digest(proof),action,ctx['reference'],trial,
                         routed_grt=h,same_inputs=True,area_ok=E.area_ok(ctx,dist['rounded_area_um2']))
    check(fact is not None, 'unmeasured reference')
    return fact,proof


def headroom(ctx):
    log=E.inputs(ctx['manifest']['task'])['odb'].parents[1]/'logs/2_1_floorplan.log'
    a,=re.findall(r'^Design area (\d+) um\^2',log.read_text(),re.M)
    limit=(float(a)-.5)*(1+ctx['manifest']['area']['stdcell']['soft_rel_increase'])
    return limit/(ctx['reference']['routing']['rounded_area_um2']+.5)-1


def learn():
    groups=identity()
    E.group_probes()
    packets={}
    for n in E.designs:
        ctx=E.bound(n)
        packets[n]=[origin(ctx,c,groups[n]) for c in ('FF','SS')]
    plans={}
    for n in E.designs:
        ctx=E.bound(n)
        others=[other for other in E.designs if groups[other]!=groups[n]]
        effects=[x[0] for peer in others for x in packets[peer]]
        previous=packets[n][0][0]
        check(previous.corner=='FF' and previous.state==ctx['binding']['input_sha256']
              and all(sha(Path(k))==v for k,v in ctx['inputs'].items()),'restoration not confirmed')
        def run(history,session):
            return plan(ctx,group=groups[n],scope=scope(ctx),effects=history,session=session,
                        area_headroom=headroom(ctx))
        plans[n]=dict(held_out=n,context=digest(ctx),donor_IPs=others,
                      historical=[x.evidence() for x in effects],initial=run([],[]),
                      one_independent_source=run(effects[:2],[]),both_sources=run(effects,[]),
                      after_observed_ff_no_op=run(effects,[previous]),local_control=previous.evidence())
    return dict(provenance={f.proof:p for packet in packets.values() for f,p in packet},
                plans=plans,lineage=sha(lineage),paper_data=False,write_back=False,strict='UNKNOWN',
                rule='DEV only. At most one SS edit after separately measured FF control, zero model calls.')


def bound_entry(n):
    snapshot=validate()
    record=read(out/'plan.json')
    check(sha(out/'plan.json')==(out/'plan.sha256').read_text().strip() and
          snapshot==record['snapshot'] and record['lineage']==sha(lineage),'plan drift')
    entry=record['plans'][n]
    ctx=E.bound(n)
    check(entry['context']==digest(ctx),'state drift')
    for fact in entry['historical']+[entry['local_control']]:
        pins=record['provenance'][fact['proof']]
        check(digest(pins)==fact['proof'] and all(sha(Path(k))==v for k,v in pins.items()),'stale fact')
    choice=entry['after_observed_ff_no_op']
    check(choice['step']=='suggest_stage_trial' and choice['automatic_execution'] is False
          and choice['state']==ctx['binding']['input_sha256'],'no authorized scratch candidate')
    group=identity()[n]
    def restore(row):
        return Effect(**{k:row[k] for k in Effect.__dataclass_fields__})
    check(plan(ctx,group=group,scope=scope(ctx),effects=list(map(restore,entry['historical'])),
               session=[restore(entry['local_control'])],area_headroom=headroom(ctx))==choice,
          'stale recommendation')
    return ctx, choice, group


def execute(n):
    ctx,choice,_=bound_entry(n)
    # A per-design, isolated, explicitly registered DEV trial, never automatic promotion.
    d=out/n
    result=E.grt(ctx,choice['suggest'],d)
    check(all(sha(Path(k))==v for k,v in ctx['inputs'].items()),'checkpoint changed')
    print(n,result['follow']['reason'],result['sha256'])


def feedback(n):
    """Only after the trial, compare to an already measured identical implementation.

    No target repair result participates in that target's ranking. The journal is
    separate from the immutable history and from the three-way measurement.
    """
    ctx,choice,group=bound_entry(n)
    d=out/n
    proof={}
    raw=logs_for_trial(d,proof)
    trial=read(d/'grt.json')
    h=sha(d/'trial.odb')
    check(trial['sha256']==h and trial['action']==choice['suggest']
          and E.counts(raw,'before')==ctx['baseline'] and E.counts(raw,'after')==trial['after']
          and trial['area_ok'] is True and E.area_ok(ctx,trial['after']['rounded_area_um2'])
          and trial['follow']['next_step']=='verify_route_rcx_both_views','recheck GRT')
    old=E.here/'r1'/n
    check(sha(old/'trial.odb')==h and sha(old/'trial.tcl')==sha(d/'trial.tcl')
          and sha(d/'constraint.sdc')==ctx['binding']['sdc_sha256'],'different state requires new verification')
    measured,source=origin(ctx,'SS',group)
    proof.update(source)
    obs=read(E.here/'coverage/summary.json')['cases'][n]['repair']
    verify=dict(same_inputs=True,area_ok=E.area_ok(ctx,obs['routing']['rounded_area_um2']),
                routed_grt=h)
    now=measured_effect(group,scope(ctx),choice['state'],digest(proof),choice['suggest'],
                        ctx['reference'],obs,**verify)
    check(now is not None and now.key()==measured.key() and now.gain==measured.gain,'conflicting evidence')
    next_step=transition(ctx['reference'],obs,**verify)
    # Group repetitions and identical physical outcomes together. Retain the
    # separate action record without multiplying the number of source votes.
    record=dict(result=now.evidence(),after_verified=next_step,proof=proof,
                primary_evidence=measured.proof,physical_equivalence=[group,choice['state'],h],
                original_confirmation_reused=True,new_independent_support=False,
                formal_launch_allowed=False,production_write_back=False)
    path=d/'feedback.json'
    if path.exists():
        check(read(path)==record,'evidence changed')
    else:
        save(path,record)
    print(n,next_step,now.gain)


def logs_for_trial(d,proof):
    rc=read(d/'trial.receipt.json')
    check(rc['rc']==0 and rc['inputs_verified'] is True and
          rc['log_sha256']==sha(d/'trial.log') and rc['script_sha256']==sha(d/'trial.tcl'),
          'incomplete local execution')
    for f in ('trial.receipt.json','grt.json','trial.odb'):
        proof[str(d/f)]=sha(d/f)
    return (d/'trial.log').read_text()


if __name__=='__main__':
    os.umask(0o077)
    if sys.argv[1:]==['audit']:
        print({k:v['after_observed_ff_no_op']['step'] for k,v in learn()['plans'].items()})
    elif sys.argv[1:]==['prepare']:
        snapshot=validate()
        packet=learn()
        out.mkdir()
        save(out/'plan.json',dict(snapshot=snapshot,**packet))
        (out/'plan.sha256').write_text(sha(out/'plan.json')+'\n')
    elif len(sys.argv)==3 and sys.argv[1]=='execute' and sys.argv[2] in E.designs:
        execute(sys.argv[2])
    elif sys.argv[1:]==['feedback']:
        for n in E.designs:
            feedback(n)
    else:
        raise SystemExit('audit | prepare | execute DESIGN | feedback')
