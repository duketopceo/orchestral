// orchestral observatory — hosted read-only mirror.
//
// The SPA and every api/*.json payload are rendered locally by harness.py
// sync and pushed here; this Worker is a thin Access-gated file server over
// R2. It does NOT contain the observatory's derivation logic — porting
// state.py would create the second engine the architecture forbids.
//
// Invariants enforced here (the sync client's allowlists are the first
// gate; this is the second):
//   - host check: only obs.shippedit.dev — the *.workers.dev route is off
//     in wrangler.toml AND rejected here, because it would bypass Access
//   - ingest requires the CF-Access-Jwt-Assertion header (service token),
//     except /ingest/openrouter-broadcast, which checks its own secret
//   - forbidden key names (call bodies, previews) are rejected recursively
//   - D1 writes are parameterized and column-allowlisted again server-side
//   - artifact bytes always carry the CSP sandbox header

import { payloadName, ingestKeyKind, isSafeSegment } from "./keys.js";

const HOST = "obs.shippedit.dev";

// Access application binding for ingest JWT validation — the JWT's aud
// must match the app AUD tag and common_name must be the obs-ingest
// service token's client ID (env.INGEST_IDENTITY in wrangler.toml).
const ACCESS_TEAM = "duketopceo.cloudflareaccess.com";
const APP_AUD = "acd03e81af7da5f90210f58bdbac8edec8025f0c5736c5847934d715f7e4457f";

const READ_ONLY = {
  error: "hosted observatory is read-only",
  detail: "Launches, threads, flags, cancels, and estimates run locally via harness.py. This mirror only serves synced snapshots.",
};

const FORBIDDEN_KEYS = new Set([
  "input_json", "output_json", "call_previews",
]);

// Same projection allowlists as orchestral/cf.py — a body naming any other
// column fails ingest rather than being silently dropped.
const RUN_COLUMNS = [
  "run_id", "orchestrator", "task_id", "worker", "status",
  "started_at", "finished_at", "total_cost_usd",
  "total_input_tokens", "total_output_tokens", "score", "passes",
  "judge_score", "judge_passed", "latency_ms", "failure_reason",
  "run_group", "replicate", "dry_run", "delegated", "holdout",
];
const CALL_COLUMNS = [
  "call_id", "run_id", "phase", "step", "role", "model",
  "input_tokens", "output_tokens", "cost_usd", "api_cost_usd",
  "pricing_source", "latency_ms", "attempt", "error_category",
  "sequence", "worker_id", "dry_run", "created_at", "finish_reason",
];
const ANNOTATION_COLUMNS = ["kind", "target", "flag", "note", "updated_at"];
const BROADCAST_SPAN_COLUMNS = [
  "span_id", "trace_id", "generation_id", "run_id", "task_id",
  "role", "suite", "model", "provider",
  "input_tokens", "output_tokens", "cost_usd", "latency_ms",
  "status_code", "received_at",
];
const BROADCAST_BODY_KEYS = new Set([
  "gen_ai.prompt",
  "gen_ai.completion",
  "gen_ai.content.prompt",
  "gen_ai.content.completion",
  "gen_ai.input.messages",
  "gen_ai.output.messages",
  "input",
  "output",
  "input_json",
  "output_json",
  "messages",
  "prompt",
  "completion",
  "choices",
  "call_previews",
  "span.input",
  "span.output",
  "trace.input",
  "trace.output",
]);
const BROADCAST_BODY_PREFIX_RE = /^(gen_ai\.(prompt|completion)|(span|trace)\.(input|output))\./i;
const BROADCAST_MAX_BYTES = 10 * 1024 * 1024;

const ARTIFACT_TYPES = {
  html: "text/html; charset=utf-8",
  htm: "text/html; charset=utf-8",
  css: "text/css; charset=utf-8",
  js: "text/javascript; charset=utf-8",
  mjs: "text/javascript; charset=utf-8",
  json: "application/json",
  svg: "image/svg+xml",
  png: "image/png",
  jpg: "image/jpeg",
  jpeg: "image/jpeg",
  gif: "image/gif",
  webp: "image/webp",
  mp4: "video/mp4",
  webm: "video/webm",
  zip: "application/zip",
  pdf: "application/pdf",
  txt: "text/plain; charset=utf-8",
  md: "text/markdown; charset=utf-8",
};

