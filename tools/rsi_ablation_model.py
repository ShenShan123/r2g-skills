"""Local Qwen choice adapter. No EDA access is needed. Greedy, CPU, offline only."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"agent"))
from r2g_agent import harness_ablation as ab, rsi_evidence as ev


def run(a):
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",TOKENIZERS_PARALLELISM="false",
                      CUDA_VISIBLE_DEVICES="")
    import torch
    import transformers as tr
    t0 = time.monotonic()
    requests = json.loads(a.request.read_bytes())
    ev.check(requests["system"] == ab.SYSTEM and requests["letters"]==ab.LETTERS
             and 0 < len(requests["prompts"])<=a.limit and 0<a.batch<=8,"bad request size")
    for key,text in requests["prompts"].items():
        ev.check(ev.digest([ab.SYSTEM,text])==key and len(text)<=2600,"changed prompt")
    files = {}
    for k in ("config.json","model.safetensors","tokenizer.json","tokenizer_config.json"):
        with (a.weights/k).open("rb") as stream:
            files[k] = hashlib.file_digest(stream,"sha256").hexdigest()
    tok = tr.Qwen2TokenizerFast.from_pretrained(a.weights,local_files_only=True,padding_side="left")
    model = tr.Qwen2ForCausalLM.from_pretrained(a.weights,local_files_only=True,dtype=torch.float32,
                     use_safetensors=True,attn_implementation="eager").cpu().eval()
    ids = [tok.encode(c,add_special_tokens=False) for c in ab.LETTERS]
    ev.check(all(len(c)==1 for c in ids) and len({c[0] for c in ids})==4,"choice alphabet")
    batch_ids = [c[0] for c in ids]
    answers = {}
    pending = sorted(requests["prompts"])
    t1 = time.monotonic()
    with torch.inference_mode():
        for start in range(0,len(pending),a.batch):
            group = pending[start:start+a.batch]
            texts = [tok.apply_chat_template([dict(role="system",content=ab.SYSTEM),
                  dict(role="user",content=requests["prompts"][k])],
                  tokenize=False,add_generation_prompt=True) for k in group]
            rows = tok(texts,add_special_tokens=False,padding=True,return_tensors="pt")
            ev.check(rows.input_ids.shape[1]<2048,"input limit")
            logits = model(**rows,logits_to_keep=1,use_cache=False).logits[:,-1,batch_ids]
            ev.check(torch.isfinite(logits).all().item(),"nonfinite logits")
            for key,values,length in zip(group,logits.tolist(),rows.attention_mask.sum(-1).tolist()):
                answers[key]=dict(tokens=length+1,logits=values)
    result = dict(request=ev.digest(requests),model=a.name,hashes=files,torch=str(torch.__version__),
                  transformers=tr.__version__,device="cpu",batch=a.batch,precision="fp32",
                  calls=len(answers),tokens=sum(x["tokens"] for x in answers.values()),
                  answers=answers,setup_s=t1-t0,inference_s=time.monotonic()-t1)
    with a.output.open("x") as f:
        json.dump(result,f,sort_keys=True,allow_nan=False,indent=2)
    print(result["calls"],result["tokens"],result["inference_s"])


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("request",type=Path)
    p.add_argument("--weights",type=Path,required=True)
    p.add_argument("--output",type=Path,required=True)
    p.add_argument("--name",required=True)
    p.add_argument("--batch",type=int,default=3)
    p.add_argument("--limit",type=int,default=128)
    run(p.parse_args())
