"""CPU-only local inference for a bounded, free-parameter ECO generator."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"agent"))
from r2g_agent import harness_proposal30 as proposal, rsi_evidence as ev


def infer(payload, model_id, prepare):
    start = time.monotonic()
    text = proposal.prompt(payload)
    prefill, pick = prepare(text)
    ev.check(type(prefill) is int and 0 < prefill <= 1024, "invalid prefill count")
    code, program = proposal.generate(pick)
    answer = dict(model=model_id, request=payload["request"], prompt=ev.digest([proposal.SYSTEM,text]),
                  prefill=prefill, tokens=prefill+len(code), seconds=time.monotonic()-start,
                  code=code, program=program)
    proposal.accept(payload, answer, model=model_id)
    return answer


def run(a):
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                      TOKENIZERS_PARALLELISM="false", CUDA_VISIBLE_DEVICES="")
    tasks = json.loads(a.input.read_bytes())
    ev.check(type(tasks) is dict and 0 < len(tasks) <= 32 and not a.output.exists(),
             "empty, too many tasks or existing result")
    for payload in tasks.values():
        proposal.prompt(payload)
    import torch
    import transformers as tr
    start = time.monotonic()
    hashes = {}
    for filename in ("config.json","tokenizer.json","tokenizer_config.json","model.safetensors"):
        with (a.weights/filename).open("rb") as f:
            hashes[filename] = hashlib.file_digest(f,"sha256").hexdigest()
    model_id = a.name+"@"+ev.digest(hashes)
    tok = tr.Qwen2TokenizerFast.from_pretrained(a.weights,local_files_only=True)
    model = tr.Qwen2ForCausalLM.from_pretrained(a.weights,local_files_only=True,dtype=torch.float32,
                                               attn_implementation="eager",use_safetensors=True).cpu().eval()
    ids = {c:tok.encode(c,add_special_tokens=False) for c in "SBPE0123456789"}
    ev.check(all(len(x)==1 for x in ids.values()) and len(set(i[0] for i in ids.values()))==len(ids),
             "unexpected alphabet")

    def prepare(prompt):
        text = tok.apply_chat_template([dict(role="system",content=proposal.SYSTEM),
            dict(role="user",content=prompt)],tokenize=False,add_generation_prompt=True)
        x = tok(text,add_special_tokens=False,return_tensors="pt").input_ids
        cache = None
        def pick(choices):
            nonlocal x, cache
            y = model(input_ids=x,past_key_values=cache,use_cache=True,logits_to_keep=1)
            cache = y.past_key_values
            logits = y.logits[0,-1,[ids[c][0] for c in choices]]
            ev.check(torch.isfinite(logits).all().item(), "nonfinite logits")
            char = choices[logits.argmax().item()]
            x = torch.tensor([ids[char]])
            return char
        return x.shape[1], pick

    setup = time.monotonic()-start
    with torch.inference_mode():
        answers = {k:infer(task,model_id,prepare) for k,task in tasks.items()}
    result = dict(request=ev.digest(tasks),model=model_id,hashes=hashes,setup_s=setup,
                  torch=str(torch.__version__),transformers=tr.__version__,device="cpu",precision="fp32",
                  calls=len(answers),tokens=sum(t["tokens"] for t in answers.values()),answers=answers)
    with a.output.open("x") as f:
        json.dump(result,f,allow_nan=False,sort_keys=True,indent=2)
    print(model_id,result["tokens"],[(k,r["code"]) for k,r in answers.items()])


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--input",type=Path,required=True)
    p.add_argument("--weights",type=Path,required=True)
    p.add_argument("--name",required=True)
    p.add_argument("--output",type=Path,required=True)
    run(p.parse_args())
