// ---------- Scriptable host ----------
const CONFIG_KEY = "xp-toolkit.ai-quota.scriptable.config.v1";
const REFRESH_ACTION = "refresh-quota";
const FAMILIES = ["small", "medium", "large", "extraLarge", "extraLargePortrait",
  "accessoryRectangular", "accessoryInline", "accessoryCircular"];
const SERVICES = [["chatgpt", "ChatGPT"], ["gemini", "Gemini"]];
const SHORT_NAME = { chatgpt: "GPT", gemini: "Gemini" };
const REFRESH_MS = 15 * 60 * 1000;

async function loadJSON(url, opts = {}) {
  const request = new Request(url);
  request.method = opts.method || "GET";
  request.headers = { Accept: "application/json", "User-Agent": UA, ...opts.headers };
  if (opts.body != null) request.body = JSON.stringify(opts.body);
  request.timeoutInterval = 8;
  // Credentials belong to the configured management origin, not a redirect target.
  request.onRedirect = () => null;
  let text;
  try {
    text = await request.loadString();
  } catch (_) {
    if (!request.response?.statusCode) throw new Error("连接失败或超时");
  }
  const statusCode = request.response?.statusCode;
  if (!(statusCode >= 200 && statusCode < 300)) {
    const message = statusCode >= 300 && statusCode < 400 ? "CPA 管理地址发生重定向"
      : statusCode === 401 || statusCode === 403 ? "CPA 密钥无效或没有权限"
        : statusCode ? `CPA HTTP ${statusCode}` : "连接失败或超时";
    throw new Error(message);
  }
  try {
    return JSON.parse(text);
  } catch (_) {
    throw new Error("CPA 返回了无效 JSON");
  }
}

// The quota client uses this for user-facing errors. Never show upstream bodies,
// exception messages or account data returned as part of an error.
function friendlyHttpError(error) {
  if (error.statusCode === 401 || error.statusCode === 403) return "上游账号授权失败";
  if (error.statusCode === 429) return "上游请求太频繁";
  const message = String(error.message || "");
  if (["连接失败或超时", "CPA 密钥无效或没有权限", "CPA 管理地址发生重定向", "CPA 返回了无效 JSON"].includes(message)
    || /^CPA HTTP \d{3}$/.test(message)) return message;
  return "账号或额度暂不可用";
}

function readConfig() {
  if (!Keychain.contains(CONFIG_KEY)) return null;
  const cfg = JSON.parse(Keychain.get(CONFIG_KEY));
  if (!cfg || typeof cfg.cpaApiKey !== "string" || !cfg.cpaApiKey.trim()
    || !/^[\da-f-]{36}$/i.test(cfg.scope)) return null;
  const cpaBaseUrl = normalizeCpaBaseUrl(cfg.cpaBaseUrl);
  return cpaBaseUrl ? { ...cfg, cpaBaseUrl } : null;
}

function cachePath(fm, cfg) {
  return fm.joinPath(fm.libraryDirectory(), `xp-ai-quota-${cfg.scope}.json`);
}

function readCache(cfg) {
  try {
    const fm = FileManager.local();
    const path = cachePath(fm, cfg);
    if (!fm.fileExists(path)) return null;
    const entry = JSON.parse(fm.readString(path));
    return entry?.scope === cfg.scope && Number.isFinite(entry.checkedAt) && entry.services ? entry : null;
  } catch (_) {
    return null;
  }
}

function removeCache(cfg) {
  if (!cfg) return;
  const fm = FileManager.local();
  const path = cachePath(fm, cfg);
  if (fm.fileExists(path)) fm.remove(path);
}

const { fetchAll } = createQuotaClient(loadJSON, friendlyHttpError);

