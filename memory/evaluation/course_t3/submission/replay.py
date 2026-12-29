"""Reproduce the course evaluation without modifying the official scorer."""
from pathlib import Path
import sys,os,subprocess,json,csv,hashlib
here=Path(__file__).resolve().parent
root=here.parent
os.chdir(here)
os.environ.update(PYTHONUTF8="1",PYTHONDONTWRITEBYTECODE="1",PYTHONPATH=str(root.parents[1]))
def read(p):
    return json.loads(Path(p).read_text(encoding="utf8"))
def run(*args,mode="full"):
    subprocess.run([sys.executable,str(root/"course.py"),*args],check=True,env=dict(os.environ,T3_MODE=mode))
def summarize():
    rows=[]
    for name in ["compare","family","off"]:
        data=read(name+".json")
        direct=data["direct_top1"]["cases"]
        method=data["method"]["cases"]
        assert len(direct)==len(method)==12
        for a,b in zip(direct,method):
            assert all(a[k]==b[k] for k in ("case_id","experience_id","label","relation"))
            if name=="off": assert a["provided"]==b["provided"]
            rows.append(dict(strategy=name,baseline=a["provided"],**b))
        print(name,data["method"]["metrics"])
    with open("audit.csv","w",encoding="utf-8-sig",newline="") as f:
        w=csv.DictWriter(f,fieldnames=rows[0]);w.writeheader();w.writerows(rows)
    print(read("compare.json")["comparison"])
if __name__=="__main__":
    if "--summary" not in sys.argv:
        for row in (root/"frozen_inputs.sha256").read_text().splitlines():
            checksum,file=row.split(maxsplit=1)
            assert hashlib.sha256((root/file).read_bytes()).hexdigest()==checksum
        cases=read(root/"cases.json")
        src=cases["sources"]
        for key in ["lineage","design"]:
            assert not {i[key] for i in src}&{i[key] for i in cases["targets"]}
        obs=read(root/"observations.json")
        cards=[dict(**i,version=read(root/"config.json")["upstream_commit"],
                    symptom=obs[i["id"]]["diagnostic"],evidence="observations.json#"+i["id"],
                    diff="teacher/patches/"+i["id"]+".diff") for i in src]
        Path("sources.json").write_text(json.dumps(cards,indent=2),encoding="utf8")
        with open("tests.log","w") as f:
            subprocess.run([sys.executable,"test_filter.py"],stderr=f,check=True)
        run("smoke","--out","smoke.json")
        run("baseline","--out","baseline.json","--queries-out","queries.json")
        for mode in ("off","family","full"):
            run("compare","--impl",str(here/"my_method.py"),"--out",
                ("compare" if mode=="full" else mode)+".json",mode=mode)
    summarize()
