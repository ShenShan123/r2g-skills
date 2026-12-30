import json, sys, os
from pathlib import Path

import pytest
from r2g_agent import process_memory as mem
from r2g_agent.pipeline import Pipeline
from r2g_agent.jobs import JobStore

@pytest.mark.parametrize('s',[None, '', '0','123','20480'])
def test_limit(s):
    assert mem.limit_mib(s)==(int(s) if s and s!='0' else None)


@pytest.mark.parametrize('s',['-1',' 30','1.5','true','9e9','4GB','0 ', '2147483647'])
def test_bad_limit(s):
    with pytest.raises(ValueError):mem.limit_mib(s)


def test_identity_and_descendant(tmp_path):
    def proc(pid, start, children):
        p=tmp_path/str(pid)
        t=p/'task'/str(pid)
        t.mkdir(parents=True)
        (t/'children').write_text(children)
        (p/'stat').write_text(f'{pid} (a) a) S '+'0 '*18+str(start))
        (p/'statm').write_text('100000 '+str(1 if pid==10 else 100000))
    proc(10,44,'11 15 13')
    proc(13,45,'')
    assert not mem.excess(10,'22',5,root=tmp_path)
    assert mem.excess(10,'44',5,root=tmp_path)['pid']==13
    assert mem.excess(10,'44',20000,root=tmp_path) is None


def test_real_child_gets_stopped(tmp_path,monkeypatch):
    # Bounded dummy, never an EDA process. The stage command tries to
    # override its own limit. An unrelated process must not be signalled.
    store=JobStore()
    jid=store.create_job('m',{},[{'name':'dut'}])
    path=tmp_path/'out'
    path.mkdir()
    p=Pipeline(store,ingest=False,min_free_gb=0,stage_timeout=10)
    child=tmp_path/'child.py'
    child.write_text('import time\nx=bytearray(64*1024*1024)\ntime.sleep(5)\n')
    monkeypatch.setenv(mem.ENV,'44')
    try:
        with pytest.raises(mem.ProcessMemoryExceeded):
            p._sh(jid,'dut','repair',['bash','-c','"$1" "$2" & wait','dummy',sys.executable,str(child)],
                  path,env={mem.ENV:'0'})
        record=json.loads((path/'agent_logs/memory_limit.jsonl').read_bytes())
        assert record['stage']=='repair' and record['rss_bytes']>44*2**20 and record['cpu_s']>=0
        stat=Path('/proc')/str(record['pid'])/'stat'
        assert not stat.is_file() or stat.read_text().rsplit(')',1)[1].split()[0]=='Z'
        assert not p._procs
    finally:
        p.pool.shutdown()

def test_loop_warnings_are_messages_not_net_counts(tmp_path):
    assert mem.loop_warnings(tmp_path) is None
    (tmp_path/'logs').mkdir()
    log=tmp_path/'logs/1_2_yosys.log'
    log.write_text('No logic loop detected\n')
    assert mem.loop_warnings(tmp_path)==0
    log.write_text('Warning: found logic loop in module xx:\n'*2)
    assert mem.loop_warnings(tmp_path)==2


def test_timeout_cpu_is_not_carried_into_next_command(tmp_path):
    import resource
    def child():
        r=resource.getrusage(resource.RUSAGE_CHILDREN)
        return r.ru_utime+r.ru_stime
    log=[]
    class Capture:
        def observe_command(self, key, stage, cmd, elapsed, rc):
            log.append((child(),rc))

    store=JobStore()
    jid=store.create_job('t',{},[{'name':'dut'}])
    path=tmp_path/'work'
    path.mkdir()
    p=Pipeline(store,ingest=False,min_free_gb=0)
    p._recorder=Capture()
    try:
        before=child()
        cmd=[sys.executable,'-c','while True:pass']
        assert p._sh(jid,'dut','repair',cmd,path,timeout=.55)==124
        peak,rc=log[0]
        assert rc==124 and peak>before and abs(child()-peak)<.005
        assert p._sh(jid,'dut','repair',['true'],path)==0
        assert log[-1][1]==0
    finally:
        p.pool.shutdown()


def test_interrupted_tree_counts_only_current_children_once(tmp_path):
    def proc(pid, parent, start, children, times):
        p = tmp_path/str(pid)
        t = p/'task'/str(pid)
        t.mkdir(parents=True)
        (t/'children').write_text(children)
        fields = ['S',str(parent)]+['0']*9+list(map(str,times))+['0']*4+[str(start)]
        (p/'stat').write_text(f'{pid} (mis)leading) '+' '.join(fields))
    proc(10, 1, 42, '14 14 16 19', [1,2,3,4])
    proc(14,10, 56, '', [5,6,7,8])
    proc(16,88, 21, '', [100,200,0,0])
    assert not mem.interrupted_cpu(10, '22',root=tmp_path)
    got = mem.interrupted_cpu(10,'42',root=tmp_path)
    assert got == dict(n=2,hz=os.sysconf('SC_CLK_TCK'),ticks=36)


def test_killed_shell_can_report_live_checker_cpu(tmp_path):
    store=JobStore()
    jid=store.create_job('m',{},[{'name':'dut'}])
    path=tmp_path/'out'
    path.mkdir()
    p=Pipeline(store,ingest=False,min_free_gb=0)
    observations={}
    p._interruption_observer=observations.__setitem__
    try:
        cmd=['bash','-c','"$1" -c "while True:pass" & wait','dummy',sys.executable]
        assert p._sh(jid,'dut','signoff',cmd,path,timeout=.7)==124
        sample,=observations.values()
        assert sample['n']>=2 and sample['ticks']>0 and sample['hz']>0
        assert p._sh(jid,'dut','signoff',['true'],path)==0
        assert len(observations)==1
        assert not p._procs
    finally:
        p.pool.shutdown()