async function loadQuota(cfg, force = false) {
  if (!cfg) return { state: "未配置", services: {} };
  const cached = readCache(cfg);
  const age = Date.now() - (cached?.checkedAt ?? 0);
  if (!force && cached && age >= 0 && age < CACHE_TTL_MS) return cached;

  const data = await fetchAll(cfg);
  if (readConfig()?.scope !== cfg.scope) return { state: "配置已变更", services: {} };
  const checkedAt = Date.now();
  const previous = readCache(cfg) ?? cached;
  const services = {};
  let freshCount = 0;
  let displayCount = 0;
  for (const [id] of SERVICES) {
    const result = data[id];
    if (result?.ok && Number.isFinite(result.remainingPct)) {
      const { warnings, ...quota } = result;
      services[id] = { ...quota, at: Date.parse(data.fetchedAt), partial: Boolean(warnings?.length) };
      freshCount++;
      displayCount++;
    } else if (previous?.services[id]?.ok) {
      services[id] = { ...previous.services[id], stale: true };
      displayCount++;
    }
  }
  const partial = Object.values(services).some((service) => service.partial);
  const state = freshCount === SERVICES.length && !partial ? "已更新" : freshCount ? "部分更新" : displayCount ? "缓存" : "暂不可用";
  const note = data.errors.find((message) => message.startsWith("CPA: "))?.slice(5);
  const snapshot = { scope: cfg.scope, checkedAt, state, services, freshCount, note };
  // Cache failed attempts too so the post-action render doesn't immediately fetch
  // again; the displayed timestamps above belong to each successful fetch only.
  try {
    const fm = FileManager.local();
    fm.writeString(cachePath(fm, cfg), JSON.stringify(snapshot));
  } catch (_) {
    return { ...snapshot, state: "缓存写入失败" };
  }
  return snapshot;
}

// Glass-safe palette: macOS desktop / iOS Liquid Glass & Monochrome modes strip
// root widget.backgroundColor and replace inner view RGB with foreground tint
// while preserving alpha. Keeping inner surfaces & tracks low-alpha (< 0.2) and
// primary text opaque (alpha = 1) guarantees crisp contrast in both Full-Color
// and transparent glass modes.
function surfaceBg() { return Color.dynamic(new Color("f4f6fa"), new Color("0f141d")); }
function ink() { return Color.dynamic(new Color("0f172a", 1), new Color("f8fafc", 1)); }
function muted() { return Color.dynamic(new Color("0f172a", 0.62), new Color("f8fafc", 0.68)); }
function trackColor() { return Color.dynamic(new Color("0f172a", 0.11), new Color("f8fafc", 0.16)); }
function cardFill(id) {
  if (id === "chatgpt") return Color.dynamic(new Color("10b981", 0.08), new Color("34d399", 0.1));
  if (id === "gemini") return Color.dynamic(new Color("3b82f6", 0.08), new Color("60a5fa", 0.1));
  return Color.dynamic(new Color("0f172a", 0.04), new Color("f8fafc", 0.06));
}
function cardBorder(id) {
  if (id === "chatgpt") return Color.dynamic(new Color("059669", 0.16), new Color("34d399", 0.18));
  if (id === "gemini") return Color.dynamic(new Color("2563eb", 0.16), new Color("60a5fa", 0.18));
  return Color.dynamic(new Color("0f172a", 0.08), new Color("f8fafc", 0.12));
}
function accent(id, pct) {
  if (pct <= 15) return Color.dynamic(new Color("dc2626", 1), new Color("fb7185", 1));
  if (pct <= 35) return Color.dynamic(new Color("d97706", 1), new Color("fbbf24", 1));
  const pairs = { chatgpt: ["059669", "34d399"], gemini: ["2563eb", "60a5fa"] };
  const [light, dark] = pairs[id];
  return Color.dynamic(new Color(light, 1), new Color(dark, 1));
}

function makeFont(size, weight = "regular") {
  if (weight === "mono") return Font.semiboldMonospacedSystemFont(size);
  if (weight === "bold") return Font.boldSystemFont(size);
  if (weight === "semibold" && typeof Font.semiboldSystemFont === "function") return Font.semiboldSystemFont(size);
  if (weight === "medium" && typeof Font.mediumSystemFont === "function") return Font.mediumSystemFont(size);
  return weight === "semibold" ? Font.boldSystemFont(size) : Font.systemFont(size);
}

