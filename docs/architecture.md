# xp-toolkit 架构

本文定义仓库在继续增长时必须保持的边界。它描述的是可执行约束，而不是目录导览的重复版。

## 一句话模型

xp-toolkit 是多个独立交付物组成的 monorepo，不是一个统一部署的应用。共享仓库、测试和发布治理，
但不同运行时之间不建立隐式运行时依赖。

```mermaid
flowchart TB
  subgraph Inputs[人工维护入口]
    QL[青龙任务]
    UL[Loon 规则源]
    US[Userscripts]
    SC[Scripting / Scriptable]
    SK[Agent Skill]
  end

  UL --> GEN[规则生成器]
  GEN --> CL[Clash 产物]
  GEN --> LO[Loon 产物]

  QL --> QLR[青龙 / Python]
  US --> BR[浏览器 / Tampermonkey]
  SC --> IOS[iOS / Scripting 与 Scriptable]
  SK --> AG[Codex / mitmproxy 工具环境]
  CL --> PC[代理客户端]
  LO --> PC

  Inputs --> CI[统一质量门禁]
  GEN --> CI
  CI --> TESTS[语法、单测、规则一致性、依赖审计]
```

## 架构原则

### 1. 按交付物划分，而不是按语言划分

顶层目录是部署边界：`qinglong/`、`proxy/`、`scripting/`、`scriptable/`、`userscripts/`、`skills/`、`codex-plugin/` 和未来的
`raycast/`。一个目录内可以共享代码；跨目录默认只能共享文档、测试约定和生成协议。

这样做避免一个独立 userscript 因为“复用”仓库模块而变得无法单文件安装，也避免青龙环境被迫安装
Raycast 或浏览器工具链。

### 2. 人工源与生成物必须单向流动

代理规则的唯一人工源是：

- `proxy/loon/Self-Direct.list`
- `proxy/loon/Self-Proxy.list`

Clash 文件是生成物。`.github/scripts/sync_rules.py` 负责转换，
`.github/scripts/check_rules.py` 负责格式、重复、语义冲突和一致性验证。禁止手工修补生成物，
因为下一次生成会覆盖它，也无法确认哪一份才是真实来源。

新增其他多端产物时，应复用同一模式：一个声明式源、确定性生成器、提交生成物、CI 中重新生成并检查
工作树无差异。

### 3. 信任边界必须显式

项目处理 cookie、API Key、WebDAV 密码、qBittorrent 删除权限和抓包响应。以下约束属于架构，
不能由每个新脚本自行决定：

- 公网凭据端点建议使用 HTTPS；对用户明确配置的 HTTP 端点保持兼容。
- URL 与密钥作为不可拆分的凭据对迁移，不能让远端配置只替换 URL。
- 密钥不进入日志、URL、剪贴板默认导出、网页可读存储或抓包明文产物。
- 核心登录/签到的网络错误、HTTP 失败和明确业务失败都算失败；余额等可选展示字段不应反过来拖垮主任务。
- 删除操作默认 dry-run；删除数据和删除文件分别授权，并要求可审计的明确确认。
- 安全检查异常时 fail closed，不以兼容性为由继续执行高风险动作。

`qinglong/common.py` 提供共享配置解析和服务根地址校验。新的 Python 任务应优先扩展小而明确的
共享原语，不能在每个脚本里复制一套宽松解析器。

### 4. 测试保存不变量，而不只保存当前输出

高价值测试关注“永远不能发生什么”：

- Direct 与 Proxy 规则不能语义重叠。
- 生成器遇到未知规则必须报错，不能静默丢弃。
- 密钥不能发往未明确配置的端点，也不能通过 URL userinfo、日志或 `localStorage` 泄露。
- 业务失败不能返回成功退出码。
- API 失败不能被解释为零条记录并触发批量删除。
- 远端 HTML 不能未经清理进入高权限 DOM。

纯静态断言适合保护元数据和危险 API 不再出现；关键解析、URL 规范化和删除决策应使用可执行单测。

## 各域边界

### 青龙任务

```mermaid
sequenceDiagram
  participant Q as 青龙调度器
  participant C as common.py
  participant T as 任务脚本
  participant S as 外部服务
  participant N as notify.py

  Q->>C: 同名环境变量 JSON
  C->>C: 解析账号并严格校验公共字段
  loop 每个账号
    C->>T: 构造 Script(account)
    T->>S: 带超时、TLS 校验的请求
    S-->>T: HTTP + 业务响应
    T-->>C: 明确 True / False 或异常
  end
  C->>N: 汇总成功与脱敏失败信息
  C-->>Q: 0=全部成功，非 0=存在失败
```

约束：

- `Script.run()` 只有在业务结果已确认成功时才返回 `True`。
- 所有请求必须有有限超时；重试只能用于幂等操作并设置上限。
- 账号配置可能包含秘密，禁止整体打印 `account`。
- 直接导入的第三方包必须出现在 `qinglong/requirements.txt`。
- 破坏性任务必须提供 dry-run、逐项决策日志和非零失败退出码。

