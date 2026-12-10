"""LLM 後端：mock（不花錢的流程測試）、api（OpenAI 相容的 chat completions API）、anthropic（Claude）。

每個後端都實作 complete(system, user, schema) -> LLMResult。
API 層級的錯誤（網路、額度、金鑰）會直接丟出例外讓整次模擬中止，
不會被默默當成「觀望」，以免汙染實驗結果。
"""
from __future__ import annotations

import http.client
import json
import os
import random
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field


@dataclass
class LLMResult:
    text: str
    usage: dict = field(default_factory=dict)
    meta: dict = field(default_factory=dict)


class MockBackend:
    """隨機決策，用來在不呼叫 API 的情況下測試整個流程。"""

    name = "mock"

    def __init__(self, seed: int = 0):
        self.rng = random.Random(seed)
        self.lock = threading.Lock()

    def complete(self, system: str, user: str, schema: dict | None = None) -> LLMResult:
        with self.lock:
            r = self.rng.random()
            pct = self.rng.choice([10, 20, 30, 50, 100])
            conf = round(self.rng.uniform(0.3, 0.9), 2)
            w = self.rng.choice([0, 0.2, 0.4, 0.6, 0.8, 1.0])
            fc = self.rng.choice(["up", "down", "flat", "uncertain"])
            emo = {k: round(self.rng.random(), 2) for k in ("fear", "fomo", "regret")}
        props = (schema or {}).get("properties", {})
        if schema is None or "summary" in props:
            text = "（mock 回顧）這段期間的決策是隨機產生的，用來測試流程。"
            return LLMResult(json.dumps({"summary": text}, ensure_ascii=False) if schema else text, meta={"model": "mock"})
        if "target_weight" in props:
            obj = {"target_weight": w, "forecast": fc, "confidence": conf, "emotion": emo, "evidence_ids": [],
                   "memory_dates": [], "reason": "（mock）隨機決策，用來測試流程。", "lesson": "（mock 心得）"}
            return LLMResult(json.dumps(obj, ensure_ascii=False), meta={"model": "mock"})
        action = "buy" if r < 0.25 else "sell" if r < 0.45 else "hold"
        obj = {
            "action": action,
            "pct": 0 if action == "hold" else pct,
            "reason": "（mock）隨機決策，用來測試流程。",
            "basis": ["mock"],
            "confidence": conf,
            "diary": "（mock 日記）",
        }
        return LLMResult(json.dumps(obj, ensure_ascii=False), meta={"model": "mock"})