function text(parent, value, size, color = ink(), weight = "regular") {
  const node = parent.addText(value);
  const resolved = weight === true ? "bold" : weight === false ? "regular" : weight;
  node.font = makeFont(size, resolved);
  node.textColor = color;
  node.lineLimit = 1;
  node.minimumScaleFactor = 0.75;
  return node;
}

function dateLabel(parent, ms, clock = false, size = 9) {
  const node = parent.addDate(new Date(ms));
  if (clock) node.applyTimeStyle();
  else node.applyRelativeStyle();
  node.font = makeFont(size, "medium");
  node.textColor = muted();
  node.lineLimit = 1;
  node.minimumScaleFactor = 0.75;
  return node;
}

function dot(parent, color, size = 6) {
  const node = parent.addStack();
  node.size = new Size(size, size);
  node.cornerRadius = size / 2;
  node.backgroundColor = color;
  return node;
}

function glassCard(parent, id, radius = 12, padding = [8, 10, 8, 10]) {
  const card = parent.addStack();
  card.layoutVertically();
  card.cornerRadius = radius;
  card.setPadding(...padding);
  card.backgroundColor = cardFill(id);
  card.borderWidth = 1;
  card.borderColor = cardBorder(id);
  return card;
}

function addRefreshBadge(parent) {
  const badge = parent.addStack();
  badge.centerAlignContent();
  badge.size = new Size(18, 18);
  badge.cornerRadius = 9;
  badge.backgroundColor = Color.dynamic(new Color("0f172a", 0.07), new Color("f8fafc", 0.11));
  badge.borderWidth = 1;
  badge.borderColor = Color.dynamic(new Color("0f172a", 0.11), new Color("f8fafc", 0.15));
  badge.addSpacer();
  if (typeof SFSymbol !== "undefined" && typeof badge.addImage === "function") {
    const sym = SFSymbol.named("arrow.clockwise");
    if (typeof sym.applySemiboldWeight === "function") sym.applySemiboldWeight();
    const img = badge.addImage(sym.image);
    img.imageSize = new Size(9.5, 9.5);
    img.tintColor = ink();
  } else {
    text(badge, "↻", 10.5, ink(), "semibold");
  }
  badge.addSpacer();
  return badge;
}

function bar(parent, id, pct, width, style = "linear", thickness = 4) {
  const known = Number.isFinite(pct);
  if (!known && style !== "linear") return null;
  const color = known ? accent(id, pct) : muted();
  const track = trackColor();
  if (known && typeof parent.addProgress === "function") {
    const progress = parent.addProgress(pct, { style, progressColor: color, trackColor: track, thickness });
    progress.size = new Size(width, style === "linear" ? thickness : width);
    return progress;
  }
  // Older Scriptable: a linear stack still shows the actual fill, including 0%.
  if (style !== "linear") return null;
  const line = parent.addStack();
  line.size = new Size(width, thickness);
  line.backgroundColor = track;
  line.cornerRadius = thickness / 2;
  if (known && pct > 0) {
    const fill = line.addStack();
    fill.size = new Size(width * pct / 100, thickness);
    fill.backgroundColor = color;
    fill.cornerRadius = thickness / 2;
  }
  line.addSpacer();
}

function resetLine(parent, caption, at, hint, size = 9) {
  const fallback = Number.isFinite(at) ? "待确认" : hint;
  const row = parent.addStack();
  row.centerAlignContent();
  row.spacing = 3;
  text(row, caption, size, muted(), "medium");
  if (at > Date.now()) dateLabel(row, at, false, size);
  else if (fallback) text(row, fallback, size, muted(), "medium");
}

function serviceLabel(name, quota) {
  return name + (quota?.stale ? " · 缓存" : quota?.partial ? " · 部分" : "");
}

