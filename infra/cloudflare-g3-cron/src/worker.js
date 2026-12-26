/**
 * AirGuard AI｜W6-RealML-G3 $0 免費外部每小時排程觸發器（可直接部署至 Cloudflare Workers Free）
 *
 * 契約與安全邊界：
 * 1. 嚴格鎖定目標倉庫 `sam052003/AirGuard-AI`、Workflow `w6-realml-g3-hourly-collector-cron.yml` 與 `ref: "main"`。
 * 2. 僅接受透過 Cloudflare Encrypted Secret 注入之最小權限 Fine-grained PAT（`GITHUB_WORKFLOW_DISPATCH_TOKEN`：
 *    僅限本倉庫 `Actions: Read and write`，其餘權限全為 No access）；缺值或空白立即 Fail-Closed。
 * 3. `trigger_source: "external_cron"` 為非可信自述欄位，不可單獨作為排程成功證明；本 Worker 成功回傳 HTTP 204 後會輸出
 *    一筆脫敏結構化 Scheduled Event 日誌（零 Token、零敏感標頭），供與 GitHub Workflow Run ID／時間／身分及 Neon 六站
 *    新鮮度進行四向交叉核對。
 * 4. 誠實聲明：Cloudflare 免費排程同屬 best-effort（無自動重試、無絕對即時執行保證，非完全 deterministic SLA）。
 * 5. 對任何公開 HTTP `fetch()` 一律回傳 405 Method Not Allowed（不觸發 Workflow、附 no-store 與 noindex）。
 */

export const APPROVED_OWNER = "sam052003";
export const APPROVED_REPO = "AirGuard-AI";
export const APPROVED_WORKFLOW_FILE = "w6-realml-g3-hourly-collector-cron.yml";
export const APPROVED_REF = "main";
export const RECOMMENDED_CRON = "35 * * * *";
export const DEFAULT_DISPATCH_TIMEOUT_MS = 15000;
export const DISPATCH_URL = `https://api.github.com/repos/${APPROVED_OWNER}/${APPROVED_REPO}/actions/workflows/${APPROVED_WORKFLOW_FILE}/dispatches`;

const SAFE_CRON_PATTERN = /^[0-9*/,\- ]{5,32}$/;

function sanitizeCronLabel(rawCron) {
  if (typeof rawCron === "string" && SAFE_CRON_PATTERN.test(rawCron.trim())) {
    return rawCron.trim();
  }
  return RECOMMENDED_CRON;
}

function formatScheduledTimeUtc(scheduledTime) {
  const numeric = typeof scheduledTime === "number" && Number.isFinite(scheduledTime)
    ? scheduledTime
    : Date.now();
  return new Date(numeric).toISOString();
}

export async function dispatchG3Workflow({
  controller = null,
  env = {},
  fetchImpl = globalThis.fetch,
  logger = console.log,
  timeoutMs = DEFAULT_DISPATCH_TIMEOUT_MS,
} = {}) {
  const token = typeof env?.GITHUB_WORKFLOW_DISPATCH_TOKEN === "string"
    ? env.GITHUB_WORKFLOW_DISPATCH_TOKEN.trim()
    : "";
  if (!token) {
    throw new Error("FAIL_CLOSED: missing_GITHUB_WORKFLOW_DISPATCH_TOKEN");
  }
  if (typeof fetchImpl !== "function") {
    throw new Error("FAIL_CLOSED: missing_fetch_implementation");
  }

  const cronLabel = sanitizeCronLabel(controller?.cron);
  const scheduledTimeUtc = formatScheduledTimeUtc(controller?.scheduledTime);
  const body = JSON.stringify({
    ref: APPROVED_REF,
    inputs: {
      // 非可信自述欄位（untrusted self-asserted hint），不可單獨作為排程成功證明
      trigger_source: "external_cron",
      dry_run_note: `cloudflare_cron_${cronLabel}`,
      allow_cold_start_warmup: false,
      backfill_p488_live: false,
    },
  });

  const abortController = typeof AbortController === "function" ? new AbortController() : null;
  let timerId = null;
  if (abortController && Number.isFinite(timeoutMs) && timeoutMs > 0) {
    timerId = setTimeout(() => abortController.abort(), timeoutMs);
  }

  let resp;
  try {
    resp = await fetchImpl(DISPATCH_URL, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${token}`,
        Accept: "application/vnd.github+json",
        "Content-Type": "application/json",
        "User-Agent": "AirGuard-G3-External-Cron/1.0",
        "X-GitHub-Api-Version": "2022-11-28",
      },
      body,
      signal: abortController ? abortController.signal : undefined,
    });
  } catch (err) {
    if (err && (err.name === "AbortError" || String(err).includes("AbortError"))) {
      throw new Error("FAIL_CLOSED: github_workflow_dispatch_timeout");
    }
    throw new Error("FAIL_CLOSED: github_workflow_dispatch_network_error");
  } finally {
    if (timerId !== null) {
      clearTimeout(timerId);
    }
  }

  if (!resp || resp.status !== 204) {
    const code = resp && typeof resp.status === "number" ? resp.status : "unknown";
    // 僅記錄 HTTP 狀態碼，絕不讀取或輸出回應主體或敏感標頭
    throw new Error(`FAIL_CLOSED: github_workflow_dispatch_http_${code}`);
  }

  const auditRecord = {
    event: "g3_cloudflare_cron_dispatched",
    scheduled_time_utc: scheduledTimeUtc,
    cron: cronLabel,
    target_repo: `${APPROVED_OWNER}/${APPROVED_REPO}`,
    workflow_file: APPROVED_WORKFLOW_FILE,
    ref: APPROVED_REF,
    http_status: 204,
    trigger_source_claimed: "external_cron",
    trigger_source_verified: false,
  };
  if (typeof logger === "function") {
    logger(JSON.stringify(auditRecord));
  }
  return auditRecord;
}

export default {
  async scheduled(controller, env, ctx) {
    await dispatchG3Workflow({ controller, env });
  },

  async fetch() {
    return new Response(
      JSON.stringify({
        status: "method_not_allowed",
        reason: "scheduled_cron_only_worker",
      }),
      {
        status: 405,
        headers: {
          "Content-Type": "application/json; charset=utf-8",
          "Cache-Control": "no-store",
          "X-Robots-Tag": "noindex, nofollow",
          Allow: "NONE",
        },
      },
    );
  },
};
