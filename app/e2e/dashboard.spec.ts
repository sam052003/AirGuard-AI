import path from "path";
import { expect, test } from "@playwright/test";

const CAPTURE_SCREENSHOTS = process.env.CAPTURE_SCREENSHOTS === "1";
const SCREENSHOT_DIR = path.resolve(__dirname, "../../docs/screenshots/w5");

test.describe("AirGuard AI Dashboard E2E (Live-first & Synthetic Demo)", () => {
  test("Live-first default: loads MOENV official data, degrades missing W3 ML safely, toggles Demo <-> Live, and reloads back to Live", async ({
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

      await route.continue();
    });

    // 1. 首次載入預設進入正式模式（Live），顯示官方監測與誠實「真實 ML 預測仍未部署」降級
    await page.goto("/", { waitUntil: "domcontentloaded" });
    await expect(page.getByTestId("live-mode-banner")).toBeVisible();
    await expect(page.getByTestId("live-ml-not-deployed-notice")).toContainText(
      "官方監測正常、真實 ML 預測仍未部署",
    );
    await expect(page.getByTestId("official-aqi-value")).toHaveText("54");
    await expect(page.getByTestId("forecast-unavailable-state")).toContainText(
      "官方監測正常、真實 ML 預測仍未部署",
    );
    await expect(page.getByTestId("exposure-index-value")).toContainText("無法計算");
    await expect(page.getByTestId("exposure-coverage")).toContainText("0%");

    // 2. 手動切換至「離線合成示範」，驗證合成橫幅與 1/3/6h 示範預測正常顯示
    await page.getByRole("button", { name: "離線合成示範" }).click();
    await expect(page.getByTestId("synthetic-demo-banner")).toContainText("合成示範資料，非即時監測");
    await expect(page.getByTestId("forecast-card-1h")).toBeVisible();

    // 3. 手動切回「正式模式（Live）」，驗證不殘留合成預測卡片
    await page.getByRole("button", { name: "正式模式（Live）" }).click();
    await expect(page.getByTestId("live-mode-banner")).toBeVisible();
    await expect(page.getByTestId("forecast-unavailable-state")).toBeVisible();
    await expect(page.getByTestId("forecast-card-1h")).toHaveCount(0);

    // 4. 重新整理頁面仍預設進入正式模式（Live）
    await page.reload({ waitUntil: "domcontentloaded" });
    await expect(page.getByTestId("live-mode-banner")).toBeVisible();
    await expect(page.getByTestId("synthetic-demo-banner")).toHaveCount(0);
  });

  test("Live-first API failure (503 unavailable): degrades cleanly and never auto-falls back to Synthetic Demo", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1440, height: 900 });

    // 確定性攔截 mode=live 模擬上游 503／無金鑰，確保本機（含 .env）與 CI 皆零外部請求且 100% 可重現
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

      if (url.pathname.endsWith("/stations")) {
        await route.fulfill({
          status: 503,
          contentType: "application/json",
          body: JSON.stringify({
            status: "unavailable",
            reason: "moenv_api_key_missing",
            data_mode: "live",
            is_synthetic: false,
            stations: [],
            sources: [],
            limitations: ["MOENV API 無法連線或未設定金鑰，絕不自動回退合成資料。"],
            trace_id: "e2e-live-503-stations",
          }),
        });
        return;
      }

      if (url.pathname.endsWith("/aqi")) {
        await route.fulfill({
          status: 503,
          contentType: "application/json",
          body: JSON.stringify({
            status: "unavailable",
            data_mode: "live",
            is_synthetic: false,
            official_aqi: null,
            official_guidance: null,
            sources: [],
            limitations: ["MOENV AQX_P_432 不可用（503），絕不回退合成示範。"],
            trace_id: "e2e-live-503-aqi",
          }),
        });
        return;
      }

      if (url.pathname.endsWith("/history")) {
        await route.fulfill({
          status: 503,
          contentType: "application/json",
          body: JSON.stringify({
            status: "unavailable",
            data_mode: "live",
            is_synthetic: false,
            station_id: "32",
            averaging_window: "hourly",
            unit: "μg/m³",
            observations: [],
            quality: { slots: 0, ok: 0, missing: 0, invalid: 0, valid_ratio: null },
            sources: [],
            limitations: ["MOENV AQX_P_13 不可用（503）。"],
            trace_id: "e2e-live-503-hist",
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
          origin_at_utc: "2026-12-22T03:00:00+00:00",
          forecasts: [],
          sources: [],
          limitations: ["正式模式資料與模型不可用，絕不自動切回合成示範。"],
          trace_id: "e2e-live-503-generic",
        }),
      });
    });

    await page.goto("/", { waitUntil: "domcontentloaded" });

    // 必須維持 Live Mode 並安全降級，絕不自動切入合成資料
    await expect(page.getByTestId("live-mode-banner")).toBeVisible();
    await expect(page.getByTestId("live-mode-banner")).toContainText("未設定金鑰（將降級）");
    await expect(page.getByTestId("aqi-unavailable-state")).toBeVisible();
    await expect(page.getByTestId("forecast-unavailable-state")).toBeVisible();
    await expect(page.getByTestId("synthetic-demo-banner")).toHaveCount(0);
  });

  test("Desktop Synthetic Demo happy path: manual toggle, station selection, AQI vs W3 1/3/6h forecast, activity exposure, and Agent query", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/", { waitUntil: "domcontentloaded" });
    await page.getByRole("button", { name: "離線合成示範" }).click();

    // 1. 明確標示離線合成示範，非即時監測
    await expect(page.getByTestId("synthetic-demo-banner")).toContainText("合成示範資料，非即時監測");

    // 2. 等待臺中測站與預設西屯（32）載入
    await expect(page.getByTestId("station-btn-32")).toHaveAttribute("aria-pressed", "true");
    await expect(page.getByTestId("official-aqi-value")).toBeVisible();
    await expect(page.getByTestId("forecast-card-1h")).toBeVisible();
    await expect(page.getByTestId("forecast-card-3h")).toBeVisible();
    await expect(page.getByTestId("forecast-card-6h")).toBeVisible();
    await expect(page.getByTestId("pm25-trend-svg")).toBeVisible();
    await expect(page.getByTestId("chart-legend")).toContainText(
      "虛線僅作視覺連接，不代表模型對未採樣之 2h／4h／5h 時刻的真實濃度預測",
    );

    // 3. 切換測站至大里（30）再切回西屯（32）
    await page.getByTestId("station-btn-30").click();
    await expect(page.getByTestId("station-btn-30")).toHaveAttribute("aria-pressed", "true");
    await expect(page.getByTestId("official-aqi-value")).toBeVisible();

    await page.getByTestId("station-btn-32").click();
    await expect(page.getByTestId("station-btn-32")).toHaveAttribute("aria-pressed", "true");
    await expect(page.getByTestId("official-guidance-text")).toBeVisible();

    // 4. 驗證活動時長 2h（預設候選 +1h/+3h，符合 6h 上限）呈現離散部分覆蓋（50%，中間未補 0）
    await page.getByLabel("活動時長").selectOption("2");
    await page.getByTestId("activity-submit-btn").click();
    await expect(page.getByTestId("exposure-coverage")).toContainText("50%");
    await expect(page.getByText("缺值（未補 0）")).toBeVisible();

    // 切回 1h 以利正常截圖展示完整 100% 覆蓋與保守比較
    await page.getByLabel("活動時長").selectOption("1");
    await page.getByTestId("activity-submit-btn").click();
    await expect(page.getByTestId("exposure-coverage")).toContainText("100%");

    // 5. 送出 W4 Agent 自然語言查詢（Rule-only + Output Verifier）
    await page.getByTestId("agent-submit-btn").click();
    await expect(page.getByTestId("agent-response-card")).toBeVisible();
    await expect(page.getByTestId("agent-status-badge")).toContainText("ok");
    await expect(page.getByTestId("agent-response-card")).toContainText("Rule-only");
    await expect(page.getByTestId("agent-response-card")).toContainText("verify_output：通過");

    // 展開去敏 Tool Trace
    await page.getByRole("button", { name: /展開去敏 Tool Trace/ }).click();
    await expect(page.getByText("get_official_aqi")).toBeVisible();

    if (CAPTURE_SCREENSHOTS) {
      await page.waitForTimeout(1200);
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

    if (CAPTURE_SCREENSHOTS) {
      await page.waitForTimeout(1000);
      await page.screenshot({
        path: path.join(SCREENSHOT_DIR, "desktop-stale-failure.png"),
        fullPage: true,
      });
    }

    // Failure Path 4: >6h 超出預測時距（out_of_horizon）
    await scenarioSelect.selectOption("normal");
    await expect(page.getByTestId("official-guidance-text")).toBeVisible();
    await page.getByLabel("輸入空氣品質與戶外活動查詢問題").fill("請問明天早上 8 點適合去慢跑嗎？");
    await page.getByTestId("agent-submit-btn").click();
    await expect(page.getByTestId("agent-status-badge")).toContainText("out_of_horizon");
  });

  test("Mobile viewport (390x844): responsive layout with no horizontal overflow in both Live-first and Synthetic Demo", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto("/", { waitUntil: "domcontentloaded" });

    // 先確認手機預設 Live Mode 無水平爆版
    await expect(page.getByTestId("live-mode-banner")).toBeVisible();
    const liveOverflow = await page.evaluate(() => {
      return document.documentElement.scrollWidth > document.documentElement.clientWidth + 2;
    });
    expect(liveOverflow).toBe(false);

    // 手動切換至合成示範，確認圖表與預測卡片無水平爆版
    await page.getByRole("button", { name: "離線合成示範" }).click();
    await expect(page.getByTestId("synthetic-demo-banner")).toBeVisible();
    await expect(page.getByTestId("official-aqi-value")).toBeVisible();
    await expect(page.getByTestId("forecast-card-1h")).toBeVisible();

    const demoOverflow = await page.evaluate(() => {
      return document.documentElement.scrollWidth > document.documentElement.clientWidth + 2;
    });
    expect(demoOverflow).toBe(false);

    if (CAPTURE_SCREENSHOTS) {
      await page.waitForTimeout(1000);
      await page.screenshot({
        path: path.join(SCREENSHOT_DIR, "mobile-normal.png"),
        fullPage: true,
      });
    }

    // 手機版失敗降級（MOENV API 失效）
    await page.getByLabel("合成展示情境").selectOption("api_unavailable");
    await expect(page.getByTestId("aqi-unavailable-state")).toBeVisible();

    if (CAPTURE_SCREENSHOTS) {
      await page.waitForTimeout(800);
      await page.screenshot({
        path: path.join(SCREENSHOT_DIR, "mobile-api-unavailable.png"),
        fullPage: true,
      });
    }
  });

  test("Desktop race-condition guard: delayed synthetic/old-station response never overwrites live/new-station UI", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1440, height: 900 });

    // 刻意讓測站 32 的 AQI 回覆延遲 700ms，而測站 30 立即回應，驗證快速換站不出現舊站資料覆蓋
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
    await expect(page.getByTestId("station-btn-32")).toHaveAttribute("aria-pressed", "true");
    await expect(page.getByTestId("official-aqi-value")).toBeVisible();
    const station32AqiText = (await page.getByTestId("official-aqi-value").textContent())?.trim();

    // 切換至大里（30）確認其 AQI 值
    await page.getByTestId("station-btn-30").click();
    await expect(page.getByTestId("station-btn-30")).toHaveAttribute("aria-pressed", "true");
    await expect(page.getByTestId("official-aqi-value")).toBeVisible();
    const station30AqiText = (await page.getByTestId("official-aqi-value").textContent())?.trim();
    expect(station30AqiText).not.toEqual(station32AqiText);

    // 啟用延遲：先點西屯（32，會延遲 700ms），立即點回大里（30，立刻回應）
    delayStation32 = true;
    await page.getByTestId("station-btn-32").click();
    await page.getByTestId("station-btn-30").click();

    await expect(page.getByTestId("station-btn-30")).toHaveAttribute("aria-pressed", "true");
    await expect(page.getByTestId("official-aqi-value")).toHaveText(station30AqiText!);

    // 等待超過 700ms 讓延遲的西屯請求到達，確認畫面仍維持大里（30）不被舊請求覆蓋
    await page.waitForTimeout(1000);
    await expect(page.getByTestId("official-aqi-value")).toHaveText(station30AqiText!);
  });
});
