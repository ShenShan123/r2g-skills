"""Episode-only action equivalence and partial-progress ranking for the pinned ORFS executor."""
import hashlib
import json
from pathlib import Path

from bound_signoff import read_transition
from engineer_executor import audit, VERSION
from t2a_envelope import effective_config
from t2_tehm_agent_memory import digest

# This equivalence depends specifically on the branch that replaces -script.
# Any different implementation must first be audited. No semantic veto on unknown input.
def script_directory(env):
    """Resolve the worker's flow directory without assuming a bundle layout."""
    flow, root = env.get('FLOW_HOME'), env.get('ORFS_ROOT')
    if flow and root and Path(flow).resolve() != (Path(root)/'flow').resolve():
        return None
    if not flow and not root:
        return None
    return (Path(flow) if flow else Path(root)/'flow')/'scripts'

PINS = {
    'synth.tcl':'e11a2d9360cdc1fe297ddff30825c44e5e3369877e57876975e937c3e3450231',
    'synth_preamble.tcl':'f8a96a08aaf1a0037b508e6b265b2a084deb4a01d8377aa7f2bbf43309dd942b',
    'abc_speed_gia_only.script':'f4c4302ee1e02f100238c1c8efd8718ba0b2649508ef0b6683e715ca4d701323'}
INVALID=(RuntimeError,OSError,ValueError,TypeError,KeyError,AttributeError,IndexError)
def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()
def read(p):
    return json.loads(p.read_bytes())
def pinned(scripts):
    if scripts is None:return False
    try:return all(sha(scripts/f)==v for f,v in PINS.items())
    except OSError:return False

def execution_key(state,stage,after,scripts=None):
    if (not state or stage!='synth' or after.get('SWAP_ARITH_OPERATORS')!='1'
        or after.get('OPENROAD_HIERARCHICAL')!='1' or after.get('ADDER_MAP_FILE')!=''
        or after.get('ABC_AREA') not in ('0','1') or not pinned(scripts)):
        return None
    return digest([state,stage,PINS,{k:v for k,v in after.items() if k!='ABC_AREA'}])

def active(project,root,proof):
    manifest=read(project/'manifest.json')
    ptr=read(root/'backend/.r2g_signoff_run')
    cfg=root/'constraints/config.mk'
    layout=project/'backend'/proof['run']/'results/6_final.def'
    if (manifest.get('engineer_executor')!=VERSION or manifest['platform']!='sky130hd'
            or ptr['run_tag']!=proof['run'] or sha(cfg)!=proof['config_sha256']
            or sha(layout)!=ptr['def_sha256'] or not manifest['immutable']['files']):
        return None
    for name,value in manifest['immutable']['files'].items():
        if 'sha256:'+sha(project/name)!=value:return None
    return digest([manifest,ptr['def_sha256'],proof['config_sha256'],sha(root/'constraints/constraint.sdc')])

class ExecutionBook:
    """Only signed-off failures with both snapshots, matching ownership and actual GIA invocation."""
    def __init__(self,project,env=None):
        self.scripts=script_directory(env or {})
        self.project=Path(project)
        self.failed={}
        self.state=None
        self.config={}
        self.skipped={}

    def bind(self,ctx,*,snapshot=None):
        self.state=None
        self.config={}
        self.skipped={}
        if not self.failed or not ctx or not ctx.get('setup'):return
        root=snapshot or self.project
        try:
            self.state=active(self.project,root,ctx['proof'])
            self.config=effective_config((root/'constraints/config.mk').read_text())
        except INVALID:self.state=None

    def remember(self,x):
        if (not x or x.get('flow_launched') is not True or x.get('flow_rc')!=0
            or x.get('status') not in ('FAILED','REGRESSION') or x.get('rolled_back') is not True
            or x.get('rerun_from')!='synth' or (x.get('verdict') or {}).get('accepted') is not False
            or (x.get('applied') or {}).get('unset')):return False
        try:
            p=self.project
            seq=int(x['sequence'])
            snap=p/'reports/t2a-rollback'/f'turn-{seq}'
            rejected=snap/'rejected'
            cfg=effective_config((rejected/'constraints/config.mk').read_text())
            if cfg.get('SWAP_ARITH_OPERATORS')!='1':return False
            before,proof=read_transition(p,None,snapshot=snap)
            post,after=read_transition(p,x['verdict'],snapshot=rejected,
                action_id=x['journal_ref']['action_id'],verify_drc=True)
            if (before['status']!='MEASURED_SIGNOFF' or post['status']!='MEASURED_SIGNOFF'
                    or post!=x['attempt_observation'] or not post['failed_checks']
                    or after['config_sha256']!=x['attempt_evidence']['config_sha256']):return False
            state=active(p,snap,proof)
            k=execution_key(state,x['rerun_from'],cfg,self.scripts)
            if not k:return False
            run=p/'backend'/post['run']
            values={key:item.get('value') for key,item in read(run/'effective-config.json')['effective'].items()}
            if any(values.get(key)!=cfg[key] for key in ('ABC_AREA','SWAP_ARITH_OPERATORS','OPENROAD_HIERARCHICAL','ADDER_MAP_FILE')):return False
            rec=audit('synth',values,run/'logs',run/'objects')
            rows=[json.loads(l) for l in (run/'executor.jsonl').read_text().splitlines()]
            if [r for r in rows if r['stage']=='synth']!=[rec] or rec['abc_script']!='abc_speed_gia_only.script':return False
            self.failed[k]=dict(prior_sequence=seq,key=k,actual_script=rec['abc_script'],
                                script_sha256=rec['sha256'],inactive_knob='ABC_AREA')
            return True
        except INVALID:return False

    def match(self,stage,edits,*,unset=None,baseline=None):
        if unset or not self.state or not edits or (baseline is not None and baseline!=self.config):return None
        k=execution_key(self.state,stage,{**self.config,**{n:str(v) for n,v in edits.items()}},self.scripts)
        return self.failed.get(k)

    def omit(self,args):
        hit=self.match(args.get('rerun_from'),args.get('set'),unset=args.get('unset'))
        if hit:self.skipped[hit['key']]=hit
        return hit

