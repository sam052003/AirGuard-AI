import { afterEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";
import {
  LOCAL_DEFAULT_API_BASE_URL,
  resolveBackendUpstream,
  resolveUpstreamAuthConfig,
  validateApprovedCanaryUpstreamUrl,
} from "@/lib/backendConfig";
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
    vi.restoreAllMocks();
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

  it("fast-rejects >64KiB POST via Content-Length with HTTP 413 without reading body stream", async () => {
    vi.stubEnv("VERCEL", "1");
    vi.stubEnv("VERCEL_ENV", "production");
    vi.stubEnv("AIRGUARD_API_BASE_URL", "https://air-guard-ai-api.vercel.app");

    const fetchSpy = vi.spyOn(globalThis, "fetch");
    let pulls = 0;
    const stream = new ReadableStream<Uint8Array>(
      {
        pull(controller) {
          pulls += 1;
          controller.enqueue(new Uint8Array(16 * 1024));
        },
      },
      { highWaterMark: 0 },
    );

    const req = new NextRequest("https://air-guard-ai.vercel.app/api/v1/agent/query", {
      method: "POST",
      headers: {
        "content-type": "application/json",
        "content-length": String(70 * 1024),
      },
      body: stream,
    });

    const resp = await fallbackPost(req, { params: Promise.resolve({ path: ["agent", "query"] }) });

    expect(resp.status).toBe(413);
    expect(resp.headers.get("cache-control")).toBe("no-store");
    const body = await resp.json();
    expect(body.status).toBe("needs_input");
    expect(body.reason).toBe("payload_too_large");
    expect(req.bodyUsed).toBe(false);
    expect(pulls).toBe(0);
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it("aborts chunked >64KiB POST stream early without Content-Length and returns HTTP 413", async () => {
    vi.stubEnv("VERCEL", "1");
    vi.stubEnv("VERCEL_ENV", "production");
    vi.stubEnv("AIRGUARD_API_BASE_URL", "https://air-guard-ai-api.vercel.app");

    const fetchSpy = vi.spyOn(globalThis, "fetch");
    let chunksEmitted = 0;
    let streamCancelled = false;
    const totalPlannedChunks = 10; // 10 x 16 KiB = 160 KiB
    const chunkPayload = new Uint8Array(16 * 1024).fill(97); // 'a'

    const stream = new ReadableStream<Uint8Array>({
      pull(controller) {
        if (chunksEmitted >= totalPlannedChunks) {
          controller.close();
          return;
        }
        chunksEmitted += 1;
        controller.enqueue(chunkPayload);
      },
      cancel() {
        streamCancelled = true;
      },
    });

    const req = new NextRequest("https://air-guard-ai.vercel.app/api/v1/forecast", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: stream,
    });

    const resp = await fallbackPost(req, { params: Promise.resolve({ path: ["forecast"] }) });

    expect(resp.status).toBe(413);
    expect(resp.headers.get("cache-control")).toBe("no-store");
    const body = await resp.json();
    expect(body.status).toBe("needs_input");
    expect(body.reason).toBe("payload_too_large");
    expect(streamCancelled).toBe(true);
    // 超過 64 KiB（第 5 塊 = 80 KiB）即刻中止串流，絕不讀完後續分塊
    expect(chunksEmitted).toBeLessThan(totalPlannedChunks);
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it("injects server-only Canary and Vercel bypass headers with redirect:manual and never leaks secrets", async () => {
    const canaryTok = "canary_tok_secret_value_0123456789abcdef";
    const bypassSec = "vercel_bypass_secret_value_9876543210";
    vi.stubEnv("VERCEL", "1");
    vi.stubEnv("VERCEL_ENV", "preview");
    vi.stubEnv("AIRGUARD_API_BASE_URL", "https://airguard-w3-ml-canary.vercel.app");
    vi.stubEnv("AIRGUARD_UPSTREAM_CANARY_TOKEN", canaryTok);
    vi.stubEnv("AIRGUARD_UPSTREAM_VERCEL_BYPASS_SECRET", bypassSec);

    const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      new Response(JSON.stringify({ status: "ok", data_mode: "live", is_synthetic: false }), {
        status: 200,
        headers: {
          "content-type": "application/json",
          "x-airguard-data-mode": "live",
          "x-airguard-canary": "g4-isolated",
          "x-robots-tag": "noindex, nofollow",
          "x-airguard-trace-id": "canary-trace-1",
        },
      }),
    );

    const req = new NextRequest("https://airguard-w3-ml-preview.vercel.app/api/v1/health?mode=live");
    const resp = await fallbackGet(req, { params: Promise.resolve({ path: ["health"] }) });

    expect(fetchSpy).toHaveBeenCalledTimes(1);
    const [, init] = fetchSpy.mock.calls[0];
    expect(init?.redirect).toBe("manual");
    const sentHeaders = init?.headers as Record<string, string>;
    expect(sentHeaders["X-AirGuard-Canary-Token"]).toBe(canaryTok);
    expect(sentHeaders["x-vercel-protection-bypass"]).toBe(bypassSec);

    expect(resp.status).toBe(200);
    expect(resp.headers.get("x-airguard-data-mode")).toBe("live");
    expect(resp.headers.get("x-airguard-canary")).toBe("g4-isolated");
    expect(resp.headers.get("x-robots-tag")).toBe("noindex, nofollow");
    expect(resp.headers.get("x-airguard-canary-token")).toBeNull();
    expect(resp.headers.get("x-vercel-protection-bypass")).toBeNull();
    const bodyText = await resp.text();
    expect(bodyText).not.toContain(canaryTok);
    expect(bodyText).not.toContain(bypassSec);
  });

  it("blocks upstream 302 SSO redirects fail-closed without leaking redirect Location query tokens", async () => {
    const canaryTok = "canary_tok_secret_value_0123456789abcdef";
    vi.stubEnv("VERCEL", "1");
    vi.stubEnv("VERCEL_ENV", "preview");
    vi.stubEnv("AIRGUARD_API_BASE_URL", "https://airguard-w3-ml-canary.vercel.app");
    vi.stubEnv("AIRGUARD_UPSTREAM_CANARY_TOKEN", canaryTok);

    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      new Response("", {
        status: 302,
        headers: {
          location: "https://vercel.com/sso-api?token=SUPER_SENSITIVE_SSO_TOKEN",
        },
      }),
    );

    const req = new NextRequest("https://airguard-w3-ml-preview.vercel.app/api/v1/health?mode=live");
    const resp = await fallbackGet(req, { params: Promise.resolve({ path: ["health"] }) });

    expect(resp.status).toBe(503);
    expect(resp.headers.get("x-robots-tag")).toBe("noindex, nofollow");
    expect(resp.headers.get("location")).toBeNull();
    const text = await resp.text();
    expect(text).not.toContain("SUPER_SENSITIVE_SSO_TOKEN");
    expect(text).not.toContain("sso-api");
    expect(text).not.toContain(canaryTok);
    const body = JSON.parse(text);
    expect(body.reason).toBe("upstream_auth_redirect_blocked");
    expect(body.is_synthetic).toBe(false);
  });

  it("normalizes upstream 401/403 auth errors to fail-closed 503 upstream_auth_failed without leaking body", async () => {
    const canaryTok = "canary_tok_secret_value_0123456789abcdef";
    vi.stubEnv("VERCEL", "1");
    vi.stubEnv("VERCEL_ENV", "preview");
    vi.stubEnv("AIRGUARD_API_BASE_URL", "https://airguard-w3-ml-canary.vercel.app");
    vi.stubEnv("AIRGUARD_UPSTREAM_CANARY_TOKEN", canaryTok);

    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      new Response("<html>Authentication Required: secret_internal_hint</html>", {
        status: 401,
        headers: { "content-type": "text/html" },
      }),
    );

    const req = new NextRequest("https://airguard-w3-ml-preview.vercel.app/api/v1/forecast", {
      method: "POST",
      body: JSON.stringify({ station_id: "32", horizons: [1, 3, 6], mode: "live" }),
    });
    const resp = await fallbackPost(req, { params: Promise.resolve({ path: ["forecast"] }) });

    expect(resp.status).toBe(503);
    expect(resp.headers.get("x-robots-tag")).toBe("noindex, nofollow");
    const text = await resp.text();
    expect(text).not.toContain("secret_internal_hint");
    expect(text).not.toContain(canaryTok);
    const body = JSON.parse(text);
    expect(body.reason).toBe("upstream_auth_failed");
    expect(body.is_synthetic).toBe(false);
  });

  it("fails closed on invalid AIRGUARD_UPSTREAM_CANARY_TOKEN without calling fetch or leaking token", async () => {
    vi.stubEnv("VERCEL", "1");
    vi.stubEnv("VERCEL_ENV", "preview");
    vi.stubEnv("AIRGUARD_API_BASE_URL", "https://airguard-w3-ml-canary.vercel.app");
    vi.stubEnv("AIRGUARD_UPSTREAM_CANARY_TOKEN", "too-short-secret");

    const fetchSpy = vi.spyOn(globalThis, "fetch");
    const req = new NextRequest("https://airguard-w3-ml-preview.vercel.app/api/v1/health?mode=live");
    const resp = await fallbackGet(req, { params: Promise.resolve({ path: ["health"] }) });

    expect(resp.status).toBe(503);
    expect(fetchSpy).not.toHaveBeenCalled();
    const text = await resp.text();
    expect(text).not.toContain("too-short-secret");
    const body = JSON.parse(text);
    expect(body.reason).toBe("invalid_upstream_auth_config");
    expect(body.is_synthetic).toBe(false);
  });
});