// Model-authored HTML/JS must never execute in the observatory origin.
const ARTIFACT_HEADERS = {
  "Content-Security-Policy": "sandbox allow-scripts",
  "X-Content-Type-Options": "nosniff",
};

function json(obj, status = 200, extra = {}) {
  return new Response(JSON.stringify(obj), {
    status,
    headers: { "Content-Type": "application/json; charset=utf-8", ...extra },
  });
}

function readOnly() {
  return json(READ_ONLY, 501);
}

function containsForbiddenKey(value) {
  if (value === null || typeof value !== "object") return false;
  if (Array.isArray(value)) return value.some(containsForbiddenKey);
  for (const [k, v] of Object.entries(value)) {
    if (FORBIDDEN_KEYS.has(k) || containsForbiddenKey(v)) return true;
  }
  return false;
}

const RUN_ID_RE = /^[A-Za-z0-9._-]+$/;

async function r2json(env, key) {
  const obj = await env.BUCKET.get(key);
  if (obj === null) return null;
  return obj;
}

async function serveJson(env, key, transform, fallbackKey = null) {
  // fallbackKey: a request that already names the .json object (/api/meta.json)
  let obj = await r2json(env, key);
  if (obj === null && fallbackKey) obj = await r2json(env, fallbackKey);
  if (obj === null) return json({ error: `not found` }, 404);
  if (!transform) {
    return new Response(obj.body, {
      headers: { "Content-Type": "application/json; charset=utf-8" },
    });
  }
  const data = await obj.json();
  return json(transform(data));
}

async function serveArtifact(env, runId, member) {
  let key;
  if (member) {
    key = `runs/${runId}/artifact.members/${member}`;
  } else {
    // artifact.* — extension varies by task type; list the prefix
    const listed = await env.BUCKET.list({ prefix: `runs/${runId}/artifact.`, limit: 20 });
    const hit = listed.objects.find(o => !o.key.startsWith(`runs/${runId}/artifact.members/`));
    if (!hit) return json({ error: "no artifact" }, 404);
    key = hit.key;
  }
  const obj = await env.BUCKET.get(key);
  if (obj === null) return json({ error: "no artifact" }, 404);
  const ext = key.includes(".") ? key.split(".").pop().toLowerCase() : "";
  return new Response(obj.body, {
    headers: {
      "Content-Type": ARTIFACT_TYPES[ext] || "application/octet-stream",
      ...ARTIFACT_HEADERS,
    },
  });
}

// --- /api routing -----------------------------------------------------------

const PUBLIC_STATIC_API_PATHS = new Set([
  "/api/meta",
  "/api/meta.json",
  "/api/leaderboard",
  "/api/pairings",
  "/api/groups",
]);

export function isPublicApiPath(pathname) {
  if (PUBLIC_STATIC_API_PATHS.has(pathname)) return true;
  const pairMatch = pathname.match(/^\/api\/pairings\.([^/]+)$/);
  if (pairMatch) return isSafeSegment(pairMatch[1]);
  const cardsMatch = pathname.match(/^\/api\/cards\.([^/]+)$/);
  if (cardsMatch) return isSafeSegment(cardsMatch[1]);
  const cardMatch = pathname.match(/^\/api\/card\/([^/]+)\/([^/]+)\.([^/]+)$/);
  if (cardMatch) {
    return (
      isSafeSegment(cardMatch[1]) &&
      isSafeSegment(cardMatch[2]) &&
      isSafeSegment(cardMatch[3])
    );
  }
  return false;
}

// Flags and notes are the operator's private annotations.
function withoutOperatorNotes(value) {
  if (Array.isArray(value)) return value.map(withoutOperatorNotes);
  if (!value || typeof value !== "object") return value;
  return Object.fromEntries(Object.entries(value).map(([k, v]) =>
    [k, k === "note" || k === "flag" ? "" : withoutOperatorNotes(v)]));
}

