"""Local two-pass diagnosis and restricted ECO generator. No EDA or network."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"agent"))
from r2g_agent import harness_rescue as rescue, rsi_evidence as ev


def infer(task, model_id, decode,*,reverse=False):
    start = time.monotonic()
    diagnostic = rescue.diagnostic(task)
    role, first = decode(diagnostic, set(rescue.ROLES))
    ev.check(type(first) is int and 0<first<=1024, "invalid diagnosis cost")
    prompt, pool, _ = rescue.options(task, role,reverse=reverse)
    code, second = decode(prompt, set(pool))
    ev.check(type(second) is int and 0<second<=1024, "invalid generation cost")
    result = dict(model=model_id, request=task["request"], role=role, code=code,
                  tokens=first+second, seconds=time.monotonic()-start,
                  prompts=ev.digest([rescue.SYSTEM,diagnostic,prompt]))
    rescue.check_answer(task,result,model=model_id,token_cap=2048,reverse=reverse)
    return result


def run(a):
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                      TOKENIZERS_PARALLELISM="false", CUDA_VISIBLE_DEVICES="")
    import torch
    import transformers as tr
    start=time.monotonic()
    tasks=json.loads(a.input.read_bytes())
    ev.check(0<len(tasks)<=32 and not a.output.exists(),"empty, too many tasks or existing result")
    hashes={}
    for filename in ("config.json","tokenizer.json","tokenizer_config.json","model.safetensors"):
        with (a.weights/filename).open("rb") as f:
            hashes[filename]=hashlib.file_digest(f,"sha256").hexdigest()
    model_id=a.name+"@"+ev.digest(hashes)
    tok=tr.Qwen2TokenizerFast.from_pretrained(a.weights,local_files_only=True)
    model=tr.Qwen2ForCausalLM.from_pretrained(a.weights,local_files_only=True,dtype=torch.float32,
                                             attn_implementation="eager",use_safetensors=True).cpu().eval()
    ids={c:tok.encode(c,add_special_tokens=False) for c in "TSBP0123456789"}
    ev.check(all(len(x)==1 for x in ids.values()),"not a one-token alphabet")
    def decode(prompt,valid):
        # Each branch has fixed syntax and length. Condition on the entire
        # generated prefix, even for symbols forced by the grammar.
        text=tok.apply_chat_template([dict(role="system",content=rescue.SYSTEM),
              dict(role="user",content=prompt)],tokenize=False,add_generation_prompt=True)
        x=tok(text,add_special_tokens=False,return_tensors="pt").input_ids
        count=x.shape[1]
        ev.check(count+max(map(len,valid))<=1024,"context overflow")
        s,cache="",None
        while s not in valid:
            options=sorted({c[len(s)] for c in valid if c.startswith(s)})
            y=model(input_ids=x,past_key_values=cache,use_cache=True,logits_to_keep=1)
            cache=y.past_key_values
            logits=y.logits[0,-1,[ids[k][0] for k in options]]
            ev.check(torch.isfinite(logits).all().item(),"nonfinite logits")
            char=options[logits.argmax().item()]
            x=torch.tensor([ids[char]])
            s+=char
        return s,count+len(s)
    setup=time.monotonic()-start
    with torch.inference_mode():
        answers={k:infer(task,model_id,decode,reverse=a.reverse) for k,task in tasks.items()}
    result=dict(request=ev.digest(tasks),model=model_id,hashes=hashes,setup_s=setup,
                torch=str(torch.__version__),transformers=tr.__version__,device="cpu",precision="fp32",
                calls=2*len(answers),tokens=sum(a["tokens"] for a in answers.values()),answers=answers)
    with a.output.open("x") as f:
        json.dump(result,f,allow_nan=False,sort_keys=True,indent=2)
    print(model_id,result["tokens"],[(k,r["role"],r["code"]) for k,r in answers.items()])


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--input",type=Path,required=True)
    p.add_argument("--weights",type=Path,required=True)
    p.add_argument("--name",required=True)
    p.add_argument("--output",type=Path,required=True)
    p.add_argument("--reverse",action="store_true",help="reverse only the script menu for sensitivity checks")
    run(p.parse_args())
