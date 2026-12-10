"""執行投資客群模擬。

    python run.py                                     # 依 config.json 執行
    python run.py --backend mock --days 10            # 不呼叫 API，測試流程
    python run.py --backend api --days 5 --agents A1,B1
    python run.py --backend anthropic --repeats 3     # 正式實驗：同設定重複跑 3 次
    python run.py --no-memory                         # 消融：不給記憶
    python run.py --no-events                         # 消融：不給新聞事件
"""
import argparse
import json
import os
from datetime import datetime

from sim.engine import run_simulation


def load_dotenv(path: str = ".env"):
    """讀取 .env 的 KEY=VALUE（已在系統設定的環境變數優先）。"""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as fp:
        for line in fp:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key, value = key.strip(), value.strip().strip('"').strip("'")
            if key and value and not os.environ.get(key):
                os.environ[key] = value


def print_summary(s: dict, cfg: dict):
    print(f"\n{'代理人':<6}{'客群':<12}{'報酬率%':>9}{'成交筆數':>8}{'不合格輸出':>8}{'預測命中':>10}")
    for a in s["agents"]:
        hit = f"{a['forecast_hits']}/{a['forecasts']}" if a.get("forecasts") else "—"
        print(f"{a['agent']:<8}{a['group']:<12}{a['return_pct']:>9.2f}{a['trades']:>10}{a['invalid_outputs']:>10}{hit:>12}")
    u = s["usage"]
    print(f"\nLLM 呼叫 {u['calls']} 次｜輸入 {u.get('input_tokens', 0):,}｜輸出 {u.get('output_tokens', 0):,}"
          f"｜快取讀取 {u.get('cache_read_input_tokens', 0):,}｜快取寫入 {u.get('cache_creation_input_tokens', 0):,} tokens")
    if cfg["backend"] == "anthropic":
        p = cfg["anthropic"]["price_per_mtok"]
        cost = (u.get("input_tokens", 0) * p["input"] + u.get("output_tokens", 0) * p["output"]
                + u.get("cache_read_input_tokens", 0) * p["cache_read"]
                + u.get("cache_creation_input_tokens", 0) * p["cache_write"]) / 1e6
        print(f"估計費用：約 US$ {cost:.2f}（依 config 的單價計算）")


def main():
    p = argparse.ArgumentParser(description="GenAI 投資客群模擬")
    p.add_argument("--config", default="config.json")
    p.add_argument("--backend", choices=["mock", "api", "anthropic"])
    p.add_argument("--model", help="覆蓋 config 中目前 backend 的模型")
    p.add_argument("--start", help="起始日期，例如 2025-04-01（覆蓋 config）")
    p.add_argument("--end", help="結束日期，例如 2025-04-11（覆蓋 config）")
    p.add_argument("--days", type=int, help="只跑前 N 個交易日（測試用）")
    p.add_argument("--agents", help="只跑指定代理人，逗號分隔，例如 A1,B1")
    p.add_argument("--personas", help="客群檔：.json（組員人格，target_weight 格式）或 .csv（買賣動作格式）")
    p.add_argument("--per-profile", type=int, help="JSON 人格：每類產生幾位代理人（覆蓋 config）")
    p.add_argument("--hide-traits", action="store_true",
                   help="JSON 人格：不給 AI 看 25 項特質分數與行為描述（對照實驗）")
    p.add_argument("--repeats", type=int, default=1, help="同一設定重複跑幾次（檢驗穩定性）")
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--no-memory", action="store_true", help="不提供跨日記憶（消融實驗）")
    p.add_argument("--no-events", action="store_true", help="不提供新聞事件（消融實驗）")
    p.add_argument("--name", help="輸出資料夾名稱（預設為時間戳記）")
    args = p.parse_args()
    load_dotenv()

    with open(args.config, encoding="utf-8") as fp:
        cfg = json.load(fp)
    if args.backend:
        cfg["backend"] = args.backend
    if args.start:
        cfg["start_date"] = args.start
    if args.end:
        cfg["end_date"] = args.end
    if args.model and cfg["backend"] in ("api", "anthropic"):
        cfg[cfg["backend"]]["model"] = args.model
    if args.personas:
        cfg["personas_file"] = args.personas
    if args.per_profile:
        cfg["profiles"]["agents_per_profile"] = args.per_profile
    if args.hide_traits:
        cfg["profiles"]["detail"] = "no_traits"

    tag = (cfg["backend"] + ("_nomem" if args.no_memory else "") + ("_noevents" if args.no_events else "")
           + ("_notraits" if args.hide_traits else ""))
    base = os.path.join(cfg["output_dir"], args.name or f"{datetime.now():%Y%m%d_%H%M%S}_{tag}")
    os.makedirs(base, exist_ok=True)
    with open(os.path.join(base, "config.json"), "w", encoding="utf-8") as fp:
        json.dump({"config": cfg, "args": vars(args)}, fp, ensure_ascii=False, indent=2)

    agents = [x.strip() for x in args.agents.split(",")] if args.agents else None
    for r in range(1, args.repeats + 1):
        out = base if args.repeats == 1 else os.path.join(base, f"r{r}")
        print(f"=== 第 {r}/{args.repeats} 次｜backend={cfg['backend']}｜輸出 → {out}")
        try:
            s = run_simulation(cfg, out, seed=args.seed + r - 1, use_memory=not args.no_memory,
                               use_events=not args.no_events, max_days=args.days, only_agents=agents)
        except RuntimeError as e:
            raise SystemExit(f"\n❌ 模擬中止：{e}\n（已完成的部分仍保留在 {out}）")
        print_summary(s, cfg)


if __name__ == "__main__":
    main()