function addMetricValue(parent, id, pct, numSize, unitSize) {
  const known = Number.isFinite(pct);
  const num = parent.addStack();
  num.bottomAlignContent();
  num.spacing = 1;
  text(num, known ? pctLabel(pct) : "—", numSize, known ? accent(id, pct) : muted(), "mono");
  if (known) {
    const unit = num.addStack();
    unit.setPadding(0, 0, Math.max(2, Math.round(numSize * 0.14)), 0);
    text(unit, "%", unitSize, muted(), "semibold");
  }
  return num;
}

function addAccessoryColumn(parent, id, quota) {
  const col = parent.addStack();
  col.layoutVertically();
  col.spacing = 1;
  text(col, SHORT_NAME[id] + (quota?.stale ? "*" : ""), 10, muted(), "semibold");
  const pct = quota?.remainingPct;
  text(col, Number.isFinite(pct) ? `${pctLabel(pct)}%` : "—", 15,
    Number.isFinite(pct) ? accent(id, pct) : muted(), "mono");
  if (Number.isFinite(pct)) bar(col, id, pct, 52, "linear", 3);
  return col;
}

function addMediumCard(parent, id, name, quota) {
  const card = glassCard(parent, id, 14, [8, 10, 8, 10]);
  card.spacing = 4;
  const known = Number.isFinite(quota?.remainingPct);
  const pct = quota?.remainingPct;

  const top = card.addStack();
  top.centerAlignContent();
  top.spacing = 5;
  dot(top, known ? accent(id, pct) : muted(), 6);
  text(top, serviceLabel(name, quota), 11, ink(), "semibold");
  top.addSpacer();
  if (quota?.accountCount > 1) {
    text(top, `${quota.accountCount}账号`, 8.5, muted(), "medium");
  }

  addMetricValue(card, id, pct, 23, 10.5);
  bar(card, id, pct, 118, "linear", 4);

  const meta = card.addStack();
  meta.layoutVertically();
  meta.spacing = 2;
  if (!quota || !known) {
    text(meta, "暂无数据", 9, muted(), "medium");
  } else {
    resetLine(meta, "重置", quota.resetAt, quota.resetHint, 9);
    if (Number.isFinite(quota.remaining5hPct)) {
      resetLine(meta, `5h ${pctLabel(quota.remaining5hPct)}%`, quota.reset5hAt, quota.reset5hHint, 9);
    }
  }
  return card;
}

function addSmallCard(parent, id, name, quota) {
  const card = glassCard(parent, id, 11, [4.5, 9, 4.5, 9]);
  card.spacing = 2;
  const known = Number.isFinite(quota?.remainingPct);
  const pct = quota?.remainingPct;

  const top = card.addStack();
  top.centerAlignContent();
  top.spacing = 5;
  dot(top, known ? accent(id, pct) : muted(), 5);
  text(top, name, 11.5, ink(), "semibold");
  top.addSpacer(4);
  top.addSpacer();
  addMetricValue(top, id, pct, 16, 8.5);

  bar(card, id, pct, 104, "linear", 3);

  const short = Number.isFinite(quota?.remaining5hPct) ? `5h ${pctLabel(quota.remaining5hPct)}%` : "";
  const qualifier = quota?.stale ? "缓存" : quota?.partial ? "部分" : "";
  const detail = [qualifier, short].filter(Boolean).join(" · ");
  const hasReset = known && (Number.isFinite(quota?.resetAt) || Boolean(quota?.resetHint));
  if (detail && hasReset) {
    const bottom = card.addStack();
    bottom.centerAlignContent();
    bottom.spacing = 3;
    text(bottom, detail, 8, muted(), "medium");
    bottom.addSpacer();
    resetLine(bottom, "重置", quota.resetAt, quota.resetHint, 8);
  } else if (detail) {
    text(card, detail, 8, muted(), "medium");
  } else if (known && Number.isFinite(quota.resetAt)) {
    resetLine(card, "重置", quota.resetAt, quota.resetHint, 8);
  } else {
    text(card, known ? quota.resetHint || "主额度" : "无数据", 8, muted(), "medium");
  }
  return card;
}

