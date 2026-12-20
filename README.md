# GenAI 投資人模擬：0050 × 125 位 AI 代理人

永豐「生成式 AI 與行為財務研究」組的模擬程式。每位 AI 代理人依自己的人格與財務背景，逐日看 0050 行情、新聞、帳戶與記憶，決定目標持股比例，並寫下理由、漲跌預測與情緒。

## 快速開始

```bash
python3 -m venv .venv                          # 不需要安裝任何套件
cp .env.example .env                           # 填入 API 網址、金鑰與模型，不要上傳或傳給別人
.venv/bin/python run.py --config config_125.json --backend mock --start 2025-08-01 --end 2025-08-08   # 不呼叫 API，測試流程
```

## 檔案結構

| 檔案／資料夾 | 內容 |
|---|---|
| `run.py` | 執行模擬 |
| `report.py`、`report_template.html` | 把一次模擬的輸出做成圖表報表（`report.html`） |
| `sim/` | 模擬引擎：`engine.py` 每日流程、`profiles.py` 人格與決策格式、`market.py` 行情與新聞、`llm.py` 模型後端、`agent.py` 共用部分 |
| `config_125.json` | **目前正式實驗用的設定**（125 人） |
| `config.json` | 25 人版的設定 |
| `0050_125_agents/` | 組員提供的 125 位代理人與 system prompt（程式只讀不改） |
| `0050_25_agents/`、`0050_agent_export/` | 較早版本的人格設定 |
| `events.csv` | 新聞事件表（AI 看到的新聞） |
| `0050_2020-01_2026-11_adj.csv` | 0050 日行情，已做 2025/6/18 的 1 拆 4 調整 |
| `fetch_0050.py`、`adjust_split.py` | 從證交所抓行情、做分割調整 |
| `outputs/run125n/batches.json` | 分批執行的代理人名單 |

## 正式實驗（125 人，Nemotron）

- **模型**：NVIDIA Nemotron 3.5 Super，透過 OpenAI 相容 API 呼叫（網址、金鑰、模型代號設定在 `.env`）
- **代理人**：5 種人格 × 5 種財務背景 × 5 人；每人用自己的起始資金與持股上限，起始全現金
- **三段期間**：

| 期間 | 交易日 | 呼叫次數 |
|---|---|---|
| 2022 CPI 放緩（2022/11/10～11/17） | 5 | 625 |
| 2025 年 8 月（2025/8/1～9/1） | 21 | 2,625 |
| 2026 年 7 月（2026/7/23～8/3） | 7 | 875 |

結束日期多一天，是為了讓最後一個交易日的決策也能在隔天開盤成交。

### 分批執行

API 每天有 1,000 次的呼叫上限（台灣時間早上 8 點重置），所以按**代理人**分批、分天跑。每位代理人的整段期間都在同一批內連續完成。代理人之間沒有互動，分批不影響結果。

```bash
B=$(python3 -c "import json;print(','.join(json.load(open('outputs/run125n/batches.json'))['aug_batch3']))")
.venv/bin/python run.py --config config_125.json --backend api \
  --start 2025-08-01 --end 2025-09-01 --agents "$B" --name run125n/aug2025_batch3
.venv/bin/python report.py outputs/run125n/aug2025_batch3
```

| 天 | 跑什麼 | 呼叫次數 |
|---|---|---|
| 1 | CPI 全部 125 人 ＋ `aug_batch1`（16 人） | 961 |
| 2 | `aug_batch2`（46 人） | 966 |
| 3 | `aug_batch3`（46 人） | 966 |
| 4 | `aug_batch4`（17 人）＋ `jul2026_batch1`（88 人） | 973 |
| 5 | `jul2026_batch2`（37 人） | 259 |

開跑前請先到服務商的帳戶頁面確認剩餘額度。

### 合併分批結果

分批跑完後，用 `merge_runs.py` 把同一段期間的各批合成一份，再產生報表。合併前會檢查各批的設定、模型、期間是否一致，以及有沒有重複的代理人；不一致就停止。

```bash
.venv/bin/python merge_runs.py outputs/run125n/aug2025 outputs/run125n/aug2025_batch{1,2,3,4}
.venv/bin/python report.py outputs/run125n/aug2025

.venv/bin/python merge_runs.py outputs/run125n/jul2026 outputs/run125n/jul2026_batch1 outputs/run125n/jul2026_batch2
.venv/bin/python report.py outputs/run125n/jul2026
```

CPI 是一次跑完 125 人，不需要合併。

### 無記憶對照

