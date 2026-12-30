"""A single isolated challenger. A rejected child never becomes an incumbent."""
from __future__ import annotations
from contextlib import nullcontext
from pathlib import Path
import time

from . import (harness_portfolio52 as p, harness_forge as forge,
               harness_policy35 as policy, harness_timing36 as timing,
               rsi_evidence as ev)
from .rsi_evidence import check


def pad_config(text, path, hook):
    """Exchange the original gap treatment for one site of detailed padding."""
    gap = p.signoff_scripts()/"flow/orfs_hooks"/p.GAP
    block = f"export POST_GLOBAL_ROUTE_TCL = {gap}\nexport R2G_GAP_MODE = even\n"
    check(text.count(block)==1 and "CELL_PAD_IN_SITES_DETAIL_PLACEMENT" not in text
          and "PRE_GLOBAL_ROUTE_TCL" not in text, "expected a single gap-close treatment")
    text=text.replace(block, "export CELL_PAD_IN_SITES_DETAIL_PLACEMENT = 1\n")
    check("POST_GLOBAL_ROUTE_TCL" not in text and "R2G_GAP_MODE" not in text, "unexpected post-hook")
    if hook:
        text+=f"export PRE_GLOBAL_ROUTE_TCL = {path/'constraints'/p.branch.HOOK}\n"
    return text


def execute(pipe, jid, top, origin, path, target, original, physical, ticket, arm, *, deadline, audit):
    """Reuse the exact post-edit CTS for a pure route edit. Rebuild if placement changes."""
    p.native.site()
    p.native.check_environment()
    start=time.monotonic()
    signed=p.branch._signed(path,physical,125)
    check(p.native.observe(origin)==original and ticket['layout']==physical['metrics']['gds']
          and ticket['original']==original['metrics']['gds'], 'unexpected input')
    incumbent=physical if ticket['kept'] else original
    action=arm['plan']['selected']
    pad=ticket['mode']=='pad'
    check(action and (pad or action!='pad_only'), 'missing alternative')
    program=None if action=='pad_only' else arm['proposal']['programs'][action]
    hook=forge.tcl(program) if program else None
    if hook:
        policy.require_timing_edit('PRE_GLOBAL_ROUTE_TCL',p.branch.HOOK,hook=hook)
    row=dict(action=action, ticket=ev.digest(ticket), hook=timing.digest(hook) if hook else None,
             verified=False, screened=False, accepted=False, restored=False, error=None,
             risks=[], audit_requested=audit, gain=0.)
    branch=target if pad else path
    with (nullcontext() if pad else p.native.reversible(path)):
        try:
            if pad:
                config=pad_config(p.clone(origin,target,original),target,hook)
                if hook:
                    with (target/'constraints'/p.branch.HOOK).open('x') as f:f.write(hook)
                (target/'constraints/config.mk').write_text(config)
                before=set()
                env={}
            else:
                before=set((path/'backend').glob('RUN_*'))
                if ticket['mode']=='route_gap':
                    # Authorize only the exact post-route treatment produced
                    # by primary(). The new timing intervention runs BEFORE GRT.
                    from . import harness_gap52 as gap
                    src=(origin/'constraints/config.mk').read_text().replace(str(origin),str(path))
                    base=p.materialize(src,original['metrics'])
                    name=path/'constraints'/p.branch.HOOK
                    check(base==(path/'constraints/config.mk').read_text() and base.count(gap.EVEN)==1
                          and name.resolve()==name and not name.exists(), 'unknown gap program')
                    env=gap.anchor(path,physical,top)
                    with name.open('x') as f:f.write(hook)
                    text=hook
                    config=base+f"\nexport PRE_GLOBAL_ROUTE_TCL = {name}\n"
                    (path/'constraints/config.mk').write_text(config)
                else:
                    text, config, env=p.branch._install(path,physical,program)
                check(text==hook, 'changed route script')
                row.update(cts=env['RSI50_ODB'],cts_sdc=env['RSI50_SDC'])
                p.native.isolate_signoff(path)
            row['config']=config
            p.invoke(pipe,jid,top,branch,deadline,"repair",env)
            folder,=set((branch/'backend').glob('RUN_*'))-before
            check(not folder.is_symlink() and (branch/'constraints/config.mk').read_text()==config,
                  'changed config or linked output')
            if not pad:
                timing.verify_route(path,folder,physical,p.branch.HOOK,hook)
                if ticket['mode']=='route_gap':
                    raw=p.ph._read(folder/'flow.log')
                    check(raw.count(b'R2G_GAP_CLOSE mode=even pad=0')==1 and
                          raw.index(b'R2G_ECO_END')<raw.index(b'R2G_GAP_CLOSE mode=even pad=0'),
                          'wrong order of timing and gap edits')
            else:
                raw=p.ph._read(folder/'flow.log')
                check(raw.count(b'R2G_ECO_BEGIN')==raw.count(b'R2G_ECO_END')==int(bool(hook))
                      and b'R2G_GAP_CLOSE' not in raw and (not hook or
                      p.ph._read(branch/'constraints'/p.branch.HOOK)==hook.encode()), 'wrong combination')
            screen=p.native._screen_timing(folder,original,incumbent)
            row['screen']=screen
            if screen['risks'] and not audit:
                row.update(screened=True,risks=screen['risks'])
            else:
                p.invoke(pipe,jid,top,branch,deadline,'signoff')
                actual=p.native.observe(branch)
                check(actual['run']==folder.name and
                      all(actual['metrics'][k]==v for k,v in screen['observed'].items()), 'stale timing')
                proof=p.branch._signed(branch,actual,125)
                check(signed['edges_ps']==proof['edges_ps'],'changed clocks')
                decision=p.compare(original,incumbent,actual)
                row.update(signed=proof,candidate=actual,decision=decision)
                row['audit']=p.crosscheck(pipe,jid,top,branch,actual,deadline)
                check(row['audit']['ok'] and time.monotonic()<=deadline,'invalid independent STA or late')
                row.update(verified=True,**decision)
        except (OSError,KeyError,TypeError,ValueError,IndexError,AttributeError) as exc:
            row.update(error=repr(exc)[:300],risks=['unverified'])
    check(p.native.observe(path)==physical and p.native.observe(origin)==original, 'failed restoration')
    if time.monotonic()>deadline:
        row.update(error='deadline',accepted=False,verified=False,screened=False,gain=0.,risks=['late'])
    row.update(restored=True,seconds=time.monotonic()-start)
    return dict(row,proof=ev.digest(row))