function setRefreshAction(widget, panel, header) {
  if (typeof panel.setAction === "function") {
    panel.setAction("刷新 AI 余量", { id: REFRESH_ACTION });
    return true;
  }
  if (typeof header.addButton === "function") header.addButton("刷新", { id: REFRESH_ACTION });
  else widget.url = URLScheme.forRunningScript();
  return false;
}

function statusDotColor(snapshot, configured) {
  if (snapshot.state === "已更新") return Color.dynamic(new Color("059669", 1), new Color("34d399", 1));
  if (configured) return Color.dynamic(new Color("d97706", 1), new Color("fbbf24", 1));
  return muted();
}

function latestUpdatedAt(services) {
  return Math.max(...Object.values(services || {}).map((s) => Number(s?.at) || 0), 0);
}

function renderSmall(widget, snapshot, configured) {
  widget.backgroundColor = surfaceBg();
  widget.setPadding(8, 10, 7, 10);
  const panel = widget.addStack();
  panel.layoutVertically();

  const header = panel.addStack();
  header.centerAlignContent();
  text(header, "AI 余量", 12, ink(), "bold");
  header.addSpacer();
  if (configured && setRefreshAction(widget, panel, header)) addRefreshBadge(header);
  panel.addSpacer(4);

  if (configured) {
    const rows = panel.addStack();
    rows.layoutVertically();
    rows.spacing = 5;
    for (const [id, name] of SERVICES) addSmallCard(rows, id, name, snapshot.services[id]);
  } else {
    const empty = glassCard(panel, null, 12, [10, 10, 10, 10]);
    empty.spacing = 3;
    text(empty, "尚未配置 CPA", 12, ink(), "semibold");
    text(empty, "点此打开脚本设置", 9.5, muted());
    widget.url = URLScheme.forRunningScript();
  }

  panel.addSpacer();
  const footer = panel.addStack();
  footer.centerAlignContent();
  footer.spacing = 4;
  dot(footer, statusDotColor(snapshot, configured), 5);
  text(footer, snapshot.note || snapshot.state, 8.5, muted(), "medium");
  const at = latestUpdatedAt(snapshot.services);
  if (at) {
    footer.addSpacer();
    dateLabel(footer, at, true, 8.5);
  }
  return widget;
}

function addAccounts(parent, snapshot, limit) {
  const groups = SERVICES.map(([id, name]) => (snapshot.services[id]?.accountDetails || []).map((detail) => ({ id, name, detail })));
  const total = groups.reduce((sum, group) => sum + group.length, 0);
  if (!total) return;
  const card = glassCard(parent, null, 14, [9, 11, 9, 11]);
  card.spacing = 5;

  const head = card.addStack();
  head.centerAlignContent();
  text(head, total > limit ? `账号明细（显示 ${limit}/${total}）` : "账号明细", 10, muted(), "semibold");
  head.addSpacer();
  text(head, `${total} 个`, 9, muted(), "medium");

  // Interleave providers so a long account list never pushes other providers out.
  const details = [];
  for (let i = 0; details.length < Math.min(total, limit); i++) {
    for (const group of groups) if (group[i] && details.length < limit) details.push(group[i]);
  }
  for (const { id, name, detail } of details) {
    const row = card.addStack();
    row.centerAlignContent();
    row.spacing = 5;
    const pct = detail.remainingPct;
    dot(row, Number.isFinite(pct) ? accent(id, pct) : muted(), 5);
    text(row, `${name} · ${detail.name}`, 10, ink(), "medium");
    row.addSpacer();
    if (Number.isFinite(detail.remaining5hPct)) text(row, `5h ${pctLabel(detail.remaining5hPct)}%`, 9, muted(), "medium");
    if (detail.resetAt > Date.now()) dateLabel(row, detail.resetAt, false, 9);
    text(row, `${pctLabel(pct)}%`, 11, accent(id, pct), "mono");
  }
}

