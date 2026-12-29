# WorkBuddy（在线版，纯 headless）

把在线版 WorkBuddy（workbuddy.ai）接进 TmuxWeb：**零浏览器、零常驻
子进程**。任务/对话/模型/附件全部走站内 REST + ACP（`wb_http.py`，
插件进程内线程池执行），任务作为 chat 会话出现在主机列表里，可在控制台 Chat 里打开、发送、
切模型、改名、归档，也能被 relay 用 `#编号` 寻址。

为什么不用官方 Open API：云端任务 API 需要开放平台的 Buddy/硬件应用
clientId/secret，企业认证才能创建；个人免费账号走不通。等资格有了，
ACP 通道是更好的长期形态，这个插件的 API 形状（任务/消息/状态）就是
照着那个方向留的。接口细节见 `HEADLESS.md`。

## 安装

无额外依赖（不需要 Playwright/Chromium）。插件是 first-party 且默认
启用；没登录时状态显示「未登录」，不报错、不影响其它功能。
可在设置 → 插件里关掉「WorkBuddy」。

## 首次登录（Headless 授权，cookie 导入兜底）

国际版登录是 Google/GitHub/X/Apple 三方授权（Keycloak），没有个人
邮箱 OTP，自动化浏览器填 Google 密码会被拦、passkey 走不了。所以
headless 登录走官方桌面端/CLI 同款的 state 轮询授权（和 Muse 的
headless 登录同形：服务端发起、用户确认一次、凭据自动落盘）：

1. 设置 → 插件 → WorkBuddy 齿轮 →「Headless 登录」，生成授权链接；
2. 在你自己的浏览器打开链接，用平常的方式（Google 等）完成登录；
3. 服务端轮询拿到 Bearer token，先探活 `/console/account`，通过才
   存进插件数据目录 `token.json`（0600、原子写），之后到期自动
   刷新（单飞轮换，refresh token 只在本插件里用）。

token 值绝不进日志/响应（status 只报过期时间与 auth_mode）。
探活不过（token 调不通 console 接口）不会落盘、不会动已有 cookie
登录，页面会明说原因。授权等待上限 10 分钟，可取消；state 值只存
内存，authUrl 只认 workbuddy 域名。

兜底仍可导入 cookie：自己已登录的 Chrome 装 Cookie-Editor 扩展，
打开 workbuddy.ai → Export → 设置里粘贴导入。只接受
workbuddy.ai / workbuddy.cn 域名的 cookie，存 `cookies.json`
（0600）。每次站内 REST 响应的 `Set-Cookie` 合并落盘保鲜；网关
session 过期但 Keycloak SSO cookie 还活着时，GET 请求会跟随 302
续期链逐跳收集新 session 自动换新。有可用 token 时优先 token，
失效自动回退 cookie。

旧浏览器方案已删除：无侧边栏插件页、无截图/输入转发、无 worker
重启路由，robo 上旧 Kasm Chrome 服务与浏览器 profile 一并清理。

## 配置（可选）

环境变量 `TMUX_WEB_PLUGIN_WORKBUDDY_CONFIG`（JSON），经 `ctx.config`
注入（仓库不再带 config.json；旧部署若留有 config.json，核心仍会合并，
其中浏览器相关键已被忽略，`model`/`max_*` 继续有效）：

```json
{
  "model": "Deepseek-V4.1-Flash",
  "max_upload_mb": 100,
  "max_files": 10
}
```

- `model`：默认模型显示名（切换后存 `model.txt`，优先于此项）。
  每次发送前确认/切换到这个模型，切不过去报错不发送，避免默认模型
  漂移烧积分。注意免费模型可能是限时免费，过期后换一个。
- `max_upload_mb` / `max_files`：multipart 上传上限。
- `base_url`：状态里展示的入口 URL，只允许 workbuddy.ai / .cn 域名。
- `data_dir`：覆盖数据目录（默认插件数据目录；测试用）。
- `cookie_domains`：额外允许的 cookie 域名（测试用，生产不要设）。

数据目录里的运行期文件（都不进仓库）：`token.json`（0600）、`cookies.json`（0600）、
`tasks.json`（任务注册表）、`model.txt`、`uploads/`（附件暂存，发送后删）。

## 能做什么 / 不能做什么

能：建任务（带附件，并发上传）、追问（带附件）、看对话与运行状态
（SSE）、停止、切模型、改名/归档、MCP 工具
`workbuddy_create_task / workbuddy_list_tasks / workbuddy_task`
（别的 agent 可以派活给 WorkBuddy）、relay `#编号` 寻址与 ask。

不能/未做：

- 任务列表只含经 TmuxWeb 创建/打开过的任务（本地注册表），网页里
  直接建的任务不会同步进来。
- 产物文件下载、专家/技能/连接器选择、场景（办公/开发）切换还没做。
- 站内接口无公开文档，形态变了要跟（`GET /api/workbuddy/netlog`
  只记 host/path/方法/状态，排查时对照用）。

## 安全

- 所有接口要 TmuxWeb 登录；写接口还要同源 + 页面/Chat 头（防 CSRF）。
- cookie 只存数据目录 0600 文件；值绝不进日志/响应。
- 没有浏览器就没有远程控制面：不存在截图/输入转发能被滥用的路径。
