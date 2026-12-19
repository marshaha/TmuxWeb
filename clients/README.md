# TmuxWeb 原生客户端

基线：`main` @ `b5a4d5f`（Release 0.92.5，2026-12-16）。本目录在
`clients/native-ios` 分支上开发，不动服务端与 Web 端。

## 原则：共享契约，不共享代码

五个平台各写各的原生实现，只共享一份东西：[CONTRACT.md](CONTRACT.md)
（认证方式、核心接口、字段形状、终端 WS 协议、长轮询语义）。
理由：

- TmuxWeb 的重心是 Chat + 终端 + needs-you 审批。这三件事在每个平台上
  的最优实现完全不同（终端组件、键盘/IME、推送、后台限制），跨平台
  框架恰好在这三处最弱——Flutter 版已于 PR #5 删除，不再走回头路。
- 服务端 API 已经是完整的客户端契约：token 认证、`/api/session`
  换 cookie 给 WS 用、transcript 长轮询（sig/since/wait）、
  `/ws/terminal` 裸 PTY 字节流。原生端不需要服务端为它改协议，
  只缺推送注册一个端点（见 CONTRACT.md「服务端缺口」）。
- 每平台独立发版、独立跟随系统设计语言；某一平台停更不拖累其他。

## 平台选型

| 平台 | 语言 / UI | 终端组件 | 凭据存储 | 推送 | 打包 |
|---|---|---|---|---|---|
| iOS | Swift + SwiftUI（iOS 17+） | SwiftTerm（MIT，UIKit `TerminalView`） | Keychain | APNs（待服务端端点） | TestFlight → App Store |
| Android | Kotlin + Jetpack Compose | Termux `terminal-emulator`+`terminal-view`（Apache-2.0，非 GPL 的 app 本体） | Keystore / EncryptedSharedPreferences | FCM（待服务端端点） | APK 直装 / Play |
| Windows | C# + WinUI 3（Windows App SDK） | WebView2 + xterm.js（仅终端面，复用 `web/vendor/xterm`） | Credential Locker / DPAPI | WNS 或轮询 | MSIX |
| macOS | Swift + SwiftUI/AppKit | SwiftTerm（AppKit `TerminalView`） | Keychain | APNs / 本地通知 | DMG / Mac App Store |
| Linux | Rust + GTK4/libadwaita | VTE（`vte4` crate） | libsecret | 桌面通知（轮询） | Flatpak |

选型说明：

- **iOS / macOS 用 SwiftTerm**：纯 Swift、MIT、iOS/macOS 双前端，
  是 Apple 平台上最成熟的嵌入式 VT/xterm 实现。注意上游已出 2.0 API，
  本工程钉 1.x（`upToNextMajor from 1.0.0`），升级 2.0 时单独适配。
  两端代码各自独立（不做共享 Swift 包），只借同一个第三方库。
- **Android 用 Termux 的两个库**：`terminal-emulator` 与 `terminal-view`
  是 Apache-2.0（GPL 的是 Termux app 本体，不引入）。它们是 Android 上
  事实标准的终端实现（256 色、鼠标、alternate screen、reflow、选字）。
  上游 `TerminalSession` 是 final 且绑本地 shell，远程 PTY 需要
  vendor 进仓库改一层（已有先例这么做），见 android/README.md。
- **Windows 终端面用 WebView2+xterm.js**：WinUI 3 没有成熟的原生 VT
  控件（XtermSharp.WinUI 仍是 alpha）；Web 端已 vendor xterm，
  终端面隔离在 WebView2 里、其余全原生，是当前最稳的组合。
  等原生控件成熟再换，接口面不变。
- **Linux 用 GTK4+VTE**：VTE 是 GNOME Terminal 的引擎，质量与
  维护都无可替代；libadwaita 给原生观感。Qt/Konsole 部件耦合 KDE
  运行时，不选。

## 目录

- `CONTRACT.md` — 五端共享的 API 契约（先读这个）
- `ios/` — iOS 客户端（本分支首个落地实现）
- `android/` `windows/` `macos/` `linux/` — 各平台方案与里程碑，
  按同一契约逐个落地

## 功能分期（每平台一致）

1. **P0**：服务器配置（URL + token/密码）、主机/pane 列表、Chat
   （transcript 长轮询、发消息、中断）、needs-you 列表与作答、终端。
2. **P1**：文件浏览/上传下载、模型切换、搜索、收藏/最近、分享链接。
3. **P2**：推送（依赖服务端端点）、小组件/菜单栏、离线缓存 transcript。
