"""每日模擬迴圈。

每個交易日 t：
  1. 開盤：以開盤價執行前一天收盤後下的委託（含手續費、證交稅）
  2. 收盤：結算前一天的方向預測（target_weight 格式才有）、更新帳戶高點
  3. 收盤後：每個代理人看行情、新聞、帳戶、記憶 → LLM 回傳 JSON 決策（附理由）
  4. 檢查輸出：格式不合格重問一次，仍不合格就不交易；不可行的委託改為不交易並記錄
  5. 更新記憶：日記、重大事件；每 N 天寫一次階段回顧
帳戶（現金、持股、成本、損益）一律由程式計算，不交給 LLM 記。

兩種格式（依 personas_file 副檔名自動選擇）：
  .csv  → ActionFormat：買進／賣出／觀望 + 比例（sim/agent.py）
  .json → TargetFormat：組員的人格檔 + 目標持股比例（sim/profiles.py）
"""
from __future__ import annotations

import csv
import json
import os
from concurrent.futures import ThreadPoolExecutor

from .agent import ACTION_ZH, SUMMARY_SCHEMA, ActionFormat, Agent, build_summary_prompt, load_personas, parse_summary
from .llm import make_backend
from .market import Market, load_events
from .profiles import TargetFormat, load_profiles

DECISION_FIELDS = ["day", "date", "group", "agent", "close", "cash", "shares", "avg_cost", "unrealized_pct",
                   "weight_before", "events", "action_raw", "pct_raw", "action", "pct", "target_weight",
                   "reason", "basis", "confidence", "diary", "forecast", "fear", "fomo", "regret",
                   "evidence_ids", "memory_refs", "flags", "attempts"]
TRADE_FIELDS = ["decision_day", "exec_day", "date", "group", "agent", "side", "shares", "price", "fee", "tax",
                "realized_pnl", "cash_after", "shares_after", "avg_cost_after", "note"]
PORTFOLIO_FIELDS = ["day", "date", "group", "agent", "close", "cash", "shares", "avg_cost", "market_value",
                    "total", "return_pct", "unrealized_pct", "realized_pnl", "drawdown_pct"]


def personas_path(cfg: dict) -> str:
    return cfg.get("personas_file") or cfg["personas_csv"]


def make_format(cfg: dict):
    return TargetFormat(cfg) if personas_path(cfg).endswith(".json") else ActionFormat()


def load_agents(cfg: dict, first_price: float) -> list[Agent]:
    path = personas_path(cfg)
    return load_profiles(path, cfg, first_price) if path.endswith(".json") else load_personas(path, first_price)


class RunLog:
    def __init__(self, out_dir: str):
        self.files = []
        self.decisions = self._csv(out_dir, "decisions.csv", DECISION_FIELDS)
        self.trades = self._csv(out_dir, "trades.csv", TRADE_FIELDS)
        self.portfolio = self._csv(out_dir, "portfolio.csv", PORTFOLIO_FIELDS)
        self.llm = self._open(out_dir, "llm_calls.jsonl")
        self.memory = self._open(out_dir, "memory.jsonl")

    def _open(self, d, name):
        fp = open(os.path.join(d, name), "w", encoding="utf-8")
        self.files.append(fp)
        return fp

    def _csv(self, d, name, fields):
        fp = open(os.path.join(d, name), "w", newline="", encoding="utf-8-sig")
        self.files.append(fp)
        w = csv.DictWriter(fp, fieldnames=fields)
        w.writeheader()
        return w

    @staticmethod
    def jsonl(fp, obj):
        fp.write(json.dumps(obj, ensure_ascii=False) + "\n")

    def flush(self):
        for fp in self.files:
            fp.flush()

    def close(self):
        for fp in self.files:
            fp.close()


def _short(s: str, n: int) -> str:
    return s if len(s) <= n else s[:n] + "…"


