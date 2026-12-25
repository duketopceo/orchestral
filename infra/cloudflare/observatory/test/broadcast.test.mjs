import test from "node:test";
import assert from "node:assert/strict";

import worker, {
  extractBroadcastSpans,
  handleBroadcastIngest,
  stripBroadcastBodies,
} from "../worker.js";

function makeEnv(secret = "test-broadcast-secret") {
  const objects = new Map();
  const dbRows = [];
  const env = {
    OPENROUTER_BROADCAST_SECRET: secret,
    BUCKET: {
      async put(key, body) {
        objects.set(key, new TextDecoder().decode(body));
      },
    },
    DB: {
      prepare(sql) {
        return {
          bind(...values) {
            return { sql, values };
          },
        };
      },
      async batch(stmts) {
        for (const s of stmts) dbRows.push(s);
      },
    },
  };
  return { env, objects, dbRows };
}

function makeOtlpPayload() {
  return {
    resourceSpans: [
      {
        resource: { attributes: [{ key: "service.name", value: { stringValue: "openrouter" } }] },
        scopeSpans: [
          {
            spans: [
              {
                traceId: "trace-001",
                spanId: "span-001",
                startTimeUnixNano: "1000000000",
                endTimeUnixNano: "1250000000",
                status: { code: 1 },
                attributes: [
                  { key: "gen_ai.response.id", value: { stringValue: "gen-xyz" } },
                  { key: "gen_ai.response.model", value: { stringValue: "deepseek/deepseek-v4-pro" } },
                  { key: "openrouter.provider_name", value: { stringValue: "DeepSeek" } },
                  { key: "gen_ai.usage.input_tokens", value: { intValue: "120" } },
                  { key: "gen_ai.usage.output_tokens", value: { intValue: "30" } },
                  { key: "gen_ai.usage.total_cost", value: { doubleValue: 0.0042 } },
                  { key: "trace.metadata.run_id", value: { stringValue: "run-42" } },
                  { key: "trace.metadata.task", value: { stringValue: "v3-mi-runs-of" } },
                  { key: "trace.metadata.role", value: { stringValue: "orchestrator" } },
                  { key: "trace.metadata.suite", value: { stringValue: "v2-core-10" } },
                  { key: "gen_ai.prompt", value: { stringValue: "SECRET PROMPT TEXT" } },
                  { key: "gen_ai.completion", value: { stringValue: "SECRET COMPLETION TEXT" } },
                  { key: "span.input", value: { stringValue: "SECRET SPAN INPUT" } },
                  { key: "span.output", value: { stringValue: "SECRET SPAN OUTPUT" } },
                  { key: "trace.input", value: { stringValue: "SECRET TRACE INPUT" } },
                  { key: "some.future.body", value: { stringValue: "SECRET UNKNOWN FIELD" } },
                  { key: "gen_ai.prompt.0.content", value: { stringValue: "SECRET TURN 0" } },
                ],
                messages: [{ role: "user", content: "SECRET MESSAGE" }],
                input_json: "{\"secret\":true}",
                output_json: "{\"secret\":true}",
              },
            ],
          },
        ],
      },
    ],
  };
}

test("rejects non-POST, unconfigured secret, and invalid secret before parsing body", async () => {
  const { env } = makeEnv();
  const getReq = new Request("https://obs.shippedit.dev/ingest/openrouter-broadcast", {
    method: "GET",
  });
  assert.equal((await handleBroadcastIngest(getReq, env)).status, 405);

  const noSecretEnv = makeEnv("");
  const req1 = new Request("https://obs.shippedit.dev/ingest/openrouter-broadcast", {
    method: "POST",
    body: "not-json",
  });
  assert.equal((await handleBroadcastIngest(req1, noSecretEnv.env)).status, 503);

  const req2 = new Request("https://obs.shippedit.dev/ingest/openrouter-broadcast", {
    method: "POST",
    headers: { Authorization: "Bearer wrong-secret" },
    body: "not-json",
  });
  assert.equal((await handleBroadcastIngest(req2, env)).status, 401);
});