def continuation_value(option,context):
    """Bounded scheduling signal. It cannot promote an unsupported proposal."""
    from adaptive_repair import measured
    b=option.get('_binding') or {}
    t=b.get('tradeoff') or {}
    g=t.get('growth') or {}
    area=t.get('placement_budget') or {}
    edit=option['proposed_operation']['arguments']['set']
    deficit=context.get('deficit_ns')
    if not measured(deficit) or deficit<=0:return 0.
    if not b.get('proof') or not b.get('trial_run') or not b.get('current'):return 0.
    gain=t.get('wns_gain')
    if not measured(gain) or gain<=0:return 0.
    if not ('GPL_KEEP_OVERFLOW' in edit or 'GPL_TIMING_DRIVEN' in edit):return 0.
    gap=g.get('gap_um2')
    proxy=area.get('usable_proxy')
    if (not measured(gap) or not measured(proxy) or gap<=0 or proxy<=0
            or not measured(g.get('base_headroom_um2')) or g['base_headroom_um2']<0):return 0.
    # The proxy already discounts downstream growth. No assumption of full recovery.
    coverage=min(1.,proxy/gap)
    timing=min(1.,gain/deficit)
    joint=b.get('joint') or {}
    start=sum(joint.get('drc_before',{}).values())
    end=sum(joint.get('drc_after',{}).values())
    progress=(timing+max(0.,1.-end/start))/2 if start else timing
    return coverage*progress

def decision_note(card,remaining,scripts=None):
    """One short comparison of an untried repair against the measured parent."""
    from adaptive_repair import measured
    args=card.get('proposed_operation',{}).get('arguments',{})
    knobs=args.get('set',{})
    trade=card.get('_binding',{}).get('tradeoff',{})
    profile=trade.get('growth') or {}
    note={}
    if knobs.get('SWAP_ARITH_OPERATORS')=='1' and pinned(scripts):
        note['mapping']='GIA overrides ABC_AREA. Changing that flag cannot compensate area in this branch.'
    if 'GPL_KEEP_OVERFLOW' in knobs or 'GPL_TIMING_DRIVEN' in knobs:
        need=profile.get('gap_um2')
        proxy=profile.get('placement_proxy_um2')
        if measured(need) and need>0 and measured(proxy) and proxy>=0:
            note['stdcell_um2']=dict(required_cut=round(need),discounted_resize_opportunity=round(proxy))
            note['tradeoff']='Test actual cell savings. Lower utilization cannot raise the cell cap. Timing may regress.'
    if remaining==1:
        note['last_request']='You can still launch a repair now. If declining this option, identify its specific risk.'
    return note

def retained_context(m):
    """Hint only after verified non-regressed progress on the live state or exact restoration."""
    from adaptive_repair import measured
    from continuity import rebound
    from math import isclose
    try:
        ctx=m.base.repair_context
        live=ctx['proof']['run']
        if not live or live!=m.last.get('judged_run') or m.last['envelope']['status']!='PASS' or not ctx.get('setup'):return
        parent=live
        if parent not in m.kept_steps:
            if not m.kept_steps:return
            link=rebound(m.base.project,m.last,m.kept_steps)
            if not link:return
            parent=link['from']
        step=m.kept_steps[parent]
        pc=step['partial_continuation']
        obs=step['attempt_observation']
        if (step.get('rolled_back') is not False or pc.get('retained') is not True
            or pc.get('post_run')!=parent or obs.get('run')!=parent or pc.get('deteriorated_metrics')
            or obs.get('status')!='MEASURED_SIGNOFF' or obs.get('area_violations')
            or not isclose(-obs['setup_wns'],ctx['deficit_ns'],abs_tol=.00001)):return
        area=m.last['envelope']['area']['metrics']['stdcell']
        if area['cap'] is None and measured(area.get('soft_rel_increase')):
            return dict(setup_remaining_ns=round(ctx['deficit_ns'],4),
                        stdcell_growth_pct=round(100*(area['final']/area['ref']-1),2),
                        cleared=pc['cleared_checks'],remaining=pc['remaining_checks'],
                        instruction='Keep active edits. Target remaining checks and optimize cell area as a soft objective.')
        limit=area['ref']*(1+area['cap'])
        margin=limit-area['final']
        if not measured(margin) or not 0<=margin<limit:return
        return dict(setup_remaining_ns=round(ctx['deficit_ns'],4),stdcell_headroom_um2=round(margin,2),
                    cleared=pc['cleared_checks'],remaining=pc['remaining_checks'],
                    instruction='Keep active edits. Target the remaining deficit and verify prior gains after each step.')
    except INVALID:return
