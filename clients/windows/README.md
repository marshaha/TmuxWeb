# TmuxWeb for Windows（方案，未开工）

C# + WinUI 3（Windows App SDK）。契约见 [../CONTRACT.md](../CONTRACT.md)。

- **UI**：WinUI 3 原生（NavigationView 侧栏 + Chat 页），
  跟随 Fluent / Mica。桌面端信息密度高于移动端：多 pane 分栏、
  键盘快捷键（Ctrl+数字跳 pane）是桌面专属增量。
- **网络**：HttpClient + ClientWebSocket；cookie 容器与 WS 共用，
  token 换 cookie 流程同契约。
- **终端**：WebView2 + xterm.js，**只隔离终端面**，复用仓库
  `web/vendor/xterm` 的版本。理由：WinUI 3 没有成熟原生 VT 控件
  （XtermSharp.WinUI 仍 alpha）；其余界面全原生。C# 侧持有 WS，
  经 WebView2 消息桥把字节喂给 xterm、把输入/resize 收回来。
  原生控件成熟后替换这一层，桥协议不变。
- **凭据**：Credential Locker（打包）/ DPAPI（非打包）。
- **通知**：Windows App SDK 本地通知 + 轮询；WNS 推送需商店
  身份，自用阶段不做。
- **打包**：MSIX（自签名侧载或商店），x64 + arm64。
- **里程碑**：P0 同移动端；桌面先行验证点是 WebView2 桥的
  输入延迟与 IME（中文输入法组合态不能被 xterm 吞掉）。
