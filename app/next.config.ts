import type { NextConfig } from "next";
import { resolveBackendUpstream, resolveUpstreamAuthConfig } from "./src/lib/backendConfig";

const backendUpstream = resolveBackendUpstream(process.env);
const upstreamAuth = resolveUpstreamAuthConfig(process.env);

if (!backendUpstream.configured && process.env.AIRGUARD_STRICT_BACKEND_BUILD === "1") {
  throw new Error(
    `[AirGuard Build] ${backendUpstream.reason}: ${backendUpstream.message ?? "AIRGUARD_API_BASE_URL is required."}`,
  );
}

const nextConfig: NextConfig = {
  reactStrictMode: true,
  async headers() {
    if (!upstreamAuth.useRouteHandlerProxy) {
      return [];
    }
    return [
      {
        source: "/:path*",
        headers: [
          {
            key: "X-Robots-Tag",
            value: "noindex, nofollow",
          },
        ],
      },
    ];
  },
  async rewrites() {
    if (!backendUpstream.configured || !backendUpstream.destination || upstreamAuth.useRouteHandlerProxy) {
      // Fail-closed：
      // 1) 部署環境未設定合法 HTTPS AIRGUARD_API_BASE_URL 時，交由 /api/v1/[...path] 回傳 503 backend_not_configured；
      // 2) 啟用隔離 Canary 伺服器驗證標頭（AIRGUARD_UPSTREAM_CANARY_TOKEN / AIRGUARD_UPSTREAM_VERCEL_BYPASS_SECRET）
      //    或 AIRGUARD_PROXY_MODE=route_handler 時，停用靜態 rewrite，改由伺服器 Route Handler 安全注入標頭（絕不暴露給瀏覽器）。
      return [];
    }
    return [
      {
        source: "/api/v1/:path*",
        destination: `${backendUpstream.destination}/api/v1/:path*`,
      },
    ];
  },
};

export default nextConfig;
