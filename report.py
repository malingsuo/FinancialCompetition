"""把一次模擬的輸出做成圖表報表（單一 HTML 檔，不需網路即可開啟）。

用法：
    .venv/bin/python report.py outputs/demo_0401_0411           # 產生 outputs/demo_0401_0411/report.html
    .venv/bin/python report.py outputs/demo_0401_0411 --open    # 產生後直接用瀏覽器打開
    .venv/bin/python report.py outputs/某次重複實驗              # 有 r1、r2… 子資料夾時，每次各產生一份
"""
import argparse
import csv
import json
import os
import shutil
import subprocess
import sys
import webbrowser
from collections import defaultdict
from datetime import datetime


def _csv(path):
    with open(path, newline="", encoding="utf-8-sig") as fp:
        return list(csv.DictReader(fp))


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _load_config(run_dir):
    for p in (os.path.join(run_dir, "config.json"), os.path.join(os.path.dirname(run_dir.rstrip("/")), "config.json")):
        if os.path.exists(p):
            with open(p, encoding="utf-8") as fp:
                return json.load(fp)
    return {"config": {}, "args": {}}


def build_data(run_dir):
    dec = _csv(os.path.join(run_dir, "decisions.csv"))
    port = _csv(os.path.join(run_dir, "portfolio.csv"))
    trades = _csv(os.path.join(run_dir, "trades.csv"))
    with open(os.path.join(run_dir, "summary.json"), encoding="utf-8") as fp:
        summary = json.load(fp)
    with open(os.path.join(run_dir, "agents.json"), encoding="utf-8") as fp:
        agents_meta = json.load(fp)
    conf = _load_config(run_dir)
    cfg = conf.get("config", {})
    every = (cfg.get("memory") or {}).get("summary_every", 5)

    models, summaries, event_mem = set(), defaultdict(list), {}
    with open(os.path.join(run_dir, "llm_calls.jsonl"), encoding="utf-8") as fp:
        for line in fp:
            c = json.loads(line)
            m = (c.get("meta") or {}).get("model")
            if m:
                models.add(m)
            if c["kind"] == "summary":
                summaries[c["agent"]].append({"from": c["day"] - every + 1, "to": c["day"],
                                              "text": (c.get("response") or "").strip()})
    mem_path = os.path.join(run_dir, "memory.jsonl")
    if os.path.exists(mem_path):
        with open(mem_path, encoding="utf-8") as fp:
            for line in fp:
                c = json.loads(line)
                event_mem[c["agent"]] = c.get("event_memories", [])

    # 交易日
    day_nums = sorted({int(r["day"]) for r in port})
    idx = {d: i for i, d in enumerate(day_nums)}
    days = [None] * len(day_nums)
    for r in port:
        i = idx[int(r["day"])]
        if days[i] is None:
            days[i] = {"date": r["date"], "close": _f(r["close"]), "events": []}
    for r in dec:
        i = idx[int(r["day"])]
        if r["events"] and not days[i]["events"]:
            days[i]["events"] = r["events"].split(" | ")
    for i, d in enumerate(days):
        d["chg"] = None if i == 0 else round((d["close"] / days[i - 1]["close"] - 1) * 100, 2)

    # 代理人、客群顏色（依出現順序固定分配，不隨篩選改變）
    groups = []
    for a in agents_meta:
        if a["group"] not in [g["name"] for g in groups]:
            groups.append({"name": a["group"], "slot": len(groups) + 1 if len(groups) < 8 else 0})
    slot = {g["name"]: g["slot"] for g in groups}
    final = {a["agent"]: a for a in summary["agents"]}

    agents = []
    for a in agents_meta:
        aid = a["agent"]
        mine = [r for r in dec if r["agent"] == aid]
        confs = [_f(r["confidence"]) for r in mine if _f(r["confidence"]) is not None]
        st = {"buy": 0, "sell": 0, "hold": 0, "gain_n": 0, "gain_sell": 0, "loss_n": 0, "loss_sell": 0}
        for r in mine:
            st[r["action"]] += 1
            up = _f(r["unrealized_pct"])
            if int(r["shares"] or 0) > 0 and up is not None and up != 0:
                k = "gain" if up > 0 else "loss"
                st[k + "_n"] += 1
                st[k + "_sell"] += r["action"] == "sell"
        fears = [_f(r.get("fear")) for r in mine if _f(r.get("fear")) is not None]
        agents.append({
            "id": aid, "group": a["group"], "slot": slot[a["group"]], "profile": a["profile"],
            "ret": final.get(aid, {}).get("return_pct"), "trades": final.get(aid, {}).get("trades"),
            "invalid": final.get(aid, {}).get("invalid_outputs"),
            "forecasts": final.get(aid, {}).get("forecasts", 0), "hits": final.get(aid, {}).get("forecast_hits", 0),
            "conf": round(sum(confs) / len(confs), 2) if confs else None,
            "fear": round(sum(fears) / len(fears), 2) if fears else None,
            "summaries": summaries.get(aid, []), "event_mem": event_mem.get(aid, []), **st,
        })

    group_stats = []
    for g in groups:
        members = [a for a in agents if a["group"] == g["name"]]
        rets = [a["ret"] for a in members if a["ret"] is not None]
        gs = {"name": g["name"], "slot": g["slot"], "n": len(members),
              "ret": round(sum(rets) / len(rets), 2) if rets else None}
        for k in ("buy", "sell", "hold", "gain_n", "gain_sell", "loss_n", "loss_sell", "trades", "forecasts", "hits"):
            gs[k] = sum(a[k] or 0 for a in members)
        fears = [a["fear"] for a in members if a["fear"] is not None]
        gs["fear"] = round(sum(fears) / len(fears), 2) if fears else None
        group_stats.append(gs)

    ret_series = {a["id"]: [None] * len(days) for a in agents}
    stock_series = {a["id"]: [None] * len(days) for a in agents}
    emo_series = {k: {a["id"]: [None] * len(days) for a in agents} for k in ("fear", "fomo", "regret")}
    for r in dec:
        if r["agent"] in ret_series:
            for k in emo_series:
                emo_series[k][r["agent"]][idx[int(r["day"])]] = _f(r.get(k))
    for r in port:
        i, aid = idx[int(r["day"])], r["agent"]
        if aid in ret_series:
            ret_series[aid][i] = _f(r["return_pct"])
            total = _f(r["total"]) or 0
            stock_series[aid][i] = round(_f(r["market_value"]) / total * 100, 2) if total else 0

    decisions = [{
        "i": idx[int(r["day"])], "a": r["agent"], "act": r["action"], "pct": _f(r["pct"]),
        "conf": _f(r["confidence"]), "up": _f(r["unrealized_pct"]), "reason": r["reason"],
        "basis": r["basis"], "diary": r["diary"], "flags": r["flags"],
        "tw": _f(r.get("target_weight")), "wb": _f(r.get("weight_before")), "fc": r.get("forecast") or None,
        "emo": [_f(r.get(k)) for k in ("fear", "fomo", "regret")] if r.get("fear", "") != "" else None,
    } for r in dec]
    trade_rows = [{
        "i": idx.get(int(r["exec_day"])), "dec_day": int(r["decision_day"]), "a": r["agent"], "side": r["side"],
        "shares": int(float(r["shares"] or 0)), "price": _f(r["price"]), "fee": _f(r["fee"]), "tax": _f(r["tax"]),
        "pnl": _f(r["realized_pnl"]), "note": r["note"],
    } for r in trades]

    args = conf.get("args", {})
    return {
        "run": {
            "name": os.path.basename(os.path.normpath(run_dir)), "backend": summary.get("backend"),
            "models": sorted({m.split(":")[0] for m in models}), "start": days[0]["date"], "end": days[-1]["date"], "n_days": len(days),
            "use_memory": summary.get("use_memory"), "use_events": summary.get("use_events"),
            "anonymize": cfg.get("anonymize", True), "generated": f"{datetime.now():%Y-%m-%d %H:%M}",
            "calls": summary.get("usage", {}).get("calls"), "repeats": args.get("repeats"),
            "format": summary.get("format", "action"),
            "detail": (cfg.get("profiles") or {}).get("detail") if summary.get("format") == "target" else None,
        },
        "days": days, "groups": groups, "agents": agents, "groupStats": group_stats,
        "series": {"ret": ret_series, "stock": stock_series, **emo_series},
        "decisions": decisions, "trades": trade_rows,
    }