async function handleApi(env, url) {
  const p = url.pathname;

  if (env.PUBLIC_MODE === "1" && !isPublicApiPath(p)) {
    return json({ error: "not available on public scorecard" }, 403);
  }
  if (env.PUBLIC_MODE === "1" && (p === "/api/meta" || p === "/api/meta.json")) {
    return serveJson(env, "api/meta.json", data => ({ ...data, public_scorecard: true }));
  }

  // Endpoints that need live harness state or playwright — explicit 501
  // rather than a silent wrong answer.
  if (p === "/api/shot.png" || p === "/api/estimate" ||
      p === "/api/thread-estimate" || p === "/api/thread" ||
      p === "/api/tasks" || p === "/api/models") {
    return readOnly();
  }

  // run/<id>/artifact[/<member>]: scrubbed bytes under runs/, not a payload.
  const art = p.match(/^\/api\/run\/([^/]+)\/artifact(?:\/(.+))?$/);
  if (art) {
    let runId, member;
    try {
      runId = decodeURIComponent(art[1]);
      member = art[2] ? decodeURIComponent(art[2]) : null;
    } catch {
      return json({ error: "bad path" }, 400);
    }
    if (!RUN_ID_RE.test(runId)) return json({ error: "bad run id" }, 400);
    if (member && !member.split("/").every(isSafeSegment)) {
      return json({ error: "bad member" }, 400);
    }
    return serveArtifact(env, runId, member);
  }

  // Everything else is a snapshot key: /api/<rest> -> api/<rest>.json. All
  // filtering, sorting and pagination is client-side (ui/js/data.js), so query
  // strings never select a key.
  const name = payloadName(p.slice("/api/".length));
  if (name === null) return json({ error: `bad key: ${p}` }, 400);
  return serveJson(env, `api/${name}.json`, env.PUBLIC_MODE === "1" ? withoutOperatorNotes : null,
    name.endsWith(".json") ? `api/${name}` : null);
}

// --- ingest -----------------------------------------------------------------

function checkColumns(rows, allowed, table) {
  const ok = new Set(allowed);
  for (const row of rows) {
    for (const k of Object.keys(row)) {
      if (!ok.has(k)) {
        throw Object.assign(
          new Error(`${table}: column '${k}' is not in the projection allowlist`),
          { status: 400 });
      }
    }
  }
}

async function upsert(env, table, columns, rows) {
  if (!rows || rows.length === 0) return;
  checkColumns(rows, columns, table);
  const stmt = env.DB.prepare(
    `INSERT OR REPLACE INTO ${table} (${columns.join(",")}) ` +
    `VALUES (${columns.map(() => "?").join(",")})`);
  await env.DB.batch(
    rows.map(r => stmt.bind(...columns.map(c => r[c] ?? null))));
}

async function writeObjects(env, map, prefixRe, kind) {
  const written = [];
  for (const [key, value] of Object.entries(map || {})) {
    if (ingestKeyKind(key) !== kind || !prefixRe.test(key)) {
      throw Object.assign(
        new Error(`rejected object key '${key}'`), { status: 400 });
    }
    let body;
    if (typeof value === "string") {
      body = Uint8Array.from(atob(value), c => c.charCodeAt(0));
    } else {
      body = new TextEncoder().encode(JSON.stringify(value));
    }
    await env.BUCKET.put(key, body);
    written.push(key);
  }
  return written;
}

// --- Access JWT verification -------------------------------------------------
// Access signs Cf-Access-Jwt-Assertion RS256 with the team keys at
// /cdn-cgi/access/certs. Verify signature + exp + aud + service-token
// common_name here — presence alone proves nothing if a client-side header
// were ever forwarded unverified, and an aud/common_name pin blocks the
// app's other admitted identities (human logins) from the write path.

let jwksCache = { keys: null, exp: 0 };

function b64url(s) {
  return Uint8Array.from(
    atob(s.replace(/-/g, "+").replace(/_/g, "/")),
    c => c.charCodeAt(0));
}