### 代理规则

Loon 文件是 canonical source。同步器采用临时文件、`fsync` 和原子替换；一次提交同时修改多个来源时，
只有语义一致才允许继续。CI 在 PR 中重新生成并拒绝未提交差异；`main` 上的同步任务始终从最新源全量生成，
并使用有界重试处理推送竞争。

将来规则集增加到三组以上时，应把名称、策略和输出路径移入单一 manifest，由生成、校验、工作流路径和
文档共同读取，避免多处硬编码漂移。

### Userscripts

每个文件必须保持可独立安装。网页和网页 DOM 都是不可信输入；`@grant none` 脚本尤其没有隔离存储。

- 修改代码时递增 `@version`。
- 从页面复制内容时使用 `textContent` 或严格白名单构造 DOM。
- 不覆盖 `JSON.parse`、`fetch` 等全局原语；必须 hook 时只处理已知端点并保留原实现。
- 会话和令牌只写 userscript 管理器存储，不降级到页面 `localStorage`。
- `@match`、`@connect` 和跨域请求权限保持最小化，并在无法静态收窄时记录残余风险。

### Scripting / Scriptable

Scripting 文件同样是独立交付物。凭据放 Keychain，缓存键必须包含非明文的账号/端点作用域，避免切换账号后
复用旧数据。多个互不依赖的数据源并行请求；单源失败应被隔离并在 UI 中明确显示，不能伪装成零用量。

Scriptable 版的单文件部署产物 `scriptable/AI-Quota.js` 在构建时复用 Scripting 版的 CPA 数据逻辑，
两者不共享运行时、凭据或缓存。构建检查防止产物与两边的源文件不一致。

### Skills

Skill 是自包含工具包：`SKILL.md` 是使用契约，`scripts/` 是实现。脚本不能仅为测试而假设 mitmproxy 已安装；
导入应保持可测试，运行时再验证可选工具。抓包默认仅保存元数据，结构模式也必须脱敏，明文模式要求显式
unsafe opt-in。

## 质量门禁

`.github/workflows/quality.yml` 当前执行：

1. Python lint、格式和语法检查。
2. Python 单元测试。
3. Scriptable、userscript 与 Loon JavaScript 语法检查；校验 Scriptable 单文件产物。
4. JavaScript 单元测试。
5. 青龙直接依赖漏洞审计。

`.github/workflows/sync-rules.yml` 单独保护规则生成链路。Dependabot 维护 Python 和 GitHub Actions
直接依赖。

尚未覆盖的门禁记录在[安全与稳定性审计](2026-08-15-security-and-architecture-audit.md)中，不能用
“当前 CI 绿色”替代对残余风险的判断。

## 扩展决策

新增功能时按以下顺序判断：

1. 它在哪里运行、如何安装、由谁持有凭据？这决定顶层目录。
2. 它是否能作为单文件交付？若是，避免跨文件运行时依赖。
3. 是否已有三个以上调用点重复同一规则？达到后再提取小型共享模块。
4. 输入、输出、失败和副作用契约是否能被测试？先定义契约再接网络。
5. 是否引入新的生成物、包管理器或秘密类型？同步扩展 CI、Dependabot、忽略规则和文档。

不要因为预计项目会变大就提前建立一个万能框架。这里优先稳定边界、确定性生成和窄接口；只有真实重复出现时
才抽象实现。

### Codex 个人插件

`codex-plugin/` 是独立本地插件市场。`plugins/site-research/` 包含插件清单、Skills、Node stdio MCP、
锁定的 Playwright Core 依赖和专用浏览器会话；不依赖青龙、顶层 Skills 或浏览器扩展。

Linux.do 读取路径是 Codex → stdio MCP → 自动鉴权的 IPv4 loopback 浏览器服务 → 专用 Chrome 配置。
本机服务密钥由程序管理，不让用户复制配对码；网站登录由用户在独立窗口完成，不接管日常 Chrome 配置。
浏览器使用进程管道控制，不开放浏览器调试 TCP 端口。密码/Cookie 不导出，专用 profile 包含敏感会话数据，
保存在用户私有目录且不入库。读取在 CDP isolated world 完成，站点请求只允许白名单 GET，正文投影后才返回模型。

0.2.0 删除旧扩展源码，新服务使用 47832，避免与旧 47831 桥接混淆；不自动删除用户的旧扩展/登录状态。
0.3.0 增加 Appstorrent，stdio MCP 通过站点适配器校验目标路径，匿名获取 HTML 并投影搜索和详情字段。
这条路径不启动浏览器。站点读取仍可能更新访问记录。新站点提供适配器、端点策略和行为测试；需要账号时增加会话隔离。

CI 发现插件离线测试、包入口/版本/市场/锁文件检查；锁定 npm 依赖受审计与 Dependabot 维护。
`test:browser` 用临时浏览器配置和本地 fixture 验证真实浏览器隔离执行、登录会话重启复用，
不以此冒充真实账号/目标帖子已验证。正式账号访问须由用户首次手动登录后另行确认。