2026/7 期間另外跑一次不給記憶的對照組（看不到過去的決策日記、重大事件記憶與累積統計，但仍看得到當天行情、新聞與目前帳戶）。125 人 × 7 天共 875 次呼叫，一天的額度內可以一次跑完：

```bash
.venv/bin/python run.py --config config_125.json --backend api --no-memory \
  --start 2026-07-23 --end 2026-08-03 --name run125n/jul2026_nomem
.venv/bin/python report.py outputs/run125n/jul2026_nomem
```

### 執行期間（台灣時間）

| 期間 | 執行日期 |
|---|---|
| CPI（125 人）、8 月第 1 批 | 2026/12/9～12/10 |
| 8 月第 2 批 | 12/10 |
| 8 月第 3 批 | 12/11 |
| 8 月第 4 批、2026/7 第 1 批 | 12/12 |
| 2026/7 第 2 批 | 12/13 |
| 2026/7 無記憶對照 | 12/19 |

## 模擬規則

**每個交易日：**
1. 開盤：以開盤價執行前一天收盤後的決定（手續費 0.1425%，賣出另加證交稅 0.1%，以 1 股為單位）
2. 收盤：結算資產，核對前一天的漲跌預測
3. 收盤後：AI 看當天行情、新聞、帳戶與記憶，回覆目標持股比例、隔天漲跌預測、信心、情緒（恐懼／錯失恐懼／後悔）、理由與心得
4. 記下決策，隔天開盤照目標比例買賣（相差 0.5 個百分點以內不交易）

**其他規則：**
- **帳戶由程式計算**：現金、持股、成本、損益都由程式算，不交給 AI 記
- **記憶**：最近 5 天的紀錄，加上經歷過的重大新聞與當時的反應
- **匿名化**：價格換算成第一天 = 100，日期只顯示「第 N 日」，新聞改寫成不提公司名稱與年份
- **不給 AI 看實驗設計**：`agent_id`、`original_id`、`background_id`、`variant`、`note` 不放進 prompt
- **一字漲跌停**：整天鎖在漲停時買單不成交、鎖在跌停時賣單不成交，AI 當天也會看到提示
- **輸出不合格**：重問一次，仍不合格就維持原配置並記錄；引用不存在的新聞或記憶時，刪掉該筆引用並標記

## 新聞事件表（`events.csv`）

| 欄位 | 說明 |
|---|---|
| `日期` | 消息公開的日期；不是交易日會順延到下一個交易日 |
| `事件` | 給 AI 看的內容。不寫公司名稱與年份，只放台股收盤前已公開的消息 |
| `類別` | 自己分類用，不給 AI 看 |
| `資訊類型` | `official`、`research`、`fundamentals`、`news`、`technical`、`social`、`peers`，對應人格的資訊來源權重 |
| `來源` | 新聞連結，寫報告用，不給 AI 看 |

內容裡的逗號請用全形「，」。

## 輸出（`outputs/<名稱>/`）

| 檔案 | 內容 |
|---|---|
| `decisions.csv` | 每人每天的目標持股、預測、情緒、理由、系統標記 |
| `trades.csv` | 實際成交（含漲跌停未成交紀錄） |
| `portfolio.csv` | 每人每天的現金、持股、總資產、報酬率 |
| `summary.json` | 每人的最終報酬、成交筆數、預測命中次數、token 用量 |
| `llm_calls.jsonl` | 每次呼叫 AI 的完整輸入與原始回覆（含實際回答的模型名稱） |
| `memory.jsonl`、`agents.json` | 每日記憶快照、每人的人格與 system prompt |
| `config.json` | 這次執行使用的設定 |
| `report.html` | 圖表報表（用瀏覽器開啟） |

實驗輸出檔案大，不放在 GitHub，另外傳。

## 其他參數

```bash
--backend mock|api|anthropic          # 模型後端；mock 不呼叫 API
--start / --end                       # 期間
--agents A-B1-01,B-B2-03              # 只跑指定代理人
--repeats 3                           # 同設定重複跑幾次
--no-memory / --no-events             # 消融：不給記憶／不給新聞
--hide-traits                         # 對照：不給 AI 看 25 項特質分數與行為描述
--model 模型名稱                       # 覆蓋設定檔裡的模型
```

## 已知限制

- 未處理配息
- 只有單一標的（0050），只在收盤後決策
- AI 輸出有隨機性；理由是 AI 的自述，不等於內部真正的推理過程
- 新聞雖已匿名化，模型仍可能認出知名歷史事件
- 模型可能被服務商下架或更新（ERNIE 已下架），每次呼叫都有記錄模型名稱可供核對
- 2025/12 以前用 ERNIE 跑的結果（`run1/`、`run125/`）不可和 Nemotron 的結果比較
