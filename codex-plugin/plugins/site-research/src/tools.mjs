import { getSite, listSites, siteForReference } from './adapters/index.mjs';

const site = { type: 'string', enum: listSites().map(entry => entry.id), description: '检索站点。省略时默认 linuxdo，ref 为完整链接时按域名识别。' };
const limit = { type: 'integer', minimum: 1, maximum: 20, default: 10 };
function tool(name, description, properties = {}, required = []) {
  return { name, description, inputSchema: { type: 'object', properties, required, additionalProperties: false },
    annotations: { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: true } };
}

export const tools = [
  tool('research_sites', '列出站点、支持的操作和连接方式'),
  tool('research_status', '检查 Linux.do 专用浏览器状态'),
  tool('research_open_browser', '打开专用 Chrome 窗口，供用户本人登录 Linux.do'),
  tool('research_close_browser', '关闭 Linux.do 专用窗口并保留登录会话'),
  tool('research_account', '按需读取当前 Linux.do 登录账号的用户名和显示名', { site }),
  tool('research_search', '搜索站点。Appstorrent 按标题和正文搜索，关键词至少 3 个字符。按功能找 Mac 软件时用简短的英文或俄文关键词，读取候选详情核对功能。按 next 返回的位置续查。', {
    site, query: { type: 'string', minLength: 1, maxLength: 500 },
    page: { type: 'integer', minimum: 1, maximum: 100 },
    offset: { type: 'integer', minimum: 0, maximum: 100000, description: '本页起始位置，沿用 next.offset' }, limit,
  }, ['query']),
  tool('research_read', '读取 Appstorrent 软件条目或 Linux.do 帖子。ref 和旧参数 topic 二选一。Linux.do 按 next_post 续读。', {
    site, ref: { type: 'string', description: '站点条目链接，Linux.do 也接受数字帖子 ID' },
    topic: { type: 'string', description: '兼容旧调用的 Linux.do 帖子链接或数字 ID' },
    start_post: { type: 'integer', minimum: 1, maximum: 9999999, description: 'Linux.do 起始楼层' },
    limit: { type: 'integer', minimum: 1, maximum: 20, description: 'Linux.do 返回楼层数，默认 10' },
  }),
  tool('research_latest', '读取 Linux.do 最新、热门或高赞列表', { site, filter: { type: 'string', enum: ['latest', 'hot', 'top'] }, limit }),
];

const explanations = {
  BROWSER_RUNTIME_MISSING: '缺少浏览器运行时，请在插件目录运行 npm run install-runtime（一次性安装，不下载浏览器）。',
  BROWSER_START_FAILED: '专用 Chrome 启动失败。请确认已安装 Google Chrome；不要使用或复制日常 Chrome 配置。',
  UNSAFE_BROWSER_PROFILE: '专用浏览器配置目录不安全，已停止。请检查用户目录权限。',
  HTTP_401: '登录已失效，请在插件专用 Chrome 窗口中重新登录 Linux.do。',
  HTTP_403: '需要浏览器验证或账号没有访问权限。请在插件专用窗口手动检查，不自动重试。',
  HTTP_404: '帖子当前不可访问：可能是账号权限、帖子删除或链接问题，不能仅据此判断帖子不存在。',
  HTTP_429: '站点正在限流，请稍后再试。',
  BROWSER_VERIFICATION_REQUIRED: '需要在 Chrome 手动完成站点验证。',
};
const publicErrors = {
  HTTP_401: '站点限制匿名读取。',
  HTTP_403: '站点拒绝了此次匿名读取。',
  HTTP_404: '站点当前找不到这个条目。',
  HTTP_429: explanations.HTTP_429,
  PUBLIC_REDIRECT_DENIED: '公开页面返回重定向，已停止读取。',
  PUBLIC_EXPECTED_HTML: '站点未返回 HTML 页面。',
  PUBLIC_REQUEST_TIMEOUT: '读取公开页面超时。',
  PUBLIC_NETWORK_FAILED: '公开页面连接失败。',
  APPSTORRENT_QUERY_TOO_SHORT: 'Appstorrent 搜索关键词至少需要 3 个字符，请换用完整的功能词或软件名。',
  INVALID_SEARCH_RESPONSE: '未能识别站点的搜索结果页。',
  INVALID_ITEM_RESPONSE: '未能识别站点的软件详情页。',
  QUEUE_FULL: '读取队列已满，请稍后再试。',
  RESPONSE_TOO_LARGE: '公开页面超过单次读取大小限制。',
};

export async function callTool(name, args, transport) {
  const definition = tools.find(t => t.name === name);
  if (!definition) throw new Error('UNKNOWN_TOOL');
  if (!args || typeof args !== 'object' || Array.isArray(args)) throw new Error('INVALID_ARGUMENTS');
  const schema = definition.inputSchema;
  if (Object.keys(args).some(k => !Object.hasOwn(schema.properties, k)) || schema.required.some(k => !Object.hasOwn(args, k))) throw new Error('INVALID_ARGUMENTS');
  if (name === 'research_sites') return { sites: listSites() };
  if (name === 'research_status' || name === 'research_open_browser' || name === 'research_close_browser') {
    const action = name === 'research_status' ? 'status' : name === 'research_open_browser' ? 'open' : 'close';
    const result = await transport[action]();
    if (result.error) throw new Error(explanations[result.error] ?? '专用浏览器操作失败');
    return result;
  }
  const operation = name.slice('research_'.length);
  if (operation === 'read' && Object.hasOwn(args, 'ref') === Object.hasOwn(args, 'topic')) {
    throw new Error('INVALID_ARGUMENTS: provide ref or topic');
  }
  const adapter = args.site === undefined && args.ref !== undefined ? siteForReference(args.ref) : getSite(args.site);
  if (!adapter.capabilities.includes(operation)) throw new Error(`UNSUPPORTED_OPERATION: ${adapter.name} 支持 ${adapter.capabilities.join(', ')}`);
  const errors = adapter.transport === 'public-http' ? publicErrors : explanations;
  try {
    const { request, project } = adapter.plan(operation, args);
    const result = await transport.request(request, adapter.transport);
    if (result.error) throw new Error(errors[result.error] ?? `${adapter.name} 读取失败：${result.error}`);
    return { site: adapter.id, untrusted_content: true, data: project(result.data) };
  } catch (error) {
    if (Object.hasOwn(errors, error.message)) throw new Error(errors[error.message], { cause: error });
    throw error;
  }
}
