export type BackendConfigErrorReason =
  | "backend_not_configured"
  | "invalid_production_api_base_url"
  | "invalid_api_base_url"
  | "invalid_upstream_auth_config"
  | "disallowed_canary_upstream_host"
  | "upstream_auth_failed"
  | "upstream_auth_redirect_blocked";

export interface BackendUpstreamResolution {
  configured: boolean;
  destination: string | null;
  reason: BackendConfigErrorReason | null;
  isDeployedProduction: boolean;
  usedLocalDefault: boolean;
  message: string | null;
}

export interface UpstreamAuthResolution {
  valid: boolean;
  useRouteHandlerProxy: boolean;
  hasCanaryToken: boolean;
  hasVercelBypassSecret: boolean;
  canaryToken: string | null;
  vercelBypassSecret: string | null;
  reason: "invalid_upstream_auth_config" | null;
  message: string | null;
}

const MIN_CANARY_TOKEN_LEN = 24;
const MIN_VERCEL_BYPASS_SECRET_LEN = 16;
const DISALLOWED_HEADER_SECRET_CHARS = /[\s\x00-\x1f\x7f]/;

/**
 * 程式碼鎖定之隔離 Canary 上游主機白名單（嚴禁透過任何環境變數覆寫）：
 * - 僅允許已核准之隔離 Canary 專案 `airguard-w3-ml-canary`（Team `cwa-weather-project`）標準 HTTPS 根網域，
 *   禁止任意外部 HTTPS、Production API（`air-guard-ai-pm7m` / `air-guard-ai-mu`）、localhost 與私人 IP。
 */
export const APPROVED_CANARY_EXACT_HOSTS: ReadonlySet<string> = new Set([
  "airguard-w3-ml-canary.vercel.app",
]);
export const APPROVED_CANARY_DEPLOYMENT_HOST_RE =
  /^airguard-w3-ml-canary-[a-z0-9]{6,16}-cwa-weather-project\.vercel\.app$/;

export interface CanaryUpstreamTargetValidation {
  allowed: boolean;
  reason: "disallowed_canary_upstream_host" | null;
  message: string | null;
}

/**
 * 當啟用 `AIRGUARD_UPSTREAM_CANARY_TOKEN` 或 `AIRGUARD_UPSTREAM_VERCEL_BYPASS_SECRET` 時，
 * 必須於 `fetch()` 之前強制驗證目標 URL 屬於程式碼鎖定之核准隔離 Canary HTTPS 主機：
 * - protocol 僅限 `https:`
 * - port 須為預設 443（`parsed.port === ""`）
 * - path 僅限根路徑（`""` 或 `"/"`）
 * - 禁止 username / password / search / hash
 * - hostname 僅限 `APPROVED_CANARY_EXACT_HOSTS` 或 `APPROVED_CANARY_DEPLOYMENT_HOST_RE`
 *   （並明文拒絕 loopback、私人 IP 與非核准主機）
 */
export function validateApprovedCanaryUpstreamUrl(
  rawDestination: string | null | undefined,
): CanaryUpstreamTargetValidation {
  const candidate = (rawDestination || "").trim();
  if (!candidate) {
    return {
      allowed: false,
      reason: "disallowed_canary_upstream_host",
      message:
        "啟用伺服器端 Canary 驗證密鑰時，必須明確指定已核准之隔離 Canary HTTPS 網址，禁止發送密鑰至預設本機或未設定上游。",
    };
  }

  let parsed: URL;
  try {
    parsed = new URL(candidate);
  } catch {
    return {
      allowed: false,
      reason: "disallowed_canary_upstream_host",
      message: "上游目標 URL 格式不合法，已採 fail-closed 停止發送 Canary 驗證密鑰。",
    };
  }

  const normalizedHost = parsed.hostname.trim().toLowerCase();
  const hasRootPathOnly = parsed.pathname === "" || parsed.pathname === "/";
  const isApprovedHost =
    !isDisallowedProductionHostname(normalizedHost) &&
    (APPROVED_CANARY_EXACT_HOSTS.has(normalizedHost) ||
      APPROVED_CANARY_DEPLOYMENT_HOST_RE.test(normalizedHost));

  if (
    parsed.protocol !== "https:" ||
    parsed.port !== "" ||
    parsed.username !== "" ||
    parsed.password !== "" ||
    parsed.search !== "" ||
    parsed.hash !== "" ||
    !hasRootPathOnly ||
    !isApprovedHost
  ) {
    return {
      allowed: false,
      reason: "disallowed_canary_upstream_host",
      message:
        "上游目標不在程式碼鎖定之隔離 Canary HTTPS 主機白名單內（禁止 Production API、任意外部網域、非預設埠、子路徑、localhost 或私人 IP），已於 fetch 前拒絕發送驗證密鑰。",
    };
  }

  return {
    allowed: true,
    reason: null,
    message: null,
  };
}

