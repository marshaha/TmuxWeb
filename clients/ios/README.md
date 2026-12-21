# TmuxWeb for iOS

Swift + SwiftUI（iOS 17+），终端用 SwiftTerm。契约见
[../CONTRACT.md](../CONTRACT.md)，选型理由见 [../README.md](../README.md)。

## 构建

CI：`ci/ios.yml` 是 GitHub Actions workflow（macos runner、
模拟器目标、免签名编译）。Muse 的 GitHub App 没有 workflows
写权限，推不到 `.github/workflows/`；把该文件移到
`.github/workflows/ios.yml` 即激活，之后改 `clients/ios/**`
自动编译。

本地需要 Mac + Xcode 15+：

```sh
brew install xcodegen
cd clients/ios
xcodegen generate
open TmuxWeb.xcodeproj   # 选自己的签名 Team，真机运行
```

## 已实现（P0）

- 服务器配置：URL + API token（推荐）/ 登录密码；凭据存 Keychain；
  token 路径自动 `POST /api/session` 换 WS cookie。
- 主机/pane 列表：按主机分组、离线标记、本地搜索（编号/标题/路径）、
  20s 轮询刷新（与 Web 侧栏同节奏）、needs-you 铃铛计数。
- Chat：transcript 长轮询（sig/since/wait，增量追加）、发消息
  （`submitted:false` 不重发）、中断按钮、Markdown 行内渲染。
- 终端：SwiftTerm 原生渲染 + `/ws/terminal` 字节流、resize 同步、
  Esc/Tab/Ctrl/方向键扩展键栏、断线重连（重换 cookie）。
- needs-you 收件箱：列表 + 跳转到对应 pane。

## 未实现 / 下一步

- P1：菜单作答卡片（`/prompt` + `/prompt/choose` revision 流，
  APIClient 已备好）、文件浏览/上传、模型切换、完整 Markdown
  （代码块/表格）、收藏与最近。
- P2：APNs 推送（等服务端 `POST /api/devices/push-token`，
  见 CONTRACT.md 服务端缺口）、小组件、离线 transcript 缓存。
- App 图标：复用 `web/app-icon-512.png` 生成 asset catalog。
- ATS：当前只放行本地网络（局域网/Tailscale http）；公网入口走 https。

## 结构

```
TmuxWeb/
  App.swift          入口 + AppModel（配置状态）
  Models.swift       容忍未知字段的契约模型
  APIClient.swift    REST + WS，token/cookie 两条认证路径
  Keychain.swift     凭据存储 + ServerConfig
  Views/
    RootView.swift       配置页 / pane 列表 / 详情分段
    ChatView.swift       长轮询 Chat
    TerminalScreen.swift SwiftTerm 桥 + 扩展键栏
    NeedsYouView.swift   待处理收件箱
project.yml          XcodeGen 工程定义（.xcodeproj 不入库）
```
