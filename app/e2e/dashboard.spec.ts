import path from "path";
import { expect, test } from "@playwright/test";

const CAPTURE_SCREENSHOTS = process.env.CAPTURE_SCREENSHOTS === "1";
const SCREENSHOT_DIR = path.resolve(__dirname, "../../docs/screenshots/w5");

test.describe("AirGuard AI W5 Dashboard E2E (Synthetic Demo)", () => {
  test("Desktop happy path: station selection, AQI vs W3 1/3/6h forecast, activity exposure, and Agent query", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/", { waitUntil: "domcontentloaded" });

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
      // 等待地圖圖磚與版面穩定
      await page.waitForTimeout(1200);
      await page.screenshot({
        path: path.join(SCREENSHOT_DIR, "desktop-normal.png"),
        fullPage: true,
      });
    }
  });

  test("Desktop failure paths: MOENV 503 unavailable, missing W3 model, stale AQI, and >6h out_of_horizon", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/", { waitUntil: "domcontentloaded" });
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

  test("Mobile viewport (390x844): responsive layout with no horizontal overflow and failure degradation", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto("/", { waitUntil: "domcontentloaded" });

    await expect(page.getByTestId("synthetic-demo-banner")).toBeVisible();
    await expect(page.getByTestId("official-aqi-value")).toBeVisible();
    await expect(page.getByTestId("forecast-card-1h")).toBeVisible();

    // 確認手機版面沒有整頁水平爆版
    const hasHorizontalOverflow = await page.evaluate(() => {
      return document.documentElement.scrollWidth > document.documentElement.clientWidth + 2;
    });
    expect(hasHorizontalOverflow).toBe(false);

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
