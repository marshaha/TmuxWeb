# TmuxWeb for Linux（方案，未开工）

Rust + GTK4/libadwaita，终端用 VTE。契约见 [../CONTRACT.md](../CONTRACT.md)。

- **UI**：gtk4-rs + libadwaita（AdwNavigationSplitView 三栏），
  跟随 GNOME HIG。KDE 用户也能跑，观感以 GNOME 为准；
  Qt 方案因 Konsole 部件耦合 KDE 运行时不选。
- **终端**：VTE（`vte4` crate，GNOME Terminal 的引擎）。
  VTE 的 feed API 吃字节流，与 `/ws/terminal` 天然对齐；
  输入走 `commit` 信号收回。五端里终端质量最高的一端。
- **网络**：reqwest（REST）+ tokio-tungstenite（WS），
  serde 容忍未知字段；长轮询同契约。
- **凭据**：libsecret（Secret Service，GNOME Keyring/KWallet）。
- **通知**：桌面通知（org.freedesktop.Notifications）+ 轮询；
  无推送通道，也不假装有。
- **打包**：Flatpak 优先（Flathub 或自建 repo），AppImage 兜底；
  不做各发行版原生包。
- **里程碑**：P0 同移动端；先行验证点是 VTE 在 Flatpak 沙盒里
  的字体/输入法（fcitx5 Wayland）与剪贴板。
