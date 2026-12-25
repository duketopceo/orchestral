import test from "node:test";
import assert from "node:assert/strict";

import worker, { isPublicApiPath } from "../worker.js";

function makePublicEnv() {
  const objects = new Map([
    ["api/meta.json", JSON.stringify({ mode: "hosted", synced_at: "2026-12-23T00:00:00Z" })],
    ["api/leaderboard.json", JSON.stringify([])],
    ["api/pairings.json", JSON.stringify({ rows: [] })],
    ["api/pairings.v2-core-10.json", JSON.stringify({ rows: [] })],
    ["api/cards.overall.json", JSON.stringify({ cards: [{ target: "a|b", flag: "best", note: "PRIVATE NOTE" }] })],
    ["api/runs.json", JSON.stringify([])],
    ["api/overview.json", JSON.stringify({})],
    ["api/experiments.json", JSON.stringify([])],
  ]);
  return {
    PUBLIC_MODE: "1",
    INGEST_IDENTITY: "obs-ingest.access",
    OPENROUTER_BROADCAST_SECRET: "secret-123",
    BUCKET: {
      async get(key) {
        if (!objects.has(key)) return null;
        return { body: objects.get(key), async json() { return JSON.parse(objects.get(key)); } };
      },
    },
    DB: { prepare() { return { bind() { return {}; } }; }, async batch() {} },
    ASSETS: { async fetch() { return new Response("ok"); } },
  };
}

test("isPublicApiPath allows only aggregate scorecard and card routes", () => {
  for (const ok of [
    "/api/meta",
    "/api/meta.json",
    "/api/leaderboard",
    "/api/pairings",
    "/api/groups",
    "/api/pairings.v2-core-10",
    "/api/cards.overall",
    "/api/card/pairing/orch%7Cworker.overall",
  ]) {
    assert.equal(isPublicApiPath(ok), true, `expected public: ${ok}`);
  }
  for (const blocked of [
    "/api/runs",
    "/api/overview",
    "/api/flags",
    "/api/experiments",
    "/api/models-catalog",
    "/api/run/abc/artifact",
    "/api/run/abc/live",
    "/api/compare.a.b",
    "/api/pairings/../runs",
  ]) {
    assert.equal(isPublicApiPath(blocked), false, `expected blocked: ${blocked}`);
  }
});

test("PUBLIC_MODE serves public GET aggregates and blocks operator/run routes", async () => {
  const env = makePublicEnv();
  for (const path of [
    "/api/meta",
    "/api/leaderboard",
    "/api/pairings",
    "/api/pairings.v2-core-10",
    "/api/cards.overall",
  ]) {
    const resp = await worker.fetch(new Request(`https://obs.shippedit.dev${path}`), env);
    assert.equal(resp.status, 200, `expected 200 for ${path}`);
  }
  for (const path of [
    "/api/runs",
    "/api/run/abc/artifact",
    "/api/run/abc/live",
    "/api/overview",
    "/api/experiments",
  ]) {
    const resp = await worker.fetch(new Request(`https://obs.shippedit.dev${path}`), env);
    assert.equal(resp.status, 403, `expected 403 for ${path}`);
  }
});

test("PUBLIC_MODE keeps ingest endpoints strictly authenticated", async () => {
  const env = makePublicEnv();
  const stateResp = await worker.fetch(
    new Request("https://obs.shippedit.dev/ingest/state", {
      method: "POST",
      body: JSON.stringify({}),
    }),
    env,
  );
  assert.equal(stateResp.status, 401);

  const bcastResp = await worker.fetch(
    new Request("https://obs.shippedit.dev/ingest/openrouter-broadcast", {
      method: "POST",
      body: JSON.stringify({}),
    }),
    env,
  );
  assert.equal(bcastResp.status, 401);
});

test("operator notes and the scorecard marker depend on PUBLIC_MODE", async () => {
  const read = async (path, env) =>
    (await worker.fetch(new Request(`https://obs.shippedit.dev${path}`), env)).json();
  const pub = makePublicEnv();
  const priv = { ...makePublicEnv(), PUBLIC_MODE: undefined };
  assert.deepEqual((await read("/api/cards.overall", pub)).cards[0], { target: "a|b", flag: "", note: "" });
  assert.equal((await read("/api/cards.overall", priv)).cards[0].note, "PRIVATE NOTE");
  assert.equal((await read("/api/meta", pub)).public_scorecard, true);
  assert.equal((await read("/api/meta", priv)).public_scorecard, undefined);
  const flags = await worker.fetch(new Request("https://obs.shippedit.dev/api/flags"), pub);
  assert.equal(flags.status, 403);
});
