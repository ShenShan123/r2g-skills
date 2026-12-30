"""Offline CPU Qwen adapter for paid-history playbook proposals."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"agent"))
from r2g_agent import harness_editor31 as editor, rsi_evidence as ev


def infer(payload,model_id,prepare):
    start=time.monotonic()
    text=editor.prompt(payload)
    prefill,pick=prepare(text)
    ev.check(type(prefill) is int and 0 < prefill <= 1024,"invalid prefill count")
    code,program=editor.generate(pick)
    answer=dict(model=model_id,request=payload["request"],prompt=ev.digest([editor.SYSTEM,text]),
                prefill=prefill,tokens=prefill+len(code),seconds=time.monotonic()-start,
                code=code,program=program)
    answer["receipt"]=ev.digest(answer)
    editor.accept(payload,answer,model=model_id)
    return answer


def run(args):
    os.environ.update(HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1",
                      TOKENIZERS_PARALLELISM="false",CUDA_VISIBLE_DEVICES="")
    tasks=json.loads(args.input.read_bytes())
    ev.check(type(tasks) is dict and 0 < len(tasks) <= 64 and not args.output.exists(),
             "empty, too many tasks or existing result")
    for payload in tasks.values():
        editor.prompt(payload)
    import torch
    import transformers as tr
    start=time.monotonic()
    hashes={}
    for filename in sorted(editor.FILES):
        with (args.weights/filename).open("rb") as f:
            hashes[filename]=hashlib.file_digest(f,"sha256").hexdigest()
    identity=args.name+"@"+ev.digest(hashes)
    tok=tr.Qwen2TokenizerFast.from_pretrained(args.weights,local_files_only=True)
    model=tr.Qwen2ForCausalLM.from_pretrained(args.weights,local_files_only=True,dtype=torch.float32,
                                             attn_implementation="eager",use_safetensors=True).cpu().eval()
    ids={c:tok.encode(c,add_special_tokens=False) for c in editor.ALPHABET}
    ev.check(all(len(x)==1 for x in ids.values()) and len(set(i[0] for i in ids.values()))==len(ids),
             "unexpected alphabet")

    def prepare(prompt):
        text=tok.apply_chat_template([dict(role="system",content=editor.SYSTEM),
             dict(role="user",content=prompt)],tokenize=False,add_generation_prompt=True)
        x=tok(text,add_special_tokens=False,return_tensors="pt").input_ids
        cache=None
        def pick(choices):
            nonlocal x,cache
            y=model(input_ids=x,past_key_values=cache,use_cache=True,logits_to_keep=1)
            cache=y.past_key_values
            logits=y.logits[0,-1,[ids[c][0] for c in choices]]
            ev.check(torch.isfinite(logits).all().item(),"nonfinite logits")
            char=choices[logits.argmax().item()]
            x=torch.tensor([ids[char]])
            return char
        return x.shape[1],pick

    setup=time.monotonic()-start
    with torch.inference_mode():
        answers={k:infer(task,identity,prepare) for k,task in tasks.items()}
    result=dict(request=ev.digest(tasks),model=identity,hashes=hashes,setup_s=setup,
                torch=str(torch.__version__),transformers=tr.__version__,device="cpu",precision="fp32",
                calls=len(answers),tokens=sum(t["tokens"] for t in answers.values()),answers=answers)
    result["receipt"]=ev.digest(result)
    editor.verify(tasks,result,model=identity,weights=hashes)
    with os.fdopen(os.open(args.output,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600),"w") as f:
        json.dump(result,f,allow_nan=False,sort_keys=True,indent=2)
    print(identity,result["tokens"],[(k,r["code"]) for k,r in answers.items()])


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--input",type=Path,required=True)
    p.add_argument("--weights",type=Path,required=True)
    p.add_argument("--name",required=True)
    p.add_argument("--output",type=Path,required=True)
    run(p.parse_args())
