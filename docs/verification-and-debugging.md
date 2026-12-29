# 功能验证与可调试性矩阵

原则（2026-12-26 用户原话）：所有开发功能必须经验验证且可调试，允许 debug 版本。
证据分四类不互相替代：单测/回归（robo 分片隔离全量）、编译（#614）、真机、PerfProbe 数字。
CI 绿只证明编译；模拟器截图不证明真机；单路径绿不推全绿（本地/远程、结构化/终端、Web/iOS 变体逐一验）。

基线：0.148.0。服务端 87 个 Python 测试文件约 1910 用例 + JS 241 + iOS 纯逻辑 35 条（FocusLogic）。

## 按域矩阵

| 域 | 验证证据 | 调试手段 | 缺口 |
|---|---|---|---|
| Chat | transcript/队列/乐观气泡单测；真机多轮 | 网络决策链日志（0.148）、500 脱敏详情、状态胶囊 PaneActivity | 长会话滚动真机帧率未签 |
| 终端 | mobile_terminal/位置协调单测；真机 Termius 形态 | 实时终端片段、WS 关闭码 4401/4404/4503 | ANSI 16 主题未对齐 SwiftTerm 默认 |
| ACP 多面 | kimi/agy/claude/codex 单测+隔离 peer 集成；队列/去重/seq/终端作答用例 | seq 事件日志保留 500、IPC events 补齐、caps multiface/attach 声明、终端镜像来源标注 | 真机三面共控未验；ACP steer 排队代替 |
| 模式切换 | interface 单测；切换锁/revision/409/blockers 用例；Kimi cache 实测 99% | GET mode eligible/reason/blockers、mode_changed 事件、不可切明说原因 | Claude cache 未测（robo 无 claude）；agy 运行中不可切 |
| Muse 直连 | muse_link 56 用例；双模式 E2E、附件/文件、scope/审计/心跳用例 | audit 查询保留 500、error code 帧、heartbeat_timeout reason、scope_source 暴露 | gateway 原生轮次未实证（macmini 登录待）；PerfProbe 真机数字缺 |
| 翻译 | translate 单测；harness 引擎 409/504 用例 | 失败保留草稿、控制消息绕过、引擎 picker | iOS picker 未列 DSH；真机未验 |
| 确认 | native_forms/position/approvals 单测；重试 2 次用例 | 页内卡、revision 票据核对、uncertain 禁重发、过期读时清理 | 真机确认链未全验 |
| 文件 | file_browser/transfer 单测；jail/穿越 422 用例 | 路径写进 prompt、sha 校验、路线切换 局域网/Tailscale/CF | 真机文件全操作未验 |
| 侧边栏 | sidebar_panes 单测；画布逻辑入 skill | 离线缓存标注、展开定位当前行 | 正文搜索不查 harness；历史分页缺 |
| 设置 | settings 单测；默认界面 prefs 同步 | 诊断页 PerfProbe 开关、日志一键上传+编号复制（0.148） | archive 顶栏入口缺 |
| 远程主机 | remote_hosts 单测；transport parity 用例（本批新增，feat/verify-debug-gaps 扩展至全签名面+caps 声明） | SSHRunner 签名对齐、500 详情、网络日志 | 远程变体曾漏验致 500（0.148 修）；子节点真机未验 |
| 网络 | client_logs 单测；500 脱敏详情用例 | iOS 网络决策链：方法/路径/状态/耗时/错误（无 query/header/body） | 成功 GET 仅 >2s 记录；服务端请求日志无统一 request_id |
| 性能 | PerfProbe 埋点；状态隔离/Equatable/实色气泡 | 帧直方图/hitch/input-to-vsync/body 计数，10s 汇总进日志 | 无真机帧率数字，不签验收 |
| 白屏 | FocusLogic 35 条纯逻辑用例进 CI；日志逐行脱敏保留最新 | 键盘 frame/first responder/canvas/scene/rotation/sheet 埋点；一键上传 | 真机 0.143/0.144 后未复现确认 |

## 调试手段清单

- iOS 诊断日志：本地滚动 512KB、逐行脱敏、保留最新 256KB、上传前 flush；设置一键上传返回编号（点按复制）；含 scroll/键盘/焦点/画布/场景/旋转/sheet/网络决策链。
- PerfProbe：默认关，设置→诊断开；帧/hitch/input 延迟/body 计数/内存，signpost。
- 服务端：未处理异常返回脱敏可读详情并记 traceback；client-logs 落盘按编号取。
- Muse 插件：audit、scope、heartbeat、error code、seq。
- ACP：seq 事件、caps 声明、终端镜像。
- debug 版本允许：需要时出带额外埋点的 debug 包，不等正式版。

## 缺口优先级

1. 真机验收债：0.108.24–0.148 各批端到端（流畅度、ACP 三面、模式切换、附件路径、确认卡、#54 重发）。
2. PerfProbe 真机数字（M1–M6/D1–D6 矩阵），性能不签验收的根。
3. gateway 原生轮次实证（macmini 登录 → probe → 试验 chat）。
4. 服务端统一 request_id 贯穿日志与 500 响应，客户端网络行带同一 id。
5. 变体 parity 自动化：transport 全签名面（本地/SSH/子节点/Agent/Courier）+ caps 声明（pane/muse/dsh/daemon/Web 模板/iOS 解码、multiface 三分支）已自动化（test_transport_parity/test_caps_parity，修复前代码 5 红 1 错）；余错误码表、Web/iOS 入口差集定期跑。
6. APNs/widget 签名前提；PR #50 flaky 合并。
