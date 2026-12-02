# Site Research · 站点检索（0.3.0）

| 站点 | 支持的检索 | 连接方式 |
|---|---|---|
| **Linux.do** | 搜索、分段读帖、最新/热门/高赞列表、按需确认登录用户名 | 专用 Chrome 会话 |
| **Appstorrent** | 搜索软件标题和描述、读取条目功能和兼容性 | 公开网页，无需登录 |

## 按功能找 Mac 软件

在 Codex 里说“用 Site Research 在 Appstorrent 找一款能查昨天剪贴板记录的 Mac 软件，给我匹配依据和链接”。
Codex 会把需求转成简短的英文或俄文关键词，搜出候选，再读取详情确认功能。也可以直接给软件名或条目链接。
详情可返回站点标注的版本、系统要求和芯片架构。

## Linux.do 的账号连接

**不装扩展，不复制配对码，不配置 Chrome 调试端口，不手动导出 Cookie。**

1. 安装个人插件和一次性运行时（见上级 README；本机维护者也可预先完成安装）。
2. 在 Codex 中说“用 Site Research 打开 Linux.do 登录窗口”。
3. 在弹出的**插件专用 Chrome 窗口**自己登录或完成验证。
4. 登录完成后直接给帖子链接或提出检索问题。关闭窗口后会话保存，下次自动复用；过期时仍须重新登录。

这是**专用浏览器会话**，不是 Linux DO Connect OAuth，也不是接管日常 Chrome 登录。日常 Chrome
即使已经登录，第一次使用这个专用窗口仍可能需要你登录一次。本插件没有网站官方身份。

## 架构与数据边界

```text
Codex → stdio MCP → Linux.do 本机浏览器服务 → Playwright Core → 专用 Chrome 配置
                 └→ Appstorrent 公开搜索及条目 HTML
```

- Linux.do 路径自动创建/使用本机服务密钥；它只保护本机进程通信，**不展示、不要求手动配对**。服务监听
  `127.0.0.1:47832`，校验令牌、Host，拒绝网页和扩展 Origin，没有 CORS 放行。
- Chrome 由 Playwright 的进程管道控制，不对外暴露浏览器调试 TCP 端口，不读取或复制日常 Chrome 配置。
- 用户自己登录；浏览器正常持久保存站点会话。不调用 Cookie 导出/导入接口，不返回密码、Cookie 或令牌。
- 专用浏览器配置和内部密钥在用户私有状态目录；macOS/Linux 目录 0700、密钥文件 0600。
  持久浏览器配置包含敏感登录状态，请勿分享/提交 Git。本机同权限进程/用户仍应被视作可信边界。
- Linux.do 请求在多个 Codex 会话共享的本机服务内排队串行。Appstorrent 请求在当前 MCP 进程内排队。两者的读取均至少间隔 1 秒。
- 浏览器中的页面脚本与检索脚本分隔。检索通过 CDP isolated world 执行有限 GET，避开页面修改的
  `fetch`/`JSON.parse`。公开读取也校验站点端点，只向 Appstorrent 公共搜索和详情页发匿名 GET。
- 返回结果包含作者、时间、来源、正文、分段覆盖和截断提示；应用不另建正文缓存；Chrome 自身仍可能保存站点缓存和历史记录。账号切换不复用应用正文缓存。
- 只读指没有网站写工具。正常浏览器导航、登录和 GET 仍可能更新站点会话、访问记录/计数。
  用户在浏览器手动输入、登录或导航不是插件只读 GET 的一部分。专用窗口仍是实际浏览器。
- 不自动跟进搜索结果中的外站下载链接，不提供发帖、点赞、收藏、私信或管理接口；关闭自动下载能力。

## 安装与更新

在仓库根目录执行：

```bash
codex plugin marketplace add ./codex-plugin
codex plugin add site-research@xp-toolkit-personal
npm --prefix codex-plugin/plugins/site-research run install-runtime
```

要求 Node.js >=22。Appstorrent 只用 Node.js；Linux.do 的专用会话还需要 npm、Google Chrome 和
`npm run install-runtime`。插件由 `.mcp.json` 启动 Node stdio 服务。安装或更新后，新开聊天加载工具。

安装脚本使用 `npm ci --omit=dev --ignore-scripts`，按 lockfile 的版本/完整性安装 Playwright Core 到
`~/.local/share/xp-site-research/runtime/<playwright-version>/`。不下载安装 Chrome，不需要新增云端服务。
开发时也可在插件目录 `npm ci --ignore-scripts`，先用本地锁定依赖。缺少依赖不会静默自动下载，工具会明确提示。

开发更新后可用 `codex plugin add site-research@xp-toolkit-personal` 重新安装。使用 Linux.do 时若旧版本地浏览器服务仍在运行，先执行 `npm run stop` 再打开专用窗口。现有登录状态保存在同一专用配置。

## 工具