export const LOCAL_DEFAULT_API_BASE_URL = "http://127.0.0.1:8000";

const LOOPBACK_OR_LOCAL_HOSTS = new Set([
  "localhost",
  "127.0.0.1",
  "0.0.0.0",
  "::1",
  "[::1]",
]);

export function isDeployedProductionEnv(env: Record<string, string | undefined> = process.env): boolean {
  const vercelFlag = (env.VERCEL || "").trim().toLowerCase();
  const vercelEnv = (env.VERCEL_ENV || "").trim().toLowerCase();
  const deployEnv = (env.AIRGUARD_DEPLOY_ENV || "").trim().toLowerCase();

  if (vercelEnv === "development") {
    return false;
  }

  return (
    vercelFlag === "1" ||
    vercelFlag === "true" ||
    vercelEnv === "production" ||
    vercelEnv === "preview" ||
    deployEnv === "production" ||
    deployEnv === "preview"
  );
}

function isDisallowedProductionHostname(hostname: string): boolean {
  const normalized = hostname.trim().toLowerCase();
  if (!normalized) {
    return true;
  }
  if (LOOPBACK_OR_LOCAL_HOSTS.has(normalized)) {
    return true;
  }
  if (
    normalized.startsWith("127.") ||
    normalized.startsWith("10.") ||
    normalized.startsWith("192.168.") ||
    normalized.startsWith("169.254.") ||
    /^172\.(1[6-9]|2\d|3[01])\./.test(normalized)
  ) {
    return true;
  }
  if (
    normalized.endsWith(".local") ||
    normalized.endsWith(".localhost") ||
    normalized.endsWith(".internal")
  ) {
    return true;
  }
  return false;
}

/**
 * 解析並驗證 FastAPI 後端上游 URL（fail-closed）：
 * - 本機開發／CI（非 Vercel 部署）：未設定 `AIRGUARD_API_BASE_URL` 時保留 `http://127.0.0.1:8000`。
 * - Vercel Preview／Production 部署：未設定時絕不回退 `127.0.0.1`，且僅允許合法 `https://` 公開網域。
 */
export function resolveBackendUpstream(
  env: Record<string, string | undefined> = process.env,
): BackendUpstreamResolution {
  const isDeployedProduction = isDeployedProductionEnv(env);
  const raw = (env.AIRGUARD_API_BASE_URL || "").trim();

  if (!raw) {
    if (isDeployedProduction) {
      return {
        configured: false,
        destination: null,
        reason: "backend_not_configured",
        isDeployedProduction: true,
        usedLocalDefault: false,
        message:
          "Vercel 部署環境尚未設定 AIRGUARD_API_BASE_URL；前端已採 fail-closed 停用 127.0.0.1 回退，請於 Vercel 專案環境變數設定正式 HTTPS 後端網址。",
      };
    }
    return {
      configured: true,
      destination: LOCAL_DEFAULT_API_BASE_URL,
      reason: null,
      isDeployedProduction: false,
      usedLocalDefault: true,
      message: null,
    };
  }

  let parsed: URL;
  try {
    parsed = new URL(raw);
  } catch {
    return {
      configured: false,
      destination: null,
      reason: isDeployedProduction ? "invalid_production_api_base_url" : "invalid_api_base_url",
      isDeployedProduction,
      usedLocalDefault: false,
      message: "AIRGUARD_API_BASE_URL 格式不合法，請提供完整 URL（部署環境須為 HTTPS）。",
    };
  }

  if (parsed.username || parsed.password || parsed.search || parsed.hash) {
    return {
      configured: false,
      destination: null,
      reason: isDeployedProduction ? "invalid_production_api_base_url" : "invalid_api_base_url",
      isDeployedProduction,
      usedLocalDefault: false,
      message: "AIRGUARD_API_BASE_URL 不可包含帳號密碼、查詢字串或片段識別符。",
    };
  }

  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    return {
      configured: false,
      destination: null,
      reason: isDeployedProduction ? "invalid_production_api_base_url" : "invalid_api_base_url",
      isDeployedProduction,
      usedLocalDefault: false,
      message: "AIRGUARD_API_BASE_URL 僅允許 HTTP/HTTPS 協定。",
    };
  }

  if (isDeployedProduction) {
    if (parsed.protocol !== "https:" || isDisallowedProductionHostname(parsed.hostname)) {
      return {
        configured: false,
        destination: null,
        reason: "invalid_production_api_base_url",
        isDeployedProduction: true,
        usedLocalDefault: false,
        message:
          "Vercel 部署環境之 AIRGUARD_API_BASE_URL 必須使用公開 HTTPS 網域，禁止使用 HTTP、localhost 或 127.0.0.1。",
      };
    }
  }

  const normalizedPath = parsed.pathname.replace(/\/+$/, "");
  const normalizedDestination = `${parsed.origin}${normalizedPath === "" ? "" : normalizedPath}`;

  return {
    configured: true,
    destination: normalizedDestination,
    reason: null,
    isDeployedProduction,
    usedLocalDefault: false,
    message: null,
  };
}