async function accessKeys() {
  if (!jwksCache.keys || Date.now() > jwksCache.exp) {
    const r = await fetch(`https://${ACCESS_TEAM}/cdn-cgi/access/certs`);
    if (!r.ok) throw new Error("access certs fetch failed");
    const { keys = [] } = await r.json();
    const map = new Map();
    for (const k of keys) {
      if (k.kty === "RSA") {
        map.set(k.kid, await crypto.subtle.importKey(
          "jwk", k, { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" },
          false, ["verify"]));
      }
    }
    jwksCache = { keys: map, exp: Date.now() + 3600e3 };
  }
  return jwksCache.keys;
}

async function verifyAccessJwt(assertion) {
  const parts = (assertion || "").split(".");
  if (parts.length !== 3) return null;
  try {
    const header = JSON.parse(new TextDecoder().decode(b64url(parts[0])));
    const key = (await accessKeys()).get(header.kid);
    if (!key) return null;
    const ok = await crypto.subtle.verify(
      "RSASSA-PKCS1-v1_5", key, b64url(parts[2]),
      new TextEncoder().encode(`${parts[0]}.${parts[1]}`));
    if (!ok) return null;
    const claims = JSON.parse(new TextDecoder().decode(b64url(parts[1])));
    if (!claims.exp || claims.exp * 1000 < Date.now()) return null;
    const aud = claims.aud;
    if (!(Array.isArray(aud) ? aud.includes(APP_AUD) : aud === APP_AUD)) {
      return null;
    }
    return claims;
  } catch {
    return null;
  }
}

function isBroadcastBodyKey(key) {
  const lower = String(key || "").toLowerCase();
  return BROADCAST_BODY_KEYS.has(lower) || BROADCAST_BODY_PREFIX_RE.test(lower);
}

export function stripBroadcastBodies(value) {
  if (Array.isArray(value)) {
    const out = [];
    for (const item of value) {
      if (
        item &&
        typeof item === "object" &&
        typeof item.key === "string" &&
        isBroadcastBodyKey(item.key)
      ) {
        continue;
      }
      out.push(stripBroadcastBodies(item));
    }
    return out;
  }
  if (!value || typeof value !== "object") return value;
  const out = {};
  for (const [k, v] of Object.entries(value)) {
    if (isBroadcastBodyKey(k)) continue;
    out[k] = stripBroadcastBodies(v);
  }
  return out;
}

function readOtlpValue(val) {
  if (val == null || typeof val !== "object") return val;
  if ("stringValue" in val) return val.stringValue;
  if ("intValue" in val) return Number(val.intValue);
  if ("doubleValue" in val) return Number(val.doubleValue);
  if ("boolValue" in val) return Boolean(val.boolValue);
  return undefined;
}

function attrsToMap(attrs) {
  const map = {};
  if (Array.isArray(attrs)) {
    for (const item of attrs) {
      if (!item || typeof item.key !== "string") continue;
      const v = readOtlpValue(item.value);
      if (v !== undefined) map[item.key] = v;
    }
    return map;
  }
  if (attrs && typeof attrs === "object") {
    for (const [k, v] of Object.entries(attrs)) {
      if (v !== undefined) map[k] = readOtlpValue(v);
    }
  }
  return map;
}

function toNullableNumber(val) {
  if (val == null || val === "") return null;
  const n = Number(val);
  return Number.isFinite(n) ? n : null;
}

function toNullableString(val) {
  if (val == null || val === "") return null;
  return String(val);
}

export function extractBroadcastSpans(payload, receivedAt = new Date().toISOString()) {
  const rawSpans = [];
  if (payload && Array.isArray(payload.resourceSpans)) {
    for (const rs of payload.resourceSpans) {
      const resourceAttrs = attrsToMap(rs?.resource?.attributes);
      for (const ss of rs?.scopeSpans || []) {
        for (const span of ss?.spans || []) {
          rawSpans.push({ span, resourceAttrs });
        }
      }
    }
  } else if (payload && Array.isArray(payload.spans)) {
    for (const span of payload.spans) {
      rawSpans.push({ span, resourceAttrs: {} });
    }
  }

  const out = [];
  for (const { span, resourceAttrs } of rawSpans) {
    if (!span || typeof span !== "object") continue;
    const attrs = { ...resourceAttrs, ...attrsToMap(span.attributes) };
    const generationId = toNullableString(
      attrs["gen_ai.response.id"] ?? attrs["openrouter.generation_id"] ?? span.generation_id ?? span.id
    );
    const spanId = toNullableString(span.spanId ?? span.span_id ?? generationId);
    if (!spanId) continue;

    let runId = attrs["trace.metadata.run_id"] ?? attrs["run_id"] ?? attrs["user.id"] ?? attrs["enduser.id"] ?? span.run_id ?? null;
    if (typeof runId === "string" && runId.startsWith("orchestral:")) {
      runId = runId.slice("orchestral:".length);
    }

    let latencyMs = toNullableNumber(attrs["latency_ms"] ?? span.latency_ms);
    if (latencyMs == null && span.startTimeUnixNano != null && span.endTimeUnixNano != null) {
      try {
        const deltaNs = BigInt(span.endTimeUnixNano) - BigInt(span.startTimeUnixNano);
        if (deltaNs >= 0n) latencyMs = Number(deltaNs) / 1e6;
      } catch {
        latencyMs = null;
      }
    }

    out.push({
      span_id: spanId,
      trace_id: toNullableString(span.traceId ?? span.trace_id ?? attrs["trace.id"]),
      generation_id: generationId,
      run_id: toNullableString(runId),
      task_id: toNullableString(
        attrs["trace.metadata.task_id"] ?? attrs["trace.metadata.task"] ?? attrs["task_id"] ?? attrs["task"]
      ),
      role: toNullableString(attrs["trace.metadata.role"] ?? attrs["role"]),
      suite: toNullableString(
        attrs["trace.metadata.suite"] ?? attrs["trace.metadata.group"] ?? attrs["suite"] ?? attrs["group"]
      ),
      model: toNullableString(attrs["gen_ai.response.model"] ?? attrs["gen_ai.request.model"] ?? attrs["model"]),
      provider: toNullableString(attrs["openrouter.provider_name"] ?? attrs["gen_ai.system"] ?? attrs["provider"]),
      input_tokens: toNullableNumber(attrs["gen_ai.usage.input_tokens"] ?? attrs["gen_ai.usage.prompt_tokens"]),
      output_tokens: toNullableNumber(attrs["gen_ai.usage.output_tokens"] ?? attrs["gen_ai.usage.completion_tokens"]),
      cost_usd: toNullableNumber(attrs["gen_ai.usage.total_cost"] ?? attrs["gen_ai.usage.cost"] ?? attrs["openrouter.cost_usd"] ?? attrs["cost_usd"]),
      latency_ms: latencyMs,
      status_code: toNullableNumber(span.status?.code ?? attrs["http.response.status_code"] ?? span.status_code),
      received_at: receivedAt,
    });
  }
  return out;
}

function timingSafeEqual(a, b) {
  const enc = new TextEncoder();
  const ab = enc.encode(String(a || ""));
  const bb = enc.encode(String(b || ""));
  if (ab.length !== bb.length || ab.length === 0) return false;
  let diff = 0;
  for (let i = 0; i < ab.length; i += 1) diff |= ab[i] ^ bb[i];
  return diff === 0;
}

function verifyBroadcastSecret(request, env) {
  const expected = env.OPENROUTER_BROADCAST_SECRET;
  if (!expected) {
    return json({ error: "broadcast ingest secret is not configured" }, 503);
  }
  const auth = request.headers.get("Authorization") || "";
  const bearer = auth.startsWith("Bearer ") ? auth.slice(7).trim() : "";
  const sig = (request.headers.get("X-Webhook-Signature") || "").trim();
  if (timingSafeEqual(bearer, expected) || timingSafeEqual(sig, expected)) {
    return null;
  }
  return json({ error: "invalid broadcast webhook secret" }, 401);
}

export async function handleBroadcastIngest(request, env) {
  if (request.method !== "POST") return json({ error: "POST only" }, 405);
  const authError = verifyBroadcastSecret(request, env);
  if (authError) return authError;
  const tooLarge = () => json({ error: "payload too large" }, 413);
  if (Number(request.headers.get("Content-Length") || 0) > BROADCAST_MAX_BYTES) {
    return tooLarge();
  }
  let raw;
  try {
    const bytes = await request.arrayBuffer();
    if (bytes.byteLength > BROADCAST_MAX_BYTES) return tooLarge();
    raw = JSON.parse(new TextDecoder().decode(bytes));
  } catch {
    return json({ error: "body must be JSON" }, 400);
  }
  const nowIso = new Date().toISOString();
  const datePart = nowIso.slice(0, 10);
  const scrubbed = stripBroadcastBodies(raw);
  const spans = extractBroadcastSpans(scrubbed, nowIso);
  // OpenRouter's "Test Connection" posts an empty payload and needs a 2xx.
  if (spans.length === 0) return json({ ok: true, spans: 0, archived: null });
  const r2Key = `broadcast/${datePart}/${crypto.randomUUID()}.json`;
  try {
    // Archive the allowlisted columns, never the raw envelope: a body field
    // OpenRouter adds or renames later must not reach storage by default.
    await env.BUCKET.put(r2Key, new TextEncoder().encode(JSON.stringify({ spans })));
    await upsert(env, "openrouter_broadcast_spans", BROADCAST_SPAN_COLUMNS, spans);
    return json({ ok: true, spans: spans.length, archived: r2Key });
  } catch (e) {
    return json({ error: e.message }, e.status || 500);
  }
}

async function handleIngest(request, env, url) {
  if (url.pathname === "/ingest/openrouter-broadcast") {
    return handleBroadcastIngest(request, env);
  }
  if (request.method !== "POST") return json({ error: "POST only" }, 405);
  // Access (non_identity policy) validates the service token at the edge;
  // this verifies the assertion it issued and pins it to obs-ingest —
  // human logins allowed for viewing carry different common_names and
  // must not reach the write path.
  const claims = await verifyAccessJwt(
    request.headers.get("CF-Access-Jwt-Assertion"));
  if (!claims || claims.common_name !== env.INGEST_IDENTITY) {
    return json({ error: "ingest requires the Access service token" }, 401);
  }
  let body;
  try {
    body = await request.json();
  } catch {
    return json({ error: "body must be JSON" }, 400);
  }
  if (containsForbiddenKey(body)) {
    return json({ error: "payload contains a forbidden key (call bodies never sync)" }, 400);
  }

  const d1 = body.d1 || {};
  try {
    if (url.pathname === "/ingest/run") {
      const runId = body.run_id;
      if (!RUN_ID_RE.test(runId || "")) {
        return json({ error: "bad run_id" }, 400);
      }
      const esc = runId.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      // payload keys carry the snapshot encoding of the id (dot -> %2E)
      const escKey = runId.replace(/\./g, "%2E");
      const written = await writeObjects(
        env, body.payloads, new RegExp(`^api/run/${escKey}(\\.json|/)`), "payload");
      const filesWritten = await writeObjects(
        env, body.files, new RegExp(`^runs/${esc}/`), "file");
      if (body.manifest_hash != null) {
        if (typeof body.manifest_hash !== "string" ||
            !/^[0-9a-f]{64}$/.test(body.manifest_hash)) {
          return json({ error: "manifest_hash must be a sha256 hex digest" }, 400);
        }
        await env.BUCKET.put(`runs/${runId}/.manifest-hash`, body.manifest_hash);
      }
      await upsert(env, "runs", RUN_COLUMNS, d1.runs);
      await upsert(env, "calls", CALL_COLUMNS, d1.calls);
      return json({ ok: true, run_id: runId, written: written.length + filesWritten.length });
    }
    if (url.pathname === "/ingest/state") {
      const written = await writeObjects(env, body.payloads, /^api\//, "payload");
      await upsert(env, "runs", RUN_COLUMNS, d1.runs);
      await upsert(env, "calls", CALL_COLUMNS, d1.calls);
      await upsert(env, "annotations", ANNOTATION_COLUMNS, d1.annotations);
      return json({ ok: true, written: written.length });
    }
  } catch (e) {
    return json({ error: e.message }, e.status || 500);
  }
  return json({ error: `not found: ${url.pathname}` }, 404);
}

// --- entry ------------------------------------------------------------------

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.hostname !== HOST) {
      // workers_dev is off in wrangler.toml; this is the in-code belt — a
      // stray route must never serve the observatory outside Access.
      return new Response(`orchestral observatory lives at https://${HOST}\n`, { status: 421 });
    }
    if (url.pathname.startsWith("/ingest/")) {
      return handleIngest(request, env, url);
    }
    if (request.method !== "GET" && request.method !== "HEAD") {
      return readOnly();
    }
    if (url.pathname.startsWith("/api/")) {
      return handleApi(env, url);
    }
    // static SPA — same mapping the local server uses
    if (url.pathname === "/") {
      return env.ASSETS.fetch(new Request(new URL("/app.html", url), request));
    }
    if (url.pathname === "/favicon.ico") {
      return env.ASSETS.fetch(new Request(new URL("/favicon.svg", url), request));
    }
    if (url.pathname.startsWith("/static/")) {
      const asset = new URL(url.pathname.slice("/static".length), url);
      return env.ASSETS.fetch(new Request(asset, request));
    }
    if (
      ["/runs", "/leaderboard", "/compare", "/new", "/experiment", "/cards", "/card", "/models", "/pricing", "/about"].includes(
        url.pathname
      )
    ) {
      return Response.redirect(`${url.origin}/#${url.pathname}`, 302);
    }
    if (url.pathname.startsWith("/run/")) {
      return Response.redirect(`${url.origin}/#${url.pathname}`, 302);
    }
    return json({ error: `not found: ${url.pathname}` }, 404);
  },
};
