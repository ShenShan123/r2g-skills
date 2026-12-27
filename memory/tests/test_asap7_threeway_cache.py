"""Cache checks use synthetic files only. No archived run, EDA or provider is needed."""
import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]/'scripts'
sys.path.insert(0, str(SCRIPTS))
from asap7_sta_audit import read, sha
from asap7_slew_trial import assess_verified, follow_up


def put(path, data):
    path.write_text(json.dumps(data))


def observation(slew):
    row = dict(cap=0, setup_count=0, hold_count=0, setup_ps=40, hold_ps=1, partial=0,
               coverage_warnings=[], inputs=12, outputs=3, async_pins=0, rr_ps=40, ir_ps=50,
               ro_ps=42, io_ps=None, setup_tns_ps=0, hold_tns_ps=0, unannotated=0)
    return dict(total=0, partial=0, other_loads=0, wire_count=0,
                routing=dict(sha={'routed.odb':'a'*64, 'routed.spef':'b'*64},
                             router_errors=0, rounded_area_um2=800),
                metrics=dict(SS=dict(row, slew=slew), FF=dict(row, slew=0)))


@pytest.fixture
def batch(tmp_path, monkeypatch):
    # The real backend loads a private screen at import time.
    binary = tmp_path/'openroad'
    binary.write_text('synthetic tool')
    backend = SimpleNamespace(root=tmp_path, code=tmp_path/'code', inputs=lambda n:dict(binary=binary),
                              counts=lambda text, key:json.loads(text)[key], area_ok=lambda ctx, a:a<900,
                              follow_up=follow_up, assess_verified=assess_verified)
    monkeypatch.setitem(sys.modules, 'asap7_threeway_backend', backend)
    monkeypatch.setitem(sys.modules, 'r2g_memory_eval', SimpleNamespace())
    monkeypatch.setitem(sys.modules, 't2_agent_dispatch', SimpleNamespace(episode_budget=None,OnlineGateway=None))
    spec = importlib.util.spec_from_file_location('dev_cache', SCRIPTS/'asap7_threeway_dev.py')
    dev = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dev)
    (tmp_path/'locks').mkdir()
    (tmp_path/'snapshot.json').write_text('{}')
    src = tmp_path/'episodes/agent-C00001-R2G/trial-1'
    dst = tmp_path/'episodes/local-C00001-TEHM/trial-1'
    before = dict(slew=20, cap=0, setup=0, hold=0, setup_ps=40, hold_ps=1, rounded_area_um2=788)
    after = dict(before, slew=0, rounded_area_um2=800)
    gate = follow_up(before, after, placement_and_incremental_route=True, area_in_scope=True)

    def receipt(folder, label, script, text):
        log = folder/(label+'.log')
        tcl = folder/(label+'.tcl')
        log.write_text(text)
        tcl.write_text(script)
        command = [str(binary), '-no_init', '-no_splash', '-threads', '6', '-exit', tcl.name]
        put(folder/(label+'.receipt.json'), dict(rc=0, inputs_verified=True, command=command,
                                                script_sha256=sha(tcl), log_sha256=sha(log)))

    for folder, cap in ((src, 10), (dst, 0)):
        folder.mkdir(parents=True)
        (folder/'constraint.sdc').write_text('clock')
        (folder/'trial.odb').write_text('same physical state')
        put(folder/'grt.json', dict(action=dict(slew=10, cap=cap), sha256=sha(folder/'trial.odb'),
                                    after=after, area_ok=True, follow=gate))
        receipt(folder, 'trial', f'margin 10 cap {cap}', json.dumps(dict(before=before,after=after,done='TRIAL_DONE')))
    ctx = dict(manifest=dict(task='C00001'), inputs={str(binary):sha(binary)},
               binding=dict(sdc_sha256=sha(src/'constraint.sdc')), baseline=before, reference=observation(20))
    put(dev.BOUND, dict(snapshot=sha(tmp_path/'snapshot.json'), contexts={'C00001':dev.digest(ctx)}))
    (tmp_path/'registration.sha256').write_text(sha(dev.BOUND))

    def finish(context, folder):
        assert folder == src
        for label in ('route','SS','FF','loads'):
            receipt(folder, label, 'test '+label, 'done '+label)
        data = observation(0)
        for name in data['routing']['sha']:
            (folder/name).write_text(name)
            data['routing']['sha'][name] = sha(folder/name)
        result = assess_verified(context['reference'], data, controls_matched=True)
        put(folder/'measured.json',dict(assessment=result, observation=data, strict='UNKNOWN'))
        return result, data

    backend.finish = finish
    initial = dev.post(ctx, src)
    backend.finish = lambda *_:pytest.fail('cache must never reroute the receiving trial')
    pointer, = (tmp_path/'locks').glob('*.json')
    return SimpleNamespace(dev=dev, ctx=ctx, src=src, dst=dst, pointer=pointer, initial=initial, binary=binary)


def test_share_only_downstream_for_equal_layout(batch):
    b = batch
    assert read(b.src/'grt.json')['action'] != read(b.dst/'grt.json')['action']
    assert b.dev.post(b.ctx, b.dst) == b.initial
    assert read(b.dst/'paired-verification.json') == read(b.pointer)
    assert not (b.dst/'route.receipt.json').exists()


@pytest.mark.parametrize('case', [
    'key', 'odb', 'context', 'proof', 'source', 'binary', 'snapshot', 'reference',
    'src_grt', 'dst_grt', 'dst_db', 'src_db', 'both_sdc', 'trial_log', 'gate',
    'route_tcl', 'route_cmd', 'changed_receipt', 'physical_output', 'verdict'
])
def test_reject_stale_or_wrong_cache(batch, case):
    b = batch
    rec = read(b.pointer)
    if case in ('key', 'odb', 'context', 'proof'):
        rec[case] = '9'*64
    elif case == 'source':
        rec['source'] = 'episodes/agent-C00002-R2G/trial-1'
    elif case == 'binary':
        b.binary.write_text('different binary')
    elif case == 'snapshot':
        (b.dev.R/'snapshot.json').write_text('changed')
    elif case == 'reference':
        b.ctx['reference']['metrics']['SS']['slew'] += 1
    elif case in ('src_grt','dst_grt','gate'):
        g = (b.src if case == 'src_grt' else b.dst)/'grt.json'
        row = read(g)
        if case == 'gate':
            row['follow']['next_step'] = 'restore_and_review'
        else:
            row['sha256'] = '9'*64
        put(g, row)
    elif case in ('dst_db', 'src_db'):
        ((b.dst if case == 'dst_db' else b.src)/'trial.odb').write_text('different physical state')
    elif case == 'both_sdc':
        for folder in (b.src, b.dst):
            (folder/'constraint.sdc').write_text('same changed SDC')
    elif case == 'trial_log':
        (b.dst/'trial.log').write_text('bad')
    elif case == 'route_tcl':
        (b.src/'route.tcl').write_text('changed')
    elif case in ('route_cmd', 'changed_receipt'):
        path = b.src/'route.receipt.json'
        row = read(path)
        if case == 'route_cmd':
            row['command'][4] = '12'
        else:
            row['wall_s'] = 1234
        put(path, row)
    elif case == 'physical_output':
        (b.src/'routed.spef').write_text('changed')
    elif case == 'verdict':
        path = b.src/'measured.json'
        row = read(path)
        row['assessment']['residual'] = 1
        put(path, row)
        rec['proof'] = sha(path)
    put(b.pointer, rec)
    with pytest.raises(ValueError):
        b.dev.post(b.ctx, b.dst)
    assert not (b.dst/'paired-verification.json').exists()
