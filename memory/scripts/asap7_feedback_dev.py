"""Compare adaptive planning, exact reuse, and the R2G agent in isolated ASAP7 GRT scenes.

Development diagnostic only. All methods see the same bounded tool operations and
verified current observations. A logged GRT improvement grants no field authority.
"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
import os
import subprocess
import sys
import time
import traceback
from dataclasses import replace

import asap7_feedback_eda as eda
import asap7_engineering as engineering
import feedback_planner as planner
import feedback_compensation as scratch
import feedback_coupling as paths
from asap7_feedback_stream import Stream
from asap7_feedback_coverage import verify_coverage
from asap7_feedback_sources import E, OPS, roster
from asap7_threeway_dev import validate, digest, gateway, episode_budget
from asap7_pressure_paths import envelope
from asap7_sta_audit import read, save, check, sha, scalar

ROOT=E.root
DEV=E.base/'checks/asap7-feedback-20261227'
INVENTORY=DEV/'inventory/index.json'
SOURCE=E.base/'runs/asap7-feedback-sources-20261227-r1/donors'
REG=ROOT/'protocol.json'
ARMS=['R2G','RECIPE','TEHM']
# Exact lookup tie order is the order of the existing public operations.
MENU=[OPS['slew'],OPS['setup'],dict(op='slew',slew=10,cap=10),
      dict(op='slew',slew=20,cap=0),dict(op='slew',slew=40,cap=0),dict(op='setup',margin=200)]
LIMIT=3
PRIOR=E.base/'runs/asap7-feedback-20261227-r1'


def group_profile():
    common={k:sha(v) for k,v in E.inputs(E.designs[0]).items() if
            k in ('binary','platform','setrc','suppressions') or k.startswith('lib_')}
    return digest([common,'RVT_NLDM_SS_FF_GRT','orfs20','u80','stress_95pct',sha(Path(eda.__file__))])


def compatible_renderer(archive, name):
    path=Path(__file__).with_name(name+'.py')
    before=archive['files']['memory/scripts/'+name+'.py']
    after=sha(path)
    if before==after:
        return True
    # Audited change: an opt-in, read-only report *after* all SS checks.
    # Old observations get no inferred path information. Rebind them to
    # the new common profile only after checking donor files in acquire().
    return (name=='asap7_feedback_eda' and
            before=='0ed38decee7b55acc1bb166ef48e3caeb08fdbec3e803ce9233f646a62a04f60' and
            after=='229048ffca95b511b62aee03e016978f4d2600043f1f43f9071a1e583422a9fa' and
            sha(SOURCE.parent/'code/memory/scripts'/path.name)==before)


def acquire():
    definition=read(SOURCE/'registration.json')
    verify_coverage(SOURCE,definition)
    check(sha(SOURCE/'registration.json')==(SOURCE/'sha256').read_text().strip()
          and definition['tasks']==roster() and definition['actions']==OPS,'changed sources')
    profile=group_profile()
    archive=read(SOURCE.parent/'snapshot.json')
    check(sha(SOURCE.parent/'snapshot.json')==definition['snapshot'] and
          all(compatible_renderer(archive,f)
              for f in ('asap7_feedback_eda','asap7_feedback_sources','asap7_threeway_backend',
                        'asap7_slew_render','asap7_threeway','asap7_sta_audit')), 'incompatible executor')
    pool=[]
    for n,s in definition['tasks'].items():
        d=SOURCE/n
        index=read(d/'index.json')
        check(index['name']==n and index['group']==s['group'] and
              index['base']==sha(d/'start/result.json'),'wrong history')
        origin=read(d/'start/result.json')
        check(origin['odb_sha256']==s['odb_hash'] and origin['action'] is None,'changed origin')
        for row in index['transitions']:
            directory=d/row['trial']
            check(sha(directory/'result.json')==row['receipt'],'history changed')
            parent=read(d/row['parent']/'result.json')
            trial=read(directory/'result.json')
            check(trial['action']==row['action']==OPS[row['trial'].split('-')[-1]]
                  and trial['status']==row['status'],'changed action')
            if row['status']!='MEASURED':
                continue
            for rec in (parent,trial):
                folder=Path(rec['out'])
                check(folder.parent==d and rec['name']==n and rec['binding']==origin['binding'] and
                      rec['odb_sha256']==sha(folder/'trial.odb') and sha(folder/'constraint.sdc')==s['sdc_hash']
                      and all(sha(folder/k)==v for k,v in rec['artifacts'].items()),'stale transition')
            # A crossed experiment is measured relative to its own physical parent.
            # It does not assert that the earlier branch should have been retained.
            # Preserve the common denominator while the original fault set
            # still covers the current parent. Never count a new fault as a gain.
            base=origin if (planner.read_state(parent)['deficits'].keys()
                            <= planner.read_state(origin)['deficits'].keys()) else parent
            pool.append(planner.make_fact(s['group'],profile,base,parent,trial,row['receipt']))
    check(len({x['group'] for x in pool})>=2,'insufficient source diversity')
    return pool


def inputs():
    targets=read(INVENTORY)['projects']
    identities=read(E.native/'lineage.json')['identities']
    protected={h for r in identities.values() for h in r['core_rtl_sha256'].values()}
    tops={v['top'] for v in identities.values()}
    layouts={s['odb_hash'] for s in read(SOURCE/'registration.json')['tasks'].values()}
    check(len(targets)>0,'no candidate')
    result={}
    for n,p in sorted(targets.items()):
        check(p['qualified'] is True and p['core_utilization']==80 and
              p['period_ps']==5000 and all(p['pressure'][key]==val for key,val in envelope(5000,p['baseline']).items()),'unqualified')
        group=p['design']
        check(group and group not in {v['design'] for v in result.values()} and p['odb_sha256'] not in layouts
              and p['top'] not in tops and not protected.intersection(p['source_rtl'].values()),
              'shared HDL or design')
        check(all(sha(Path(k))==h for k,h in p['source_rtl'].items()),'changed source')
        for k,a in [('source_odb','odb_sha256'),('floorplan_log','floorplan_sha256'),
                    ('stress_sdc','stress_sdc_sha256'),('cfg','cfg_sha256')]:
            check(sha(Path(p[k]))==p[a], 'input drift '+k)
        protected.update(p['source_rtl'].values())
        layouts.add(p['odb_sha256'])
        tops.add(p['top'])
        c=scene(p)
        check(c.top==p['top'] and c.period_ps==p['pressure']['stress_ps'],'wrong task')
        result[n]=dict(design=group,top=c.top,period=c.period_ps,context=c.binding,odb=p['odb_sha256'],
                       sdc=p['stress_sdc_sha256'],identity=digest(p))
    return result


def scene(p):
    ctx=eda.prepare(p['id'],p['stress_sdc'],source_odb=p['source_odb'],floorplan_log=p['floorplan_log'])
    if not carrying():
        return ctx
    # Keep the existing physical binding only after checking both copies
    # of every renderer against its original digest.
    script_dir=Path(__file__).resolve().parent
    pins={str(PRIOR/'code/memory/scripts'/Path(k).name) if Path(k).parent==script_dir else k:v
          for k,v in ctx.pins}
    check(all(sha(Path(k))==v for k,v in pins.items()),'different physical executor')
    binding=digest([ctx.name,str(ctx.source_odb),str(ctx.sdc),ctx.external,pins])
    return replace(ctx,pins=tuple(sorted(pins.items())),binding=binding)


def carrying():
    return (ROOT/'carry.json').exists()


def carry():
    old=read(PRIOR/'protocol.json')
    check(sha(PRIOR/'protocol.json')==(PRIOR/'protocol.sha256').read_text().strip() and
          old['snapshot']==sha(PRIOR/'snapshot.json') and
          read(PRIOR/'snapshot.json')['revision'].startswith('51a19153') and
          old['scope']==group_profile() and old['menu']==MENU and
          old['inputs']['experience.json']==sha(PRIOR/'experience.json'),'prior drift')
    cells={}
    for n in old['tasks']:
        for arm in ARMS:
            d=PRIOR/'episodes'/f'{n}-{arm}'
            row=read(d/'result.json')
            replies=list((d/'reports').glob('*.response.json'))
            events=row['events']
            check(row['status']=='TECHNICAL' and row['exception']=='IntegrityStop'
                  and row['registration']==sha(PRIOR/'protocol.json') and events[-1]['request']==1
                  and len(replies)==int(arm=='R2G'),'not a covered interruption')
            if replies:
                e=read(replies[0])['error']
                check(e['type']=='invalid_request_error' and "word 'json'" in e['message']
                      and len(events)==1,'unknown incident')
            else:
                check(len(events)==2 and events[0]['decision']['route']=='local'
                      and events[0]==read(d/'feedback-1.json') and events[0]['verified_retained']
                      and not list((d/'reports').glob('*.request.json')),'missing local proof')
            cells[d.name]=dict(attempt=sha(d/'result.json'),online=len(replies),
                 prior_usage='UNKNOWN' if replies else 'NOT_SENT',
                 ledger=sha(d/'reports/resource_ledger.jsonl'))
    log=PRIOR/'phase/resource_ledger.jsonl'
    rows=[json.loads(line) for line in log.read_text().splitlines()]
    settles=[r for r in rows if r['type']=='budget_settle']
    check(len(settles)==3 and all(r['actual']['tokens_in']==r['actual']['tokens_out']=='UNKNOWN'
          and r['actual']['llm_requests']==1 for r in settles)
          and sum(r['type']=='budget_refused' for r in rows)==6,'incident changed')
    save(ROOT/'carry.json',dict(from_registration=sha(PRIOR/'protocol.json'),cells=cells,
         incident_phase_log=sha(log),prior_usage='UNKNOWN',prior_ledger_modified=False,
         rule='One earlier online opportunity set aside in EVERY cell. Two remaining requests per arm. '
              'Only resume the interrupted decision after JSON protocol correction. Reuse measured edits.'))
    check(inputs()==old['tasks'],'changed physical inputs')
    prepare()


def engineering_index(projects):
    index=engineering.compile_study(E.base)
    index['scope']=group_profile()
    index['targets']={n:dict(owner=engineering.identity(p),odb=p['odb_sha256'],
                             period=p['pressure']['stress_ps'],design=p['design'])
                      for n,p in projects.items()}
    for target in index['targets'].values():
        # Reject known overlaps before a worker or any comparison arm starts.
        engineering.view(index,target['owner'],target['odb'])
    return index


def engineering_view(reg,ctx,group,root):
    if not reg.get('engineering_ranking'):
        return []
    name='engineering.json'
    check(reg['joint_planning'] and not reg['carry_prior'] and not reg['formal_launch_allowed']
          and not reg['write_back'] and reg['strict']=='UNKNOWN'
          and reg['inputs'][name]==sha(ROOT/name),'unbound engineering index')
    index=read(ROOT/name)
    target=index['targets'][ctx.name]
    check(index['lineage']==engineering.LINEAGE and index['donors']
          and index['donor_registration']==reg['source_snapshot']==engineering.DONORS,
          'unbound engineering donors')
    check(target['design']==group and target['odb']==root['odb_sha256']
          and target['period']==ctx.period_ps and ctx.binding==root['binding']
          and index['scope']==reg['scope']==group_profile(),'wrong engineering target')
    return engineering.view(index,target['owner'],root['odb_sha256'])


def prepare(*,stream=False,engineering_ranking=True,offline=False):
    snap=validate()
    check(not offline or not (stream or carrying()),'offline smoke requires a fresh fixed history')
    check(not stream or not carrying(),'a stream must start in a new isolated snapshot')
    tasks=inputs()
    pool=acquire()
    for k in ('initial','episodes','phase'):
        (ROOT/k).mkdir()
    files={'experience.json':pool,'phase/budget.json':dict(caps={},reserve={},halt_on_unknown_usage=True),
           'agent-budget.json':episode_budget()}
    engineering_ranking=engineering_ranking and not carrying()
    if engineering_ranking:
        files['engineering.json']=engineering_index(read(INVENTORY)['projects'])
    for key,obj in files.items():
        save(ROOT/key,obj)
        (ROOT/key).chmod(0o400)
    if carrying():
        check(sha(ROOT/'experience.json')==sha(PRIOR/'experience.json'),'experience drift')
        files['carry.json']=None
    plan=dict(tasks=tasks,snapshot=snap,scope=group_profile(),arms=ARMS,
        source_indices=verify_coverage(SOURCE,read(SOURCE/'registration.json')),
        stream_order=sorted(tasks) if stream else [],
        stream_policy=('After all arms finish a design, append every measured TEHM trial to '
                       'the isolated DEV journal for both memory arms. No promotion.' if stream else None),
        source_snapshot=sha(SOURCE/'registration.json'),inventory=sha(INVENTORY),
        inputs={k:sha(ROOT/k) for k in files},menu=MENU,max_online=0 if offline else LIMIT,max_edits=LIMIT,
        joint_planning=not carrying(),engineering_ranking=engineering_ranking,
        temporary_setup_growth=scratch.MAX_GROWTH,
        available_online=0 if offline else LIMIT-int(carrying()),carry_prior=carrying(),offline=offline,
        model='deepseek-flash',implicit_retries=0,
        permits='Only stage-local reversible experiments. No promotion and no signoff edits.',
        conditions='Use a shared measured GRT start per design. Re-measure both views per action. '
                   'Local selection requires matching active failures and at least two distinct positive source IPs. '
                   'R2G solves through the common agent. RECIPE uses exact stage matches by count, then menu order. '
                   'TEHM ranks linked changes. With no qualified local move, ask the same agent if online. '
                   'Stop if clear, on an explicit stop, or at the same edit or online limit. No retries.',
        measurements='Remaining initial corner-check pairs and mean normalized severity, WNS/TNS, area, new faults, '
                   'tokens per actual request, tool seconds. Global-route estimates only. Keep interrupted cases.',
        history='Common execution witnesses. TEHM may also consult separate source-filtered stage pairs for '
                'ranking only. This is a DEV integration, not a matched-history comparison. '
                'New feedback is private to a task until later independent review.',
        formal_launch_allowed=False,strict='UNKNOWN',write_back=False,paper_data=False)
    save(REG,plan)
    (ROOT/'protocol.sha256').write_text(sha(REG)+'\n')
    REG.chmod(0o400)
    (ROOT/'protocol.sha256').chmod(0o400)


def registration():
    reg=read(REG)
    check(sha(REG)==(ROOT/'protocol.sha256').read_text().strip() and validate()==reg['snapshot']
          and reg['menu']==MENU and reg['tasks']==inputs() and reg['inventory']==sha(INVENTORY)
          and reg['joint_planning'] is (not carrying()) and reg['temporary_setup_growth']==scratch.MAX_GROWTH
          and reg['engineering_ranking'] is ('engineering.json' in reg['inputs'])
          and reg['max_online']==(0 if reg['offline'] else LIMIT)
          and reg['available_online']==reg['max_online']-int(carrying())
          and reg['source_indices']==verify_coverage(SOURCE,read(SOURCE/'registration.json'))
          and reg['stream_order'] in ([],sorted(reg['tasks'])) and reg['write_back'] is False
          and reg['formal_launch_allowed'] is False and reg['scope']==group_profile()
          and all(sha(ROOT/k)==h for k,h in reg['inputs'].items()),
          'changed registration')
    return reg


def start(n):
    reg=registration()
    ctx=scene(read(INVENTORY)['projects'][n])
    r=eda.step(ctx,ROOT/'initial'/n,inspect_paths=True)
    state=planner.read_state(r)
    check(r['odb_sha256']==reg['tasks'][n]['odb'] and state['area_ok'],'different base')
    print(n,state,flush=True)


def verify_start(n,ctx):
    d=(PRIOR if carrying() else ROOT)/'initial'/n
    row=read(d/'result.json')
    check(row['out']==str(d) and row['action'] is None and row['odb_sha256']==sha(ctx.source_odb)
          and eda._parent(ctx,row)==d/'trial.odb','wrong start')
    return row


def targets(action):
    """Primary checks addressed by the SS edit, independent of the design."""
    return {'setup':{'SS.setup'},'slew':{'SS.slew','SS.cap'}}[action['op']]


def messages(row,prior,route,remaining):
    """Numeric-only payload, no paths, repository names, approval records, RTL or design IDs."""
    keyset=('setup_ps','setup_count','setup_tns_ps','hold_ps','hold_count','hold_tns_ps','slew','cap')
    state={k:{a:m[a] for a in keyset} for k,m in row['metrics'].items()}
    obj=dict(period_ps=row['period_ps'],retained=state,edits_left=remaining,
             actions=MENU,history=prior)
    if 'hint' in route:
        obj['optional_reference']=route['hint']
    return [dict(role='system',content=(
        'You are the R2G repair agent. Choose one indexed ASAP7 global-route action for the current retained state. '
        'Minimize the remaining violation families, then setup deficit, TNS, endpoint count and area. '
        'All actions use the slow corner SS and recheck SS, FF. slew=repair_design percentages, '
        'cap=0 omits override. setup=repair_timing, margin in ps. Do not repeat a no-op or regressed '
        'action at an unchanged state. Return only JSON {"index":0} using a zero-based menu index, or '
        '{"stop":true} if further work is unlikely to help.')),
        dict(role='user',content=json.dumps(obj,separators=(',',':'),allow_nan=False))]


def decode(reply):
    def unique(pairs):
        check(len(pairs)==len(dict(pairs)), 'duplicate arguments')
        return dict(pairs)
    data=json.loads(reply,object_pairs_hook=unique)
    if type(data) is dict and set(data)=={'stop'} and data['stop'] is True:
        return None
    check(type(data) is dict and set(data)=={'index'} and type(data['index']) is int
          and 0<=data['index']<len(MENU), 'invalid decision')
    return MENU[data['index']]


def verify_head(ctx,head):
    check(eda._parent(ctx,head)==Path(head['odb']) and
          all(sha(Path(k))==h for k,h in ctx.pins),'retained state not intact')


def headroom(ctx,row):
    floor=scalar(ctx.floorplan_log.read_text(), r'^Design area (\d+) um\^2')
    cap=read(E.inputs(ctx.profile)['manifest'])['area']['stdcell']['soft_rel_increase']
    return max(0.,(floor-.5)*(1+cap)/(planner.read_state(row)['area']+.5)-1)


def recovery(ctx,root,retained,trial,local,book,group,reg):
    mid=planner.read_state(trial)
    def allowed(action,observed):
        return (observed==mid and action in MENU and ctx.binding==trial['binding']
                and reg['formal_launch_allowed'] is False and reg['write_back'] is False)
    candidates=planner.recovery_menu(planner.read_state(retained),trial,MENU,book,local,
               group=group,scope=reg['scope'],headroom=headroom(ctx,trial),authorize=allowed)
    return scratch.assess(root,retained,trial,remaining=LIMIT-len(local),
                          headroom=headroom(ctx,retained),candidates=candidates)


def evaluate(folder,ctx,group,arm,reg,events,*,snapshot=None):
    root=verify_start(ctx.name,ctx)
    row=root
    baseline=planner.read_state(root)
    book=[] if arm=='R2G' else (read(ROOT/'experience.json') if snapshot is None else snapshot)
    g=None
    local=[]
    history=[]
    compensation=[]
    calls=0
    pending=None
    isolated_used=False
    joint=reg['joint_planning']
    guidance=engineering_view(reg,ctx,group,root) if arm=='TEHM' else []
    check(not (joint and reg['carry_prior']),'cannot reinterpret a carried decision')
    stop='edit_limit'
    while len(local)<LIMIT:
        verify_head(ctx,row)
        parent=pending[0] if pending else row
        if pending:
            verify_head(ctx,parent)
        state=planner.read_state(parent)
        check(sha(ROOT/'experience.json')==reg['inputs']['experience.json'],'book drift')
        def allowed(action,observed):
            return (observed==state and action in MENU and ctx.binding==parent['binding']
                    and reg['formal_launch_allowed'] is False and reg['write_back'] is False)
        observation=paths.observe(parent['out'],parent) if joint and arm=='TEHM' else None
        if pending:
            offer=recovery(ctx,root,row,parent,local,book,group,reg)
            check(arm=='TEHM' and offer['eligible'] and offer==pending[1],'compensation no longer admissible')
            decision=dict(route='local',action=offer['action'],state=state['state'],isolation=offer)
        else:
            decision=planner.decide(state,MENU,book,local,group=group,scope=reg['scope'],arm=arm,
                    headroom=headroom(ctx,row),authorize=allowed,targets=targets,observation=observation,
                    online_left=reg['available_online']-calls,local_left=LIMIT-len(local),compensation=compensation,
                    engineering=guidance)
        ev=dict(i=len(events)+1,decision=decision,from_odb=parent['odb_sha256'],before=state)
        if observation is not None:
            ev['coupling']=observation
        events.append(ev)
        if decision['route']=='stop':
            stop=decision['reason']
            break
        if decision['route']=='local':
            action=decision['action']
        else:
            check(not reg.get('offline') and calls<reg['available_online'],'no online grant')
            if g is None:
                g=gateway(folder)
            check(g.remaining()==LIMIT-calls and calls<reg['available_online'],'bad grant')
            prompt=messages(row,history,decision,LIMIT-len(local))
            check('JSON' in prompt[0]['content'],'no JSON output instruction')
            calls+=1
            ev['request']=calls
            reply,usage=g.call(prompt,folder/'reports'/f'turn-{calls}',purpose='repair',
                               candidate_generating=True,sampling_override=dict(temperature=0,max_tokens=800))
            ev['usage']=usage
            check(usage.get('repair_turn_id') and g.remaining()==LIMIT-calls,'accounting mismatch')
            try:
                action=decode(reply)
            except (ValueError,TypeError):
                ev['outcome']='invalid_decision'
                history.append(dict(outcome='invalid_decision'))
                continue
            if action is None:
                stop='agent_stop'
                break
        check(allowed(action,state),'unbound action')
        ev['action']=action
        if any(x['action']==action and x['parent']==state['state'] for x in local):
            ev['outcome']='duplicate_not_launched'
            history.append(dict(index=MENU.index(action),outcome=ev['outcome']))
            continue
        verify_head(ctx,row)
        carried=reg['carry_prior'] and not local and arm!='R2G'
        d=folder/f'edit-{len(local)+1}'
        if carried:
            prev=PRIOR/'episodes'/folder.name
            cell=read(ROOT/'carry.json')['cells'][folder.name]
            check(sha(prev/'result.json')==cell['attempt'] and
                  read(prev/'result.json')['events'][0]['decision']==decision,'decision drift')
            d=prev/'edit-1'
            trial=read(d/'result.json')
            check(trial['action']==action and trial['out']==str(d),'carried step differs')
        else:
            trial=eda.step(ctx,d,action=action,parent=parent,inspect_paths=joint)
        ev.update(receipt=str(d.relative_to(PRIOR if carried else ROOT)),carried=carried,cost=trial['cost'])
        check(trial['status']=='MEASURED','unverified execution')
        verify_head(ctx,trial)
        fact=planner.make_fact(group,reg['scope'],root,parent,trial,sha(d/'result.json'))
        result=fact['measurement']
        local.append(fact)
        ev.update(attempt=planner.read_state(trial),feedback=fact,outcome=result['outcome'])
        old=row
        if pending:
            fact['branch_only']=True
            final=scratch.settle(root,row,parent,trial,pending[1])
            ev['settlement']=final
            # Keep the measured physical edge distinct from the compound verdict.
            # Invalid evidence is a technical stop, never a measured loss.
            check(final['reason'] not in ('invalid_evidence','changed_assessment',
                  'wrong_followup','not_offered'),'unverified isolated repair')
            result=final['measurement'] or dict(result,outcome='regression',keep=False)
            pending=None
        elif (joint and arm=='TEHM' and not isolated_used and not result['keep']
              and len(local)<LIMIT and trial['area_ok']):
            ev['offer']=recovery(ctx,root,row,trial,local,book,group,reg)
            if ev['offer']['eligible']:
                pending=(trial,ev['offer'])
                isolated_used=True
        if result['keep']:
            row=trial
            compensation=result['compensation']
        verify_head(ctx,row)
        ev.update(active_odb=row['odb_sha256'],rolled_back=not result['keep'],
                  verified_retained=True,active=planner.read_state(row))
        if 'settlement' in ev:
            # Persist the compound verdict across all later planning calls, even
            # after an invalid reply. The event keeps the original edge evidence.
            local[-1]=planner.sequences.settlement_view(local[-2],fact,ev['settlement'])
        summary=dict(index=MENU.index(action),outcome=result['outcome'],retained=result['keep'],
            trial_setup_ps=trial['metrics']['SS']['setup_ps'],trial_slew=trial['metrics']['SS']['slew'],
            area_delta=result['area_delta'],worsened=result['worsened'],new=result['new'])
        if 'settlement' in ev:
            summary.update(isolated_followup=ev['settlement']['reason'],edge_outcome=ev['outcome'])
        if old is row:
            summary['restored_previous']=True
        history.append(summary)
        save(folder/f'feedback-{len(local)}.json',ev)
        if not ev['active']['deficits']:
            stop='stage_clear'
            break
    check(pending is None,'incomplete isolated trial')
    verify_head(ctx,row)
    end=planner.read_state(row)
    return dict(status='STAGE_CLEAR' if not end['deficits'] else 'RESIDUAL',
        terminal_reason=stop,initial=baseline,final=end,final_odb=row['odb_sha256'],terminal_source=row['out'],
        residual=planner.residual(baseline,end),calls=calls,attempts=len(local),
        local=sum(e['decision']['route']=='local' for e in events),
        rollback=sum(e.get('rolled_back',False) for e in events))


def cell(n,arm,revision=None):
    reg=registration()
    check(bool(reg['stream_order'])==bool(revision),'wrong evaluation mode')
    stream=Stream(sys.modules[__name__],reg) if revision else None
    snapshot=stream.view(n,revision) if stream else None
    ctx=scene(read(INVENTORY)['projects'][n])
    folder=ROOT/'episodes'/f'{n}-{arm}'
    folder.mkdir()
    (folder/'reports').mkdir()
    events=[]
    row=dict(task=n,arm=arm,registration=sha(REG),context=ctx.binding,status='TECHNICAL',prefix=revision,
             strict='UNKNOWN',formal_launch_allowed=False,paper_data=False,write_back=False,events=events)
    t=time.monotonic()
    try:
        row.update(evaluate(folder,ctx,reg['tasks'][n]['design'],arm,reg,events,snapshot=snapshot))
    except Exception as exc:
        row['exception']=type(exc).__name__
        traceback.print_exc()
    finally:
        row['wall_s']=time.monotonic()-t
        save(folder/'result.json',row)
        print(n,arm,row['status'],flush=True)
    return int(row['status']=='TECHNICAL')


def run(mode):
    reg=registration()
    jobs=[]
    for n in reg['tasks']:
        if mode=='initial':
            jobs.append([n])
        else:
            verify_start(n,scene(read(INVENTORY)['projects'][n]))
            jobs.extend([n,a] for a in ARMS)
    check(not any((ROOT/mode).iterdir()),'existing batch')
    def work(job):
        with (ROOT/(mode+'-'+'-'.join(job)+'.log')).open('x') as stream:
            return subprocess.run([sys.executable,'-B',__file__,'_one',*job],cwd=ROOT,
                                  stdout=stream,stderr=subprocess.STDOUT).returncode
    if mode=='episodes' and reg['stream_order']:
        check(not (ROOT/'journal').exists(),'stream already started')
        stream=Stream(sys.modules[__name__],reg)
        rev=stream.seed()
        for n in reg['stream_order']:
            with ThreadPoolExecutor(max_workers=len(ARMS)) as workers:
                codes=list(workers.map(work,[[n,a,rev] for a in ARMS]))
            if any(codes):
                return 1
            rev=stream.publish(n,rev)
        stream.view(None,rev)
        return 0
    with ThreadPoolExecutor(max_workers=9) as workers:
        codes=list(workers.map(work,jobs))
    print(list(zip(jobs,codes)),flush=True)
    return int(any(codes))


if __name__=='__main__':
    os.umask(0o077)
    cmd,*args=sys.argv[1:]
    if cmd in ('prepare','prepare-stream','prepare-no-engineering','prepare-offline') and not args:
        prepare(stream=cmd=='prepare-stream',engineering_ranking=cmd!='prepare-no-engineering',
                offline=cmd=='prepare-offline')
        sys.exit(run('initial'))
    if cmd=='carry' and not args:
        carry()
        sys.exit(0)
    if cmd=='compare' and not args:
        sys.exit(run('episodes'))
    if cmd=='_one' and len(args) in (1,2,3) and args[0] in registration()['tasks']:
        if len(args)==1:
            start(*args)
            sys.exit(0)
        if args[1] in ARMS:
            sys.exit(cell(*args))
    raise SystemExit('prepare | prepare-stream | prepare-no-engineering | prepare-offline | carry | compare')
