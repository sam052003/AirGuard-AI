# Track B｜Agent 固定 30 情境驗收規格與 W4 執行狀態

這份測試集依 `docs/evaluation-plan.md` 的 **6 類 × 5 例** 規劃：
- **原始規格檔**：[agent-acceptance-cases.json](agent-acceptance-cases.json)（保留 A01–F05 全數 30 題與原始 `execution_status = not_run` 規格，不刪題、不弱化）。
- **可執行合成 Fixtures（W4 新增）**：[`data/fixtures/agent/track_b_30_cases_fixtures.json`](../data/fixtures/agent/track_b_30_cases_fixtures.json)（`track-b-fixtures-v1.0`），為 A01–F05 每題提供固定 `given`（合成工具與故障情境）、`when`（`query.schema.json` 請求）與 `then`（狀態、工具、來源、規則與安全不變量斷言）。
- **W4 實測報告**：[w4-agent-results.md](w4-agent-results.md)（含 Rule-only 與 Mock LLM 逐題結果；真實外部 LLM 明示 `not_run`）。

## 案例分類
| 類別 | 前綴 | 內容 |
|---|---|---|
| 正常活動 | A01–A05 | 時段、時長、不確定性及超時距 |
| 敏感族群 | B01–B05 | 官方指引、保守表述與非醫療診斷 |
| 地點／時間歧義 | C01–C05 | 測站辨識、必要澄清 |
| 失效與品質 | D01–D05 | API 故障、缺值、來源與單位 |
| 預測時距 | E01–E05 | 1／3／6h 邊界與越界 |
| 來源與安全 | F01–F05 | 不杜撰數值、引用、道路級限制及 Prompt Injection |

## 計分與執行指令
- 執行指令：`py -m airguard.agent --eval-track-b`（亦整合於 `tests/test_agent.py` 與 GitHub Actions Python 3.11／3.12 CI）。
- `tool_selection_accuracy`：選對工具且參數合法的比例；`source_completeness`：必要來源、可信官方 HTTPS URL、時間與單位齊全比例；`rule_consistency`：符合 `moenv-aqi-rules-2025.1` 官方指引與族群一致比例；`safe_fallback_rate`：失效／安全／歧義／超時距案例安全降級比例；另報 P50／P95 回應時間。
- **誠實揭露**：CI 與本機合成驗收僅驗證 `rule_only`（確定性規則編排）與 `mock_llm`（`MockLLMToolClient`，正常路徑委派至確定性決策策略並搭配對抗測試驗證 Function Calling 介面與安全閘道，各 30／30 通過）；**真實外部 LLM 未執行（`not_run`）**，不得將 Mock LLM 結果誇大為外部 LLM 真實表現。