def find_runs(path):
    if os.path.exists(os.path.join(path, "decisions.csv")):
        return [path]
    subs = sorted(os.path.join(path, d) for d in os.listdir(path)
                  if os.path.exists(os.path.join(path, d, "decisions.csv")))
    if not subs:
        sys.exit(f"{path} 裡找不到 decisions.csv")
    return subs


def open_in_browser(path):
    if shutil.which("wslpath") and shutil.which("explorer.exe"):  # WSL：用 Windows 的預設瀏覽器
        win = subprocess.run(["wslpath", "-w", os.path.abspath(path)], capture_output=True, text=True).stdout.strip()
        subprocess.run(["explorer.exe", win])
    else:
        webbrowser.open("file://" + os.path.abspath(path))


def main():
    p = argparse.ArgumentParser(description="產生模擬結果圖表報表")
    p.add_argument("run_dir", help="outputs 底下某次執行的資料夾")
    p.add_argument("--open", action="store_true", help="產生後用瀏覽器打開")
    args = p.parse_args()
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "report_template.html"), encoding="utf-8") as fp:
        template = fp.read()
    for run in find_runs(args.run_dir):
        data = json.dumps(build_data(run), ensure_ascii=False).replace("</", "<\\/")
        out = os.path.join(run, "report.html")
        with open(out, "w", encoding="utf-8") as fp:
            fp.write(template.replace("__DATA__", data))
        print(f"已產生 {out}")
        if args.open:
            open_in_browser(out)


if __name__ == "__main__":
    main()
