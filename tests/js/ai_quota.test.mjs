import assert from "node:assert/strict";
import test from "node:test";
import * as api from "../../scriptable/src/quota.mjs";

test("CPA address accepts explicit HTTP and HTTPS endpoints", () => {
  assert.equal(
    api.normalizeCpaBaseUrl("https://cpa.example:50442/"),
    "https://cpa.example:50442"
  );
  assert.equal(api.normalizeCpaBaseUrl("http://127.0.0.1:8080"), "http://127.0.0.1:8080");
  assert.equal(api.normalizeCpaBaseUrl("http://192.168.1.20:50442"), "http://192.168.1.20:50442");
  assert.equal(api.normalizeCpaBaseUrl("http://cpa.internal"), "http://cpa.internal");
  assert.throws(() => api.normalizeCpaBaseUrl("https://user@cpa.example"), /纯主机地址/);
  assert.throws(() => api.normalizeCpaBaseUrl("https://cpa.example/path"), /纯主机地址/);
  assert.throws(() => api.normalizeCpaBaseUrl("https://cpa.example?query=1"), /纯主机地址/);
  assert.throws(() => api.normalizeCpaBaseUrl("https://cpa.example:65536"), /端口无效/);
});

test("auth index zero is valid", () => {
  assert.equal(api.authIndexOf({ auth_index: 0 }), 0);
  assert.equal(api.authIndexOf({ authIndex: "abc" }), "abc");
  assert.equal(api.authIndexOf({}), null);
});

test("usage windows accept numeric strings", () => {
  const window = api.normalizeUsageWindow({
    used_percent: "25.5",
    limit_window_seconds: "604800",
    reset_at: "2030-01-01T00:00:00Z",
  });
  assert.equal(window.usedPct, 25.5);
  assert.equal(window.remainingPct, 74.5);
  assert.equal(window.label, "本周");
});

test("ChatGPT parser chooses the longest active window", () => {
  const parsed = api.parseChatGPTUsage({
    plan_type: "plus",
    rate_limit: {
      primary_window: { used_percent: 10, limit_window_seconds: 18000 },
      secondary_window: { used_percent: 30, limit_window_seconds: 604800 },
    },
  });
  assert.equal(parsed.remainingPct, 70);
  assert.equal(parsed.windowLabel, "本周");
  assert.match(parsed.extra, /5小时剩 90%/);
});

test("Google parser rejects responses without quota buckets", () => {
  assert.throws(
    () => api.parseAntigravity({ groups: [] }),
    /无法解析 Google 额度/
  );
});

test("CPA matcher keeps every enabled account of a provider", () => {
  const files = [
    { provider: "antigravity", name: "a.json", auth_index: 1, disabled: true },
    { provider: "antigravity", name: "b.json", auth_index: 2 },
    { provider: "gemini", name: "c.json", authIndex: 3 },
    { provider: "antigravity", name: "dup.json", auth_index: 2 },
    { provider: "codex", name: "one.json", auth_index: 4 },
    { provider: "openai", name: "two.json", auth_index: 5 },
    { provider: "xai", name: "grok.json", auth_index: 9 },
  ];
  const gemini = api.findCpaFiles(files, [/antigravity/, /gemini/]);
  assert.equal(gemini.length, 2);
  assert.equal(api.authIndexOf(gemini[0]), 2);
  assert.equal(api.authIndexOf(gemini[1]), 3);
  const codex = api.findCpaFiles(files, [/openai/, /chatgpt/, /codex/]);
  assert.equal(codex.length, 2);
  assert.equal(api.authIndexOf(codex[0]), 4);
  assert.equal(api.authIndexOf(codex[1]), 5);
});

test("remaining percent averages across accounts without counting them", () => {
  const two = api.averageServices([
    { ok: true, remainingPct: 80, resetHint: "3天后", extra: "5小时剩 90%" },
    { ok: true, remainingPct: 20, resetHint: "1天后", extra: "5小时剩 10%" },
  ]);
  assert.equal(two.remainingPct, 50);
  assert.equal(two.usedPct, 50);
  assert.equal(two.extra, "5小时剩 10%");
  assert.equal(two.resetHint, "1天后");

  const three = api.averageServices([
    { ok: true, remainingPct: 90, extra: "" },
    { ok: true, remainingPct: 60, extra: "" },
    { ok: true, remainingPct: 30, extra: "" },
  ]);
  assert.equal(three.remainingPct, 60);
  assert.equal(three.extra, "");

  const partial = api.averageServices([{ ok: true, remainingPct: 40, extra: "" }, null, { ok: false }]);
  assert.equal(partial.remainingPct, 40);
  assert.equal(partial.extra, "");

  const single = api.averageServices([{ ok: true, remainingPct: 77, resetHint: "2天后", extra: "" }]);
  assert.equal(single.remainingPct, 77);
  assert.equal(single.extra, "");
});

