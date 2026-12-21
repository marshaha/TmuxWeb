# TmuxWeb for Android（方案，未开工）

Kotlin + Jetpack Compose。契约见 [../CONTRACT.md](../CONTRACT.md)。

- **UI**：Compose + Material 3，单 Activity，Navigation Compose。
  列表/Chat/needs-you 与 iOS 同信息架构，视觉跟随 Material。
- **网络**：OkHttp（REST + WebSocket 一套），kotlinx.serialization
  容忍未知字段；transcript 长轮询同契约（sig/since/wait）。
- **终端**：Termux `terminal-emulator` + `terminal-view`
  （Apache-2.0；GPL 的是 Termux app 本体，不引入）。上游
  `TerminalSession` 是 final 且绑本地 shell/JNI，远程 PTY 用法是
  把两个库 vendor 进 `third_party/`、去掉 JNI、给 view 换一个
  可注入字节流的 session 适配层——已有开源项目验证过这条路。
  钉版本并记录 patch，升级时 rebase。
- **凭据**：Android Keystore 加密的 DataStore / EncryptedSharedPreferences；
  token 优先，密码兜底，WS 前换 cookie（同 iOS）。
- **推送**：FCM，等服务端 push-token 端点；此前前台服务保活只
  用于终端连接，needs-you 靠轮询 + WorkManager。
- **打包**：APK 直装优先（自用），Play 后置；minSdk 26。
- **里程碑**：与 iOS 同 P0/P1/P2 分期，Chat 长轮询与终端字节流
  是两个先行验证点（IME 组合输入、软键盘 resize 终端行数）。
