#!/usr/bin/env python3
"""Offline optional generation adapter. Emit a variable length program, no EDA access."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"agent"))
from r2g_agent import harness_forge as forge, rsi_evidence as ev

SYSTEM = ("You are an OpenROAD ECO engineer. Compose one to three operations in order. "
          "Output S then a two-digit setup margin (01..80) and three-digit TNS percent "
          "(001..100), B then two-digit slew margin (01..30), or P then two-digit power "
          "recovery (01..20). Use E to stop. Prefer the shortest effective intervention.")


def decode(pick):
    """Constrain syntax only. Select every operation and argument digit autoregressively."""
    actions = []
    for _ in range(3):
        op = pick("SBPE" if actions else "SBP")
        if op == "E":
            break
        name = {"S":"setup", "B":"buffer", "P":"power"}[op]
        step = [name]
        for cap in forge.LIMITS[name]:
            numbers = [str(n).zfill(len(str(cap))) for n in range(1,cap+1)]
            digits = ""
            for pos in range(len(str(cap))):
                digits += pick("".join(sorted({s[pos] for s in numbers if s.startswith(digits)})))
            step.append(int(digits))
        actions.append(step)
    return forge.build(actions)


def generate(args):
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", TOKENIZERS_PARALLELISM="false")
    import torch
    import transformers as tr
    start = time.monotonic()
    tasks = [json.loads(p.read_bytes()) for p in args.requests]
    ev.check(1 <= len(tasks) <= 16 and not args.output.exists(), "batch or output")
    hashes = {}
    for name in ("model.safetensors","config.json","tokenizer.json","tokenizer_config.json"):
        with (args.weights/name).open("rb") as f:
            hashes[name] = hashlib.file_digest(f, "sha256").hexdigest()
    gpu = args.device == "cuda"
    if gpu:
        torch.cuda.set_per_process_memory_fraction(min(.5,7*1024**3/torch.cuda.get_device_properties(0).total_memory))
    dtype = torch.bfloat16 if gpu else torch.float32
    tok = tr.Qwen2TokenizerFast.from_pretrained(args.weights, local_files_only=True)
    model = tr.Qwen2ForCausalLM.from_pretrained(args.weights, local_files_only=True, dtype=dtype,
                use_safetensors=True, attn_implementation="eager").to(args.device).eval()
    ids = {v:tok.encode(v,add_special_tokens=False) for v in "SBPE0123456789"}
    ev.check(all(len(v)==1 for v in ids.values()), "expected single-token alphabet")
    answers, traces = [], []
    with torch.inference_mode():
        for task in tasks:
            t = time.monotonic()
            prompt = tok.apply_chat_template([{"role":"system","content":SYSTEM},
                      {"role":"user","content":json.dumps(task,sort_keys=True,ensure_ascii=False)}],
                      tokenize=False,add_generation_prompt=True)
            tokens = tok(prompt,add_special_tokens=False,return_tensors="pt").input_ids.to(args.device)
            n = tokens.shape[1]
            ev.check(n <= 2048, "oversized context")
            cache, generated = None, []

            def pick(choices):
                nonlocal tokens, cache
                out = model(input_ids=tokens, past_key_values=cache, use_cache=True, logits_to_keep=1)
                cache = out.past_key_values
                logits = out.logits[0,-1,[ids[c][0] for c in choices]]
                ev.check(torch.isfinite(logits).all().item(), "nonfinite logits")
                char = choices[logits.argmax().item()]
                generated.append(char)
                tokens = torch.tensor([ids[char]], device=args.device)
                return char

            program = decode(pick)
            reply = dict(model=args.name+"@"+ev.digest(hashes), request=task["request"],
                         program=program, tokens=n+len(generated))
            forge.accept(task,reply)
            answers.append(reply)
            traces.append(dict(prompt=hashlib.sha256(prompt.encode()).hexdigest(),prefill=n,
                               generated="".join(generated),seconds=time.monotonic()-t))
    bundle = dict(answers=answers,traces=traces,hashes=hashes,device=args.device,dtype=str(dtype),
                  transformers=tr.__version__,torch=str(torch.__version__),seconds=time.monotonic()-start)
    with args.output.open("x") as output:
        json.dump(bundle,output,sort_keys=True,indent=2)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("requests",nargs="+",type=Path)
    p.add_argument("--weights",type=Path,required=True)
    p.add_argument("--name",required=True)
    p.add_argument("--output",type=Path,required=True)
    p.add_argument("--device",default="cpu",choices=("cpu","cuda"))
    generate(p.parse_args())