test("reset hint chooses the earliest/fastest refreshing account", () => {
  const now = Date.now();
  const res = api.averageServices([
    { ok: true, remainingPct: 15, resetAt: now + 500000000, resetHint: "5天后", extra: "5小时剩 0%" },
    { ok: true, remainingPct: 85, resetAt: now + 3600000, resetHint: "1小时后", extra: "" },
    { ok: true, remainingPct: 50, resetAt: now + 86400000, resetHint: "1天后", extra: "" },
  ]);
  assert.equal(res.remainingPct, 50);
  assert.equal(res.usedPct, 50);
  assert.equal(res.resetHint, "1小时后");
  assert.equal(res.resetAt, now + 3600000);
});

test("ChatGPT parser extracts 5-hour window information", () => {
  const parsed = api.parseChatGPTUsage({
    plan_type: "plus",
    rate_limit: {
      primary_window: { used_percent: 20, limit_window_seconds: 18000, reset_at: "2030-01-01T05:00:00Z" },
      secondary_window: { used_percent: 40, limit_window_seconds: 604800, reset_at: "2030-01-07T00:00:00Z" },
    },
  });
  assert.equal(parsed.remainingPct, 60);
  assert.equal(parsed.remaining5hPct, 80);
  assert.ok(parsed.reset5hHint);
});

test("Google parser extracts 5-hour bucket information", () => {
  const parsed = api.parseAntigravity({
    groups: [
      {
        displayName: "Gemini Models",
        buckets: [
          { bucketId: "gemini-weekly", displayName: "Weekly Limit Remaining", remainingFraction: 0.9, resetTime: "2030-01-07T00:00:00Z" },
          { bucketId: "gemini-5h", displayName: "Five Hour Limit Remaining", remainingFraction: 0.85, resetTime: "2030-01-01T04:00:00Z" }
        ]
      }
    ]
  });
  assert.equal(parsed.remainingPct, 90);
  assert.equal(parsed.remaining5hPct, 85);
  assert.ok(parsed.reset5hHint);
});

test("averageServices computes 5-hour averages and earliest 5h cooldown", () => {
  const now = Date.now();
  const res = api.averageServices([
    { ok: true, remainingPct: 80, resetAt: now + 500000, resetHint: "5天后", remaining5hPct: 70, reset5hAt: now + 7200000, reset5hHint: "2小时后" },
    { ok: true, remainingPct: 60, resetAt: now + 300000, resetHint: "3天后", remaining5hPct: 90, reset5hAt: now + 3600000, reset5hHint: "1小时后" },
  ]);
  assert.equal(res.remainingPct, 70);
  assert.equal(res.remaining5hPct, 80);
  assert.equal(res.reset5hHint, "1小时后");
});

test("a short window without a reset date is not reported as full", () => {
  const quota = (remaining5hPct, reset5hHint = null) => ({
    ok: true, remainingPct: 60, remaining5hPct, reset5hHint,
  });
  const partial = api.averageServices([quota(60), quota(100, "满")]);
  assert.equal(partial.remaining5hPct, 80);
  assert.equal(partial.reset5hHint, null);
  assert.equal(api.averageServices([quota(100, "满")]).reset5hHint, "满");
});

test("Google parser uses the Gemini group and ignores a full Claude/GPT group", () => {
  const parsed = api.parseAntigravity({
    groups: [
      {
        displayName: "Gemini Models",
        buckets: [
          { bucketId: "gemini-weekly", window: "weekly", displayName: "Weekly Limit Remaining", remainingFraction: 0.198, resetTime: "2030-01-07T00:00:00Z" },
          { bucketId: "gemini-5h", window: "5h", displayName: "Five Hour Limit Remaining", remainingFraction: 0.98, resetTime: "2030-01-01T04:00:00Z" }
        ]
      },
      {
        displayName: "Claude and GPT models",
        buckets: [
          { bucketId: "3p-weekly", window: "weekly", displayName: "Weekly Limit Remaining", remainingFraction: 1, resetTime: "2030-01-07T00:00:00Z" },
          { bucketId: "3p-5h", window: "5h", displayName: "Five Hour Limit Remaining", remainingFraction: 1, resetTime: "2030-01-01T04:00:00Z" }
        ]
      }
    ]
  });
  assert.equal(parsed.remainingPct, 19.8);
  assert.equal(parsed.remaining5hPct, 98);
});

test("Google parser rejects a Claude-only summary instead of showing 100%", () => {
  assert.throws(
    () => api.parseAntigravity({
      groups: [
        {
          displayName: "Claude and GPT models",
          buckets: [
            { bucketId: "3p-weekly", window: "weekly", displayName: "Weekly Limit Remaining", remainingFraction: 1 },
            { bucketId: "3p-5h", window: "5h", displayName: "Five Hour Limit Remaining", remainingFraction: 1 }
          ]
        }
      ]
    }),
    /没有 Gemini 额度/
  );
});

test("missing supported credentials never adds a Grok warning", async () => {
  const client = api.createQuotaClient(async () => ({ files: [] }), (error) => error.message);
  const data = await client.fetchAll({ cpaBaseUrl: "https://cpa.example", cpaApiKey: "fixture-key" });
  assert.equal(data.errors.length, 2);
  assert.ok(data.errors.every((error) => /^(ChatGPT|Gemini):/.test(error)));
  assert.equal("grok" in data, false);
});
