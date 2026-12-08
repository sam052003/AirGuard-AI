import { NextRequest, NextResponse } from "next/server";
import { resolveBackendUpstream } from "@/lib/backendConfig";

export const dynamic = "force-dynamic";

const API_CONTRACT_VERSION = "0.3";
const MAX_FORWARD_BODY_BYTES = 64 * 1024;
const UPSTREAM_TIMEOUT_MS = 25_000;

const ALLOWED_GET_PATHS = new Set(["health", "stations", "aqi", "history"]);
const ALLOWED_POST_PATHS = new Set(["forecast", "activity/estimate", "agent/query"]);

function newTraceId(prefix = "cfg"): string {
  const rand = Math.random().toString(16).slice(2, 10);
  const ts = Date.now().toString(16).slice(-4);
  return `${prefix}-${ts}${rand}`;
}

function jsonNoStore(status: number, payload: Record<string, unknown>, traceId: string): NextResponse {
  return NextResponse.json(payload, {
    status,
    headers: {
      "Cache-Control": "no-store",
      "X-AirGuard-API-Version": API_CONTRACT_VERSION,
      "X-AirGuard-Trace-Id": traceId,
    },
  });
}

function normalizeAllowedPath(segments: string[] | undefined, method: "GET" | "POST"): string | null {
  if (!segments || segments.length === 0 || segments.length > 2) {
    return null;
  }
  for (const seg of segments) {
    if (!/^[a-z0-9_-]+$/i.test(seg)) {
      return null;
    }
  }
  const joined = segments.join("/");
  if (method === "GET" && ALLOWED_GET_PATHS.has(joined)) {
    return joined;
  }
  if (method === "POST" && ALLOWED_POST_PATHS.has(joined)) {
    return joined;
  }
  return null;
}

async function handleApiFallback(
  req: NextRequest,
  context: { params: Promise<{ path?: string[] }> },
  method: "GET" | "POST",
): Promise<NextResponse> {
  const traceId = newTraceId("cfg");
  const { path } = await context.params;
  const normalizedPath = normalizeAllowedPath(path, method);

  if (!normalizedPath) {
    return jsonNoStore(
      404,
      {
        status: "unavailable",
        reason: "unknown_api_endpoint",
        is_synthetic: false,
        limitations: ["要求的 API 路徑不在 W5/W6 核准端點白名單內。"],
        trace_id: traceId,
      },
      traceId,
    );
  }

  const upstream = resolveBackendUpstream(process.env);
  if (!upstream.configured || !upstream.destination) {
    return jsonNoStore(
      503,
      {
        status: "unavailable",
        reason: upstream.reason ?? "backend_not_configured",
        data_mode: "live",
        is_synthetic: false,
        limitations: [
          upstream.message ??
            "後端 API 尚未設定（AIRGUARD_API_BASE_URL 缺失或不合法）；前端已採 fail-closed 降級，絕不連線 127.0.0.1 或顯示假即時數值。",
        ],
        trace_id: traceId,
      },
      traceId,
    );
  }

  const targetUrl = `${upstream.destination}/api/v1/${normalizedPath}${req.nextUrl.search}`;
  let bodyText: string | undefined;
  if (method === "POST") {
    const rawBody = await req.text();
    if (Buffer.byteLength(rawBody, "utf8") > MAX_FORWARD_BODY_BYTES) {
      return jsonNoStore(
        413,
        {
          status: "needs_input",
          reason: "payload_too_large",
          is_synthetic: false,
          limitations: [`請求主體超過大小上限（${MAX_FORWARD_BODY_BYTES} bytes）。`],
          trace_id: traceId,
        },
        traceId,
      );
    }
    bodyText = rawBody;
  }

  try {
    const upstreamResp = await fetch(targetUrl, {
      method,
      cache: "no-store",
      headers: {
        Accept: "application/json",
        ...(method === "POST" ? { "Content-Type": "application/json" } : {}),
        "X-AirGuard-Trace-Id": traceId,
      },
      body: bodyText,
      signal: AbortSignal.timeout(UPSTREAM_TIMEOUT_MS),
    });

    const respText = await upstreamResp.text();
    const contentType = upstreamResp.headers.get("content-type") || "application/json; charset=utf-8";
    const upstreamTraceId = upstreamResp.headers.get("x-airguard-trace-id") || traceId;
    const upstreamMode = upstreamResp.headers.get("x-airguard-data-mode");

    const headers = new Headers({
      "Content-Type": contentType,
      "Cache-Control": "no-store",
      "X-AirGuard-API-Version": upstreamResp.headers.get("x-airguard-api-version") || API_CONTRACT_VERSION,
      "X-AirGuard-Trace-Id": upstreamTraceId,
    });
    if (upstreamMode) {
      headers.set("X-AirGuard-Data-Mode", upstreamMode);
    }

    return new NextResponse(respText, {
      status: upstreamResp.status,
      headers,
    });
  } catch {
    return jsonNoStore(
      503,
      {
        status: "unavailable",
        reason: "backend_upstream_unreachable",
        data_mode: "live",
        is_synthetic: false,
        limitations: ["無法連線至已設定的 FastAPI 後端上游服務，請稍後再試或檢查後端部署狀態。"],
        trace_id: traceId,
      },
      traceId,
    );
  }
}

export async function GET(
  req: NextRequest,
  context: { params: Promise<{ path?: string[] }> },
): Promise<NextResponse> {
  return handleApiFallback(req, context, "GET");
}

export async function POST(
  req: NextRequest,
  context: { params: Promise<{ path?: string[] }> },
): Promise<NextResponse> {
  return handleApiFallback(req, context, "POST");
}
