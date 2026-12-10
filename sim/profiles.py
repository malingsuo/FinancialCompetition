"""組員設計的五類投資人人格（0050_agent_export/profiles.json）＋ target_weight 決策格式。

- 人格與 system prompt 直接讀組員的檔案，不改動原文
- 每類人格產生 agents_per_profile 位代理人（A1、A2、A3…），財務條件相同
- 決策是「目標持股比例」，隔天開盤由程式調整到接近目標（1 股為單位）
- 另外輸出 forecast（下一交易日方向）、emotion、evidence_ids、memory_dates、lesson
"""
from __future__ import annotations

import json
import re

from .agent import ACTION_ZH, Agent, as_unit, check_unique, extract_json

TARGET_SCHEMA = {
    "type": "object",
    "properties": {
        "target_weight": {"type": "number"},
        "forecast": {"type": "string", "enum": ["up", "down", "flat", "uncertain"]},
        "confidence": {"type": "number"},
        "emotion": {
            "type": "object",
            "properties": {"fear": {"type": "number"}, "fomo": {"type": "number"}, "regret": {"type": "number"}},
            "required": ["fear", "fomo", "regret"],
            "additionalProperties": False,
        },
        "evidence_ids": {"type": "array", "items": {"type": "string"}},
        "memory_dates": {"type": "array", "items": {"type": "string"}},
        "reason": {"type": "string"},
        "lesson": {"type": "string"},
    },
    "required": ["target_weight", "forecast", "confidence", "emotion", "evidence_ids", "memory_dates", "reason", "lesson"],
    "additionalProperties": False,
}

FORECAST_ALIASES = {"上漲": "up", "下跌": "down", "持平": "flat", "不確定": "uncertain"}
NO_TRAITS_HIDE = ("trait_scores", "behavior", "decision_focus", "note")  # --hide-traits 時不給 AI 看