function renderWidget(snapshot, family, parameter = "", configured = true) {
  const widget = new ListWidget();
  widget.refreshAfterDate = new Date(Date.now() + REFRESH_MS);
  const state = snapshot.state;
  const services = snapshot.services;
  if (family === "accessoryInline") {
    const summary = SERVICES.map(([id]) => {
      const service = services[id];
      const label = SHORT_NAME[id];
      return `${label}${service?.stale ? "*" : ""} ${Number.isFinite(service?.remainingPct) ? `${pctLabel(service.remainingPct)}%` : "—"}`;
    });
    widget.addText(configured ? summary.join(" · ") : "AI Quota · 未配置");
    return widget;
  }
  if (family === "accessoryCircular") {
    const selected = SERVICES.find(([id]) => id === String(parameter).trim().toLowerCase());
    const available = SERVICES.filter(([id]) => Number.isFinite(services[id]?.remainingPct));
    available.sort(([a], [b]) => services[a].remainingPct - services[b].remainingPct);
    const [id] = selected || available[0] || SERVICES[0];
    const service = services[id];
    if (Number.isFinite(service?.remainingPct)) {
      const ring = bar(widget, id, service.remainingPct, 36, "circular");
      if (ring) text(ring, `${pctLabel(service.remainingPct)}%${service.stale ? "*" : ""}`, 10, ink(), "mono");
      else text(widget, `${pctLabel(service.remainingPct)}%`, 15, ink(), "mono");
      text(widget, SHORT_NAME[id], 8, muted(), "semibold");
    } else text(widget, "AI —", 12, muted(), "semibold");
    return widget;
  }
  if (family === "accessoryRectangular") {
    const row = widget.addStack();
    SERVICES.forEach(([id], i) => {
      if (i > 0) row.addSpacer();
      addAccessoryColumn(row, id, services[id]);
    });
    text(widget, state, 9, muted(), "medium");
    return widget;
  }

  if (family === "small") return renderSmall(widget, snapshot, configured);

  widget.backgroundColor = surfaceBg();
  widget.setPadding(10, 13, 10, 13);
  const panel = widget.addStack();
  panel.layoutVertically();
  panel.spacing = 7;

  const header = panel.addStack();
  header.centerAlignContent();
  header.spacing = 6;
  text(header, "AI Quota", 13, ink(), "bold");
  dot(header, statusDotColor(snapshot, configured), 5);
  text(header, state, 9.5, muted(), "medium");
  header.addSpacer();
  const at = latestUpdatedAt(services);
  if (at) dateLabel(header, at, true, 9.5);
  if (!configured) {
    const empty = glassCard(panel, null, 14, [14, 14, 14, 14]);
    empty.spacing = 4;
    text(empty, "尚未配置 CPA", 13, ink(), "semibold");
    text(empty, "请在 Scriptable 中运行脚本填写 CPA 地址与管理 Key", 10.5, muted());
    widget.url = URLScheme.forRunningScript();
    return widget;
  }
  if (setRefreshAction(widget, panel, header)) addRefreshBadge(header);

  const row = panel.addStack();
  row.topAlignContent();
  row.spacing = 10;
  SERVICES.forEach(([id, name]) => addMediumCard(row, id, name, services[id]));

  if (family === "large" || family.startsWith("extraLarge")) {
    addAccounts(panel, snapshot, family === "large" ? 5 : 8);
  }
  if (snapshot.note) text(panel, snapshot.note, 9, muted(), "medium");
  return widget;
}

async function message(title, body) {
  const alert = new Alert();
  alert.title = title;
  alert.message = body;
  alert.addAction("好");
  await alert.presentAlert();
}

