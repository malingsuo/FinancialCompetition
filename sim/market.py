"""行情與事件。

匿名化（anonymize=true）時：
- 價格以第一天收盤 = base（預設 100）重新縮放，避免 AI 從價位認出標的
- 只顯示「第 N 個交易日」，不顯示真實日期
真實日期仍保留在輸出紀錄中，供事後分析。
"""
from __future__ import annotations

import bisect
import csv


class Market:
    def __init__(self, csv_path: str, start: str | None = None, end: str | None = None,
                 anonymize: bool = True, base: float = 100.0):
        rows = []
        with open(csv_path, newline="", encoding="utf-8-sig") as fp:
            for r in csv.DictReader(fp):
                if start and r["date"] < start:
                    continue
                if end and r["date"] > end:
                    continue
                rows.append(r)
        if not rows:
            raise ValueError(f"{csv_path} 在 {start}~{end} 之間沒有資料")
        k = base / float(rows[0]["close"]) if anonymize else 1.0
        self.anonymize = anonymize
        self.dates = [r["date"] for r in rows]
        self.open = [round(float(r["open"]) * k, 2) for r in rows]
        self.high = [round(float(r["high"]) * k, 2) for r in rows]
        self.low = [round(float(r["low"]) * k, 2) for r in rows]
        self.close = [round(float(r["close"]) * k, 2) for r in rows]
        self.volume = [int(r["volume_shares"]) for r in rows]

    def __len__(self):
        return len(self.dates)

    def day_label(self, t: int) -> str:
        label = f"第 {t + 1} 個交易日"
        return label if self.anonymize else f"{label}（{self.dates[t]}）"

    def change_pct(self, t: int) -> float | None:
        return None if t == 0 else (self.close[t] / self.close[t - 1] - 1) * 100

    def limit_lock(self, t: int) -> str | None:
        """一字漲停／跌停：開高低收同一價，且漲跌幅接近 10%。回傳 "up"、"down" 或 None。"""
        chg = self.change_pct(t)
        if chg is None or abs(chg) < 9 or not (self.open[t] == self.high[t] == self.low[t] == self.close[t]):
            return None
        return "up" if chg > 0 else "down"

    def describe(self, t: int) -> str:
        chg = self.change_pct(t)
        chg_s = f"（較前一交易日 {chg:+.2f}%）" if chg is not None else ""
        lines = [
            f"開盤 {self.open[t]:.2f}　最高 {self.high[t]:.2f}　最低 {self.low[t]:.2f}　收盤 {self.close[t]:.2f}{chg_s}",
        ]
        recent = self.close[max(0, t - 9): t + 1]
        lines.append(f"近 {len(recent)} 日收盤（舊→新）：" + "、".join(f"{c:.2f}" for c in recent))
        win = self.close[max(0, t - 19): t + 1]
        lines.append(f"近 {len(win)} 日最高收盤 {max(win):.2f}／最低收盤 {min(win):.2f}")
        prev = self.volume[max(0, t - 20): t]
        if prev:
            ratio = self.volume[t] / (sum(prev) / len(prev))
            lines.append(f"今日成交量約為近 {len(prev)} 日平均的 {ratio:.1f} 倍")
        lock = self.limit_lock(t)
        if lock:  # 只有鎖死的日子才多一行，其他日子的內容和以前完全相同
            lines.append("今天整天鎖在漲停，想買的人多半買不到。" if lock == "up" else "今天整天鎖在跌停，想賣的人多半賣不掉。")
        return "\n".join(lines)


SOURCE_TYPES = ("official", "research", "fundamentals", "news", "technical", "social", "peers")


def load_events(path: str, market: Market) -> dict[int, list[dict]]:
    """讀事件表，對應到「日期當天或之後的第一個交易日」（假日發生的事件順延）。

    「資訊類型」欄對應組員人格的來源權重（official、research、fundamentals、news、
    technical、social、peers），沒填時視為 news。
    """
    by_day: dict[int, list[dict]] = {}
    with open(path, newline="", encoding="utf-8-sig") as fp:
        for r in csv.DictReader(fp):
            date = (r.get("日期") or "").strip()
            text = (r.get("事件") or "").strip()
            if not date or not text or date < market.dates[0]:
                continue
            t = bisect.bisect_left(market.dates, date)
            if t >= len(market):
                continue
            source = (r.get("資訊類型") or "news").strip().lower()
            if source not in SOURCE_TYPES:
                raise ValueError(f"{path}：資訊類型「{source}」不在 {SOURCE_TYPES} 之中")
            day = by_day.setdefault(t, [])
            day.append({"id": f"n{t + 1}-{len(day) + 1}", "date": date, "text": text, "source": source,
                        "category": (r.get("類別") or "").strip()})
    return by_day
