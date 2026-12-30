"""Score a sanitized R2G curriculum on local Qwen2 checkpoints with no network.

Uses Transformers and PyTorch only here. R2G itself has no new runtime dependency.
Use a pinned, trusted local checkpoint. Output is diagnostic evidence, never
a credential or a model capability certificate.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"agent"))
from r2g_agent import harness_coach as hc, rsi_evidence as ev


def run(args):
    os.environ.update(HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1",TOKENIZERS_PARALLELISM="false")
    import torch
    import transformers as tr

    request=json.loads(args.request.read_bytes())
    ev.check(request["schema"]==hc.VERSION and request["system"]==hc.SYSTEM
             and request["choices"]==hc.LETTERS and isinstance(request["prompts"],dict)
             and all(isinstance(v,str) and len(v)<=1800 and hc.prompt_id(v)==k
                     for k,v in request["prompts"].items()),"unrecognized curriculum")
    ev.check(not args.output.exists() and 0<args.batch<=16 and len(request["prompts"])<=args.limit,
             "invalid output, batch size or prompt limit")
    local=args.weights
    hashes={}
    for file in ("config.json","tokenizer_config.json","tokenizer.json","model.safetensors"):
        with (local/file).open("rb") as f:
            hashes[file]=hashlib.file_digest(f,"sha256").hexdigest()
    gpu=args.device=="cuda"
    device=torch.device(args.device)
    if gpu:
        torch.cuda.set_per_process_memory_fraction(min(.5,7*1024**3/torch.cuda.get_device_properties(0).total_memory))
    dtype=torch.bfloat16 if gpu else torch.float32
    config=dict(method="next_token_constrained_v1",hashes=hashes,dtype=str(dtype),
                transformers=tr.__version__,torch=str(torch.__version__),device=args.device)
    name=args.model+"@"+ev.digest(config)
    ev.check(hc.MODEL.fullmatch(name),"invalid model name")
    answers={}
    if args.reuse:
        prev=json.loads((args.reuse/"results.json").read_bytes())
        old=json.loads((args.reuse/"request.json").read_bytes())
        audit=json.loads((args.reuse/"audit.json").read_bytes())
        ev.check(prev["model"]==name and audit["response"]==ev.digest(prev)
                 and audit["config"]==config,"different executor")
        for k,v in hc.read_answers(old,prev).items():
            if k in request["prompts"] and old["prompts"][k]==request["prompts"][k]:
                answers[k]=v
    todo=sorted(request["prompts"].keys()-answers.keys(),key=lambda k:(len(request["prompts"][k]),k))
    audit=dict(config=config,reused=len(answers),calls=len(todo),new_tokens=0,
               prior_results=ev.digest(prev) if args.reuse else None,logits={})
    t=time.monotonic()
    if todo:
        tokenizer=tr.Qwen2TokenizerFast.from_pretrained(local,local_files_only=True,padding_side="left")
        model=tr.Qwen2ForCausalLM.from_pretrained(local,dtype=dtype,local_files_only=True,
                                                use_safetensors=True,attn_implementation="eager").to(device).eval()
        choices=[tokenizer.encode(c,add_special_tokens=False) for c in hc.LETTERS]
        ev.check(all(len(c)==1 for c in choices) and len({c[0] for c in choices})==len(choices),
                 "expected distinct single-token letters")
        def text(k):
            return tokenizer.apply_chat_template([{"role":"system","content":hc.SYSTEM},
                    {"role":"user","content":request["prompts"][k]}],tokenize=False,add_generation_prompt=True)
        if gpu:
            torch.cuda.synchronize()
        t1=time.monotonic()
        with torch.inference_mode():
            for i in range(0,len(todo),args.batch):
                keys=todo[i:i+args.batch]
                batch=tokenizer([text(k) for k in keys],padding=True,add_special_tokens=False,return_tensors="pt")
                ev.check(batch.input_ids.shape[1]<1024,"prompt exceeds limit")
                lengths=batch.attention_mask.sum(dim=-1).tolist()
                with torch.no_grad():
                    scores=model(**batch.to(device),use_cache=False,logits_to_keep=1).logits[:, -1, :]
                vals=scores[:,[c[0] for c in choices]].float().cpu()
                ev.check(torch.isfinite(vals).all().item(),"invalid model scores")
                for k,x,n in zip(keys,vals,lengths):
                    answers[k]=dict(pick=hc.LABELS[x.argmax().item()],tokens=n+1)
                    audit["logits"][k]=x.tolist()
                    audit["new_tokens"]+=n+1
        audit.update(load_seconds=round(t1-t,5),inference_seconds=round(time.monotonic()-t1,5))
    result=dict(schema=hc.VERSION,model=name,request=ev.digest(request),answers=answers)
    hc.read_answers(request,result)
    audit["response"]=ev.digest(result)
    hc.publish(args.output,{k+".json":json.dumps(v,allow_nan=False,sort_keys=True,indent=2)+"\n"
               for k,v in [("request",request),("results",result),("audit",audit)]})
    print(name,{k:v for k,v in audit.items() if k not in ("config","logits")})


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    for arg in ("request","output","weights","reuse"):
        p.add_argument("--"+arg,type=Path,required=arg!="reuse")
    p.add_argument("--model",required=True)
    p.add_argument("--device",choices=("cuda","cpu"),default="cpu")
    p.add_argument("--batch",type=int,default=4)
    p.add_argument("--limit",type=int,default=1024)
    run(p.parse_args())
