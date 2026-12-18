import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import test from "node:test";

const root = new URL("../../", import.meta.url);
const read = (path) => readFileSync(new URL(path, root), "utf8");

const cases = [
  {
    name: "Yangjibao",
    pluginPath: "proxy/loon/plugin/yangjibao.plugin",
    removedScript: "proxy/loon/script/yangjibao-vip.js",
    hostname: "app-api.yangjibao.com",
    pattern: String.raw`^https?:\/\/app-api\.yangjibao\.com\/users\/v1\/account`,
    filter: String.raw`if type == "object" and (.data | type) == "object" then .data |= (.vip_label = true | .is_pay = true | .vip_expiry_date = "2099-12-31" | .subscribe_status = 1) else . end`,
    allowedUrls: [
      "https://app-api.yangjibao.com/users/v1/account",
      "https://app-api.yangjibao.com/users/v1/account?platform=ios",
    ],
    ignoredUrls: [
      "https://app-api.yangjibao.com/users/v1/profile",
      "https://example.com/users/v1/account",
    ],
    fixtures: [
      {
        name: "updates the VIP account fields",
        payload: {
          code: 0,
          data: {
            vip_label: false,
            is_pay: false,
            vip_expiry_date: null,
            subscribe_status: 0,
            untouched: "keep",
          },
        },
        expected: {
          code: 0,
          data: {
            vip_label: true,
            is_pay: true,
            vip_expiry_date: "2099-12-31",
            subscribe_status: 1,
            untouched: "keep",
          },
        },
      },
      {
        name: "adds missing VIP fields when data is an object",
        payload: { data: {}, other: 1 },
        expected: {
          data: {
            vip_label: true,
            is_pay: true,
            vip_expiry_date: "2099-12-31",
            subscribe_status: 1,
          },
          other: 1,
        },
      },
      {
        name: "leaves a missing data field unchanged",
        payload: { other: 1 },
        expected: { other: 1 },
      },
      {
        name: "leaves non-object data unchanged",
        payload: { data: null, other: 1 },
        expected: { data: null, other: 1 },
      },
    ],
  },
  {
    name: "TFT",
    pluginPath: "proxy/loon/plugin/ydglzs-adblock.plugin",
    removedScript: "proxy/loon/script/tftplay-vip.js",
    hostname: "jcc.tftplay.com, tft.miplus.cloud",
    pattern: String.raw`^https?:\/\/(?:jcc\.tftplay\.com|tft\.miplus\.cloud)\/config\/info(?:\/|\?|$)`,
    filter: String.raw`if type == "object" and (.data | type) == "object" then .data |= (.payStatus = true | .adTypeShow = "" | .adShowTime = "0" | (if (.userResult | type) == "object" and (.userResult.user | type) == "object" then .userResult.user.vip = true else . end)) else . end`,
    allowedUrls: [
      "https://jcc.tftplay.com/config/info",
      "https://jcc.tftplay.com/config/info/",
      "https://jcc.tftplay.com/config/info?platform=ios",
      "https://tft.miplus.cloud/config/info/s5",
    ],
    ignoredUrls: [
      "https://jcc.tftplay.com/config/information",
      "https://static.tftplay.com/config/info/s5",
      "https://example.com/config/info",
    ],
    fixtures: [
      {
        name: "updates VIP and ad configuration",
        payload: {
          data: {
            userResult: { user: { vip: false, nickname: "player" } },
            payStatus: false,
            adTypeShow: "banner",
            adShowTime: "5",
          },
        },
        expected: {
          data: {
            userResult: { user: { vip: true, nickname: "player" } },
            payStatus: true,
            adTypeShow: "",
            adShowTime: "0",
          },
        },
      },
      {
        name: "updates ad configuration without creating missing user objects",
        payload: { data: { payStatus: false }, other: 1 },
        expected: {
          data: { payStatus: true, adTypeShow: "", adShowTime: "0" },
          other: 1,
        },
      },
      {
        name: "keeps a null userResult unchanged",
        payload: { data: { userResult: null, payStatus: false } },
        expected: {
          data: {
            userResult: null,
            payStatus: true,
            adTypeShow: "",
            adShowTime: "0",
          },
        },
      },
      {
        name: "leaves a missing data field unchanged",
        payload: { other: 1 },
        expected: { other: 1 },
      },
      {
        name: "leaves non-object data unchanged",
        payload: { data: [], other: 1 },
        expected: { data: [], other: 1 },
      },
    ],
  },
];

function rewriteRule(source) {
  const heading = "[Rewrite]\n";
  const start = source.indexOf(heading);
  assert.notEqual(start, -1, "plugin must define [Rewrite]");
  const rest = source.slice(start + heading.length);
  const next = rest.indexOf("\n[");
  const section = next === -1 ? rest : rest.slice(0, next);
  const rules = section
    .split("\n")
    .map((line) => line.trim())
    .filter((line) => line && !line.startsWith("#"));
  assert.equal(rules.length, 1, "expected one rewrite rule");
  return rules[0];
}

function parsePattern(rule) {
  const before = "${url} ~= /";
  const start = rule.indexOf(before);
  const end = rule.indexOf("/ then ", start + before.length);
  assert.ok(start >= 0 && end > start, "expected a URL regex condition");
  return new RegExp(rule.slice(start + before.length, end));
}

function parseFilter(rule) {
  const before = "then response.json.jq(";
  const start = rule.indexOf(before);
  assert.ok(start >= 0 && rule.endsWith(")"), "expected a jq rewrite action");
  return JSON.parse(rule.slice(start + before.length, -1));
}

function runJq(filter, payload) {
  const output = execFileSync("jq", ["-c", filter], {
    input: JSON.stringify(payload),
    encoding: "utf8",
  });
  return JSON.parse(output);
}

for (const item of cases) {
  test(`${item.name} plugin uses only native Loon rewrite`, () => {
    const source = read(item.pluginPath);
    const expectedRule =
      "response if ${url} ~= /" +
      item.pattern +
      "/ then response.json.jq(" +
      JSON.stringify(item.filter) +
      ")";
    assert.equal(rewriteRule(source), expectedRule);
    assert.doesNotMatch(source, /^\[Script\]$/m);
    assert.doesNotMatch(source, /script-path\s*=/);
    assert.ok(source.includes(`[MITM]\nhostname = ${item.hostname}\n`));
    assert.equal(existsSync(new URL(item.removedScript, root)), false);
  });

  test(`${item.name} plugin matches only its target endpoint`, () => {
    const pattern = parsePattern(rewriteRule(read(item.pluginPath)));
    for (const url of item.allowedUrls) {
      assert.equal(pattern.test(url), true, url);
    }
    for (const url of item.ignoredUrls) {
      assert.equal(pattern.test(url), false, url);
    }
  });

  for (const fixture of item.fixtures) {
    test(`${item.name} rewrite ${fixture.name}`, () => {
      const filter = parseFilter(rewriteRule(read(item.pluginPath)));
      assert.equal(filter, item.filter);
      assert.deepEqual(runJq(filter, fixture.payload), fixture.expected);
    });
  }
}
