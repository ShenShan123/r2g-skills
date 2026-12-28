"""Advisory overlap of failing SS setup paths with active electrical violations.

All counters refer to distinct setup endpoints. Shared context is not a causal
claim. An unbound or ambiguous relationship is never a measured absence.
"""
from hashlib import sha256
from pathlib import Path
import math
import re

from asap7_sta_audit import check, read, sha

UNKNOWN = 'UNKNOWN'


def inline():
    """Append before FEEDBACK_DONE in the SS view only. No extra STA launch."""
    return r"""
catch {
    set joint_n [sta::endpoint_violation_count max]
    if {$joint_n > 0 && $joint_n < 10000} {
        report_checks -path_delay max -slack_max 0 -group_path_count [expr {$joint_n + 1}] -endpoint_path_count 1 -format json -digits 6 > joint-paths.json
        set joint_file [open joint-bindings.tsv w]
        try {
            foreach joint_net [[ord::get_db_block] getNets] {
                set joint_sources {}
                set joint_pins {}
                foreach jt [$joint_net getITerms] {
                    set ji [[$jt getInst] getName]
                    set jm [$jt getMTerm]
                    lappend joint_pins "$ji/[$jm getName]"
                    if {[$jm getIoType] eq "OUTPUT"} {
                        lappend joint_sources $ji
                    } elseif {[$jm getIoType] ne "INPUT"} {
                        lappend joint_sources ?
                    }
                }
                foreach jt [$joint_net getBTerms] {
                    lappend joint_pins [$jt getName]
                    if {[$jt getIoType] ne "OUTPUT"} {lappend joint_sources ?}
                }
                set joint_driver ?
                if {[llength $joint_sources] == 1} {set joint_driver [lindex $joint_sources 0]}
                foreach jp $joint_pins {
                    puts $joint_file [join [list $jp [$joint_net getName] $joint_driver] "\t"]
                }
            }
            puts $joint_file END
        } finally {close $joint_file}
    }
}
"""

_ERRORS = (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError)


def _empty(row, status=UNKNOWN):
    value = 0 if status == 'NOT_APPLICABLE' else UNKNOWN
    fields = ('pins', 'nets', 'drivers', 'edge', 'other_edge', 'indirect')
    row=row if isinstance(row,dict) else {}
    return dict(status=status, binding=row.get('binding'), layout=row.get('odb_sha256'),
                endpoints=value, checks={k: dict.fromkeys(fields,value) for k in ('SS.slew','SS.cap')})


def _violations(metrics, text):
    def one(pattern):
        item, = re.findall(pattern, text, re.M)
        return item
    check(text.rstrip().endswith('FEEDBACK_DONE') and text.count('FEEDBACK_DONE')==1 and one(r'^ time (\S+)$')=='1ps'
          and one(r'^ capacitance (\S+)$')=='1fF', 'incomplete SS or wrong units')
    counts = list(map(int,one(r'^DRV view (.*)$').split()))
    keys = ('slew','cap','setup_count','hold_count','instances')
    check(all(type(metrics[k]) is int and metrics[k]>=0 for k in keys)
          and counts==[metrics[k] for k in keys], 'SS count mismatch')
    for code,field in [('max','setup'),('min','hold')]:
        for prefix,suffix in [('worst slack','_ps'),('tns','_tns_ps')]:
            actual=float(one(r'^'+prefix+' '+code+r' (\S+)$'))
            check(math.isfinite(actual) and actual==metrics[field+suffix], 'SS metric mismatch')
        n=metrics[field+'_count']
        check((n>0)==(metrics[field+'_ps']<0)==(metrics[field+'_tns_ps']<0)
              and metrics[field+'_tns_ps']<=0, 'inconsistent slack')
    kinds={'max slew':'slew','max capacitance':'cap'}
    seen=set()
    violations={'slew':{},'cap':{}}
    kind=None
    for line in text.splitlines():
        if line in kinds:
            kind=kinds[line]
            check(kind not in seen,'duplicate table')
            seen.add(kind)
        elif '(VIOLATED)' in line:
            pin,limit,actual,slack,flag=line.split()
            limit,actual,slack=map(float,(limit,actual,slack))
            check(kind and flag=='(VIOLATED)' and pin not in violations[kind]
                  and 0<limit<actual and slack<0 and abs(limit-actual-slack)<.001,'bad violation')
            violations[kind][pin]=limit
    check(all(len(v)==metrics[k] for k,v in violations.items()),'missing violations')
    return violations


