import path from "path";
import { expect, test } from "@playwright/test";

const CAPTURE_SCREENSHOTS = process.env.CAPTURE_SCREENSHOTS === "1";
const SCREENSHOT_DIR = path.resolve(__dirname, "../../docs/screenshots/w5");

test.describe("AirGuard AI Agent-first UX E2E (Live-first, 3-Tab Navigation & Synthetic Demo)", () => {
  test("Live-first default on AI 決策 tab: first-screen task shortcuts, honest ML degradation, keyboard tab navigation, Demo <-> Live toggle, and reload back to Live", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1440, height: 900 });

    // 僅對 mode=live 提供可控的離線模擬 MOENV 回應（data_mode=live, is_synthetic=false），mode=synthetic_demo 仍直連真實 FastAPI
    await page.route("**/api/v1/**", async (route) => {
      const req = route.request();
      const url = new URL(req.url());
      const bodyMode = req.method() === "POST" ? (req.postDataJSON()?.mode as string | undefined) : undefined;
      const reqMode = url.searchParams.get("mode") || bodyMode;
      if (reqMode !== "live") {
        await route.continue();
        return;
      }

      if (url.pathname.endsWith("/health")) {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            status: "ok",
            api_version: "0.3",
            data_mode: "live",
            is_synthetic: false,
            readiness: {
              moenv_ready: true,
              model_bundle_ready: false,
              hourly_store_configured: false,
              llm_ready: false,
              planner_mode: "rule_only",
              rule_version: "moenv-aqi-rules-2025.1",
              supported_horizons: [1, 3, 6],
              notes: ["官方 MOENV API 已就緒；真實 W3 模型尚未部署。"],
            },
            checked_at_utc: "2026-12-22T03:00:00+00:00",
            trace_id: "e2e-live-health",
          }),
        });
        return;
      }

      if (url.pathname.endsWith("/stations")) {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            status: "ok",
            data_mode: "live",
            is_synthetic: false,
            as_of_utc: "2026-12-22T03:00:00+00:00",
            stations: [
              {
                station_id: "32",
                station_name: "西屯",
                county: "臺中市",
                longitude_twd97: 120.6169,
                latitude_twd97: 24.1622,
                coordinate_system: "TWD97",
                coordinate_status: "ok",
                map_coordinates: { lat: 24.1622, lng: 120.6169, datum: "WGS84", accuracy_note: "ok" },
              },
              {
                station_id: "30",
                station_name: "大里",
                county: "臺中市",
                longitude_twd97: 120.6777,
                latitude_twd97: 24.0996,
                coordinate_system: "TWD97",
                coordinate_status: "ok",
                map_coordinates: { lat: 24.0996, lng: 120.6777, datum: "WGS84", accuracy_note: "ok" },
              },
            ],
            sources: [
              {
                source_id: "AQX_P_07",
                source_url: "https://data.moenv.gov.tw/dataset/detail/AQX_P_07",
                retrieved_at_utc: "2026-12-22T03:00:00+00:00",
              },
            ],
            limitations: [],
            trace_id: "e2e-live-stations",
          }),
        });
        return;
      }

      if (url.pathname.endsWith("/aqi")) {
        const sid = url.searchParams.get("station_id") || "32";
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            status: "ok",
            data_mode: "live",
            is_synthetic: false,
            as_of_utc: "2026-12-22T03:00:00+00:00",
            official_aqi: {
              station_id: sid,
              station_name: sid === "32" ? "西屯" : "大里",
              official_aqi: sid === "32" ? 54 : 67,
              aqi_level: "moderate",
              aqi_category: "普通",
              observed_pm25_ug_m3: 15.0,
              pm25_moving_avg_ug_m3: 14.2,
              published_at_utc: "2026-12-22T02:00:00+00:00",
              retrieved_at_utc: "2026-12-22T03:00:00+00:00",
              freshness_status: "current",
              is_cached: false,
              source_id: "AQX_P_432",
              source_url: "https://data.moenv.gov.tw/dataset/detail/AQX_P_432",
            },
            official_guidance: {
              status: "ok",
              rule_version: "moenv-aqi-rules-2025.1",
              effective_date: "2025-01-01",
              aqi_level: "moderate",
              population_group: "general",
              guidance_text: "正常戶外活動。",
              source_url: "https://airtw.moenv.gov.tw/cht/Information/Standard/AirQualityIndicatorNew.aspx",
            },
            sources: [
              {
                source_id: "AQX_P_432",
                source_url: "https://data.moenv.gov.tw/dataset/detail/AQX_P_432",
                retrieved_at_utc: "2026-12-22T03:00:00+00:00",
                published_at_utc: "2026-12-22T02:00:00+00:00",
              },
            ],
            limitations: [],
            trace_id: "e2e-live-aqi",
          }),
        });
        return;
      }

      if (url.pathname.endsWith("/history")) {
        const sid = url.searchParams.get("station_id") || "32";
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            status: "ok",
            data_mode: "live",
            is_synthetic: false,
            station_id: sid,
            as_of_utc: "2026-12-22T03:00:00+00:00",
            averaging_window: "hourly",
            unit: "μg/m³",
            observations: [
              {
                station_id: sid,
                observed_at_utc: "2026-12-21T14:00:00+00:00",
                value_ug_m3: 16.0,
                unit: "μg/m³",
                quality_flag: "ok",
              },
              {
                station_id: sid,
                observed_at_utc: "2026-12-21T15:00:00+00:00",
                value_ug_m3: 17.5,
                unit: "μg/m³",
                quality_flag: "ok",
              },
            ],
            quality: { slots: 2, ok: 2, missing: 0, invalid: 0, valid_ratio: 1.0 },
            sources: [
              {
                source_id: "AQX_P_13",
                source_url: "https://data.moenv.gov.tw/dataset/detail/AQX_P_13",
                retrieved_at_utc: "2026-12-22T03:00:00+00:00",
              },
            ],
            limitations: [],
            trace_id: "e2e-live-history",
          }),
        });
        return;
      }

      if (url.pathname.endsWith("/forecast")) {
        await route.fulfill({
          status: 503,
          contentType: "application/json",
          body: JSON.stringify({
            status: "unavailable",
            reason: "model_bundle_missing",
            data_mode: "live",
            is_synthetic: false,
            station_id: "32",
            origin_at_utc: "2026-12-22T03:00:00+00:00",
            forecasts: [],
            sources: [],
            limitations: ["真實 W3 模型封包尚未部署，不以合成或歷史濃度冒充未來預測。"],
            trace_id: "e2e-live-fc-503",
          }),
        });
        return;
      }

      if (url.pathname.endsWith("/activity/estimate")) {
        await route.fulfill({
          status: 503,
          contentType: "application/json",
          body: JSON.stringify({
            status: "unavailable",
            reason: "model_bundle_missing",
            data_mode: "live",
            is_synthetic: false,
            station_id: "32",
            as_of_utc: "2026-12-22T03:00:00+00:00",
            window_comparison: null,
            exposure_estimate: {
              status: "unavailable",
              reason: "model_bundle_missing",
              station_id: "32",
              exposure_index_ug_h_m3: null,
              unit: "μg·h/m³",
              coverage_ratio: 0,
              covered_duration_h: 0,
              total_duration_h: 1,
              is_personal_inhaled_dose: false,
              limitations: ["真實 W3 模型尚未部署，未來覆蓋率 0%。"],
            },
            official_guidance: null,
            sources: [],
            limitations: ["真實 W3 模型尚未部署，不以目前濃度估算未來活動暴露。"],
            trace_id: "e2e-live-act-503",
          }),
        });
        return;
      }

      if (url.pathname.endsWith("/agent/query")) {
        const body = req.postDataJSON() || {};
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          headers: { "X-AirGuard-Data-Mode": "live" },
          body: JSON.stringify({
            status: "partial",
            planner_mode: "rule_only",
            interpreted_request: {
              station_id: body.station_id || "32",
              population_group: body.population_group || "general",
            },
            official_aqi: {
              station_id: body.station_id || "32",
              station_name: (body.station_id || "32") === "32" ? "西屯" : "大里",
              official_aqi: 54,
              aqi_level: "moderate",
              aqi_category: "普通",
              observed_pm25_ug_m3: 15.0,
              published_at_utc: "2026-12-22T02:00:00+00:00",
              retrieved_at_utc: "2026-12-22T03:00:00+00:00",
              freshness_status: "current",
              is_cached: false,
              source_id: "AQX_P_432",
            },
            official_guidance: {
              status: "ok",
              rule_version: "moenv-aqi-rules-2025.1",
              effective_date: "2025-01-01",
              aqi_level: "moderate",
              population_group: body.population_group || "general",
              guidance_text: "正常戶外活動。",
              source_url: "https://airtw.moenv.gov.tw/cht/Information/Standard/AirQualityIndicatorNew.aspx",
            },
            forecasts: [],
            considered_windows: [],
            exposure_estimate: null,
            recommendation: "目前西屯站官方 AQI 為 54（普通），一般民眾可正常戶外活動；因真實 W3 模型尚未部署，無法可靠推薦未來最佳時段。",
            clarification_prompts: [],
            sources: [
              {
                source_id: "AQX_P_432",
                source_url: "https://data.moenv.gov.tw/dataset/detail/AQX_P_432",
                retrieved_at_utc: "2026-12-22T03:00:00+00:00",
              },
            ],
            limitations: ["真實 W3 1/3/6h 模型尚未部署，僅依官方即時觀測評估。"],
            tool_trace: [
              { step: 1, tool_name: "get_official_aqi", status: "ok", elapsed_ms: 11.2, source_version: "AQX_P_432" },
              { step: 2, tool_name: "forecast_pm25", status: "unavailable", error_code: "model_bundle_missing", elapsed_ms: 1.5, source_version: null },
            ],
            verification: { passed: true, checks_run: ["official_aqi_freshness"], violations: [] },
            generated_at: "2026-12-22T03:00:00+00:00",
            trace_id: "e2e-live-agent-1",
          }),
        });
        return;
      }

      await route.continue();
    });

    // 1. 首次載入預設進入「AI 決策」分頁 ＋ Live Mode，首屏免捲動即見輸入框與四張任務卡
    await page.goto("/", { waitUntil: "domcontentloaded" });
    await expect(page.getByTestId("tabpanel-agent")).toBeVisible();
    await expect(page.getByTestId("live-mode-banner")).toBeVisible();
    await expect(page.getByTestId("live-ml-not-deployed-notice")).toContainText(
      "官方監測正常、真實 ML 預測仍未部署",
    );
    await expect(page.getByTestId("sidebar-aqi-value")).toHaveText("54");
    await expect(page.getByTestId("sidebar-forecast-unavailable")).toContainText(
      "官方監測正常、真實 ML 預測仍未部署",
    );

    // 驗證 1440×900 第一屏可視區域：核心任務卡與送出按鈕皆不需長頁捲動即可見
    const submitBox = await page.getByTestId("agent-submit-btn").boundingBox();
    expect(submitBox).not.toBeNull();
    expect((submitBox?.y ?? 9999) + (submitBox?.height ?? 0)).toBeLessThanOrEqual(900);

    // 2. 點擊任務卡「今天適合跑步嗎？」真的執行 Agent 查詢並呈現誠實 Live ML 限制
    await page.getByTestId("task-card-jogging").click();
    await expect(page.getByTestId("agent-response-card")).toBeVisible();
    await expect(page.getByTestId("agent-recommendation-summary")).toContainText("西屯站官方 AQI 為 54");
    await expect(page.getByTestId("agent-live-ml-honesty-note")).toContainText(
      "目前僅能根據官方即時觀測評估，無法可靠推薦未來最佳時段",
    );

    // 3. 鍵盤操作切換三分頁（ArrowRight -> 空品地圖 -> 分析依據 -> Home 回 AI 決策）
    const agentTab = page.getByTestId("nav-tab-agent");
    await agentTab.focus();
    await page.keyboard.press("ArrowRight");
    await expect(page.getByTestId("tabpanel-map")).toBeVisible();
    await page.keyboard.press("ArrowRight");
    await expect(page.getByTestId("tabpanel-evidence")).toBeVisible();
    await expect(page.getByTestId("official-aqi-value")).toHaveText("54");
    await expect(page.getByTestId("forecast-unavailable-state")).toContainText(
      "官方監測正常、真實 ML 預測仍未部署",
    );
    await expect(page.getByTestId("exposure-index-value")).toContainText("無法計算");
    await expect(page.getByTestId("exposure-coverage")).toContainText("0%");

    // 4. 手動切換至「離線合成示範」，驗證合成橫幅與 1/3/6h 示範預測正常顯示
    await page.getByRole("button", { name: "離線合成示範" }).click();
    await expect(page.getByTestId("synthetic-demo-banner")).toContainText("合成示範資料，非即時監測");
    await expect(page.getByTestId("forecast-card-1h")).toBeVisible();

    // 5. 手動切回「正式模式（Live）」，驗證不殘留合成預測卡片
    await page.getByRole("button", { name: "正式模式（Live）" }).click();
    await expect(page.getByTestId("live-mode-banner")).toBeVisible();
    await expect(page.getByTestId("forecast-unavailable-state")).toBeVisible();
    await expect(page.getByTestId("forecast-card-1h")).toHaveCount(0);

    // 6. 重新整理頁面仍預設進入正式模式（Live）
    await page.reload({ waitUntil: "domcontentloaded" });
    await expect(page.getByTestId("live-mode-banner")).toBeVisible();
    await expect(page.getByTestId("synthetic-demo-banner")).toHaveCount(0);
  });

  test("Live-first API failure (503 unavailable): degrades cleanly and never auto-falls back to Synthetic Demo", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1440, height: 900 });

    await page.route("**/api/v1/**", async (route) => {
      const req = route.request();
      const url = new URL(req.url());
      const bodyMode = req.method() === "POST" ? (req.postDataJSON()?.mode as string | undefined) : undefined;
      const reqMode = url.searchParams.get("mode") || bodyMode;
      if (reqMode !== "live") {
        await route.continue();
        return;
      }

      if (url.pathname.endsWith("/health")) {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            status: "degraded",
            api_version: "0.3",
            data_mode: "live",
            is_synthetic: false,
            readiness: {
              moenv_ready: false,
              model_bundle_ready: false,
              hourly_store_configured: false,
              llm_ready: false,
              planner_mode: "rule_only",
              rule_version: "moenv-aqi-rules-2025.1",
              supported_horizons: [1, 3, 6],
              notes: ["伺服器未設定 MOENV_API_KEY，正式模式安全降級。"],
            },
            checked_at_utc: "2026-12-22T03:00:00+00:00",
            trace_id: "e2e-live-503-health",
          }),
        });
        return;
      }

      await route.fulfill({
        status: 503,
        contentType: "application/json",
        body: JSON.stringify({
          status: "unavailable",
          reason: "moenv_api_key_missing",
          data_mode: "live",
          is_synthetic: false,
          station_id: "32",
          stations: [],
          official_aqi: null,
          official_guidance: null,
          observations: [],
          quality: { slots: 0, ok: 0, missing: 0, invalid: 0, valid_ratio: null },
          origin_at_utc: "2026-12-22T03:00:00+00:00",
          forecasts: [],
          sources: [],
          limitations: ["正式模式資料與模型不可用，絕不自動切回合成示範。"],
          trace_id: "e2e-live-503-generic",
        }),
      });
    });

    await page.goto("/", { waitUntil: "domcontentloaded" });

    // 首頁 AI 決策側欄立即呈現降級，絕不自動切回合成資料
    await expect(page.getByTestId("live-mode-banner")).toBeVisible();
    await expect(page.getByTestId("live-mode-banner")).toContainText("未設定金鑰（將降級）");
    await expect(page.getByTestId("sidebar-aqi-unavailable")).toBeVisible();
    await expect(page.getByTestId("sidebar-forecast-unavailable")).toBeVisible();
    await expect(page.getByTestId("synthetic-demo-banner")).toHaveCount(0);

    // 切至分析依據分頁確認完整卡片同樣呈現 unavailable
    await page.getByTestId("nav-tab-evidence").click();
    await expect(page.getByTestId("aqi-unavailable-state")).toBeVisible();
    await expect(page.getByTestId("forecast-unavailable-state")).toBeVisible();
  });

  test("Desktop Synthetic Demo happy path: Agent task shortcuts, Map-to-Agent station switching, AQI vs W3 1/3/6h forecast, activity exposure, and progressive Tool Trace", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/", { waitUntil: "domcontentloaded" });
    await page.getByRole("button", { name: "離線合成示範" }).click();

    // 1. 明確標示離線合成示範，非即時監測
    await expect(page.getByTestId("synthetic-demo-banner")).toContainText("合成示範資料，非即時監測");
    await expect(page.getByTestId("sidebar-aqi-value")).toBeVisible();
    await expect(page.getByTestId("sidebar-forecast-1h")).toBeVisible();

    // 2. 在 AI 決策首頁直接執行任務卡，展開去敏 Tool Trace
    await page.getByTestId("task-card-jogging").click();
    await expect(page.getByTestId("agent-response-card")).toBeVisible();
    await expect(page.getByTestId("agent-status-badge")).toContainText("ok");
    await expect(page.getByTestId("agent-response-card")).toContainText("Rule-only");
    await expect(page.getByTestId("agent-response-card")).toContainText("verify_output：通過");
    await expect(page.getByTestId("agent-stateless-followups")).toContainText("非多輪對話記憶");

    await page.getByTestId("agent-evidence-toggle").click();
    await expect(page.getByTestId("agent-tool-trace-table")).toBeVisible();
    await expect(page.getByText("get_official_aqi")).toBeVisible();

    // 3. 切至「空品地圖」切換測站至大里（30）並切回西屯（32）
    await page.getByTestId("nav-tab-map").click();
    await expect(page.getByTestId("tabpanel-map")).toBeVisible();
    await expect(page.getByTestId("station-btn-32")).toHaveAttribute("aria-pressed", "true");

    await page.getByTestId("station-btn-30").click();
    await expect(page.getByTestId("station-btn-30")).toHaveAttribute("aria-pressed", "true");
    await expect(page.getByTestId("map-selected-station-bar")).toContainText("大里");

    await page.getByTestId("station-btn-32").click();
    await expect(page.getByTestId("station-btn-32")).toHaveAttribute("aria-pressed", "true");

    // 4. 切至「分析依據」驗證 AQI、1/3/6h 預測卡、24h 圖表與 2h 離散 50% 暴露覆蓋率
    await page.getByTestId("map-open-evidence-btn").click();
    await expect(page.getByTestId("tabpanel-evidence")).toBeVisible();
    await expect(page.getByTestId("official-aqi-value")).toBeVisible();
    await expect(page.getByTestId("official-guidance-text")).toBeVisible();
    await expect(page.getByTestId("forecast-card-1h")).toBeVisible();
    await expect(page.getByTestId("forecast-card-3h")).toBeVisible();
    await expect(page.getByTestId("forecast-card-6h")).toBeVisible();
    await expect(page.getByTestId("pm25-trend-svg")).toBeVisible();
    await expect(page.getByTestId("chart-legend")).toContainText(
      "虛線僅作視覺連接，不代表模型對未採樣之 2h／4h／5h 時刻的真實濃度預測",
    );

    await page.getByLabel("活動時長").selectOption("2");
    await page.getByTestId("activity-submit-btn").click();
    await expect(page.getByTestId("exposure-coverage")).toContainText("50%");
    await expect(page.getByText("缺值（未補 0）")).toBeVisible();

    await page.getByLabel("活動時長").selectOption("1");
    await page.getByTestId("activity-submit-btn").click();
    await expect(page.getByTestId("exposure-coverage")).toContainText("100%");

    if (CAPTURE_SCREENSHOTS) {
      await page.waitForTimeout(800);
      await page.screenshot({
        path: path.join(SCREENSHOT_DIR, "desktop-normal.png"),
        fullPage: true,
      });
    }
  });

  test("Desktop Synthetic Demo failure paths: MOENV 503 unavailable, missing W3 model, stale AQI, and >6h out_of_horizon", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/", { waitUntil: "domcontentloaded" });
    await page.getByRole("button", { name: "離線合成示範" }).click();
    await expect(page.getByTestId("synthetic-demo-banner")).toBeVisible();

    const scenarioSelect = page.getByLabel("合成展示情境");

    // 切至分析依據驗證 3 項失敗情境
    await page.getByTestId("nav-tab-evidence").click();

    // Failure Path 1: MOENV API 失效（503）
    await scenarioSelect.selectOption("api_unavailable");
    await expect(page.getByTestId("aqi-unavailable-state")).toBeVisible();

    // Failure Path 2: 缺少 W3 模型封包（僅保留現況，預測誠實降級且未來暴露不可用、覆蓋率 0%）
    await scenarioSelect.selectOption("missing_model");
    await expect(page.getByTestId("forecast-unavailable-state")).toBeVisible();
    await expect(page.getByTestId("official-aqi-value")).toBeVisible();
    await expect(page.getByTestId("exposure-index-value")).toContainText("無法計算");
    await expect(page.getByTestId("exposure-coverage")).toContainText("0%");

    // Failure Path 3: 官方 AQI 過期（>3h，停止輸出即時建議）
    await scenarioSelect.selectOption("stale_aqi");
    await expect(page.getByTestId("aqi-stale-warning")).toBeVisible();
    await expect(page.getByTestId("aqi-freshness-badge")).toContainText("過期");

    // Failure Path 4: 回 AI 決策測試 >6h 超出預測時距（out_of_horizon）
    await scenarioSelect.selectOption("normal");
    await page.getByTestId("nav-tab-agent").click();
    await page.getByLabel("輸入空氣品質與戶外活動查詢問題").fill("請問明天早上 8 點適合去慢跑嗎？");
    await page.getByTestId("agent-submit-btn").click();
    await expect(page.getByTestId("agent-status-badge")).toContainText("out_of_horizon");
  });

  test("Mobile viewport (390x844): bottom tab nav, above-the-fold Agent tasks, zero horizontal overflow across all tabs", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto("/", { waitUntil: "domcontentloaded" });

    // 1. Live Mode 首屏：底部分頁列、四張任務卡與輸入框皆可見，且無水平爆版
    await expect(page.getByTestId("live-mode-banner")).toBeVisible();
    await expect(page.getByTestId("mobile-bottom-nav")).toBeVisible();
    await expect(page.getByTestId("task-card-jogging")).toBeVisible();
    await expect(page.getByTestId("agent-submit-btn")).toBeVisible();

    const liveOverflow = await page.evaluate(() => {
      return document.documentElement.scrollWidth > document.documentElement.clientWidth + 2;
    });
    expect(liveOverflow).toBe(false);

    // 2. 切換合成示範並遍歷三個分頁，均維持無水平爆版
    await page.getByRole("button", { name: "離線合成示範" }).click();
    await expect(page.getByTestId("synthetic-demo-banner")).toBeVisible();
    await expect(page.getByTestId("sidebar-aqi-value")).toBeVisible();

    await page.getByTestId("mobile-nav-tab-map").click();
    await expect(page.getByTestId("tabpanel-map")).toBeVisible();
    const mapOverflow = await page.evaluate(() => {
      return document.documentElement.scrollWidth > document.documentElement.clientWidth + 2;
    });
    expect(mapOverflow).toBe(false);

    await page.getByTestId("mobile-nav-tab-evidence").click();
    await expect(page.getByTestId("tabpanel-evidence")).toBeVisible();
    await expect(page.getByTestId("official-aqi-value")).toBeVisible();
    await expect(page.getByTestId("forecast-card-1h")).toBeVisible();
    const evidenceOverflow = await page.evaluate(() => {
      return document.documentElement.scrollWidth > document.documentElement.clientWidth + 2;
    });
    expect(evidenceOverflow).toBe(false);

    // 手機版失敗降級（MOENV API 失效）
    await page.getByLabel("合成展示情境").selectOption("api_unavailable");
    await expect(page.getByTestId("aqi-unavailable-state")).toBeVisible();
  });

  test("Desktop race-condition guard: delayed old-station response never overwrites new-station UI", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1440, height: 900 });

    let delayStation32 = false;
    await page.route("**/api/v1/aqi*", async (route) => {
      const url = route.request().url();
      if (delayStation32 && url.includes("station_id=32")) {
        await new Promise((r) => setTimeout(r, 700));
      }
      await route.continue();
    });

    await page.goto("/", { waitUntil: "domcontentloaded" });
    await page.getByRole("button", { name: "離線合成示範" }).click();
    await expect(page.getByTestId("quick-station-btn-32")).toHaveAttribute("aria-pressed", "true");
    await expect(page.getByTestId("sidebar-aqi-value")).toBeVisible();
    const station32AqiText = (await page.getByTestId("sidebar-aqi-value").textContent())?.trim();

    // 切換至大里（30）確認其 AQI 值
    await page.getByTestId("quick-station-btn-30").click();
    await expect(page.getByTestId("quick-station-btn-30")).toHaveAttribute("aria-pressed", "true");
    await expect(page.getByTestId("sidebar-aqi-value")).toBeVisible();
    const station30AqiText = (await page.getByTestId("sidebar-aqi-value").textContent())?.trim();
    expect(station30AqiText).not.toEqual(station32AqiText);

    // 啟用延遲：先點西屯（32，會延遲 700ms），立即點回大里（30，立刻回應）
    delayStation32 = true;
    await page.getByTestId("quick-station-btn-32").click();
    await page.getByTestId("quick-station-btn-30").click();

    await expect(page.getByTestId("quick-station-btn-30")).toHaveAttribute("aria-pressed", "true");
    await expect(page.getByTestId("sidebar-aqi-value")).toHaveText(station30AqiText!);

    // 等待超過 700ms 讓延遲的西屯請求到達，確認畫面仍維持大里（30）不被舊請求覆蓋
    await page.waitForTimeout(1000);
    await expect(page.getByTestId("sidebar-aqi-value")).toHaveText(station30AqiText!);
  });

  test("PR #55 R1: preserves Agent answer & in-flight query across tabs on desktop and mobile, invalidates on context change, and enforces responsive ARIA tab IDs", async ({
    page,
  }) => {
    // --- Part A: Desktop 1440x900 ---
    await page.setViewportSize({ width: 1440, height: 900 });

    let agentPostCount = 0;
    let delayNextAgentMs = 0;
    await page.route("**/api/v1/agent/query", async (route) => {
      agentPostCount += 1;
      if (delayNextAgentMs > 0) {
        const ms = delayNextAgentMs;
        delayNextAgentMs = 0;
        await new Promise((r) => setTimeout(r, ms));
      }
      await route.continue();
    });

    await page.goto("/", { waitUntil: "domcontentloaded" });
    await page.getByRole("button", { name: "離線合成示範" }).click();
    await expect(page.getByTestId("sidebar-aqi-value")).toBeVisible();

    // P2: Desktop ARIA tabpanel aria-labelledby 指向可見的 desktop-tab-agent
    await expect(page.getByTestId("tabpanel-agent")).toHaveAttribute("aria-labelledby", "desktop-tab-agent");
    await expect(page.getByTestId("nav-tab-agent")).toHaveAttribute("id", "desktop-tab-agent");
    await expect(page.getByTestId("mobile-bottom-nav")).toBeHidden();

    // 1. 完成查詢 -> 切至空品地圖 -> 返回 AI 決策 -> 保留回答與輸入文字且不重送 POST
    const input = page.getByLabel("輸入空氣品質與戶外活動查詢問題");
    await input.fill("請問西屯 1 小時後散步適合嗎？");
    await page.getByTestId("agent-submit-btn").click();
    await expect(page.getByTestId("agent-response-card")).toBeVisible();
    const firstTraceText = (await page.getByTestId("agent-response-card").textContent()) || "";
    expect(agentPostCount).toBe(1);

    await page.getByTestId("nav-tab-map").click();
    await expect(page.getByTestId("tabpanel-map")).toBeVisible();
    await expect(page.getByTestId("tabpanel-map")).toHaveAttribute("aria-labelledby", "desktop-tab-map");
    await expect(page.getByTestId("tabpanel-agent")).toBeHidden();
    await expect(page.getByTestId("tabpanel-agent")).toHaveAttribute("aria-hidden", "true");
    await expect(page.getByTestId("agent-submit-btn")).toBeHidden();

    await page.getByTestId("nav-tab-agent").click();
    await expect(page.getByTestId("tabpanel-agent")).toBeVisible();
    await expect(input).toHaveValue("請問西屯 1 小時後散步適合嗎？");
    await expect(page.getByTestId("agent-response-card")).toBeVisible();
    expect(agentPostCount).toBe(1);

    // 2. 查看分析依據再返回 -> 同樣保留上下文與回答，不重送 POST
    await page.getByTestId("agent-open-evidence-btn").click();
    await expect(page.getByTestId("tabpanel-evidence")).toBeVisible();
    await expect(page.getByTestId("tabpanel-evidence")).toHaveAttribute("aria-labelledby", "desktop-tab-evidence");
    await page.getByTestId("nav-tab-agent").click();
    await expect(page.getByTestId("agent-response-card")).toBeVisible();
    expect((await page.getByTestId("agent-response-card").textContent()) || "").toEqual(firstTraceText);
    expect(agentPostCount).toBe(1);

    // 3. 進行中查詢切換分頁（測站與模式未變）-> 查詢不應無故遺失
    delayNextAgentMs = 500;
    await page.getByTestId("task-card-window").click();
    await page.getByTestId("nav-tab-map").click();
    await expect(page.getByTestId("tabpanel-map")).toBeVisible();
    await page.waitForTimeout(750);
    await page.getByTestId("nav-tab-agent").click();
    await expect(page.getByTestId("agent-response-card")).toBeVisible();
    expect(agentPostCount).toBe(2);

    // 4. 在其他分頁切換測站（32 -> 30）-> 返回 AI 決策時舊站回答必須清除
    await page.getByTestId("nav-tab-map").click();
    await page.getByTestId("station-btn-30").click();
    await page.getByTestId("map-ask-agent-btn").click();
    await expect(page.getByTestId("tabpanel-agent")).toBeVisible();
    await expect(page.getByTestId("agent-response-card")).toHaveCount(0);

    // --- Part B: Mobile 390x844 ---
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto("/", { waitUntil: "domcontentloaded" });
    await page.getByRole("button", { name: "離線合成示範" }).click();
    await expect(page.getByTestId("sidebar-aqi-value")).toBeVisible();

    // P2: Mobile ARIA tabpanel aria-labelledby 指向可見的 mobile-tab-agent，桌機 tablist 隱藏
    await expect(page.getByTestId("tabpanel-agent")).toHaveAttribute("aria-labelledby", "mobile-tab-agent");
    await expect(page.getByTestId("mobile-nav-tab-agent")).toHaveAttribute("id", "mobile-tab-agent");
    await expect(page.getByTestId("desktop-tablist")).toBeHidden();

    // 手機底部分頁列鍵盤導覽
    await page.getByTestId("mobile-nav-tab-agent").focus();
    await page.keyboard.press("ArrowRight");
    await expect(page.getByTestId("tabpanel-map")).toBeVisible();
    await expect(page.getByTestId("tabpanel-map")).toHaveAttribute("aria-labelledby", "mobile-tab-map");
    await page.keyboard.press("Home");
    await expect(page.getByTestId("tabpanel-agent")).toBeVisible();

    // 手機送出查詢 -> 切換至空品地圖再返回 -> 保留回答、不重送 POST、無水平溢位
    const countBeforeMobile = agentPostCount;
    await page.getByTestId("task-card-jogging").click();
    await expect(page.getByTestId("agent-response-card")).toBeVisible();
    expect(agentPostCount).toBe(countBeforeMobile + 1);

    await page.getByTestId("mobile-nav-tab-map").click();
    await expect(page.getByTestId("tabpanel-map")).toBeVisible();
    await page.getByTestId("mobile-nav-tab-agent").click();
    await expect(page.getByTestId("agent-response-card")).toBeVisible();
    expect(agentPostCount).toBe(countBeforeMobile + 1);

    const mobileOverflow = await page.evaluate(() => {
      return document.documentElement.scrollWidth > document.documentElement.clientWidth + 2;
    });
    expect(mobileOverflow).toBe(false);

    // 手機在空品地圖換站（32 -> 30）-> 返回 AI 決策時舊回答清除
    await page.getByTestId("mobile-nav-tab-map").click();
    await page.getByTestId("station-btn-30").click();
    await page.getByTestId("mobile-nav-tab-agent").click();
    await expect(page.getByTestId("agent-response-card")).toHaveCount(0);
  });
});