/**
 * 解析僅限伺服器端使用之上游保護驗證設定（絕不讀取任何 NEXT_PUBLIC_* 變數）：
 * - `AIRGUARD_UPSTREAM_CANARY_TOKEN`：注入 `X-AirGuard-Canary-Token`（若設定則須 >= 24 字元且不含空白／控制字元）。
 * - `AIRGUARD_UPSTREAM_VERCEL_BYPASS_SECRET`：注入 `x-vercel-protection-bypass`（若設定則須 >= 16 字元且不含空白／控制字元）。
 * - `AIRGUARD_PROXY_MODE=route_handler`：強制停用 `next.config.ts` 靜態 rewrite，改由 `/api/v1/[...path]` 伺服器代理轉發。
 * 任一驗證密鑰有設定但不合法時，採 fail-closed 強制經由 Route Handler 回傳 503，絕不洩漏密鑰原文。
 */
export function resolveUpstreamAuthConfig(
  env: Record<string, string | undefined> = process.env,
): UpstreamAuthResolution {
  const rawCanary = env.AIRGUARD_UPSTREAM_CANARY_TOKEN;
  const rawBypass = env.AIRGUARD_UPSTREAM_VERCEL_BYPASS_SECRET;
  const proxyMode = (env.AIRGUARD_PROXY_MODE || "").trim().toLowerCase();

  const hasCanaryEnv = rawCanary !== undefined && rawCanary !== "";
  const hasBypassEnv = rawBypass !== undefined && rawBypass !== "";

  const trimmedCanary = (rawCanary || "").trim();
  const trimmedBypass = (rawBypass || "").trim();

  if (hasCanaryEnv) {
    if (
      trimmedCanary.length < MIN_CANARY_TOKEN_LEN ||
      DISALLOWED_HEADER_SECRET_CHARS.test(rawCanary!)
    ) {
      return {
        valid: false,
        useRouteHandlerProxy: true,
        hasCanaryToken: true,
        hasVercelBypassSecret: hasBypassEnv,
        canaryToken: null,
        vercelBypassSecret: null,
        reason: "invalid_upstream_auth_config",
        message:
          "伺服器端 AIRGUARD_UPSTREAM_CANARY_TOKEN 格式不合法（須至少 24 字元且不得含空白或控制字元）；已採 fail-closed 拒絕轉發。",
      };
    }
  }

  if (hasBypassEnv) {
    if (
      trimmedBypass.length < MIN_VERCEL_BYPASS_SECRET_LEN ||
      DISALLOWED_HEADER_SECRET_CHARS.test(rawBypass!)
    ) {
      return {
        valid: false,
        useRouteHandlerProxy: true,
        hasCanaryToken: hasCanaryEnv,
        hasVercelBypassSecret: true,
        canaryToken: null,
        vercelBypassSecret: null,
        reason: "invalid_upstream_auth_config",
        message:
          "伺服器端 AIRGUARD_UPSTREAM_VERCEL_BYPASS_SECRET 格式不合法（須至少 16 字元且不得含空白或控制字元）；已採 fail-closed 拒絕轉發。",
      };
    }
  }

  const hasCanaryToken = trimmedCanary.length > 0;
  const hasVercelBypassSecret = trimmedBypass.length > 0;
  const useRouteHandlerProxy =
    hasCanaryToken || hasVercelBypassSecret || proxyMode === "route_handler";

  return {
    valid: true,
    useRouteHandlerProxy,
    hasCanaryToken,
    hasVercelBypassSecret,
    canaryToken: hasCanaryToken ? trimmedCanary : null,
    vercelBypassSecret: hasVercelBypassSecret ? trimmedBypass : null,
    reason: null,
    message: null,
  };
}
