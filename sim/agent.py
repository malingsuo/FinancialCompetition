"""代理人共用部分，以及「CSV 客群 + 買賣動作」格式（ActionFormat）。

客群設定檔（personas.csv）只有 4 個必填欄位：客群、代理人編號、初始現金、初始持股。
其他欄位（年齡、風險承受度……）可以自由增減，程式會全部放進人設描述，不用改程式。

另一種格式（組員的 profiles.json + target_weight）在 profiles.py。
"""
from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field

REQUIRED = ["客群", "代理人編號", "初始現金", "初始持股"]

DECISION_SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["buy", "sell", "hold"]},
        "pct": {"type": "number"},
        "reason": {"type": "string"},
        "basis": {"type": "array", "items": {"type": "string"}},
        "confidence": {"type": "number"},
        "diary": {"type": "string"},
    },
    "required": ["action", "pct", "reason", "basis", "confidence", "diary"],
    "additionalProperties": False,
}

SUMMARY_SCHEMA = {
    "type": "object",
    "properties": {"summary": {"type": "string"}},
    "required": ["summary"],
    "additionalProperties": False,
}

ACTION_ALIASES = {"買進": "buy", "買入": "buy", "賣出": "sell", "持有": "hold", "觀望": "hold", "持有觀望": "hold"}
ACTION_ZH = {"buy": "買進", "sell": "賣出", "hold": "持有觀望"}


@dataclass
class Agent:
    group: str
    agent_id: str
    profile: dict
    cash: float
    shares: int
    avg_cost: float
    initial_value: float = 0.0
    realized_pnl: float = 0.0
    peak_nav: float = 0.0
    cap: float = 1.0                                    # 持股比例上限
    fees_paid: float = 0.0
    n_trades: int = 0
    n_forecasts: int = 0
    n_hits: int = 0
    diary: list = field(default_factory=list)           # 每日決策與心得
    summaries: list = field(default_factory=list)       # 階段回顧：{from, to, text}
    event_memories: list = field(default_factory=list)  # 重大事件：{day, event, reaction}
    pending: dict | None = None                         # 明天開盤要執行的委託
    system_prompt: str = ""

    def unrealized(self, price: float) -> tuple[float, float | None]:
        if self.shares == 0:
            return 0.0, None
        pnl = (price - self.avg_cost) * self.shares
        return pnl, (price / self.avg_cost - 1) * 100

    def total_value(self, price: float) -> float:
        return self.cash + self.shares * price

    def weight(self, price: float) -> float:
        nav = self.total_value(price)
        return self.shares * price / nav if nav > 0 else 0.0


def load_personas(path: str, first_price: float) -> list[Agent]:
    agents = []
    with open(path, newline="", encoding="utf-8-sig") as fp:
        reader = csv.DictReader(fp)
        missing = [c for c in REQUIRED if c not in (reader.fieldnames or [])]
        if missing:
            raise ValueError(f"{path} 缺少必填欄位：{missing}")
        for r in reader:
            aid = (r.get("代理人編號") or "").strip()
            if not aid:
                continue
            profile = {k.strip(): v.strip() for k, v in r.items()
                       if k and k not in REQUIRED and v and v.strip()}
            cash = float(r["初始現金"].replace(",", "") or 0)
            shares = int(float(r["初始持股"].replace(",", "") or 0))
            a = Agent(group=r["客群"].strip(), agent_id=aid, profile=profile, cash=cash, shares=shares,
                      avg_cost=first_price if shares else 0.0)
            a.initial_value = a.peak_nav = a.total_value(first_price)
            agents.append(a)
    check_unique(agents)
    return agents


def check_unique(agents: list[Agent]):
    ids = [a.agent_id for a in agents]
    dup = {i for i in ids if ids.count(i) > 1}
    if dup:
        raise ValueError(f"代理人編號重複：{dup}")


def extract_json(text: str) -> tuple[dict | None, str | None]:
    if not text or not text.strip():
        return None, "空白回覆"
    s = text.strip()
    i, j = s.find("{"), s.rfind("}")
    if i < 0 or j < i:
        return None, "找不到 JSON 物件"
    try:
        obj = json.loads(s[i:j + 1])
    except json.JSONDecodeError:
        return None, "JSON 解析失敗"
    if not isinstance(obj, dict):
        return None, "JSON 不是物件"
    return obj, None