def execute(agent: Agent, t: int, market: Market, cfg: dict) -> dict:
    o = agent.pending
    price = market.open[t]
    fee_r, tax_r = cfg["fee_rate"], cfg["sell_tax_rate"]
    rec = {"decision_day": o["day"] + 1, "exec_day": t + 1, "date": market.dates[t], "group": agent.group,
           "agent": agent.agent_id, "side": ACTION_ZH[o["action"]], "shares": 0, "price": price,
           "fee": 0, "tax": 0, "realized_pnl": 0, "note": ""}

    if o["type"] == "target":  # 調整到目標持股比例（公式同組員的 run.py，再取整股）
        w, nav, cur = o["target_weight"], agent.total_value(price), agent.shares * price
        if o["action"] == "buy":
            x = min(agent.cash / (1 + fee_r), max(0.0, (w * nav - cur) / (1 + w * fee_r)))
            q = int(x // price)
        else:
            s = fee_r + tax_r
            q = agent.shares if w <= 0 else min(agent.shares, int(max(0.0, (cur - w * nav) / (1 - w * s)) // price))
    elif o["action"] == "buy":
        q = int(agent.cash * o["pct"] / 100 // (price * (1 + fee_r)))
    else:
        q = agent.shares if o["pct"] >= 100 else int(agent.shares * o["pct"] / 100)

    lock = market.limit_lock(t)
    if lock == "up" and o["action"] == "buy":
        q, rec["note"] = 0, "一字漲停鎖死，買單未成交"
    elif lock == "down" and o["action"] == "sell":
        q, rec["note"] = 0, "一字跌停鎖死，賣單未成交"
    elif q <= 0:
        rec["note"] = "以開盤價計算不足一股，未成交"
    elif o["action"] == "buy":
        cost = q * price
        fee = round(cost * fee_r, 2)
        agent.avg_cost = (agent.avg_cost * agent.shares + cost + fee) / (agent.shares + q)
        agent.shares += q
        agent.cash -= cost + fee
        agent.fees_paid += fee
        rec.update(shares=q, fee=fee)
    else:
        proceeds = q * price
        fee, tax = round(proceeds * fee_r, 2), round(proceeds * tax_r, 2)
        pnl = proceeds - fee - tax - agent.avg_cost * q
        agent.realized_pnl += pnl
        agent.cash += proceeds - fee - tax
        agent.shares -= q
        agent.fees_paid += fee + tax
        if agent.shares == 0:
            agent.avg_cost = 0.0
        rec.update(shares=q, fee=fee, tax=tax, realized_pnl=round(pnl, 2))
    if q > 0:
        agent.n_trades += 1
    rec.update(cash_after=round(agent.cash, 2), shares_after=agent.shares, avg_cost_after=round(agent.avg_cost, 4))
    return rec


def decide(agent: Agent, t: int, market: Market, events_today: list, backend, cfg: dict, use_memory: bool, fmt) -> dict:
    """在背景執行緒裡跑：只讀代理人狀態，不修改。"""
    user = fmt.user(agent, t, market, events_today, use_memory, cfg)
    ctx = {"t": t, "events": events_today, "evidence_ids": {e["id"] for e in events_today},
           "cap": agent.cap}
    prompt, calls, flags, d = user, [], [], None
    for attempt in range(1 + cfg["max_invalid_retries"]):
        res = backend.complete(agent.system_prompt, prompt, fmt.schema)
        calls.append({"kind": "decision", "attempt": attempt + 1, "user": prompt, "response": res.text,
                      "usage": res.usage, "meta": res.meta})
        d, err, soft = fmt.parse(res.text, ctx)
        if d:
            flags += soft
            break
        if res.meta.get("stop_reason") == "refusal":
            err = f"模型拒答（{res.meta.get('refusal_category')}）"
        flags.append(f"第{attempt + 1}次不合格：{err}")
        prompt = user + f"\n\n（你上一次的回覆不符合要求：{err}。請只回覆一個符合指定欄位的 JSON 物件。）"
    return {"d": fmt.resolve(agent, t, market, d, flags, cfg, ctx), "flags": flags, "calls": calls}


def summarize(agent: Agent, t: int, every: int, backend) -> tuple[dict, dict]:
    entries = [x for x in agent.diary if x["day"] > t - every]
    prompt = build_summary_prompt(entries)
    res = backend.complete(agent.system_prompt, prompt, SUMMARY_SCHEMA)
    text = _short(parse_summary(res.text), 300) or "（這段期間的回顧沒有產生）"
    call = {"kind": "summary", "attempt": 1, "user": prompt, "response": res.text, "usage": res.usage, "meta": res.meta}
    return {"from": entries[0]["day"], "to": t, "text": text}, call


def run_simulation(cfg: dict, out_dir: str, seed: int = 0, use_memory: bool = True, use_events: bool = True,
                   max_days: int | None = None, only_agents: list[str] | None = None) -> dict:
    market = Market(cfg["prices_csv"], cfg.get("start_date"), cfg.get("end_date"),
                    cfg["anonymize"], cfg["price_base"])
    n = min(max_days, len(market)) if max_days else len(market)
    events = load_events(cfg["events_csv"], market) if use_events else {}
    fmt = make_format(cfg)
    agents = load_agents(cfg, market.close[0])
    if only_agents:
        agents = [a for a in agents if a.agent_id in only_agents]
        if not agents:
            raise ValueError(f"找不到指定的代理人：{only_agents}")
    backend = make_backend(cfg, seed)
    mem = cfg["memory"]

    os.makedirs(out_dir, exist_ok=True)
    for a in agents:
        a.system_prompt = fmt.system(a, cfg)
    with open(os.path.join(out_dir, "agents.json"), "w", encoding="utf-8") as fp:
        json.dump([{"agent": a.agent_id, "group": a.group, "profile": a.profile, "cash": a.cash,
                    "shares": a.shares, "format": fmt.name, "system_prompt": a.system_prompt} for a in agents],
                  fp, ensure_ascii=False, indent=2)

    log = RunLog(out_dir)
    usage: dict = {"calls": 0}
    invalid = {a.agent_id: 0 for a in agents}

    def add_usage(call):
        usage["calls"] += 1
        for k, v in (call.get("usage") or {}).items():
            usage[k] = usage.get(k, 0) + (v or 0)

    try:
        with ThreadPoolExecutor(cfg.get("max_workers", 4)) as pool:
            for t in range(n):
                price = market.close[t]
                # 1) 開盤：執行委託
                for a in agents:
                    if a.pending:
                        log.trades.writerow(execute(a, t, market, cfg))
                        a.pending = None
                # 2) 收盤：結算昨天的方向預測、記錄帳戶
                for a in agents:
                    if t > 0 and a.diary and a.diary[-1]["day"] == t - 1 and a.diary[-1].get("forecast") in ("up", "down", "flat"):
                        c0 = market.close[t - 1]
                        outcome = "up" if price > c0 else "down" if price < c0 else "flat"
                        a.diary[-1]["outcome"] = outcome
                        a.n_forecasts += 1
                        a.n_hits += a.diary[-1]["forecast"] == outcome
                    total = a.total_value(price)
                    a.peak_nav = max(a.peak_nav, total)
                    _, upct = a.unrealized(price)
                    log.portfolio.writerow({
                        "day": t + 1, "date": market.dates[t], "group": a.group, "agent": a.agent_id,
                        "close": price, "cash": round(a.cash, 2), "shares": a.shares,
                        "avg_cost": round(a.avg_cost, 4), "market_value": round(a.shares * price, 2),
                        "total": round(total, 2), "return_pct": round((total / a.initial_value - 1) * 100, 4),
                        "unrealized_pct": "" if upct is None else round(upct, 4),
                        "realized_pnl": round(a.realized_pnl, 2),
                        "drawdown_pct": round((total / a.peak_nav - 1) * 100, 4)})
                if t == n - 1:
                    break  # 最後一天沒有下一個開盤，不再決策

                # 3) 收盤後決策（各代理人平行呼叫 LLM）
                ev = events.get(t, [])
                results = list(pool.map(lambda a: decide(a, t, market, ev, backend, cfg, use_memory, fmt), agents))
                counts = {"buy": 0, "sell": 0, "hold": 0}
                for a, r in zip(agents, results):
                    d = r["d"]
                    counts[d["action"]] += 1
                    invalid[a.agent_id] += any("不合格輸出" in f for f in r["flags"])
                    for c in r["calls"]:
                        add_usage(c)
                        log.jsonl(log.llm, {"day": t + 1, "agent": a.agent_id, **c})
                    _, upct = a.unrealized(price)
                    emo = d["emotion"] or {}
                    log.decisions.writerow({
                        "day": t + 1, "date": market.dates[t], "group": a.group, "agent": a.agent_id,
                        "close": price, "cash": round(a.cash, 2), "shares": a.shares,
                        "avg_cost": round(a.avg_cost, 4), "unrealized_pct": "" if upct is None else round(upct, 4),
                        "weight_before": round(d["weight_before"], 4),
                        "events": " | ".join(e["text"] for e in ev), "action_raw": d["raw_action"],
                        "pct_raw": d["raw_value"], "action": d["action"], "pct": d["pct"] if d["pct"] is not None else "",
                        "target_weight": "" if d["target_weight"] is None else d["target_weight"],
                        "reason": d["reason"], "basis": " | ".join(d["basis"]),
                        "confidence": "" if d["confidence"] is None else d["confidence"], "diary": d["diary"],
                        "forecast": d["forecast"] or "", "fear": emo.get("fear", ""), "fomo": emo.get("fomo", ""),
                        "regret": emo.get("regret", ""), "evidence_ids": " ".join(d["evidence_ids"]),
                        "memory_refs": " ".join(str(x) for x in d["memory_refs"]),
                        "flags": " | ".join(r["flags"]), "attempts": len(r["calls"])})

                    # 4) 記憶
                    a.diary.append({"day": t, "close": price, "chg": market.change_pct(t), "action": d["label"],
                                    "action_zh": ACTION_ZH[d["action"]], "text": d["diary"],
                                    "target_weight": d["target_weight"], "forecast": d["forecast"],
                                    "confidence": d["confidence"], "emotion": d["emotion"],
                                    "reason": _short(d["reason"], 80), "outcome": None})
                    for e in ev:
                        a.event_memories.append({"day": t, "event": e["text"],
                                                 "reaction": f"{d['label']}。{_short(d['reason'], 60)}"})
                    if d["order"]:
                        a.pending = {"day": t, **d["order"]}

                if use_memory and mem["summary_every"] and (t + 1) % mem["summary_every"] == 0:
                    sums = list(pool.map(lambda a: summarize(a, t, mem["summary_every"], backend), agents))
                    for a, (s, call) in zip(agents, sums):
                        a.summaries.append(s)
                        add_usage(call)
                        log.jsonl(log.llm, {"day": t + 1, "agent": a.agent_id, **call})

                for a in agents:
                    log.jsonl(log.memory, {
                        "day": t + 1, "date": market.dates[t], "agent": a.agent_id,
                        "event_memories": a.event_memories, "summaries": a.summaries[-mem["max_summaries"]:],
                        "recent_diary": a.diary[-mem["recent_days"]:]})
                log.flush()
                print(f"[{t + 1}/{n}] {market.dates[t]} 收盤 {price:.2f}"
                      f"{'  事件×' + str(len(ev)) if ev else ''}  買 {counts['buy']}／賣 {counts['sell']}／不動 {counts['hold']}",
                      flush=True)
    finally:
        log.close()

    final_price = market.close[n - 1]
    summary = {
        "days": n, "backend": cfg["backend"], "format": fmt.name, "use_memory": use_memory,
        "use_events": use_events, "usage": usage,
        "agents": [{"agent": a.agent_id, "group": a.group,
                    "return_pct": round((a.total_value(final_price) / a.initial_value - 1) * 100, 2),
                    "trades": a.n_trades, "invalid_outputs": invalid[a.agent_id],
                    "forecasts": a.n_forecasts, "forecast_hits": a.n_hits} for a in agents],
    }
    with open(os.path.join(out_dir, "summary.json"), "w", encoding="utf-8") as fp:
        json.dump(summary, fp, ensure_ascii=False, indent=2)
    return summary
