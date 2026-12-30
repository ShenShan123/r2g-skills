"""Offline development diagnostics. Python 3.10+, no EDA or model invocation.

python tools/rsi_growth.py R26/final [more_archives ...] [--extra R27.json] --output NEW_DIR

Each archive supplies comparison.json, scheduling.json, matrix.json and both
{small,large}/{audit,results}.json. If present, SHA256SUMS must cover them.
Each --extra supplies a separate measurement batch, e.g.
{"name":"example",
 "physical":[{"case":"C1","method":"candidate","seconds":12.2,"score":null,
              "control_score":0.4,"verified":false,"closed":false}],
 "models":[{"model":"M","calls":4,"tokens":null,"accepted":1}]}
Report every paid branch once, including control runs and unsuccessful attempts.
Control scores are references only and incur no implicit charge. Model counts
may be null. Count at most one syntactically complete program per call.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import math
import tempfile
from pathlib import Path

ROLES = ("small", "large")
LABELS = ("setup", "drc", "hold", "repeat", "gain")
MODES = ("plain", "counts", "contrast", "adapted", "transfer", "routed")


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def digest(obj):
    data = json.dumps(obj, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def number(x, integer=False, *, signed=False):
    check(type(x) in ((int,) if integer else (int, float)) and math.isfinite(x) and (signed or x >= 0),
          f"invalid number: {x!r}")
    return x


def rate(x, denominator):
    return x / denominator if denominator and x is not None else None


def paired(current, reference):
    return dict(won=sorted(current - reference), lost=sorted(reference - current),
                delta=len(current) - len(reference))


def audit_matrix(load, role, identity, matrix):
    audit = load(f"{role}/audit.json")
    result = load(f"{role}/results.json")
    answers = result["answers"]
    check(result["request"] == digest(matrix) and result["model"] == identity
          and identity.endswith("@" + digest(audit["config"]))
          and audit["response"] == digest(result), f"{role}: mismatched audit")
    check(answers.keys() == matrix["prompts"].keys() == audit["logits"].keys()
          and number(audit["calls"], True) == len(answers) and audit["reused"] == 0,
          f"{role}: expected fully measured matrix")
    for k, logits in audit["logits"].items():
        check(len(logits) == len(LABELS) and all(type(x) in (float, int) and math.isfinite(x) for x in logits)
              and answers[k]["pick"] == LABELS[logits.index(max(logits))], f"{role}: logits disagree")
    check(all(number(a["tokens"], True) > 0 for a in answers.values()), "missing measured tokens")
    tokens = sum(a["tokens"] for a in answers.values())
    check(tokens == number(audit["new_tokens"], True), f"{role}: token ledger mismatch")
    return answers, dict(model=identity, calls=len(answers), tokens=tokens,
                         load_seconds=number(audit["load_seconds"]),
                         inference_seconds=number(audit["inference_seconds"]))


def route_cost(role, execution, guesses, answers, hits):
    prompts = set()
    routes = execution["routes"]
    check({k for k, r in routes.items() if r["route"] != "abstain"} == guesses.keys(),
          "routing coverage mismatch")
    for case, p in guesses.items():
        r = routes[case]
        check(r["route"] in ("local", "audit", "model"), "unknown route")
        if r["route"] == "local":
            label = r["pick"]
        else:
            prompts.add(r["prompt"])
            label = answers[r["prompt"]]["pick"]
        check(p[role + "/routed"] == execution["forecasts"][case] == label, "routed answer mismatch")
    tokens = sum(answers[k]["tokens"] for k in prompts)
    check(tokens == number(execution["tokens"], True) and len(prompts) == number(execution["calls"], True),
          "route cost mismatch")
    rehearsal = number(execution["rehearsal_tokens"], True)
    return dict(calls=len(prompts), tokens=tokens, rehearsal_calls=number(execution["rehearsal_calls"], True),
                rehearsal_tokens=rehearsal, first_batch_tokens=tokens + rehearsal,
                first_batch_hits_per_1k_tokens=rate(hits * 1000, tokens + rehearsal))


def diagnosis(n, step, truth, answers, eligible):
    guesses = step["predictions"]
    check(truth.keys() <= guesses.keys() <= eligible and len(guesses) == step["questions"]
          and number(step["supported"], True) <= len(guesses), "diagnosis coverage mismatch")
    methods = set(step["metrics"])
    required = {r + "/" + m for r in ROLES for m in MODES} | {"always_setup", "always_drc"}
    check(required <= methods and all(p.keys() == methods and set(p.values()) <= set(LABELS)
                                      for p in guesses.values()), "incomplete predictions")
    hits = {m: {c for c, t in truth.items() if guesses[c][m] in t["labels"]} for m in methods}
    metrics = {}
    for m, recorded in step["metrics"].items():
        base = m.split("/")[0] + "/plain" if "/" in m else "always_setup"
        delta = paired(hits[m], hits[base])
        check(recorded["n"] == len(truth) and recorded["hits"] == len(hits[m])
              and all(recorded[k] == delta[k] for k in ("won", "lost")), "paired hits disagree")
        metrics[m] = dict(hits=len(hits[m]), cases=sorted(hits[m]), reference=base, **delta)
    cross = {m: paired(hits["large/" + m], hits["small/" + m]) for m in MODES}
    routed = {r: route_cost(r, step["execution"][r], guesses, answers[r], len(hits[r + "/routed"]))
              for r in ROLES}
    return dict(history=int(n), questions=len(guesses), supported=step["supported"], metrics=metrics,
                large_vs_small=cross, interaction=cross["adapted"]["delta"] - cross["plain"]["delta"],
                large_readaptation=paired(hits["large/adapted"], hits["large/transfer"]),
                routed_replay=routed)


def summary(row, projects, limit):
    seconds = number(row["seconds"])
    score = number(row["score"])
    check(row["projects"] == projects and seconds <= limit + 1e-6
          and all(number(row[k], True) <= projects for k in ("closed", "improved", "covered")),
          "invalid repair denominator or budget")
    return dict(row, score_per_1k_seconds=rate(score * 1000, seconds))


def replay_budget(label, budget, steps, eligible):
    limit = number(budget["seconds"])
    controls = {k: summary(v, len(eligible), limit) for k, v in budget["controls"].items()}
    check({"fixed", "serial"} <= controls.keys() and budget["history"].keys() == steps.keys(),
          "missing control or history")
    best = max(c["score"] for c in controls.values())
    rows = []
    for n in sorted(steps, key=int):
        rec = budget["history"][n]
        result = summary(rec["summary"], len(eligible), limit)
        check(rec["vs_best_control"] == round(result["score"] - best, 6), "wrong best control")
        for ref in ("serial", "fixed"):
            diff = rec["vs_" + ref]
            check(diff["gain"] == round(result["score"] - controls[ref]["score"], 6)
                  and all(set(diff[k]) <= eligible for k in ("ahead", "behind", "lost", "lost_drc",
                                                            "lost_setup", "lost_hold")), "invalid paired repair")
        rows.append(dict(history=int(n), summary=result, vs_serial=rec["vs_serial"], vs_fixed=rec["vs_fixed"],
                         vs_best_control=rec["vs_best_control"], opportunity=rec["opportunity"]["status"]))
    return dict(label=label, budget_seconds=limit, exploratory=budget["exploratory"], controls=controls,
                best_controls=sorted(k for k, c in controls.items() if c["score"] == best), history=rows)


def panel(name, comp, schedule, answers):
    enrolled, eligible = set(schedule["enrolled"]), set(schedule["eligible"])
    truth, steps = comp["truth"], comp["steps"]
    history = schedule["history"]
    check(len(enrolled) == len(schedule["enrolled"]) == comp["enrolled"]
          and len(eligible) == len(schedule["eligible"]) and eligible <= enrolled
          and enrolled - eligible == schedule["omitted"].keys()
          and len(truth) == comp["matched"] > 0 and truth.keys() <= eligible
          and enrolled - truth.keys() == comp["excluded"].keys(), "panel denominator mismatch")
    check(len(set(history)) == len(history) and not eligible.intersection(history)
          and "0" in steps and max(map(int, steps)) == len(history)
          and all(str(int(n)) == n and int(n) >= 0 for n in steps), "invalid or overlapping history")
    check(len({v["receipt"] for v in truth.values()}) == len(truth)
          and all(v["labels"] and set(v["labels"]) <= set(LABELS) for v in truth.values()), "invalid truth")
    paid = schedule["enrolled_paid_seconds"]
    check(abs(sum(number(paid[k]) for k in ("baseline", "ordinary", "control")) - number(paid["total"])) < 1e-5
          and number(schedule["ordinary_seconds"]) <= paid["ordinary"] + 1e-5, "paid seconds mismatch")
    diag = [diagnosis(n, steps[n], truth, answers, eligible) for n in sorted(steps, key=int)]
    budgets = [replay_budget(k, b, steps, eligible) for k, b in schedule["budgets"].items()]
    check(budgets and all(set(s["predictions"]) == set(steps["0"]["predictions"]) for s in steps.values()),
          "missing budget or changing sample")
    return dict(name=name, enrolled=len(enrolled), eligible=sorted(eligible), omitted=schedule["omitted"],
                history_ids=history, matched=len(truth), truth=truth, excluded=comp["excluded"],
                measured_paid_seconds=paid, ordinary_seconds=schedule["ordinary_seconds"],
                full_replay=summary(schedule["full"], len(eligible), schedule["ordinary_seconds"]),
                diagnosis=diag, budget_replay=sorted(budgets, key=lambda b: b["budget_seconds"]))


def archive(path):
    sha = path / "SHA256SUMS"
    manifest = {}
    if sha.exists():
        for line in sha.read_text().splitlines():
            value, name = line.split(maxsplit=1)
            manifest[name.removeprefix("./")] = value
    files = {}

    def load(name):
        data = (path / name).read_bytes()
        files[name] = hashlib.sha256(data).hexdigest()
        check(not sha.exists() or manifest.get(name) == files[name], f"checksum failed: {name}")
        return json.loads(data)

    comp, sched, matrix = load("comparison.json"), load("scheduling.json"), load("matrix.json")
    check(comp["promotion_authorized"] is sched["promotion_authorized"] is False
          and sched["development_only"] is True and sched["model_calls"] == 0
          and comp["panels"] and matrix["choices"] == "SDHNG" and digest(matrix) == comp["request"]
          and set(comp["roles"]) == set(ROLES) and len(set(comp["roles"].values())) == 2,
          "expected development comparison with two distinct models")
    answers, measured = {}, {}
    for role in ROLES:
        answers[role], measured[role] = audit_matrix(load, role, comp["roles"][role], matrix)
    panels = [panel(k, comp["panels"][k], sched[k], answers) for k in sorted(comp["panels"])]
    return dict(source=path.name, sha256=files, manifest_checked=sha.exists(), measured_matrix=measured, panels=panels)


def extra(path):
    data = path.read_bytes()
    source = json.loads(data)
    check(isinstance(source.get("name"), str) and source["name"]
          and (source.get("physical") or source.get("models")), "unnamed or empty extra")
    methods = {}
    for row in source.get("physical", []):
        key = row["method"]
        check(isinstance(key, str) and key and isinstance(row["case"], str) and row["case"]
              and type(row["verified"]) is type(row["closed"]) is bool
              and (row["verified"] or not row["closed"]), "invalid physical result")
        v = methods.setdefault(key, dict(attempts=0, seconds=0, verified=0, comparable=0, closed=0,
                                         wins=[], ties=[], regressions=[], unpaired=[], net_delta=0))
        v["attempts"] += 1
        v["seconds"] += number(row["seconds"])
        v["verified"] += row["verified"]
        v["closed"] += row["closed"]
        score, control = row["score"], row["control_score"]
        for x in (score, control):
            if x is not None:
                number(x, signed=True)
        if row["verified"] and score is not None and control is not None:
            v["comparable"] += 1
            v["net_delta"] += score - control
            tag = "wins" if score > control else ("ties" if score == control else "regressions")
        else:
            tag = "unpaired"
        v[tag].append(row["case"])
    for v in methods.values():
        v["net_delta"] = round(v["net_delta"], 12) if v["comparable"] else None
        v["delta_per_1k_paid_seconds"] = rate(v["net_delta"] * 1000, v["seconds"]) if v["comparable"] else None
    models = []
    for m in source.get("models", []):
        calls, tokens, accepted = (m[k] for k in ("calls", "tokens", "accepted"))
        for x in (calls, tokens, accepted):
            if x is not None:
                number(x, True)
        check(isinstance(m["model"], str) and m["model"] and
              (calls is None or accepted is None or accepted <= calls), "invalid proposal counts")
        models.append(dict(m, accepted_per_call=rate(accepted, calls),
                           accepted_per_1k_tokens=rate(None if accepted is None else accepted * 1000, tokens)))
    return dict(name=source["name"], sha256=hashlib.sha256(data).hexdigest(), models=models, methods=methods,
                paid_seconds=math.fsum(v["seconds"] for v in methods.values()), physical=source.get("physical", []))


def chart(title, labels, series, ceiling, discrete=True):
    """Use categorical x ticks. Concentric markers preserve exact ties."""
    width = max(800, len(labels) * 126)
    colors = ("#144e92", "#b64521", "#08775b", "#723898")
    svg = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="332" viewBox="0 0 {width} 332">',
           f'<title>{html.escape(title)}</title>', '<rect width="100%" height="100%" fill="#fff"/>',
           '<g font-family="sans-serif" font-size="14" fill="#132845">']

    def text(x, y, s, anchor="middle"):
        svg.append(f'<text x="{x}" y="{y}" text-anchor="{anchor}">{html.escape(str(s))}</text>')

    text(20, 28, title, "start")
    ceiling = max(1, ceiling)
    ticks = min(5, ceiling) if discrete else 4
    for i in range(ticks + 1):
        value = ceiling * i / ticks
        if discrete:
            value = round(value)
        y = 282 - 196 * value / ceiling
        text(56, y + 5, f"{value:.4g}", "end")
        svg.append(f'<path d="M68 {y}H{width - 24}" stroke="#dce3ec"/>')
    xs = [80 + i * (width - 190) / (len(labels) - 1) for i in range(len(labels))] if len(labels) > 1 else [width / 2]
    for x, label in zip(xs, labels):
        text(x, 313, label)
    for i, (name, values) in enumerate(series.items()):
        x0 = 32 + i * width / len(series)
        color = colors[i]
        text(x0 + 16, 59, name, "start")
        points = [(x, 282 - 196 * v / ceiling) for x, v in zip(xs, values)]
        coords = " ".join(f"{x},{y}" for x, y in points)
        dash = ("none", "8 6", "4 5", "2 6")[i]
        svg.append(f'<polyline points="{coords}" fill="none" stroke="{color}" stroke-width="2.4" stroke-dasharray="{dash}"/>')
        for (x, y), v in zip([(x0, 54)] + points, [name] + values):
            svg.append(f'<circle cx="{x}" cy="{y}" r="{9 - 2*i}" fill="none" stroke="{color}" '
                       f'stroke-width="2"><title>{name} {v}</title></circle>')
    return "\n".join(svg + ["</g></svg>\n"])


def plots(panel):
    steps, budgets = panel["diagnosis"], panel["budget_replay"]
    last, n = steps[-1], panel["matched"]
    prefix = f'{panel["name"]}  ·  '
    methods = [r + "/" + m for r in ROLES for m in ("adapted", "contrast")]
    yield "experience", chart(prefix + f"诊断命中数 / {n}    横轴为历史设计数",
                              [d["history"] for d in steps],
                              {m: [d["metrics"][m]["hits"] for d in steps] for m in methods}, n)
    yield "models", chart(prefix + f'同批诊断命中数 / {n}    历史设计数 {last["history"]}，横轴为策略',
                          MODES, {r: [last["metrics"][r + "/" + m]["hits"] for m in MODES] for r in ROLES}, n)
    values = {"串行": [b["controls"]["serial"]["score"] for b in budgets],
              "经验调度": [b["history"][-1]["summary"]["score"] for b in budgets],
              "各预算最高对照": [b["controls"][b["best_controls"][0]]["score"] for b in budgets]}
    yield "budget", chart(prefix + "预算回放总分    横轴为预算档位（秒），* 为事后探索",
                          [f'{b["budget_seconds"]:.2f}' + ("*" if b["exploratory"] else "") for b in budgets],
                          values, max(map(max, values.values())), False)


def fmt(x):
    if x is None:
        return "—"
    return f"{x:.4f}" if isinstance(x, float) else str(x)


def md(x):
    return html.escape(str(x)).replace("|", "&#124;").replace("\n", " ").replace("\r", " ")


def ids(cases):
    return "、".join(map(md, cases)) or "无"


def describe_panel(p):
    last = p["diagnosis"][-1]
    full = p["full_replay"]
    paid = p["measured_paid_seconds"]
    size = len(p["eligible"])
    yield f'### {md(p["name"])} · 登记 {p["enrolled"]}，诊断可配对 {p["matched"]}，物理回放 {size}'
    yield (f'\n实际支付 {paid["total"]:.2f} 秒，含基线 {paid["baseline"]:.2f}、普通分支 {paid["ordinary"]:.2f}、'
           f'对照 {paid["control"]:.2f}，含被排除设计。可用普通分支共 {p["ordinary_seconds"]:.2f} 秒。'
           f'全额回放中 {full["improved"]}/{size} 个设计得分改善，{full["closed"]}/{size} 个完全修复。')
    yield f'\n使用前 {last["history"]} 个历史设计时，每列为同一批后续设计的诊断命中数。\n'
    yield "|模型|" + "|".join(MODES) + "|路由调用|路由 token|校准 token|首批总 token|"
    yield "|---|" + "---:|" * (len(MODES) + 4)
    for r in ROLES:
        hits = [last["metrics"][r + "/" + m]["hits"] for m in MODES]
        route = last["routed_replay"][r]
        yield "|" + "|".join(map(str, [r, *hits, route["calls"], route["tokens"],
                                       route["rehearsal_tokens"], route["first_batch_tokens"]])) + "|"
    cold = p["diagnosis"][0]["routed_replay"]
    yield (f'\n零历史路由所需 token 为 small {cold["small"]["tokens"]}、large {cold["large"]["tokens"]}。'
           f'同一诊断任务从 small 换到 large，plain 命中数变化 {last["large_vs_small"]["plain"]["delta"]:+d}，'
           f'adapted 变化 {last["large_vs_small"]["adapted"]["delta"]:+d}，'
           f'large 重新适配较直接迁移变化 {last["large_readaptation"]["delta"]:+d}。')
    for r in ROLES:
        for m in ("adapted", "contrast", "routed"):
            result = last["metrics"][r + "/" + m]
            if result["won"] or result["lost"]:
                yield f'\n{r}/{m} 相较同模型 plain，新增命中 {ids(result["won"])}，丢失 {ids(result["lost"])}。'
    yield "\n|预算秒|扣费秒|经验调度总分|每千扣费秒得分|串行|最高对照|比固定策略低分的设计|"
    yield "|---:|---:|---:|---:|---:|---:|---|"
    for b in p["budget_replay"]:
        h = b["history"][-1]
        res = h["summary"]
        ctr = b["controls"]
        yield (f'|{b["budget_seconds"]:.2f}{"*" if b["exploratory"] else ""}|{res["seconds"]:.2f}|{res["score"]:.6f}|'
               f'{fmt(res["score_per_1k_seconds"])}|{ctr["serial"]["score"]:.6f}|'
               f'{ctr[b["best_controls"][0]]["score"]:.6f}|{ids(h["vs_fixed"]["behind"])}|')
    for path in p["plots"]:
        yield f"\n![{path}]({path})"


def describe_extra(batch):
    yield f'## {md(batch["name"])} · 补充实测'
    if batch["models"]:
        yield "\n只统计语法完整的程序提案。通过语法检查不代表物理修复成功。缺失或分母为零时比率留空。\n"
        yield "|模型|调用|token|完整提案|每千 token 完整提案|"
        yield "|---|---:|---:|---:|---:|"
        for m in batch["models"]:
            yield "|" + md(m["model"]) + "|" + "|".join(fmt(m[k]) for k in
                ("calls", "tokens", "accepted", "accepted_per_1k_tokens")) + "|"
    if batch["methods"]:
        yield (f'\n合计 {batch["paid_seconds"]:.2f} 秒。按尝试计数，重复设计不增加独立样本。'
               '净分仅统计已核验且有对照的分支，效率分母为该方法全部已付秒数，含失败。\n')
        yield "|方法|尝试|已核验|可比|改善|持平|退化|不可比|完全修复|秒|净分|净分/千秒|"
        yield "|---|---:|---:|---:|---:|---:|---|---|---:|---:|---:|---:|"
        for key, v in batch["methods"].items():
            yield (f'|{md(key)}|{v["attempts"]}|{v["verified"]}|{v["comparable"]}|{len(v["wins"])}|{len(v["ties"])}|'
                   f'{ids(v["regressions"])}|{ids(v["unpaired"])}|{v["closed"]}|{v["seconds"]:.2f}|'
                   f'{fmt(v["net_delta"])}|{fmt(v["delta_per_1k_paid_seconds"])}|')


def generate(archives, extras, output):
    check(archives or extras, "provide at least one archive or --extra")
    check(not output.exists(), "output directory must be new")
    report = dict(schema="r2g-growth-1", development_only=True, promotion_authorized=False,
                  archives=[archive(p) for p in archives], extra=[extra(p) for p in extras])
    lines = ["# R2G 开发集成长评测", "",
             "各批次独立展示。不同历史长度反复使用同一批设计，不能累加样本或据此推断泛化。所有结果仅供开发，不自动晋升。"]
    if archives:
        lines += ["", "诊断按每个设计命中任一实测标签计一次。plain 为原始提示，counts 加入统计，contrast 强制加入对比经验，"
                  "adapted 按当前模型选策略，transfer 沿用另一模型策略，routed 允许本地判断。"
                  "路由和校准为矩阵内的用量回放，不重复加到实测费用。", "",
                  "物理调度只回放已有签核记录，不调用模型。经验调度取最长历史，最高对照按各预算事后选出。"
                  "星号标出探索预算。各图横轴按档位等距排列，同心圆代表数值重合。"]
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        folder = Path(tmp) / "report"
        folder.mkdir()
        for i, group in enumerate(report["archives"], start=1):
            lines += ["", f'## 数据包 {i} · {md(group["source"])}', ""]
            for r, v in group["measured_matrix"].items():
                lines.append(f'- {r} 使用 {md(v["model"].split("@")[0])}。全矩阵实测 {v["calls"]} 次，'
                             f'{v["tokens"]} token，推理 {v["inference_seconds"]:.3f} 秒。')
            for j, p in enumerate(group["panels"], start=1):
                p["plots"] = []
                for kind, svg in plots(p):
                    file = f"data{i}-panel{j}-{kind}.svg"
                    p["plots"].append(file)
                    (folder / file).write_text(svg, encoding="utf-8")
                lines.extend(["", *describe_panel(p)])
        for batch in report["extra"]:
            lines.extend(["", *describe_extra(batch)])
        blob = json.dumps(report, allow_nan=False, indent=2, ensure_ascii=False, sort_keys=True)
        (folder / "growth.json").write_text(blob + "\n", encoding="utf-8")
        (folder / "growth.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        folder.rename(output)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("archives", type=Path, nargs="*")
    parser.add_argument("--extra", type=Path, action="append", default=[])
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        generate(args.archives, args.extra, args.output)
    except (OSError, ValueError, KeyError, TypeError, OverflowError, AttributeError) as err:
        parser.error(str(err))
