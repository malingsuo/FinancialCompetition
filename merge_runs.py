"""把分批執行的結果合併成一份，方便產生報表與分析。

    python merge_runs.py outputs/run125n/aug2025 outputs/run125n/aug2025_batch1 outputs/run125n/aug2025_batch2 ...

合併前會檢查：各批設定、模型、期間一致，而且沒有重複的代理人；不符就停止。
"""
import csv
import json
import os
import sys


def load(p):
    with open(p, encoding="utf-8") as fp:
        return json.load(fp)


def models_of(d):
    with open(os.path.join(d, "llm_calls.jsonl"), encoding="utf-8") as fp:
        return {(json.loads(line).get("meta") or {}).get("model") for line in fp}


def main(out, dirs):
    confs = [load(os.path.join(d, "config.json")) for d in dirs]
    sums = [load(os.path.join(d, "summary.json")) for d in dirs]
    agents = [load(os.path.join(d, "agents.json")) for d in dirs]

    def same(values, what):
        if any(v != values[0] for v in values):
            sys.exit(f"停止：各批的{what}不一致")

    def core(c):
        return {k: v for k, v in c["config"].items() if k not in ("api", "backend", "output_dir", "max_workers")}

    same([core(c) for c in confs], "設定")
    same([(s["days"], s["use_memory"], s["use_events"]) for s in sums], "天數或實驗條件")
    models = [models_of(d) for d in dirs]
    same(models, "模型")
    if len(models[0]) != 1:
        sys.exit(f"停止：同一批出現多個模型 {models[0]}")
    ids = [a["agent"] for ag in agents for a in ag]
    if len(ids) != len(set(ids)):
        sys.exit("停止：有重複的代理人")

    os.makedirs(out, exist_ok=True)
    for name in ("decisions.csv", "trades.csv", "portfolio.csv"):
        rows, fields = [], None
        for d in dirs:
            with open(os.path.join(d, name), newline="", encoding="utf-8-sig") as fp:
                r = csv.DictReader(fp)
                fields = fields or r.fieldnames
                rows += list(r)
        key = "exec_day" if name == "trades.csv" else "day"
        order = {a: i for i, a in enumerate(ids)}
        rows.sort(key=lambda r: (int(r[key]), order[r["agent"]]))
        with open(os.path.join(out, name), "w", newline="", encoding="utf-8-sig") as fp:
            w = csv.DictWriter(fp, fieldnames=fields)
            w.writeheader()
            w.writerows(rows)
    for name in ("llm_calls.jsonl", "memory.jsonl"):
        with open(os.path.join(out, name), "w", encoding="utf-8") as fo:
            for d in dirs:
                with open(os.path.join(d, name), encoding="utf-8") as fi:
                    fo.writelines(fi)

    usage = {}
    for s in sums:
        for k, v in s["usage"].items():
            usage[k] = usage.get(k, 0) + v
    merged = {**sums[0], "usage": usage, "agents": [a for s in sums for a in s["agents"]], "merged_from": dirs}
    conf = {"config": confs[0]["config"], "args": {**confs[0]["args"], "agents": None, "name": os.path.basename(out)}}
    for name, obj in (("summary.json", merged), ("agents.json", [a for ag in agents for a in ag]), ("config.json", conf)):
        with open(os.path.join(out, name), "w", encoding="utf-8") as fp:
            json.dump(obj, fp, ensure_ascii=False, indent=2)
    print(f"已合併 {len(dirs)} 批、{len(ids)} 位代理人、{usage.get('calls')} 次呼叫 → {out}")


if __name__ == "__main__":
    if len(sys.argv) < 4:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2:])
