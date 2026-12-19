# WorkBuddy（在线版）

把在线版 WorkBuddy（workbuddy.ai）接进 TmuxWeb：服务器上跑一个持久登录的
Chromium（`worker.py` 子进程 + Playwright），插件页面里创建任务、对话、
上传文件。侧边栏会出现「WorkBuddy」按钮，打开插件自己的页面。

为什么不用官方 Open API：云端任务 API 需要开放平台的 Buddy/硬件应用
clientId/secret，企业认证才能创建；个人免费账号走不通。等资格有了，
ACP 通道是更好的长期形态，这个插件的 API 形状（任务/消息/状态）就是
照着那个方向留的。

## 安装

在 TmuxWeb 服务所在的机器、服务用的 venv 里：

```bash
pip install playwright
playwright install chromium        # 缺系统库时用 --with-deps（需要 sudo）
```

然后在 TmuxWeb 设置 → 插件里打开「WorkBuddy」（或 `TMUX_WEB_PLUGINS=relay,agent,workbuddy`）。

## 首次登录

国际版登录是 Google/GitHub/X 三方授权（Keycloak），没有扫码。Google
登录在自动化浏览器里常被拦（「此浏览器可能不安全」），passkey 也走不了，
所以推荐 cookie 导入：

1. 在你自己已登录的 Chrome 里装 Cookie-Editor 扩展，打开
   workbuddy.ai → Export，复制 JSON。
2. 插件页面 →「登录 / 接管浏览器」→ 粘到 cookie 输入框 → 导入。
   只接受 workbuddy 域名的 cookie，存进服务器浏览器 profile（0700），
   不落数据库、不记日志。

cookie 不行（被风控/绑定设备）就走真实 Chrome + KasmVNC：`docker/compose.yaml`
起一个带 KasmVNC 网页桌面的 Chrome 容器，你在 VNC 页面里亲自登录
（Google 登录在这里是真 Chrome、真桌面，一般能过），插件配置设
`{"cdp_url": "http://127.0.0.1:9222"}`，worker 通过 CDP 驱动同一个
Chrome 建任务/对话/上传。VNC 和 CDP 端口只绑本机，不要暴露公网。

备选是截图接管：在同一面板里看服务器浏览器实时画面，点画面即点页面，
邮箱验证码之类在下方输入框打。登录态过期后页面会提示未登录，
重新导入一次 cookie 即可。

## 配置（可选）

插件目录下 `config.json`，或环境变量 `TMUX_WEB_PLUGIN_WORKBUDDY_CONFIG`（JSON）：

```json
{
  "model": "Deepseek-V4.1-Flash",
  "max_upload_mb": 100,
  "max_files": 10
}
```

- `model`：每次发送前确认/切换到这个模型，切不过去就报错不发送，避免
  默认模型漂移烧积分。注意免费模型可能是限时免费，过期后换一个。
  不设则用页面当前模型（状态栏会显示）。
- `python`：worker 用的解释器，默认与 TmuxWeb 相同。Playwright 装在
  别的 venv 里时指向那个解释器。
- `chromium_path`：用系统 Chromium 时填路径，跳过 Playwright 自带浏览器。
- `base_url`：默认 `https://www.workbuddy.ai/app?locale=zh-CN`，
  只允许 workbuddy.ai / workbuddy.cn 域名。
- `headed: true`：服务器有桌面时可开有头模式调试。
- `cdp_url`：控制外部真实 Chrome（见上 KasmVNC 方案），设了就不再自带浏览器。
- `proxy`：服务器出网要走代理时填，如 `http://127.0.0.1:7890`。

## 现在能做什么 / 不能做什么（MVP 边界）

能：建任务（带附件）、追问（带附件）、看对话与运行状态、停止、
登录接管、MCP 工具 `workbuddy_create_task / workbuddy_list_tasks /
workbuddy_task`（别的 agent 可以派活给 WorkBuddy）。

不能/未做：

- 任务列表只含经 TmuxWeb 创建/打开过的任务（本地注册表），网页里
  直接建的任务不会同步进来。
- 一个浏览器一个页面：同时只能盯一个任务的实时状态，其它任务在
  WorkBuddy 云端照常跑，打开时看结果。
- 对话内容是 DOM 抓取（消息块优先，抓不到退回整页文本），页面改版
  可能要跟。worker 把页面请求路径记在 `GET /api/workbuddy/netlog`
  （只记 host/path/方法/状态），后续换页面内部 API 时对照用。
- 产物文件下载、专家/技能/连接器选择、场景（办公/开发）切换还没做。

## 安全

- 所有接口要 TmuxWeb 登录；写接口还要同源 + 页面头（防 CSRF）。
- 登录 profile、上传暂存、任务注册表都在插件数据目录（0700），
  上传文件发送后即删暂存。
- 截图/输入转发等于远程控制这个浏览器，所以 `base_url` 锁死
  WorkBuddy 域名，不做通用远程浏览器。