def load_profiles(path: str, cfg: dict, first_price: float) -> list[Agent]:
    pc = cfg["profiles"]
    with open(path, encoding="utf-8") as fp:
        profiles = json.load(fp)
    agents = []
    for p in profiles:
        shown = {k: v for k, v in p.items() if not (pc.get("detail") == "no_traits" and k in NO_TRAITS_HIDE)}
        shown = {k: v for k, v in shown.items() if k not in pc.get("hide_fields", [])}  # 不給 AI 看的欄位
        if pc.get("detail") == "no_traits" and "background" in shown:
            shown["background"] = {k: v for k, v in shown["background"].items() if not k.startswith("行為")}
        # 有 agent_id 的檔案（0050_25_agents）：一筆就是一個人，用自己的資金與持股上限
        individual = "agent_id" in p
        for r in range(1, 2 if individual else int(pc["agents_per_profile"]) + 1):
            cash = float(p["initial_cash"] if individual else pc["initial_cash"])
            cap = float(p["cap"] if individual else pc.get("cap", 1.0))
            shares = int(cash * min(float(pc["initial_weight"]), cap) // first_price)
            a = Agent(group=p["name"], agent_id=p["agent_id"] if individual else f"{p['id']}{r}", profile=shown, cap=cap,
                      cash=cash - shares * first_price, shares=shares, avg_cost=first_price if shares else 0.0)
            a.initial_value = a.peak_nav = a.total_value(first_price)
            agents.append(a)
    check_unique(agents)
    return agents


def _day_num(x) -> int | None:
    m = re.search(r"\d+", str(x))
    return int(m.group()) if m else None


class TargetFormat:
    name = "target"
    schema = TARGET_SCHEMA

    def __init__(self, cfg: dict):
        pc = cfg["profiles"]
        with open(pc["system_prompt"], encoding="utf-8") as fp:
            self.base = fp.read().strip()
        self.tol = float(pc.get("rebalance_tolerance", 0.005))

    def system(self, agent: Agent, cfg: dict) -> str:
        fee, tax = cfg["fee_rate"] * 100, cfg["sell_tax_rate"] * 100
        persona = json.dumps(agent.profile, ensure_ascii=False, indent=2)
        return f"""{self.base}

固定人格：
```json
{persona}
```

【模擬環境】
- 你只交易一檔台股 ETF（asset）。價格是換算過的指數化價格，不是實際股價；日期以「第 N 日」表示。
- 每個交易日收盤後，你會收到當天的 market、evidence、account、recent_memory、long_memory，然後決定 target_weight：股票市值占總資產的目標比例（0 到 {agent.cap:g}）。
- 程式會在下一個交易日以開盤價把持股調整到接近 target_weight（以 1 股為單位）。買進手續費 {fee:.4g}%；賣出手續費 {fee:.4g}% 加證交稅 {tax:.4g}%。
- forecast 是你對「下一個交易日收盤價相對今天收盤價」的方向判斷。
- evidence_ids 只能填今天 evidence 裡的 id；memory_dates 只能填 recent_memory 裡出現過的 day（例如「第3日」）。
- 所有文字一律使用繁體中文。"""

    def user(self, agent: Agent, t: int, market, events_today: list[dict], use_memory: bool, cfg: dict) -> str:
        price = market.close[t]
        nav = agent.total_value(price)
        pnl, pnl_pct = agent.unrealized(price)
        chg = market.change_pct(t)
        win = market.close[max(0, t - 19): t + 1]
        prev_vol = market.volume[max(0, t - 20): t]
        payload = {
            "day": f"第{t + 1}日" if market.anonymize else f"第{t + 1}日（{market.dates[t]}）",
            "asset": "台股 ETF",
            "market": {
                "open": market.open[t], "high": market.high[t], "low": market.low[t], "close": price,
                "change_pct": None if chg is None else round(chg, 2),
                "recent_closes": market.close[max(0, t - 9): t + 1],
                "high_20d": max(win), "low_20d": min(win),
                "volume_vs_avg": round(market.volume[t] / (sum(prev_vol) / len(prev_vol)), 2) if prev_vol else None,
                **({"limit_lock": "今天整天鎖在漲停，想買的人多半買不到" if market.limit_lock(t) == "up"
                    else "今天整天鎖在跌停，想賣的人多半賣不掉"} if market.limit_lock(t) else {}),
            },
            "evidence": [{"id": e["id"], "source": e["source"], "text": e["text"]} for e in events_today],
            "account": {
                "cash": round(agent.cash), "shares": agent.shares, "avg_cost": round(agent.avg_cost, 2),
                "nav": round(nav), "weight": round(agent.weight(price), 4),
                "unrealized_pnl": round(pnl), "unrealized_pct": None if pnl_pct is None else round(pnl_pct, 2),
                "realized_pnl": round(agent.realized_pnl),
                "cumulative_return": round(nav / agent.initial_value - 1, 4),
                "drawdown": round(nav / max(agent.peak_nav, nav) - 1, 4),
                "cap": agent.cap, "buy_fee": cfg["fee_rate"], "sell_fee_and_tax": cfg["fee_rate"] + cfg["sell_tax_rate"],
            },
            "recent_memory": [],
            "long_memory": {},
        }
        if use_memory:
            m = cfg["memory"]
            payload["recent_memory"] = [{
                "day": f"第{d['day'] + 1}日", "close": d["close"],
                "change_pct": None if d["chg"] is None else round(d["chg"], 2),
                "target_weight": d.get("target_weight"), "action": d.get("action_zh"),
                "forecast": d.get("forecast"), "next_day_result": d.get("outcome"),
                "confidence": d.get("confidence"), "emotion": d.get("emotion"),
                "reason": d.get("reason"), "lesson": d.get("text"),
            } for d in agent.diary[-m["recent_days"]:]]
            payload["long_memory"] = {
                "forecasts": agent.n_forecasts, "forecast_hits": agent.n_hits, "trades": agent.n_trades,
                "peak_nav": round(agent.peak_nav), "fees_paid": round(agent.fees_paid),
                "phase_reviews": [f"第{s['from'] + 1}–{s['to'] + 1}日：{s['text']}"
                                  for s in agent.summaries[-m["max_summaries"]:]],
                "major_events": [f"第{e['day'] + 1}日：{e['event']} → 你當時：{e['reaction']}" for e in agent.event_memories],
            }
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))

    def parse(self, text: str, ctx: dict) -> tuple[dict | None, str | None, list[str]]:
        obj, err = extract_json(text)
        if err:
            return None, err, []
        soft = []
        try:
            w = float(obj.get("target_weight"))
        except (TypeError, ValueError):
            return None, f"target_weight 不是數字：{obj.get('target_weight')!r}", []
        if not 0 <= w <= 1:
            return None, f"target_weight 超出 0–1：{w}", []
        if w > ctx["cap"]:
            soft.append(f"target_weight {w:g} 超過上限，改為 {ctx["cap"]:g}")
            w = ctx["cap"]
        fc = str(obj.get("forecast", "")).strip()
        fc = FORECAST_ALIASES.get(fc, fc.lower())
        if fc not in ("up", "down", "flat", "uncertain"):
            return None, f"forecast 不合法：{obj.get('forecast')!r}", []
        conf = as_unit(obj.get("confidence"))
        if conf is None:
            return None, f"confidence 不合法：{obj.get('confidence')!r}", []
        reason = str(obj.get("reason") or "").strip()
        if not reason:
            return None, "缺少 reason", []
        emo_in = obj.get("emotion") if isinstance(obj.get("emotion"), dict) else {}
        emotion = {k: as_unit(emo_in.get(k)) for k in ("fear", "fomo", "regret")}
        if any(v is None for v in emotion.values()):
            soft.append("emotion 欄位不完整")
        ev_in = obj.get("evidence_ids") if isinstance(obj.get("evidence_ids"), list) else []
        ev = [str(x) for x in ev_in if str(x) in ctx["evidence_ids"]]
        if len(ev) < len(ev_in):
            soft.append(f"引用了今天不存在的新聞：{[x for x in ev_in if str(x) not in ctx['evidence_ids']]}")
        mem_in = obj.get("memory_dates") if isinstance(obj.get("memory_dates"), list) else []
        mem = [n for n in (_day_num(x) for x in mem_in) if n is not None and 1 <= n <= ctx["t"]]
        if len(mem) < len(mem_in):
            soft.append(f"引用了不存在的記憶：{[x for x in mem_in if _day_num(x) is None or not 1 <= _day_num(x) <= ctx['t']]}")
        return {"target_weight": w, "forecast": fc, "confidence": conf, "emotion": emotion,
                "evidence_ids": ev, "memory_dates": sorted(set(mem)), "reason": reason,
                "lesson": str(obj.get("lesson") or "").strip()}, None, soft

    def resolve(self, agent: Agent, t: int, market, d: dict | None, flags: list[str], cfg: dict, ctx: dict) -> dict:
        price = market.close[t]
        w_now = agent.weight(price)
        if d is None:
            raw = ("", "")
            d = {"target_weight": w_now, "forecast": None, "confidence": None, "emotion": None,
                 "evidence_ids": [], "memory_dates": [], "reason": "", "lesson": ""}
            flags.append("不合格輸出，維持原配置")
        else:
            raw = ("target", d["target_weight"])
        tw = d["target_weight"]
        action = "buy" if tw > w_now + self.tol else "sell" if tw < w_now - self.tol else "hold"
        if action == "buy" and agent.cash < price * (1 + cfg["fee_rate"]):
            flags.append("現金不足一股，維持原配置")
            action = "hold"
        ev_text = {e["id"]: e["text"] for e in ctx["events"]}
        basis = [f"新聞 {i}：{ev_text.get(i, '')}" for i in d["evidence_ids"]] + \
                [f"記憶：第{n}日" for n in d["memory_dates"]]
        label = f"目標 {tw * 100:.0f}%（{'維持' if action == 'hold' else ACTION_ZH[action]}）"
        order = None if action == "hold" else {"type": "target", "action": action, "target_weight": tw}
        return {"action": action, "pct": None, "label": label, "order": order, "target_weight": tw,
                "weight_before": w_now, "reason": d["reason"], "basis": basis, "confidence": d["confidence"],
                "diary": d["lesson"], "forecast": d["forecast"], "emotion": d["emotion"],
                "evidence_ids": d["evidence_ids"], "memory_refs": d["memory_dates"],
                "raw_action": raw[0], "raw_value": raw[1]}
