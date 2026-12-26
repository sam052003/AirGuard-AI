import test from "node:test";
import assert from "node:assert/strict";

import worker, {
  APPROVED_OWNER,
  APPROVED_REF,
  APPROVED_REPO,
  APPROVED_WORKFLOW_FILE,
  DISPATCH_URL,
  RECOMMENDED_CRON,
  dispatchG3Workflow,
} from "../src/worker.js";

test("happy path: dispatches pinned workflow_dispatch on main and logs sanitized audit event without secret", async () => {
  const fakeSecret = "OFFLINE_UNIT_TEST_SECRET_DO_NOT_LEAK_998877";
  const calls = [];
  const logs = [];

  const record = await dispatchG3Workflow({
    controller: {
      cron: "35 * * * *",
      scheduledTime: Date.parse("2026-12-26T08:35:00.000Z"),
    },
    env: { GITHUB_WORKFLOW_DISPATCH_TOKEN: `  ${fakeSecret}  ` },
    logger: (msg) => logs.push(String(msg)),
    fetchImpl: async (url, init) => {
      calls.push({ url, init });
      return { status: 204 };
    },
  });

  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, DISPATCH_URL);
  assert.equal(calls[0].init.method, "POST");
  assert.equal(calls[0].init.headers.Authorization, `Bearer ${fakeSecret}`);
  assert.equal(calls[0].init.headers["X-GitHub-Api-Version"], "2022-11-28");

  const parsedBody = JSON.parse(calls[0].init.body);
  assert.deepEqual(parsedBody, {
    ref: APPROVED_REF,
    inputs: {
      trigger_source: "external_cron",
      dry_run_note: "cloudflare_cron_35 * * * *",
      allow_cold_start_warmup: false,
      backfill_p488_live: false,
    },
  });

  assert.equal(record.event, "g3_cloudflare_cron_dispatched");
  assert.equal(record.scheduled_time_utc, "2026-12-26T08:35:00.000Z");
  assert.equal(record.cron, RECOMMENDED_CRON);
  assert.equal(record.target_repo, `${APPROVED_OWNER}/${APPROVED_REPO}`);
  assert.equal(record.workflow_file, APPROVED_WORKFLOW_FILE);
  assert.equal(record.http_status, 204);
  assert.equal(record.trigger_source_claimed, "external_cron");
  assert.equal(record.trigger_source_verified, false);

  assert.equal(logs.length, 1);
  assert.ok(!logs[0].includes(fakeSecret), "Audit log must never contain PAT secret");
  assert.deepEqual(JSON.parse(logs[0]), record);
});

test("fail-closed when GITHUB_WORKFLOW_DISPATCH_TOKEN is missing or blank (zero network calls)", async () => {
  let called = false;
  const mockFetch = async () => {
    called = true;
    return { status: 204 };
  };

  for (const env of [{}, { GITHUB_WORKFLOW_DISPATCH_TOKEN: "" }, { GITHUB_WORKFLOW_DISPATCH_TOKEN: "   " }]) {
    await assert.rejects(
      () => dispatchG3Workflow({ env, fetchImpl: mockFetch }),
      /FAIL_CLOSED: missing_GITHUB_WORKFLOW_DISPATCH_TOKEN/,
    );
  }
  assert.equal(called, false);
});

test("fail-closed on non-204 GitHub responses without leaking token or response body", async () => {
  const fakeSecret = "OFFLINE_UNIT_TEST_SECRET_403_LEAK_GUARD";
  for (const status of [401, 403, 422, 500]) {
    await assert.rejects(
      () =>
        dispatchG3Workflow({
          env: { GITHUB_WORKFLOW_DISPATCH_TOKEN: fakeSecret },
          fetchImpl: async () => ({
            status,
            text: async () => `sensitive_upstream_echo_${fakeSecret}`,
          }),
        }),
      (err) => {
        assert.equal(err.message, `FAIL_CLOSED: github_workflow_dispatch_http_${status}`);
        assert.ok(!err.message.includes(fakeSecret));
        return true;
      },
    );
  }
});

test("fail-closed on dispatch timeout and network failure without leaking token", async () => {
  const fakeSecret = "OFFLINE_UNIT_TEST_SECRET_TIMEOUT_GUARD";
  await assert.rejects(
    () =>
      dispatchG3Workflow({
        env: { GITHUB_WORKFLOW_DISPATCH_TOKEN: fakeSecret },
        timeoutMs: 25,
        fetchImpl: (_url, init) =>
          new Promise((_resolve, reject) => {
            init.signal.addEventListener("abort", () => {
              const e = new Error(`aborted ${fakeSecret}`);
              e.name = "AbortError";
              reject(e);
            });
          }),
      }),
    (err) => {
      assert.equal(err.message, "FAIL_CLOSED: github_workflow_dispatch_timeout");
      assert.ok(!err.message.includes(fakeSecret));
      return true;
    },
  );

  await assert.rejects(
    () =>
      dispatchG3Workflow({
        env: { GITHUB_WORKFLOW_DISPATCH_TOKEN: fakeSecret },
        fetchImpl: async () => {
          throw new Error(`socket failed with ${fakeSecret}`);
        },
      }),
    (err) => {
      assert.equal(err.message, "FAIL_CLOSED: github_workflow_dispatch_network_error");
      assert.ok(!err.message.includes(fakeSecret));
      return true;
    },
  );
});

test("sanitizes unexpected cron strings and blocks public HTTP fetch with 405 + no-store + noindex", async () => {
  const calls = [];
  const rec = await dispatchG3Workflow({
    controller: { cron: "35 * * * *; rm -rf /" },
    env: { GITHUB_WORKFLOW_DISPATCH_TOKEN: "TEST_OK_TOKEN" },
    logger: () => {},
    fetchImpl: async (url, init) => {
      calls.push({ url, init });
      return { status: 204 };
    },
  });
  assert.equal(rec.cron, RECOMMENDED_CRON);
  assert.equal(JSON.parse(calls[0].init.body).inputs.dry_run_note, "cloudflare_cron_35 * * * *");

  const httpResp = await worker.fetch();
  assert.equal(httpResp.status, 405);
  assert.equal(httpResp.headers.get("cache-control"), "no-store");
  assert.equal(httpResp.headers.get("x-robots-tag"), "noindex, nofollow");
});