test("strips prompt and completion bodies recursively from D1 and R2", async () => {
  const { env, objects, dbRows } = makeEnv();
  const req = new Request("https://obs.shippedit.dev/ingest/openrouter-broadcast", {
    method: "POST",
    headers: {
      Authorization: "Bearer test-broadcast-secret",
      "Content-Type": "application/json",
    },
    body: JSON.stringify(makeOtlpPayload()),
  });

  const resp = await worker.fetch(req, env);
  assert.equal(resp.status, 200);
  const body = await resp.json();
  assert.equal(body.ok, true);
  assert.equal(body.spans, 1);
  assert.match(body.archived, /^broadcast\/\d{4}-\d{2}-\d{2}\/.+\.json$/);

  const archived = objects.get(body.archived);
  assert.ok(archived);
  assert.equal(archived.includes("SECRET"), false);
  assert.equal(JSON.stringify(dbRows).includes("SECRET"), false);
  assert.equal(JSON.parse(archived).spans[0].generation_id, "gen-xyz");
  assert.equal(archived.includes("SECRET COMPLETION"), false);
  assert.equal(archived.includes("SECRET TURN 0"), false);
  assert.equal(archived.includes("SECRET MESSAGE"), false);
  assert.equal(archived.includes("input_json"), false);
  assert.equal(archived.includes("output_json"), false);

  assert.equal(dbRows.length, 1);
  assert.match(dbRows[0].sql, /^INSERT OR REPLACE INTO openrouter_broadcast_spans /);
  const vals = dbRows[0].values;
  assert.equal(vals[0], "span-001");
  assert.equal(vals[1], "trace-001");
  assert.equal(vals[2], "gen-xyz");
  assert.equal(vals[3], "run-42");
  assert.equal(vals[4], "v3-mi-runs-of");
  assert.equal(vals[5], "orchestrator");
  assert.equal(vals[6], "v2-core-10");
  assert.equal(vals[7], "deepseek/deepseek-v4-pro");
  assert.equal(vals[8], "DeepSeek");
  assert.equal(vals[9], 120);
  assert.equal(vals[10], 30);
  assert.equal(vals[11], 0.0042);
  assert.equal(vals[12], 250);
  assert.equal(vals[13], 1);
});

test("accepts X-Webhook-Signature header and is idempotent on duplicate span_id", async () => {
  const { env, dbRows } = makeEnv("sig-secret");
  const payload = JSON.stringify(makeOtlpPayload());
  const makeReq = () =>
    new Request("https://obs.shippedit.dev/ingest/openrouter-broadcast", {
      method: "POST",
      headers: {
        "X-Webhook-Signature": "sig-secret",
        "Content-Type": "application/json",
      },
      body: payload,
    });
  assert.equal((await handleBroadcastIngest(makeReq(), env)).status, 200);
  assert.equal((await handleBroadcastIngest(makeReq(), env)).status, 200);
  assert.equal(dbRows.length, 2);
  assert.match(dbRows[0].sql, /^INSERT OR REPLACE INTO openrouter_broadcast_spans /);
  assert.equal(dbRows[0].values[0], dbRows[1].values[0]);
});

test("stripBroadcastBodies and extractBroadcastSpans handle flat spans cleanly", () => {
  const scrubbed = stripBroadcastBodies({
    spans: [
      {
        span_id: "s-flat",
        run_id: "orchestral:run-7",
        prompt: "DROP ME",
        completion: "DROP ME",
        attributes: {
          "gen_ai.request.model": "z-ai/glm-5.3-flash",
          "gen_ai.usage.prompt_tokens": 50,
          "gen_ai.usage.completion_tokens": 10,
          "gen_ai.prompt.1.content": "DROP ME",
        },
      },
    ],
  });
  const spans = extractBroadcastSpans(scrubbed, "2026-12-23T00:00:00.000Z");
  assert.equal(spans.length, 1);
  assert.equal(spans[0].span_id, "s-flat");
  assert.equal(spans[0].run_id, "run-7");
  assert.equal(spans[0].model, "z-ai/glm-5.3-flash");
  assert.equal(spans[0].input_tokens, 50);
  assert.equal(spans[0].output_tokens, 10);
});

test("connection test payload returns 2xx and stores nothing", async () => {
  const { env, objects, dbRows } = makeEnv();
  const resp = await handleBroadcastIngest(
    new Request("https://obs.shippedit.dev/ingest/openrouter-broadcast", {
      method: "POST",
      headers: { Authorization: "Bearer test-broadcast-secret", "X-Test-Connection": "true" },
      body: JSON.stringify({ resourceSpans: [] }),
    }),
    env,
  );
  assert.equal(resp.status, 200);
  assert.equal(objects.size, 0);
  assert.equal(dbRows.length, 0);
});

test("oversized payloads are refused before parsing", async () => {
  const { env, objects } = makeEnv();
  const resp = await handleBroadcastIngest(
    new Request("https://obs.shippedit.dev/ingest/openrouter-broadcast", {
      method: "POST",
      headers: { Authorization: "Bearer test-broadcast-secret" },
      body: "x".repeat(10 * 1024 * 1024 + 1),
    }),
    env,
  );
  assert.equal(resp.status, 413);
  assert.equal(objects.size, 0);
});