class APIBackend:
    """OpenAI 相容的 chat completions API。

    連線資訊放在 .env：API_BASE_URL（例如 https://服務商網址/v1）、API_KEY、API_MODEL。
    min_interval 用來配合服務商的每分鐘請求上限。
    """

    name = "api"

    def __init__(self, model: str, min_interval: float = 3.2, json_mode: bool = False, timeout: int = 120):
        self.key = os.environ.get("API_KEY")
        base = os.environ.get("API_BASE_URL")
        if not self.key or not base:
            raise SystemExit("請先在 .env 設定 API_BASE_URL 與 API_KEY")
        self.URL = base.rstrip("/") + "/chat/completions"
        self.model = model
        self.min_interval = min_interval
        self.json_mode = json_mode
        self.timeout = timeout
        self._lock = threading.Lock()
        self._last = 0.0

    def _throttle(self):
        with self._lock:
            wait = self._last + self.min_interval - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()

    def complete(self, system: str, user: str, schema: dict | None = None) -> LLMResult:
        body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        if schema is not None and self.json_mode:
            body["response_format"] = {"type": "json_object"}
        data = json.dumps(body).encode("utf-8")
        last_err = ""
        for attempt in range(9):
            self._throttle()
            req = urllib.request.Request(
                self.URL,
                data=data,
                headers={"Authorization": f"Bearer {self.key}", "Content-Type": "application/json"},
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    resp = json.load(r)
            except urllib.error.HTTPError as e:
                last_err = f"HTTP {e.code}: {e.read()[:300].decode('utf-8', 'replace')}"
                if e.code in (429, 500, 502, 503, 504):
                    time.sleep(min(60, 2 ** (attempt + 1)))
                    continue
                raise RuntimeError(f"API 錯誤 {last_err}") from e
            except (OSError, http.client.HTTPException, ValueError) as e:
                last_err = str(e)
                time.sleep(min(60, 2 ** (attempt + 1)))
                continue
            if "error" in resp or not resp.get("choices"):  # 有些服務商會以 200 回傳錯誤
                last_err = str(resp.get("error", "沒有回覆內容"))[:300]
                time.sleep(min(60, 2 ** (attempt + 1)))
                continue
            msg = resp["choices"][0]["message"]
            u = resp.get("usage") or {}
            return LLMResult(
                text=msg.get("content") or "",
                usage={"input_tokens": u.get("prompt_tokens", 0), "output_tokens": u.get("completion_tokens", 0)},
                meta={"model": resp.get("model", self.model), "finish_reason": resp["choices"][0].get("finish_reason")},
            )
        if "429" in last_err:
            hint = f"服務商限流（今天的額度用完，或模型 {self.model} 使用的人太多），請稍後再試，或用 --model 換其他模型。"
        else:
            hint = f"最後錯誤：{last_err[:200]}"
        raise RuntimeError(f"API 重試 9 次仍失敗。{hint}")


class AnthropicBackend:
    """Claude API（正式實驗用）。

    - 結構化輸出（output_config.format）保證回傳合法 JSON
    - system prompt（規則 + 人設）每天相同，標記 cache_control 以使用 prompt caching
    - 開啟 server-side fallback：若模型因安全分類器拒答，API 會自動改由備援模型回答
    """

    name = "anthropic"

    def __init__(self, model: str, effort: str = "medium", max_tokens: int = 16000):
        import anthropic  # 只有用到這個後端才需要安裝

        if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")
                or os.environ.get("ANTHROPIC_PROFILE") or os.path.isdir(os.path.expanduser("~/.config/anthropic"))):
            raise SystemExit("請先設定環境變數 ANTHROPIC_API_KEY")
        self.anthropic = anthropic
        self.client = anthropic.Anthropic(max_retries=5)
        self.model = model
        self.effort = effort
        self.max_tokens = max_tokens

    def complete(self, system: str, user: str, schema: dict | None = None) -> LLMResult:
        output_config: dict = {"effort": self.effort}
        if schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": schema}
        resp = self.client.beta.messages.create(
            model=self.model,
            max_tokens=self.max_tokens,
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": user}],
            output_config=output_config,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        u = resp.usage
        usage = {
            "input_tokens": u.input_tokens,
            "output_tokens": u.output_tokens,
            "cache_read_input_tokens": getattr(u, "cache_read_input_tokens", 0) or 0,
            "cache_creation_input_tokens": getattr(u, "cache_creation_input_tokens", 0) or 0,
        }
        meta = {"model": resp.model, "stop_reason": resp.stop_reason}
        if resp.stop_reason == "refusal":
            details = getattr(resp, "stop_details", None)
            meta["refusal_category"] = getattr(details, "category", None)
            return LLMResult("", usage, meta)
        text = "".join(b.text for b in resp.content if b.type == "text")
        return LLMResult(text, usage, meta)


def make_backend(cfg: dict, seed: int):
    b = cfg["backend"]
    if b == "mock":
        return MockBackend(seed)
    if b == "api":
        o = cfg["api"]
        model = o.get("model") or os.environ.get("API_MODEL")
        if not model:
            raise SystemExit("請在 .env 設定 API_MODEL，或用 --model 指定模型")
        return APIBackend(model, o.get("min_interval_sec", 3.2), o.get("json_mode", False))
    if b == "anthropic":
        a = cfg["anthropic"]
        return AnthropicBackend(a["model"], a.get("effort", "medium"), a.get("max_tokens", 16000))
    raise ValueError(f"未知的 backend: {b}")
