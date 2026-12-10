"""抓取證交所個股日成交資訊（只用 Python 標準函式庫）。

用法:
    python3 fetch_0050.py                      # 預設 0050, 2025/01 ~ 2025/09
    python3 fetch_0050.py 2330 2025-01 2025-12 # 自訂股票代號與月份區間
"""
import csv
import json
import sys
import time
import urllib.request

API = "https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY?date={date}&stockNo={stock}&response=json"
HEADERS = {"User-Agent": "Mozilla/5.0"}


def roc_to_iso(roc: str) -> str:
    """'114/01/02' -> '2025-01-02'"""
    y, m, d = roc.split("/")
    return f"{int(y) + 1911}-{m}-{d}"


def to_num(s: str):
    s = s.replace(",", "").strip()
    if s in ("", "--", "X0.00"):
        return None
    s = s.lstrip("X+")  # 漲跌價差可能帶 X（除權息）或 +
    return float(s)


def fetch_month(stock: str, year: int, month: int):
    url = API.format(date=f"{year}{month:02d}01", stock=stock)
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.load(r)
    if data.get("stat") != "OK":
        print(f"  {year}-{month:02d}: {data.get('stat')}", file=sys.stderr)
        return []
    rows = []
    for f in data["data"]:
        rows.append({
            "date": roc_to_iso(f[0]),
            "volume_shares": int(f[1].replace(",", "")),
            "turnover_twd": int(f[2].replace(",", "")),
            "open": to_num(f[3]),
            "high": to_num(f[4]),
            "low": to_num(f[5]),
            "close": to_num(f[6]),
            "change": to_num(f[7]),
            "transactions": int(f[8].replace(",", "")),
        })
    return rows


def month_range(start: str, end: str):
    y, m = map(int, start.split("-"))
    ey, em = map(int, end.split("-"))
    while (y, m) <= (ey, em):
        yield y, m
        m += 1
        if m > 12:
            y, m = y + 1, 1


def main():
    stock = sys.argv[1] if len(sys.argv) > 1 else "0050"
    start = sys.argv[2] if len(sys.argv) > 2 else "2025-01"
    end = sys.argv[3] if len(sys.argv) > 3 else "2025-09"

    all_rows = []
    for y, m in month_range(start, end):
        rows = fetch_month(stock, y, m)
        print(f"{y}-{m:02d}: {len(rows)} 筆")
        all_rows.extend(rows)
        time.sleep(3)  # 證交所會擋太頻繁的請求

    out = f"{stock}_{start}_{end}.csv"
    with open(out, "w", newline="", encoding="utf-8-sig") as fp:  # utf-8-sig 讓 Excel 正常開
        w = csv.DictWriter(fp, fieldnames=list(all_rows[0].keys()))
        w.writeheader()
        w.writerows(all_rows)
    print(f"共 {len(all_rows)} 筆 -> {out}")


if __name__ == "__main__":
    main()
