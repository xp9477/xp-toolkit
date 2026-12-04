export const CACHE_TTL_MS = 10 * 60 * 1000;
export const UA =
  "Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.5 Mobile/15E148 Safari/604.1";

const URLS = {
  chatgpt: "com.openai.chat://",
  gemini: "googlegemini://",
};

// Cloud Code hides the Gemini quota group from clients older than 2.23.
// The old CLI UA only returned the Claude/GPT group, which is often still 100%.
const ANTIGRAVITY_UA = "antigravity/hub/2.23.0 darwin/arm64";

export function normalizeCpaBaseUrl(value) {
  const clean = String(value || "").trim().replace(/\/+$/, "");
  if (!clean) return "";

  const match = clean.match(
    /^(https?):\/\/(\[[0-9a-f:]+\]|[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?)(?::(\d{1,5}))?$/i
  );
  if (!match) throw new Error("CPA 地址必须是纯主机地址，例如 https://host:port");
  const port = match[3] ? Number(match[3]) : null;
  if (port != null && (port < 1 || port > 65535)) throw new Error("CPA 端口无效");
  return clean;
}

// ---------- Helpers ----------
function clampPct(n) {
  if (n == null || Number.isNaN(Number(n))) return null;
  return Math.max(0, Math.min(100, Number(n)));
}

function pctLabel(v) {
  if (v == null || Number.isNaN(Number(v))) return "—";
  return `${Math.round(v)}`;
}

function formatResetMs(ms) {
  if (ms <= 0) return "即将恢复";
  const days = Math.floor(ms / 86400000);
  const hours = Math.floor((ms % 86400000) / 3600000);
  const mins = Math.floor((ms % 3600000) / 60000);
  if (days > 0) return hours > 0 ? `${days}天${hours}小时后` : `${days}天后`;
  if (hours > 0) return mins > 0 ? `${hours}小时${mins}分后` : `${hours}小时后`;
  return `${Math.max(1, mins)}分钟后`;
}

function parseResetTimeMs(isoOrMs, description) {
  if (isoOrMs != null) {
    let end;
    if (typeof isoOrMs === "number") end = new Date(isoOrMs < 1e12 ? isoOrMs * 1000 : isoOrMs);
    else end = new Date(isoOrMs);
    const ms = end.getTime();
    if (!Number.isNaN(ms)) return ms;
  }
  if (description) {
    const src = String(description);
    const d = src.match(/(\d+)\s*days?/i);
    const h = src.match(/(\d+)\s*hours?/i);
    const m = src.match(/(\d+)\s*min/i);
    if (d || h || m) {
      const days = d ? Number(d[1]) : 0;
      const hours = h ? Number(h[1]) : 0;
      const mins = m ? Number(m[1]) : 0;
      return Date.now() + ((days * 24 + hours) * 60 + mins) * 60000;
    }
  }
  return null;
}

function parseResetHint(isoOrMs, description) {
  const ms = parseResetTimeMs(isoOrMs, description);
  if (ms != null) {
    return formatResetMs(ms - Date.now());
  }
  return null;
}

function emptyService(id, name, url, note) {
  return {
    id,
    name,
    plan: "",
    remainingPct: null,
    usedPct: null,
    windowLabel: note || "未配置",
    resetHint: "",
    resetAt: null,
    remaining5hPct: null,
    reset5hHint: null,
    reset5hAt: null,
    extra: "",
    url,
    ok: false,
  };
}

export function findCpaFiles(files, testers) {
  const seen = new Set();
  const matched = [];
  for (const f of files || []) {
    if (f.disabled) continue;
    const blob = `${f.provider || ""} ${f.type || ""} ${f.name || ""}`.toLowerCase();
    if (!testers.some((t) => t.test(blob))) continue;
    const index = authIndexOf(f);
    const key = index == null ? `name:${f.name || ""}` : `idx:${index}`;
    if (seen.has(key)) continue;
    seen.add(key);
    matched.push(f);
  }
  return matched;
}

export function authIndexOf(file) {
  const value = file?.auth_index ?? file?.authIndex;
  return value == null || value === "" ? null : value;
}

// ---------- Parsers ----------
function prettyChatPlan(plan) {
  const raw = String(plan || "");
  const p = raw.toLowerCase();
  if (!p) return "Plus";
  if (p === "plus") return "Plus";
  if (p === "pro") return "Pro";
  if (p === "free") return "Free";
  if (p === "team") return "Team";
  return raw.charAt(0).toUpperCase() + raw.slice(1);
}

function windowLabelFromSeconds(seconds) {
  if (!Number.isFinite(seconds)) return "额度";
  if (seconds >= 6 * 24 * 3600) return "本周";
  if (seconds >= 20 * 3600) return `${Math.round(seconds / 86400)}天`;
  const hours = Math.max(1, Math.round(seconds / 3600));
  return `${hours}小时`;
}

function isLatentWindow(win) {
  const used = Number(win?.used_percent);
  const resetAfter = Number(win?.reset_after_seconds);
  const limit = Number(win?.limit_window_seconds);
  return used === 0 && Number.isFinite(resetAfter) && Number.isFinite(limit) && resetAfter >= limit;
}

export function normalizeUsageWindow(win) {
  const usedPercent = Number(win?.used_percent);
  if (!Number.isFinite(usedPercent)) return null;
  const seconds = Number(win.limit_window_seconds);
  return {
    usedPct: clampPct(usedPercent),
    remainingPct: clampPct(100 - usedPercent),
    seconds: Number.isFinite(seconds) ? seconds : null,
    resetHint: parseResetHint(win.reset_at),
    resetAt: parseResetTimeMs(win.reset_at),
    label: windowLabelFromSeconds(seconds),
    latent: isLatentWindow(win),
  };
}

export function parseChatGPTUsage(usage) {
  const rl = usage?.rate_limit || {};
  const windows = [rl.primary_window, rl.secondary_window]
    .map(normalizeUsageWindow)
    .filter((w) => w !== null);

  if (!windows.length && usage?.spend_control?.individual_limit) {
    const lim = usage.spend_control.individual_limit;
    const usedPct = clampPct(Number(lim.used_percent));
    const remainingPct =
      lim.remaining_percent != null
        ? clampPct(Number(lim.remaining_percent))
        : usedPct == null
          ? null
          : clampPct(100 - usedPct);
    return {
      id: "chatgpt",
      name: "ChatGPT",
      plan: prettyChatPlan(usage?.plan_type),
      remainingPct,
      usedPct,
      windowLabel: "额度",
      resetHint: parseResetHint(lim.reset_at),
      resetAt: parseResetTimeMs(lim.reset_at),
      remaining5hPct: null,
      reset5hHint: null,
      reset5hAt: null,
      extra: "",
      url: URLS.chatgpt,
      ok: remainingPct != null,
    };
  }

  if (!windows.length) throw new Error("无法解析 ChatGPT 额度");

  const weekly =
    windows.find((w) => w.seconds != null && w.seconds >= 6 * 24 * 3600) ||
    windows.slice().sort((a, b) => (b.seconds || 0) - (a.seconds || 0))[0];
  const win5h = windows.find((w) => w !== weekly && w.seconds != null && w.seconds <= 24 * 3600);

  let remaining5hPct = null;
  let reset5hHint = null;
  let reset5hAt = null;

  if (win5h) {
    remaining5hPct = win5h.remainingPct;
    if (win5h.usedPct === 0) {
      reset5hHint = "满";
      reset5hAt = null;
    } else {
      reset5hHint = win5h.resetHint;
      reset5hAt = win5h.resetAt;
    }
  }

  return {
    id: "chatgpt",
    name: "ChatGPT",
    plan: prettyChatPlan(usage?.plan_type),
    remainingPct: weekly.remainingPct,
    usedPct: weekly.usedPct,
    windowLabel: weekly.label,
    resetHint: weekly.resetHint,
    resetAt: weekly.resetAt,
    remaining5hPct,
    reset5hHint,
    reset5hAt,
    extra: win5h ? `${win5h.label}剩 ${Math.round(win5h.remainingPct || 0)}%` : "",
    url: URLS.chatgpt,
    ok: weekly.remainingPct != null,
  };
}

function bucketText(bucket) {
  return `${bucket.window || ""} ${bucket.bucketId || ""} ${bucket.id || ""} ${bucket.label || ""}`.toLowerCase();
}

export function parseAntigravity(body) {
  const groups = Array.isArray(body?.groups) ? body.groups : [];
  const buckets = [];
  for (const g of groups) {
    const groupName = g.displayName || g.display_name || "";
    for (const b of g.buckets || []) {
      const remaining = Number(b.remainingFraction ?? b.remaining_fraction);
      if (Number.isNaN(remaining)) continue;
      const remainingPct = clampPct(remaining <= 1 ? remaining * 100 : remaining);
      const bucketId = b.bucketId || b.bucket_id || "";
      buckets.push({
        id: `${bucketId} ${groupName} ${b.displayName || b.display_name || ""}`,
        remainingPct,
        usedPct: clampPct(100 - (remainingPct || 0)),
        resetHint: parseResetHint(b.resetTime || b.reset_time, b.description),
        resetAt: parseResetTimeMs(b.resetTime || b.reset_time, b.description),
        label: b.displayName || b.display_name || groupName || "额度",
        bucketId,
        window: String(b.window || "").toLowerCase(),
      });
    }
  }
  if (!buckets.length) throw new Error("无法解析 Google 额度");
  // A too-old client only receives the Claude/GPT group, which stays at 100%
  // while Gemini itself is partly used. Never substitute that group.
  const pool = buckets.filter((b) => /gemini/.test(bucketText(b)));
  if (!pool.length) throw new Error("响应里没有 Gemini 额度");
  const weekly =
    pool.find((b) => /week|weekly|7d|周/.test(bucketText(b))) ||
    pool[0];
  const bucket5h = pool.find(
    (b) => b !== weekly && (/5h|five[-_ ]?hour|hour|小时/.test(bucketText(b)) || b.bucketId === "gemini-5h")
  );

  let remaining5hPct = null;
  let reset5hHint = null;
  let reset5hAt = null;

  if (bucket5h) {
    remaining5hPct = bucket5h.remainingPct;
    if (bucket5h.remainingPct != null && bucket5h.remainingPct >= 99.9) {
      reset5hHint = "满";
      reset5hAt = null;
    } else {
      reset5hHint = bucket5h.resetHint;
      reset5hAt = bucket5h.resetAt;
    }
  }

  return {
    id: "gemini",
    name: "Gemini",
    plan: "",
    remainingPct: weekly.remainingPct,
    usedPct: weekly.usedPct,
    windowLabel: "本周",
    resetHint: weekly.resetHint,
    resetAt: weekly.resetAt,
    remaining5hPct,
    reset5hHint,
    reset5hAt,
    extra: bucket5h ? `5小时剩 ${Math.round(bucket5h.remainingPct || 0)}%` : "",
    url: URLS.gemini,
    ok: weekly.remainingPct != null,
  };
}

// ---------- Fetchers ----------
export function averageServices(services) {
  const ok = (services || []).filter(
    (s) => s != null && s.ok && s.remainingPct != null
  );
  if (!ok.length) throw new Error("无法解析额度");
  const remainingPct = clampPct(
    ok.reduce((sum, s) => sum + Number(s.remainingPct), 0) / ok.length
  );
  const bottleneck = ok.slice().sort((a, b) => (a.remainingPct || 0) - (b.remainingPct || 0))[0];
  const withReset = ok.filter((s) => s.resetAt != null && Number.isFinite(s.resetAt));
  const earliestReset = withReset.length
    ? withReset.slice().sort((a, b) => (a.resetAt || 0) - (b.resetAt || 0))[0]
    : bottleneck;

  const with5h = ok.filter((s) => s.remaining5hPct != null && Number.isFinite(s.remaining5hPct));
  let remaining5hPct = null;
  let reset5hHint = null;
  let reset5hAt = null;

  if (with5h.length > 0) {
    remaining5hPct = clampPct(
      with5h.reduce((sum, s) => sum + Number(s.remaining5hPct), 0) / with5h.length
    );
    const activeCooldowns = with5h.filter(
      (s) => s.reset5hAt != null && Number.isFinite(s.reset5hAt) && s.reset5hHint !== "满"
    );
    if (activeCooldowns.length > 0) {
      const earliest5h = activeCooldowns.slice().sort((a, b) => (a.reset5hAt || 0) - (b.reset5hAt || 0))[0];
      reset5hHint = earliest5h.reset5hHint;
      reset5hAt = earliest5h.reset5hAt;
    } else if (with5h.every((s) => s.reset5hHint === "满")) {
      reset5hHint = "满";
    }
  }

  return Object.assign({}, bottleneck, {
    remainingPct,
    usedPct: remainingPct == null ? null : clampPct(100 - remainingPct),
    resetHint: earliestReset.resetHint || bottleneck.resetHint || "",
    resetAt: earliestReset.resetAt ?? bottleneck.resetAt ?? null,
    remaining5hPct,
    reset5hHint,
    reset5hAt,
    extra: bottleneck.extra || "",
    ok: remainingPct != null,
  });
}

async function fetchAveragedAccounts(
  files,
  testers,
  fetchOne,
  missingError
) {
  const accounts = findCpaFiles(files, testers);
  if (!accounts.length) throw new Error(missingError);
  const errors = [];
  const settled = await Promise.all(
    accounts.map(async (file) => {
      try {
        const res = await fetchOne(file);
        return { ok: true, res, file };
      } catch (e) {
        errors.push(`${file.name || "account"}: ${e.message || e}`);
        return { ok: false, error: e, file };
      }
    })
  );
  const successful = settled.filter(
    (s) =>
      Boolean(s && s.ok && s.res && s.res.ok && s.res.remainingPct != null)
  );
  if (!successful.length) {
    throw new Error(errors[0] || missingError);
  }
  const result = averageServices(successful.map((s) => s.res));
  result.accountCount = successful.length;
  result.totalAccounts = accounts.length;
  result.accountDetails = successful.map((s) => ({
    name: s.file.name || s.file.account || s.file.email || "account",
    remainingPct: s.res.remainingPct,
    resetHint: s.res.resetHint,
    resetAt: s.res.resetAt,
    remaining5hPct: s.res.remaining5hPct,
    reset5hHint: s.res.reset5hHint,
    reset5hAt: s.res.reset5hAt,
    extra: s.res.extra,
  }));
  if (errors.length > 0 && errors.length < accounts.length) {
    result.warnings = errors;
  }
  return result;
}

// The host supplies the request transport and user-facing error formatting.
export function createQuotaClient(loadJSON, friendlyHttpError) {
  async function cpaGet(baseUrl, apiKey, path) {
    const trustedBaseUrl = normalizeCpaBaseUrl(baseUrl);
    return loadJSON(`${trustedBaseUrl}/v0/management${path}`, {
      headers: { Authorization: `Bearer ${apiKey}` },
    });
  }

  async function cpaApiCall(baseUrl, apiKey, body) {
    const trustedBaseUrl = normalizeCpaBaseUrl(baseUrl);
    const normalizedBody = Object.assign({}, body);
    const rawIdx = normalizedBody.authIndex ?? normalizedBody.auth_index;
    if (rawIdx != null) {
      const strIdx = String(rawIdx);
      normalizedBody.auth_index = strIdx;
      normalizedBody.authIndex = strIdx;
    }
    return loadJSON(`${trustedBaseUrl}/v0/management/api-call`, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${apiKey}`,
        "Content-Type": "application/json",
      },
      body: normalizedBody,
    });
  }

  function parseApiBody(resp) {
    if (!resp) throw new Error("empty api-call");
    const code = Number(resp.status_code ?? resp.statusCode ?? 0);
    let body = resp.body;
    if (typeof body === "string") {
      try {
        body = JSON.parse(body);
      } catch (_) {}
    }
    if (code && code >= 400) {
      const msg = (body && (body.error || body.message || body.msg)) || `HTTP ${code}`;
      const err = new Error(String(msg));
      err.statusCode = code;
      throw err;
    }
    return body;
  }

  async function listCpaFiles(cfg) {
    if (!cfg.cpaBaseUrl || !cfg.cpaApiKey) return [];
    const resp = await cpaGet(cfg.cpaBaseUrl, cfg.cpaApiKey, "/auth-files");
    return Array.isArray(resp?.files) ? resp.files : [];
  }

  async function fetchChatGPTAccount(cfg, openai) {
    const authIndex = authIndexOf(openai);
    if (authIndex == null) throw new Error("CPA 未找到 ChatGPT 认证");
    const accountId =
      openai.account_id ||
      openai.accountId ||
      openai.chatgpt_account_id ||
      openai.chatgptAccountId ||
      openai.id_token?.chatgpt_account_id ||
      openai.idToken?.chatgptAccountId ||
      "";
    const header = {
      Authorization: "Bearer $TOKEN$",
      Accept: "application/json",
    };
    if (accountId) header["ChatGPT-Account-Id"] = String(accountId);
    const resp = await cpaApiCall(cfg.cpaBaseUrl, cfg.cpaApiKey, {
      authIndex,
      method: "GET",
      url: "https://chatgpt.com/backend-api/wham/usage",
      header,
    });
    return parseChatGPTUsage(parseApiBody(resp));
  }

  async function fetchChatGPT(cfg, files) {
    if (!cfg.cpaApiKey || !cfg.cpaBaseUrl) {
      return emptyService("chatgpt", "ChatGPT", URLS.chatgpt, "未配置");
    }
    return fetchAveragedAccounts(
      files,
      [/openai/, /chatgpt/, /codex/],
      (file) => fetchChatGPTAccount(cfg, file),
      "CPA 未找到 ChatGPT 认证"
    );
  }

  async function fetchGeminiAccount(cfg, ag) {
    const authIndex = authIndexOf(ag);
    if (authIndex == null) throw new Error("CPA 未找到 Google 认证");
    const project = ag.project_id || ag.projectId || "";
    const resp = await cpaApiCall(cfg.cpaBaseUrl, cfg.cpaApiKey, {
      authIndex,
      method: "POST",
      url: "https://daily-cloudcode-pa.googleapis.com/v1internal:retrieveUserQuotaSummary",
      header: {
        Authorization: "Bearer $TOKEN$",
        "Content-Type": "application/json",
        "User-Agent": ANTIGRAVITY_UA,
      },
      data: JSON.stringify(project ? { project } : {}),
    });
    return parseAntigravity(parseApiBody(resp));
  }

  async function fetchGemini(cfg, files) {
    if (!cfg.cpaApiKey || !cfg.cpaBaseUrl) {
      return emptyService("gemini", "Gemini", URLS.gemini, "未配置");
    }
    return fetchAveragedAccounts(
      files,
      [/antigravity/, /gemini/],
      (file) => fetchGeminiAccount(cfg, file),
      "CPA 未找到 Google 认证"
    );
  }

  async function fetchAll(cfg) {
    const errors = [];
    let files = [];
    if (cfg.cpaApiKey && cfg.cpaBaseUrl) {
      try {
        files = await listCpaFiles(cfg);
      } catch (e) {
        errors.push(`CPA: ${friendlyHttpError(e)}`);
      }
    }

    const jobs = [
      ["chatgpt", () => fetchChatGPT(cfg, files), "ChatGPT", URLS.chatgpt],
      ["gemini", () => fetchGemini(cfg, files), "Gemini", URLS.gemini],
    ];

    const results = await Promise.all(
      jobs.map(async ([id, fn, name, url]) => {
        try {
          const service = await fn();
          const errs = service.warnings || [];
          return [id, service, errs.length ? `${name}: 部分账号获取失败 (${errs.join("; ")})` : null];
        } catch (e) {
          const msg = friendlyHttpError(e);
          return [id, emptyService(id, name, url, msg), `${name}: ${msg}`];
        }
      })
    );
    const services = {};
    for (const [id, service, error] of results) {
      services[id] = service;
      if (error) errors.push(error);
    }

    return {
      fetchedAt: new Date().toISOString(),
      chatgpt: services.chatgpt,
      gemini: services.gemini,
      errors,
    };
  }

  return { fetchAll };
}
