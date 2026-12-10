"""把股票分割前的價格調整成分割後的基準。

價格欄位（開高低收、漲跌）除以 ratio，成交股數乘以 ratio；
成交金額、成交筆數不受分割影響，維持原值。

用法:
    python3 adjust_split.py                                   # 預設 0050：2025-06-18 起 1 拆 4
    python3 adjust_split.py 輸入.csv 分割後首個交易日 比例      # 例：python3 adjust_split.py x.csv 2025-06-18 4
"""
import csv
import sys

PRICE_COLS = ["open", "high", "low", "close", "change"]


def main():
    src = sys.argv[1] if len(sys.argv) > 1 else "0050_2025-01_2025-09.csv"
    split_date = sys.argv[2] if len(sys.argv) > 2 else "2025-06-18"
    ratio = float(sys.argv[3]) if len(sys.argv) > 3 else 4

    with open(src, newline="", encoding="utf-8-sig") as fp:
        reader = csv.DictReader(fp)
        fields = reader.fieldnames
        rows = list(reader)

    n = 0
    for r in rows:
        if r["date"] < split_date:  # ISO 日期字串可直接比較
            for c in PRICE_COLS:
                if r[c]:
                    r[c] = f"{float(r[c]) / ratio:.4f}".rstrip("0").rstrip(".")
            r["volume_shares"] = str(round(int(r["volume_shares"]) * ratio))
            n += 1

    out = src.replace(".csv", "_adj.csv")
    with open(out, "w", newline="", encoding="utf-8-sig") as fp:
        w = csv.DictWriter(fp, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)
    print(f"調整 {n} 筆（{split_date} 之前，價格 ÷{ratio:g}、股數 ×{ratio:g}）-> {out}")


if __name__ == "__main__":
    main()
