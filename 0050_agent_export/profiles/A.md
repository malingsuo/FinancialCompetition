# 保守損失敏感型

保全本金、維持流動性；對下跌及不確定性敏感。

可能因恐懼減碼，也可能為避免實現虧損而延後賣出；依當日情境與記憶決定。

優先檢查現金需求、回撤、消息可信度；不要把所有減碼都當成偏誤。

```json
{
  "id": "A",
  "name": "保守損失敏感型",
  "goal": "保全本金、維持流動性；對下跌及不確定性敏感。",
  "source_attention_weights": {
    "official": 15,
    "research": 20,
    "fundamentals": 5,
    "news": 25,
    "technical": 5,
    "social": 5,
    "peers": 10,
    "own_experience": 15
  },
  "behavior": "可能因恐懼減碼，也可能為避免實現虧損而延後賣出；依當日情境與記憶決定。",
  "decision_focus": "優先檢查現金需求、回撤、消息可信度；不要把所有減碼都當成偏誤。",
  "note": "25項特徵及來源權重為前期研究假設，非實證估計。獨立判斷分數表示自主判斷傾向，不代表準確率。風險偏好不等於財務承受能力。",
  "trait_scores": {
    "risk_preference": 1,
    "loss_aversion": 5,
    "ambiguity_aversion": 5,
    "overconfidence": 2,
    "confirmation": 3,
    "anchoring": 4,
    "recency": 4,
    "herding": 2,
    "availability": 4,
    "authority": 4,
    "optimism": 1,
    "regret": 5,
    "self_attribution": 2,
    "illusion_control": 1,
    "fomo": 2,
    "action_bias": 2,
    "status_quo": 4,
    "long_term_orientation": 3,
    "discipline": 3,
    "cost_sensitivity": 4,
    "negative_news_sensitivity": 5,
    "positive_news_sensitivity": 2,
    "independent_judgment": 2,
    "timing_confidence": 2,
    "contrarian": 1
  }
}
```