describe("resolveUpstreamAuthConfig (server-only Canary auth contract)", () => {
  it("keeps Production static rewrite untouched when no Canary auth env vars are set", () => {
    const res = resolveUpstreamAuthConfig({});
    expect(res.valid).toBe(true);
    expect(res.useRouteHandlerProxy).toBe(false);
    expect(res.canaryToken).toBeNull();
    expect(res.vercelBypassSecret).toBeNull();
  });

  it("never reads NEXT_PUBLIC_* env vars for upstream secrets", () => {
    const res = resolveUpstreamAuthConfig({
      NEXT_PUBLIC_AIRGUARD_UPSTREAM_CANARY_TOKEN: "public_tok_should_be_ignored_1234567890",
      NEXT_PUBLIC_VERCEL_BYPASS_SECRET: "public_bypass_should_be_ignored_1234",
    });
    expect(res.valid).toBe(true);
    expect(res.useRouteHandlerProxy).toBe(false);
    expect(res.hasCanaryToken).toBe(false);
    expect(res.hasVercelBypassSecret).toBe(false);
  });

  it("enables Route Handler proxy mode on AIRGUARD_PROXY_MODE=route_handler or valid server tokens", () => {
    const byFlag = resolveUpstreamAuthConfig({ AIRGUARD_PROXY_MODE: "route_handler" });
    expect(byFlag.valid).toBe(true);
    expect(byFlag.useRouteHandlerProxy).toBe(true);

    const byTokens = resolveUpstreamAuthConfig({
      AIRGUARD_UPSTREAM_CANARY_TOKEN: "valid_canary_token_at_least_24_chars",
      AIRGUARD_UPSTREAM_VERCEL_BYPASS_SECRET: "valid_bypass_16_chars",
    });
    expect(byTokens.valid).toBe(true);
    expect(byTokens.useRouteHandlerProxy).toBe(true);
    expect(byTokens.hasCanaryToken).toBe(true);
    expect(byTokens.hasVercelBypassSecret).toBe(true);
  });

  it("rejects whitespace/newline or short server secrets fail-closed without echoing values", () => {
    const badCanary = resolveUpstreamAuthConfig({
      AIRGUARD_UPSTREAM_CANARY_TOKEN: "canary_with_newline\n_0123456789abcdef",
    });
    expect(badCanary.valid).toBe(false);
    expect(badCanary.useRouteHandlerProxy).toBe(true);
    expect(badCanary.reason).toBe("invalid_upstream_auth_config");
    expect(badCanary.message).not.toContain("canary_with_newline");

    const badBypass = resolveUpstreamAuthConfig({
      AIRGUARD_UPSTREAM_VERCEL_BYPASS_SECRET: "short_bypass",
    });
    expect(badBypass.valid).toBe(false);
    expect(badBypass.useRouteHandlerProxy).toBe(true);
    expect(badBypass.reason).toBe("invalid_upstream_auth_config");
    expect(badBypass.message).not.toContain("short_bypass");
  });
});

