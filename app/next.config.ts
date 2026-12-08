import type { NextConfig } from "next";
import { resolveBackendUpstream } from "./src/lib/backendConfig";

const backendUpstream = resolveBackendUpstream(process.env);

if (!backendUpstream.configured && process.env.AIRGUARD_STRICT_BACKEND_BUILD === "1") {
  throw new Error(
    `[AirGuard Build] ${backendUpstream.reason}: ${backendUpstream.message ?? "AIRGUARD_API_BASE_URL is required."}`,
  );
}

const nextConfig: NextConfig = {
  reactStrictMode: true,
  async rewrites() {
    if (!backendUpstream.configured || !backendUpstream.destination) {
      // Fail-closed：部署環境未設定合法 HTTPS AIRGUARD_API_BASE_URL 時，不產生 127.0.0.1 rewrite，
      // 交由 /api/v1/[...path] Route Handler 回傳明確 503 backend_not_configured。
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