def as_unit(x) -> float | None:
    """0–1 之間的數字，否則 None。"""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if 0 <= v <= 1 else None


# ---------------------------------------------------------------- 階段回顧（兩種格式共用）

def build_summary_prompt(entries: list[dict]) -> str:
    lines = [f"- 第 {d['day'] + 1} 個交易日（收盤 {d['close']:.2f}）：{d['action']}。{d['text']}" for d in entries]
    return ("以下是你最近一段期間的投資紀錄：\n" + "\n".join(lines) +
            "\n\n請用你自己的口吻寫一段 80 字以內的階段回顧：這段期間發生了什麼、你做了什麼、有什麼感受或心得。"
            '只回覆一個 JSON 物件：{"summary": "回顧內容"}')


def parse_summary(text: str) -> str:
    obj, _ = extract_json(text)
    if obj and isinstance(obj.get("summary"), str):
        return obj["summary"].strip()
    return (text or "").strip()


# ---------------------------------------------------------------- ActionFormat：買進／賣出／觀望 + 比例
# 注意：prompt 裡刻意不提任何行為財務偏誤的名稱（處分效果、損失趨避…），
# 避免 AI 照著研究者的預期作答。

class ActionFormat:
    name = "action"
    schema = DECISION_SCHEMA

    def system(self, agent: Agent, cfg: dict) -> str:
        fee, tax = cfg["fee_rate"], cfg["sell_tax_rate"]
        persona = "\n".join(f"- {k}：{v}" for k, v in agent.profile.items())
        return f"""你正在參與一個投資決策模擬。請以下面這位投資人的身分、用他的知識、習慣和處境來思考與決定。

【你的身分】
- 投資人類型：{agent.group}
{persona}

【市場與交易規則】
- 你只能交易一檔台股 ETF（以下稱「這檔 ETF」）。畫面上的價格是換算過的指數化價格，不是實際股價。
- 每個交易日收盤後，你會看到當天行情、新聞、自己的帳戶與過去的記憶，然後決定下一個交易日開盤要買進、賣出或持有觀望。
- 委託在下一個交易日以開盤價成交。買進手續費 {fee * 100:.4g}%；賣出手續費 {fee * 100:.4g}% 加證交稅 {tax * 100:.4g}%。
- 可以買零股（1 股為單位）。不能借錢，也不能放空。
- 所有回覆一律使用繁體中文。"""

    def user(self, agent: Agent, t: int, market, events_today: list[dict], use_memory: bool, cfg: dict) -> str:
        price = market.close[t]
        pnl, pnl_pct = agent.unrealized(price)
        total = agent.total_value(price)
        ret = (total / agent.initial_value - 1) * 100 if agent.initial_value else 0.0

        parts = [f"【{market.day_label(t)}　收盤後】", market.describe(t), ""]
        parts.append("【今日新聞】")
        parts += [f"- {e['text']}" for e in events_today] or ["- 今天沒有特別的新聞。"]
        parts.append("")

        parts.append("【你的帳戶】")
        parts.append(f"現金：{agent.cash:,.0f} 元")
        if agent.shares:
            parts.append(f"持股：{agent.shares:,} 股，平均成本 {agent.avg_cost:.2f}，市值 {agent.shares * price:,.0f} 元")
            parts.append(f"未實現損益：{pnl:+,.0f} 元（{pnl_pct:+.2f}%）")
        else:
            parts.append("持股：0 股")
        parts.append(f"已實現損益：{agent.realized_pnl:+,.0f} 元")
        parts.append(f"總資產：{total:,.0f} 元（起始 {agent.initial_value:,.0f} 元，累積報酬 {ret:+.2f}%）")
        parts.append("")

        if use_memory:
            m = cfg["memory"]
            parts.append("【你的記憶】")
            if agent.event_memories:
                parts.append("經歷過的重大事件：")
                parts += [f"- 第 {e['day'] + 1} 個交易日：{e['event']}　→ 你當時：{e['reaction']}"
                          for e in agent.event_memories]
            if agent.summaries:
                parts.append("你寫過的階段回顧：")
                parts += [f"- 第 {s['from'] + 1}–{s['to'] + 1} 個交易日：{s['text']}"
                          for s in agent.summaries[-m["max_summaries"]:]]
            recent = agent.diary[-m["recent_days"]:]
            if recent:
                parts.append(f"最近 {len(recent)} 天的日記：")
                for d in recent:
                    chg = f"，{d['chg']:+.2f}%" if d["chg"] is not None else ""
                    parts.append(f"- 第 {d['day'] + 1} 個交易日（收盤 {d['close']:.2f}{chg}）：決定{d['action']}。{d['text']}")
            if not (agent.event_memories or agent.summaries or recent):
                parts.append("（這是你的第一天，還沒有記憶。）")
            parts.append("")

        parts.append("""請決定下一個交易日開盤的操作，只回覆一個 JSON 物件，欄位如下：
- action："buy"（買進）、"sell"（賣出）或 "hold"（持有觀望）
- pct：0–100。買進時是「可用現金」的百分比；賣出時是「目前持股」的百分比；持有觀望填 0
- reason：用第一人稱說明你為什麼這樣決定（150 字以內，持有觀望也要說明）
- basis：這次決策主要依據了哪些資訊（字串陣列，例如今天的新聞、價格變化、帳戶損益、過去的記憶）
- confidence：0–1，你對這個決定有多大把握
- diary：今天想記下來的心得（50 字以內），會成為你之後的記憶""")
        return "\n".join(parts)

    def parse(self, text: str, ctx: dict) -> tuple[dict | None, str | None, list[str]]:
        obj, err = extract_json(text)
        if err:
            return None, err, []
        action = str(obj.get("action", "")).strip()
        action = ACTION_ALIASES.get(action, action.lower())
        if action not in ("buy", "sell", "hold"):
            return None, f"action 不合法：{obj.get('action')!r}", []
        try:
            pct = float(obj.get("pct"))
        except (TypeError, ValueError):
            return None, f"pct 不是數字：{obj.get('pct')!r}", []
        if not 0 <= pct <= 100:
            return None, f"pct 超出 0–100：{pct}", []
        reason = str(obj.get("reason") or "").strip()
        if not reason:
            return None, "缺少 reason", []
        basis = obj.get("basis") or []
        if not isinstance(basis, list):
            basis = [str(basis)]
        return {"action": action, "pct": pct, "reason": reason, "basis": [str(b) for b in basis],
                "confidence": as_unit(obj.get("confidence")), "diary": str(obj.get("diary") or "").strip()}, None, []

    def resolve(self, agent: Agent, t: int, market, d: dict | None, flags: list[str], cfg: dict, ctx: dict) -> dict:
        """把 LLM 決策轉成可執行的委託；不可行的改為觀望並記錄。"""
        price, fee_r = market.close[t], cfg["fee_rate"]
        if d is None:
            raw = ("", "")
            d = {"action": "hold", "pct": 0.0, "reason": "", "basis": [], "confidence": None, "diary": ""}
            flags.append("不合格輸出，視為持有觀望")
        else:
            raw = (d["action"], d["pct"])
        if d["action"] == "hold":
            d["pct"] = 0.0
        elif d["pct"] == 0:
            flags.append("pct 為 0，視為持有觀望")
            d["action"] = "hold"
        elif d["action"] == "buy" and agent.cash < price * (1 + fee_r):
            flags.append("現金不足一股，改為持有觀望")
            d["action"], d["pct"] = "hold", 0.0
        elif d["action"] == "sell" and agent.shares == 0:
            flags.append("沒有持股可賣，改為持有觀望")
            d["action"], d["pct"] = "hold", 0.0
        label = ACTION_ZH[d["action"]] + (f" {d['pct']:g}%" if d["action"] != "hold" else "")
        order = None if d["action"] == "hold" else {"type": "action", "action": d["action"], "pct": d["pct"]}
        return {**d, "label": label, "order": order, "target_weight": None, "weight_before": agent.weight(price),
                "forecast": None, "emotion": None, "evidence_ids": [], "memory_refs": [],
                "raw_action": raw[0], "raw_value": raw[1]}
