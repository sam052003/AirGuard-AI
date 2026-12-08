import { afterEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";
import { LOCAL_DEFAULT_API_BASE_URL, resolveBackendUpstream } from "@/lib/backendConfig";
import { GET as fallbackGet, POST as fallbackPost } from "@/app/api/v1/[...path]/route";

describe("resolveBackendUpstream (W6 fail-closed deployment config)", () => {
  it("falls back to 127.0.0.1:8000 in local dev / CI when VERCEL is unset", () => {
    const res = resolveBackendUpstream({});
    expect(res.configured).toBe(true);
    expect(res.destination).toBe(LOCAL_DEFAULT_API_BASE_URL);
    expect(res.usedLocalDefault).toBe(true);
    expect(res.isDeployedProduction).toBe(false);
    expect(res.reason).toBeNull();
  });

  it("allows local fallback under vercel dev (VERCEL_ENV=development)", () => {
    const res = resolveBackendUpstream({ VERCEL: "1", VERCEL_ENV: "development" });
    expect(res.configured).toBe(true);
    expect(res.destination).toBe(LOCAL_DEFAULT_API_BASE_URL);
    expect(res.isDeployedProduction).toBe(false);
  });

  it("fails closed without 127.0.0.1 fallback on Vercel when AIRGUARD_API_BASE_URL is missing", () => {
    const res = resolveBackendUpstream({ VERCEL: "1", VERCEL_ENV: "production" });
    expect(res.configured).toBe(false);
    expect(res.destination).toBeNull();
    expect(res.reason).toBe("backend_not_configured");
    expect(res.usedLocalDefault).toBe(false);
    expect(res.isDeployedProduction).toBe(true);
  });

  it("rejects loopback, private IP, non-HTTPS, and credentialed URLs on Vercel deployments", () => {
    const badUrls = [
      "http://127.0.0.1:8000",
      "https://127.0.0.1:8000",
      "https://localhost:8000",
      "http://air-guard-ai-api.vercel.app",
      "https://10.0.0.12",
      "https://user:pass@air-guard-ai-api.vercel.app",
      "https://air-guard-ai-api.vercel.app?token=abc",
      "not-a-valid-url",
    ];

    for (const url of badUrls) {
      const res = resolveBackendUpstream({
        VERCEL: "1",
        VERCEL_ENV: "preview",
        AIRGUARD_API_BASE_URL: url,
      });
      expect(res.configured, `URL should be rejected: ${url}`).toBe(false);
      expect(res.destination).toBeNull();
      expect(res.reason).toBe("invalid_production_api_base_url");
    }
  });

  it("accepts and normalizes a valid HTTPS backend URL on Vercel", () => {
    const res = resolveBackendUpstream({
      VERCEL: "1",
      VERCEL_ENV: "production",
      AIRGUARD_API_BASE_URL: "https://air-guard-ai-api.vercel.app///",
    });
    expect(res.configured).toBe(true);
    expect(res.destination).toBe("https://air-guard-ai-api.vercel.app");
    expect(res.reason).toBeNull();
    expect(res.usedLocalDefault).toBe(false);
  });
});

describe("/api/v1/[...path] fail-closed fallback Route Handler", () => {
  afterEach(() => {
    vi.unstubAllEnvs();
  });

  it("returns 503 backend_not_configured with no-store and zero secret leakage on Vercel without backend URL", async () => {
    vi.stubEnv("VERCEL", "1");
    vi.stubEnv("VERCEL_ENV", "production");
    vi.stubEnv("AIRGUARD_API_BASE_URL", "");
    vi.stubEnv("MOENV_API_KEY", "SUPER_SECRET_MOENV_TOKEN_NEVER_LEAK");

    const req = new NextRequest("https://air-guard-ai.vercel.app/api/v1/health?mode=synthetic_demo");
    const resp = await fallbackGet(req, { params: Promise.resolve({ path: ["health"] }) });

    expect(resp.status).toBe(503);
    expect(resp.headers.get("cache-control")).toBe("no-store");
    expect(resp.headers.get("x-airguard-trace-id")).toBeTruthy();

    const text = await resp.text();
    expect(text).not.toContain("SUPER_SECRET_MOENV_TOKEN_NEVER_LEAK");
    const body = JSON.parse(text);
    expect(body.status).toBe("unavailable");
    expect(body.reason).toBe("backend_not_configured");
    expect(body.is_synthetic).toBe(false);
  });

  it("returns 503 invalid_production_api_base_url when Vercel points to 127.0.0.1", async () => {
    vi.stubEnv("VERCEL", "1");
    vi.stubEnv("VERCEL_ENV", "preview");
    vi.stubEnv("AIRGUARD_API_BASE_URL", "http://127.0.0.1:8000");

    const req = new NextRequest("https://air-guard-ai.vercel.app/api/v1/forecast", {
      method: "POST",
      body: JSON.stringify({ station_id: "32", horizons: [1, 3, 6], mode: "synthetic_demo" }),
    });
    const resp = await fallbackPost(req, { params: Promise.resolve({ path: ["forecast"] }) });

    expect(resp.status).toBe(503);
    expect(resp.headers.get("cache-control")).toBe("no-store");
    const body = await resp.json();
    expect(body.status).toBe("unavailable");
    expect(body.reason).toBe("invalid_production_api_base_url");
  });

  it("rejects non-allowlisted or path-traversal routes with 404", async () => {
    vi.stubEnv("VERCEL", "1");
    vi.stubEnv("VERCEL_ENV", "production");
    vi.stubEnv("AIRGUARD_API_BASE_URL", "");

    const req = new NextRequest("https://air-guard-ai.vercel.app/api/v1/internal/admin");
    const resp = await fallbackGet(req, { params: Promise.resolve({ path: ["..", "admin"] }) });

    expect(resp.status).toBe(404);
    const body = await resp.json();
    expect(body.reason).toBe("unknown_api_endpoint");
  });
});