| 工具 | 功能 |
|---|---|
| `research_sites` | 列出站点、支持的操作和连接方式 |
| `research_status` | 浏览器服务状态，不读账号、不开窗口；`browser_open` 不是登录成功 |
| `research_open_browser` | 打开/聚焦专用 Chrome，让用户本人登录/验证 |
| `research_close_browser` | 关闭专用窗口，保留登录；不关闭日常 Chrome |
| `research_account` | 按需检查登录状态，只返回用户名、显示名 |
| `research_search` | `site`、`query`、`limit`（1–20）、`page`（1–100）、`offset`（从 0 开始）；沿用返回的 `next` 续查 |
| `research_read` | `ref` 填软件或帖子 URL，可按域名识别站点。Linux.do 兼容 `topic` URL/ID 和 `start_post`，按 `next_post` 续读 |
| `research_latest` | `filter`: `latest` / `hot` / `top` |

`research_search` 省略 `site` 时默认使用 Linux.do。用 `next` 续查时保持原 `site` 和 `query`。
Linux.do 读取可自动启动专用窗口。带楼层的链接默认从该楼开始读，也可用 `start_post` 指定。
大帖分窗口返回，默认读取 10 楼，最多 20 楼，每楼正文最多 10000 字符。用 `text_truncated` 和 `coverage` 判断覆盖情况。
Appstorrent 返回公开条目页和软件说明，`description_truncated` 表示正文达到读取长度上限。

## 诊断与失败语义

在插件目录可运行（不显示内部密钥）：

```bash
npm run login    # 打开专用窗口，由你手动登录；不是索要密码的命令
npm run status   # 服务/窗口元数据；不读取账号
npm run stop     # 关闭专用窗口并停止服务，保留登录，不动日常 Chrome
```

- Linux.do 401 时在专用窗口重新登录。403 或要求验证时，在窗口检查账号权限并手动验证。
- Appstorrent 无法匿名读取、响应模板异常时会返回错误。
- 两站收到 429 时都提示稍后再试。
- `BROWSER_RUNTIME_MISSING`：运行一次 `npm run install-runtime`。
- `BROWSER_START_FAILED`：检查 Google Chrome 安装、专用配置是否被另一个进程占用、系统权限；不会自动结束别的进程。
- 本机端口被占用或服务版本不符：明确失败，不把未知服务当作浏览器，不终止未知进程。

站点 fetch 超时 18 秒，单响应上限 2 MiB。Linux.do 浏览器启动超时 20 秒、首页导航超时 18 秒、
本机工具调用最长等待 60 秒。
关闭窗口后，本机服务无请求约 15 分钟会退出；窗口仍打开时不因为空闲强制关闭正在登录的窗口。

状态目录默认 `~/.local/share/xp-site-research/`，也可用绝对路径 `XP_RESEARCH_STATE_DIR` 隔离部署。
其中 `browser-profile/` 是专用会话，`bridge-token` 是自动管理的本机密钥，`runtime/` 是锁定依赖。
该变量必须在 MCP/CLI 中一致；不用它指向日常 Chrome 配置。状态目录、真实正文、账号配置不提交仓库。

## 0.1.x → 0.2.0 迁移与卸载

新版不包含任何浏览器扩展，旧扩展与手动配对流程已经从源码移除。
如你曾安装旧扩展，可自行禁用/移除；不需要为此删除浏览器 Cookie 或网站数据。
旧版扩展桥接监听 47831，新版用 47832，避免把旧进程误当新版。旧服务无人轮询后会自行空闲退出；
如果旧扩展仍开着会继续轮询，请先禁用它。不会擅自终止旧服务或改动用户原来的 Chrome 配置。

卸载时先 `npm run stop`，再 `codex plugin remove site-research@xp-toolkit-personal`，可选移除个人市场。
插件/市场卸载不会自动删除 `browser-profile/`，便于保留登录恢复。若你确认不再需要，可在服务停止后
手动删除插件的私有状态目录；这是清除插件专用会话，不是清理日常浏览器数据。没有自动破坏性清理脚本。

## 接入其他网站

在 `src/adapters/` 添加适配器并登记到 `index.mjs`，声明站点、支持的操作和传输方式。公开网页适配器提供
`validatePath` 校验本站读取端点，`plan` 负责构造请求与投影数据。MCP 站点选项来自注册表。需要登录的站点
目前使用 Linux.do 专用传输，新增登录站点需补对应的端点策略、会话和测试。

## 验证

```bash
npm ci --ignore-scripts
npm test
npm run check
npm run test:browser
npm audit --omit=dev
```

真实浏览器 fixture 测试覆盖：无扩展启动、专用配置固定、隔离世界读取、搜索/读帖/账号字段最小化，
主世界 fetch 被改写不影响检索，关闭并重启后会话仍可用。所有 fixture 都使用临时配置与拦截的响应，
不读取真实账号数据。**真实登录、站点验证和目标帖子访问必须等用户在专用窗口登录后另行确认。**