def _error(x):
    # OpenSTA JSON uses four significant digits in SI units, even with -digits 6.
    return .5001*10**(math.floor(math.log10(abs(x)))-3) if x else 0.


def _paths(metrics, data, bindings):
    seen=set()
    paths=[]
    slacks=[]
    pin_nets={}
    for r in data['checks']:
        path=r['source_path']
        endpoint=r['endpoint']
        output=(r['type']=='output_delay' and r.get('target_clock')=='core_clk'
                and path[-1]['instance']=='' and endpoint in bindings and '/' not in endpoint)
        check(isinstance(endpoint,str) and endpoint and (r['type']=='check' or output)
              and r['path_type']=='max' and r['path_group']=='core_clk'
              and r['startpoint']==path[0]['pin'] and endpoint==path[-1]['pin']
              and endpoint not in seen and type(r['slack']) in (int,float)
              and -1<r['slack']<0, 'wrong path')
        seen.add(endpoint)
        slacks.append(r['slack']*1e12)
        for p in path:
            pin=p['pin']
            check(isinstance(pin,str) and pin and isinstance(p['instance'],str)
                  and (not p['instance'] or pin.startswith(p['instance']+'/')), 'pin identity')
            net=p.get('net')
            if net:
                check(isinstance(net,str) and pin_nets.setdefault(pin,net)==net,'net conflict')
                if pin in bindings:
                    check(bindings[pin]['net']==net,'wrong pin binding')
            for key in ('slew','capacitance'):
                if key in p:
                    check(type(p[key]) in (int,float) and 0<=p[key]<1,'not SI')
        paths.append(path)
    check(len(paths)==metrics['setup_count'] and
          abs(min(slacks)-metrics['setup_ps'])<=_error(min(slacks))+1e-6 and
          abs(sum(slacks)-metrics['setup_tns_ps'])<=sum(map(_error,slacks))+1e-5*len(paths),
          'slack mismatch')
    return paths,pin_nets


def _overlap(paths, kind, limits, bindings, pin_nets):
    nets=set()
    drivers=set()
    for pin in limits:
        record=bindings.get(pin,{})
        nets.add(record.get('net') or pin_nets.get(pin) or None)
        drivers.add(record.get('driver') or None)
    hits={key:set() for key in ('pins','nets','drivers','edge','other_edge','indirect')}
    unknown=set()
    key,scale=('slew',1e12) if kind=='slew' else ('capacitance',1e15)
    for i,path in enumerate(paths):
        pins=[p for p in path if p['pin'] in limits]
        network={p.get('net') or bindings.get(p['pin'],{}).get('net') or None for p in path}
        inst={p['instance'] for p in path if p['instance']}
        if (nets & network)-{None}:
            hits['nets'].add(i)
        elif limits and (None in nets or None in network):
            unknown.add('nets')
        if drivers & inst:
            hits['drivers'].add(i)
        elif None in drivers:
            unknown.add('drivers')
        if not pins:
            if i in hits['nets'] or i in hits['drivers']:
                hits['indirect'].add(i)
            elif limits and (None in nets or None in network or None in drivers):
                unknown.add('indirect')
            continue
        hits['pins'].add(i)
        ambiguous=False
        for p in pins:
            if key not in p:
                ambiguous=True
                continue
            value=p[key]*scale
            delta=value-limits[p['pin']]
            tolerance=_error(value)+.000005
            if delta>tolerance:
                hits['edge'].add(i)
                break
            if delta>=-tolerance:
                ambiguous=True
        else:
            if ambiguous:
                unknown.update(('edge','other_edge'))
            else:
                hits['other_edge'].add(i)
    result={k:len(v) for k,v in hits.items()}
    for field in sorted(unknown):
        result[field+'_min']=result[field]
        result[field]=UNKNOWN
    return result