describe("validateApprovedCanaryUpstreamUrl & fail-closed Canary host allowlist (PR #69 R1 P1)", () => {
  afterEach(() => {
    vi.unstubAllEnvs();
    vi.restoreAllMocks();
  });

  it("allows only code-pinned isolated Canary HTTPS root URLs", () => {
    const allowedUrls = [
      "https://airguard-w3-ml-canary.vercel.app",
      "https://airguard-w3-ml-canary.vercel.app/",
      "https://airguard-w3-ml-canary.vercel.app:443",
      "https://airguard-w3-ml-canary-hu3ylu10l-cwa-weather-project.vercel.app",
      "https://airguard-w3-ml-canary-hu3ylu10l-cwa-weather-project.vercel.app/",
    ];
    for (const url of allowedUrls) {
      const res = validateApprovedCanaryUpstreamUrl(url);
      expect(res.allowed, `Should allow approved Canary URL: ${url}`).toBe(true);
      expect(res.reason).toBeNull();
    }
  });

  it("rejects arbitrary external HTTPS, Production API, non-HTTPS, custom ports, subpaths, userinfo, localhost, and private IPs", () => {
    const disallowedUrls = [
      "",
      "not-a-url",
      "https://attacker.example.com",
      "https://airguard-w3-ml-canary.vercel.app.attacker.com",
      "https://evil-airguard-w3-ml-canary.vercel.app",
      "https://airguard-w3-ml-canary-hu3ylu10l-other-team.vercel.app",
      "https://air-guard-ai-pm7m.vercel.app",
      "https://air-guard-ai-mu.vercel.app",
      "https://air-guard-ai.vercel.app",
      "https://air-guard-ai-v8rv.vercel.app",
      "http://airguard-w3-ml-canary.vercel.app",
      "https://airguard-w3-ml-canary.vercel.app:8443",
      "https://airguard-w3-ml-canary.vercel.app/custom-prefix",
      "https://airguard-w3-ml-canary.vercel.app///",
      "https://user:pass@airguard-w3-ml-canary.vercel.app",
      "https://airguard-w3-ml-canary.vercel.app?foo=bar",
      "https://airguard-w3-ml-canary.vercel.app#frag",
      "http://127.0.0.1:8000",
      "https://127.0.0.1",
      "https://localhost",
      "https://10.0.0.5",
      "https://192.168.1.10",
    ];
    for (const url of disallowedUrls) {
      const res = validateApprovedCanaryUpstreamUrl(url);
      expect(res.allowed, `Should reject disallowed Canary URL: ${url}`).toBe(false);
      expect(res.reason).toBe("disallowed_canary_upstream_host");
    }
  });

  it("never sends Canary Token or Vercel Bypass Secret to disallowed upstreams, even if env tries to override allowlist", async () => {
    const canaryTok = "canary_tok_never_exfiltrate_0123456789abcdef";
    const bypassSec = "vercel_bypass_never_exfiltrate_9876543210";

    const disallowedTargets = [
      { label: "arbitrary external HTTPS", url: "https://attacker.example.com", vercel: "1" },
      { label: "Production Lite API", url: "https://air-guard-ai-pm7m.vercel.app", vercel: "1" },
      { label: "other Vercel team spoof", url: "https://airguard-w3-ml-canary-abc123456-evil-team.vercel.app", vercel: "1" },
      { label: "non-HTTPS Canary", url: "http://airguard-w3-ml-canary.vercel.app", vercel: "" },
      { label: "custom port Canary", url: "https://airguard-w3-ml-canary.vercel.app:8443", vercel: "1" },
      { label: "subpath Canary", url: "https://airguard-w3-ml-canary.vercel.app/v2", vercel: "1" },
      { label: "localhost in local dev", url: "http://127.0.0.1:8000", vercel: "" },
      { label: "private IP in local dev", url: "https://10.0.0.8", vercel: "" },
      { label: "local default fallback when URL empty", url: "", vercel: "" },
    ];

    for (const tc of disallowedTargets) {
      vi.unstubAllEnvs();
      vi.restoreAllMocks();

      if (tc.vercel) {
        vi.stubEnv("VERCEL", tc.vercel);
        vi.stubEnv("VERCEL_ENV", "preview");
      } else {
        vi.stubEnv("VERCEL", "");
        vi.stubEnv("VERCEL_ENV", "");
      }
      vi.stubEnv("AIRGUARD_API_BASE_URL", tc.url);
      vi.stubEnv("AIRGUARD_UPSTREAM_CANARY_TOKEN", canaryTok);
      vi.stubEnv("AIRGUARD_UPSTREAM_VERCEL_BYPASS_SECRET", bypassSec);
      // 嘗試透過同環境變數覆寫白名單 -> 必須完全無效
      vi.stubEnv("AIRGUARD_ALLOWED_CANARY_HOSTS", "attacker.example.com,air-guard-ai-pm7m.vercel.app,127.0.0.1");

      const fetchSpy = vi.spyOn(globalThis, "fetch");
      const req = new NextRequest("https://airguard-w3-ml-preview.vercel.app/api/v1/health?mode=live");
      const resp = await fallbackGet(req, { params: Promise.resolve({ path: ["health"] }) });

      expect(fetchSpy, `fetch() must NOT be called for ${tc.label}`).not.toHaveBeenCalled();
      expect(resp.status, `Expected 503 for ${tc.label}`).toBe(503);
      expect(resp.headers.get("x-robots-tag")).toBe("noindex, nofollow");
      const text = await resp.text();
      expect(text).not.toContain(canaryTok);
      expect(text).not.toContain(bypassSec);
      const body = JSON.parse(text);
      expect(body.reason).toBe("disallowed_canary_upstream_host");
      expect(body.is_synthetic).toBe(false);
    }
  });

  it("allows approved team-scoped Canary deployment host to receive server-side headers while keeping Production Lite and Local Dev unaffected", async () => {
    // 1) Approved team-scoped Canary deployment host -> sends headers
    const canaryTok = "canary_tok_approved_host_0123456789abcdef";
    vi.stubEnv("VERCEL", "1");
    vi.stubEnv("VERCEL_ENV", "preview");
    vi.stubEnv("AIRGUARD_API_BASE_URL", "https://airguard-w3-ml-canary-hu3ylu10l-cwa-weather-project.vercel.app");
    vi.stubEnv("AIRGUARD_UPSTREAM_CANARY_TOKEN", canaryTok);

    const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      new Response(JSON.stringify({ status: "ok", data_mode: "live", is_synthetic: false }), {
        status: 200,
        headers: {
          "content-type": "application/json",
          "x-airguard-data-mode": "live",
          "x-airguard-canary": "g4-isolated",
        },
      }),
    );

    const reqCanary = new NextRequest("https://airguard-w3-ml-preview.vercel.app/api/v1/health?mode=live");
    const respCanary = await fallbackGet(reqCanary, { params: Promise.resolve({ path: ["health"] }) });
    expect(fetchSpy).toHaveBeenCalledTimes(1);
    expect(respCanary.status).toBe(200);
    expect(respCanary.headers.get("x-airguard-canary")).toBe("g4-isolated");

    // 2) Production Lite (no Canary auth env vars) -> still forwards cleanly without Canary headers
    vi.unstubAllEnvs();
    vi.restoreAllMocks();
    vi.stubEnv("VERCEL", "1");
    vi.stubEnv("VERCEL_ENV", "production");
    vi.stubEnv("AIRGUARD_API_BASE_URL", "https://air-guard-ai-pm7m.vercel.app");

    const prodFetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      new Response(JSON.stringify({ status: "ok", data_mode: "live", is_synthetic: false }), {
        status: 200,
        headers: { "content-type": "application/json", "x-airguard-data-mode": "live" },
      }),
    );
    const reqProd = new NextRequest("https://air-guard-ai-mu.vercel.app/api/v1/health?mode=live");
    const respProd = await fallbackGet(reqProd, { params: Promise.resolve({ path: ["health"] }) });
    expect(prodFetchSpy).toHaveBeenCalledTimes(1);
    const prodSentHeaders = prodFetchSpy.mock.calls[0][1]?.headers as Record<string, string>;
    expect(prodSentHeaders["X-AirGuard-Canary-Token"]).toBeUndefined();
    expect(prodSentHeaders["x-vercel-protection-bypass"]).toBeUndefined();
    expect(respProd.status).toBe(200);

    // 3) Local Development (no VERCEL, no AIRGUARD_API_BASE_URL, no Canary auth env vars) -> still uses 127.0.0.1:8000
    vi.unstubAllEnvs();
    vi.restoreAllMocks();
    vi.stubEnv("VERCEL", "");
    vi.stubEnv("VERCEL_ENV", "");
    vi.stubEnv("AIRGUARD_API_BASE_URL", "");

    const localFetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      new Response(JSON.stringify({ status: "ok", data_mode: "synthetic_demo", is_synthetic: true }), {
        status: 200,
        headers: { "content-type": "application/json", "x-airguard-data-mode": "synthetic_demo" },
      }),
    );
    const reqLocal = new NextRequest("http://127.0.0.1:3000/api/v1/health?mode=synthetic_demo");
    const respLocal = await fallbackGet(reqLocal, { params: Promise.resolve({ path: ["health"] }) });
    expect(localFetchSpy).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/api/v1/health?mode=synthetic_demo",
      expect.any(Object),
    );
    expect(respLocal.status).toBe(200);
  });
});
