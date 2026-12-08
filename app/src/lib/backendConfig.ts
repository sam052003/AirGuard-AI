export type BackendConfigErrorReason =
  | "backend_not_configured"
  | "invalid_production_api_base_url"
  | "invalid_api_base_url";

export interface BackendUpstreamResolution {
  configured: boolean;
  destination: string | null;
  reason: BackendConfigErrorReason | null;
  isDeployedProduction: boolean;
  usedLocalDefault: boolean;
  message: string | null;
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
