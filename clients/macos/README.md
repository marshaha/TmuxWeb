# TmuxWeb for macOS（方案，未开工）

Swift + SwiftUI/AppKit。契约见 [../CONTRACT.md](../CONTRACT.md)。

- **与 iOS 的关系**：独立工程、独立代码（按「不共享代码」原则），
  只共用第三方库 SwiftTerm（AppKit 前端）。模型/API 层照契约
  重写一遍是刻意的——桌面交互（多窗口、菜单栏、快捷键）与
  iOS 分叉得很快，共享层会变成双边的约束。
- **UI**：SwiftUI `NavigationSplitView` 三栏（主机/pane、Chat、
  终端或文件），AppKit 补菜单与窗口行为；菜单栏常驻
  needs-you 计数（MenuBarExtra），全局快捷键唤出。
- **终端**：SwiftTerm AppKit `TerminalView`，WS 字节流同契约；
  桌面键盘无扩展键栏需求，重点是选字复制与链接点击。
- **凭据**：Keychain；token 优先。
- **通知**：本地通知 + 轮询即可（桌面常开）；APNs 等服务端端点
  后与 iOS 一起接。
- **打包**：DMG 直装（Developer ID 公证）优先，Mac App Store 后置
  （沙盒对本地网络/Tailscale 地址要额外 entitlement 说明）。
- **里程碑**：P0 同移动端 + 三栏布局；先行验证点是多窗口下
  同一 pane 的终端连接互斥（连终端会 resize tmux window，
  第二个窗口应降级为只读抓屏流 `/ws/panes`）。