async function editConfig(previous) {
  const alert = new Alert();
  alert.title = "配置 CPA";
  alert.message = "仅填管理协议、主机和端口。公网请使用 HTTPS。旧密钥不会显示；同一地址留空则保留原密钥。";
  alert.addTextField("https://cpa.example:50442", previous?.cpaBaseUrl || "");
  alert.addSecureTextField("CPA 管理 API Key");
  alert.addAction("保存");
  alert.addCancelAction("取消");
  if (await alert.presentAlert() !== 0) return;
  let cpaBaseUrl;
  try {
    cpaBaseUrl = normalizeCpaBaseUrl(alert.textFieldValue(0));
  } catch (error) {
    return message("地址未保存", error.message);
  }
  const cpaApiKey = alert.textFieldValue(1).trim() || (cpaBaseUrl === previous?.cpaBaseUrl ? previous.cpaApiKey : "");
  if (!cpaBaseUrl || !cpaApiKey) return message("配置未保存", "请输入 CPA 地址和管理 Key；修改地址时必须重新输入 Key。");
  if (cpaBaseUrl !== previous?.cpaBaseUrl || cpaApiKey !== previous?.cpaApiKey) {
    Keychain.set(CONFIG_KEY, JSON.stringify({ cpaBaseUrl, cpaApiKey, scope: UUID.string() }));
    removeCache(previous);
  }
  await message("配置已保存", "再运行脚本可测试连接或预览组件；桌面组件会使用新配置。旧组件快照可能会保留到系统重新渲染。");
}

async function runInApp(cfg) {
  if (!cfg) return editConfig(null);
  const menu = new Alert();
  menu.title = "AI Quota";
  menu.message = "检查 CPA 连接、预览小组件或修改配置。";
  const actions = ["测试连接并刷新", "预览小号", "预览中号", "预览大号", "修改 CPA 配置", "清除配置和缓存"];
  actions.forEach((label) => menu.addAction(label));
  menu.addCancelAction("取消");
  const action = await menu.presentAlert();
  if (action === 0) {
    const snapshot = await loadQuota(cfg, true);
    return message(snapshot.state, snapshot.note || `成功读取 ${snapshot.freshCount ?? 0}/${SERVICES.length} 个服务。`);
  }
  if (action >= 1 && action <= 3) {
    const family = FAMILIES[action - 1];
    const widget = renderWidget(await loadQuota(cfg), family);
    await widget[`present${family[0].toUpperCase()}${family.slice(1)}`]();
  }
  if (action === 4) return editConfig(cfg);
  if (action === 5) {
    const confirm = new Alert();
    confirm.title = "清除 CPA 配置和本机缓存？";
    confirm.addDestructiveAction("清除");
    confirm.addCancelAction("取消");
    if (await confirm.presentAlert() === 0) {
      removeCache(cfg);
      Keychain.remove(CONFIG_KEY);
    }
  }
}

async function main() {
  const cfg = readConfig();
  if (args.widgetAction?.id === REFRESH_ACTION) {
    // The action and the subsequent render are separate Scriptable runs.
    await loadQuota(cfg, true);
    return;
  }
  if (args.widgetAction) return;
  if (config.runsInWidget) {
    const family = FAMILIES.includes(config.widgetFamily) ? config.widgetFamily : "small";
    Script.setWidget(renderWidget(await loadQuota(cfg), family, args.widgetParameter, Boolean(cfg)));
  } else if (config.runsInApp) {
    await runInApp(cfg);
  }
}

try {
  await main();
} catch (_) {
  if (args.widgetAction?.id === REFRESH_ACTION) throw new Error("AI Quota 刷新失败");
  if (config.runsInWidget) {
    const widget = new ListWidget();
    widget.backgroundColor = surfaceBg();
    text(widget, "AI Quota 暂不可用", 12, ink(), "semibold");
    widget.refreshAfterDate = new Date(Date.now() + REFRESH_MS);
    Script.setWidget(widget);
  } else if (config.runsInApp) {
    await message("AI Quota 暂不可用", "请检查 Scriptable 本机存储权限后重试。");
  }
} finally {
  Script.complete();
}