def from_reports(row, ss_text, path_json, bindings=None):
    """Count failing endpoints by overlap. Caller binds offline inputs to the same layout.

    edge counts a direct pin whose reported path transition (or path load for
    capacitance) exceeds the limit. other_edge means only below-limit direct
    matches. Neither infers polarity. indirect excludes direct pin matches.
    """
    try:
        check(row['status']=='MEASURED' and isinstance(row['binding'],str) and row['binding']
              and isinstance(row['odb_sha256'],str) and row['odb_sha256']
              and row['placement_ok'] is True,'unbound SS')
        if 'SS.log' in row.get('artifacts',{}):
            check(sha256(ss_text.encode()).hexdigest()==row['artifacts']['SS.log'],'wrong SS log')
        metrics=row['metrics']['SS']
        limits=_violations(metrics,ss_text)
        if not metrics['setup_count']:
            check(not path_json or not path_json['checks'],'unexpected paths')
            return _empty(row,'NOT_APPLICABLE')
        bindings={} if bindings is None else bindings
        for pin,record in bindings.items():
            check(isinstance(pin,str) and pin and isinstance(record['net'],str) and record['net']
                  and (record.get('driver') is None or isinstance(record['driver'],str)), 'invalid map')
        paths,pin_nets=_paths(metrics,path_json,bindings)
        checks={'SS.'+k:_overlap(paths,k,v,bindings,pin_nets) for k,v in limits.items()}
        return dict(status='MEASURED',binding=row['binding'],layout=row['odb_sha256'],
                    endpoints=len(paths),checks=checks)
    except _ERRORS:
        return _empty(row)


def _bindings(path):
    lines=path.read_text().splitlines()
    check(lines.pop()=='END','incomplete map')
    records={}
    for line in lines:
        pin,net,driver=re.sub(r'\\([\[\]])', r'\1',line).split('\t')
        check(pin and net and pin not in records,'ambiguous pin')
        records[pin]=dict(net=net,driver=driver if driver!='?' else None)
    return records


def _utilization(directory, row, slow):
    """Only use the same measured occupancy in both sealed reports."""
    try:
        fast=(directory/'FF.log').read_bytes()
        if sha256(fast).hexdigest()!=row['artifacts']['FF.log']:
            return None
        pattern=r'^Design area (\d+) um\^2 (\d+)% utilization\.$'
        values=re.findall(pattern,slow,re.M)
        if len(values)!=1 or values!=re.findall(pattern,fast.decode(),re.M):
            return None
        area,percent=map(int,values[0])
        if 0<percent<100 and all(row['metrics'][corner]['rounded_area_um2']==area for corner in ('SS','FF')):
            return percent/100
    except _ERRORS:
        pass
    return None


def observe(directory, row):
    """Use only the primary SS receipt and sidecars sealed with this exact layout."""
    d=Path(directory).resolve()
    try:
        check(str(d)==row['out'] and str(d/'trial.odb')==row['odb']
              and sha(d/'trial.odb')==row['odb_sha256'] and read(d/'result.json')==row,
              'wrong parent')
        files=['SS.receipt.json','SS.tcl','SS.log','inputs.json']
        if row['metrics']['SS']['setup_count']:
            files+=['joint-paths.json','joint-bindings.tsv']
        check(all(sha(d/name)==row['artifacts'][name] for name in files),'stale files')
        receipt=read(d/'SS.receipt.json')
        check(read(d/'inputs.json')['binding']==row['binding'] and receipt['rc']==0
              and receipt['inputs_verified'] is True and receipt['command'][-1]=='SS.tcl'
              and receipt['log_sha256']==row['artifacts']['SS.log']
              and receipt['script_sha256']==row['artifacts']['SS.tcl'],'SS identity')
        log=(d/'SS.log').read_text()
        if not row['metrics']['SS']['setup_count']:
            return from_reports(row,log,None)
        check(inline().strip() in (d/'SS.tcl').read_text(),'wrong inline producer')
        result=from_reports(row,log,read(d/'joint-paths.json'),_bindings(d/'joint-bindings.tsv'))
        if result['status']=='MEASURED':
            result['utilization']=_utilization(d,row,log)
        return result
    except _ERRORS:
        return _empty(row)
