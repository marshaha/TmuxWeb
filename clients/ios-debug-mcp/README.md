# TmuxWeb iOS 远程调试 MCP

让放在局域网 / tailnet 可达环境里的 iOS 客户端可被远程直接分析调试：
App 内置只读 debug server（默认关），本目录是它的 stdio MCP 封装。

## 启用（设备上）

1. 打开 TmuxWeb → 设置 → 远程调试（MCP）→ 打开「远程调试服务（局域网 / tailnet）」。
   首次开启自动生成 token（也可手动生成/复制/轮换）。
2. 记下设备在局域网 / tailnet 里的地址（如 `192.168.x.y`，或 Tailscale App 里看形如 `100.x.y.z`
   或 `*.ts.net`）和 token。
3. 用完随时关开关：立即停监听、断开现有连接、终止在途请求，
   端口随即不可达。**每次启动 App 都回到关闭**，需手动重新开启
   （per-session 授权，不做重启自动恢复）。

## MCP 配置

```json
{
  "mcpServers": {
    "tmuxweb-ios-debug": {
      "command": "node",
      "args": ["/path/to/TmuxWeb/clients/ios-debug-mcp/server.mjs"],
      "env": {
        "TMUXWEB_IOS_DEBUG_HOST": "100.x.y.z",
        "TMUXWEB_IOS_DEBUG_TOKEN": "<从设置页复制>"
      }
    }
  }
}
```

可选 `TMUXWEB_IOS_DEBUG_PORT`（默认 8765；App 设置 → 系统 · MCP 调试端口可配避冲突，此处对齐）、
`TMUXWEB_IOS_DEBUG_TIMEOUT_MS`（默认 10000）。

## 工具（全部只读 GET）

| 工具 | 路由 | 内容 |
| --- | --- | --- |
| `ios_debug_list` | `GET /health` | 版本、uptime、请求计数、路由表 |
| `ios_debug_state` | `GET /state` | 版本/scene/当前表面与会话/canvas/键盘与焦点/cover/内存/最近网络摘要 |
| `ios_debug_read_logs` | `GET /logs?tail=N` | AppLog 最新脱敏行（决策链，无消息正文） |
| `ios_debug_perf` | `GET /perf` | PerfProbe 摘要（窗口 fps/hitch/worst、最近 10s flush、内存） |
| `ios_debug_network` | `GET /network?tail=N` | REST 决策链 method/path/status/ms/rid（无 query/header/body；WS 帧不记） |
| `ios_debug_screenshot` | `GET /screenshot` | 当前 key window PNG（**含屏幕上的用户内容**） |

`tail` 默认 200，钳制 1..2000。

## 安全边界

- **默认关**：不开启就没有监听、没有键盘观察者、零热路径开销；
  重启 App 回到关。
- **局域网 / tailnet 来源**（2026-12-29 用户放行局域网）：
  设备端逐连接校验来源地址，放行局域网（RFC1918
  `10/8`、`172.16/12`、`192.168/16`、IPv4/IPv6 链路本地、
  IPv6 ULA）与 tailnet（`100.64.0.0/10` CGNAT、
  `fd7a:115c:a1e0::/48` ULA，含 `::ffff:` 映射形式）；
  公网、loopback、无法解析的来源一律拒绝
  （fail-closed，403）。iOS 无法稳定绑定具体接口，所以
  监听在所有接口上、靠逐连接来源校验划界——**不要把
  8765 端口转发到公网**。
- **Bearer token**：32 字节随机、优先存设备 Keychain（AfterFirstUnlock）、常量时间比较；侧载丢 Keychain 时兜底 App 容器文件（CompleteUntilFirstUserAuthentication、排除 iCloud/iTunes 备份，弱于 Keychain），设置页「token 存储」明示实际位置与保护等级，轮换先清除旧兜底文件；
  设置页可复制/轮换，轮换后旧 token 立即失效。token 不进仓库、
  不进日志、不进错误信息；MCP 侧只从环境变量读，且拒绝把
  token 发往非局域网/tailnet 地址（`TMUXWEB_IOS_DEBUG_ALLOW_NON_TAILNET=1`
  仅供本地 mock 测试，生产不要设）。
- **只读**：非 GET 一律 405；没有写操作、没有输入注入、
  没有文件访问。
- **截图敏感**：`/screenshot` 返回当前屏幕像素，含用户内容；
  与其它路由同等门控（局域网/tailnet + token），但请只在需要定位
  视觉问题时调用，不要外传。
- **明文 HTTP**：tailnet 上保密性来自 WireGuard + token；
  局域网是明文，同网段设备能看到流量（含截图），只在
  可信网络开启，来源校验和 token 缺一不可。
- **关闭即停**：关开关取消 listener、断开所有现有连接、
  在途请求不再回包（generation 失效）；关后端口不可达
  （连接拒绝）是验收项。
- **限流与连接数上限**：并发连接上限 8，局域网/tailnet 来源超出回 429 `rate_limited`（不静默关闭），其它来源仍无回复 fail-closed；
  每来源固定窗口限流 120 请求/60s（含鉴权失败，防 token
  猜测），`/screenshot` 更严 20/60s。超限回 429
  `rate_limited` + `Retry-After`/`retry_after_s`；
  `/health` 暴露连接数、限流参数与 `rate_limited` 计数。
- **轮换断旧连接**：设置页轮换 token 时立即断开全部现有
  连接并使在途请求失效（listener 保持），旧 token 的连接
  不能继续用；新连接必须带新 token。
- **日志脱敏字段**（`/logs` 每行 `sanitizeLine`）：脱敏
  bearer token、`token/password/secret/api_key/authorization`
  的值、JWT 形态三段串，每行截断 600 字符。**仍敏感、
  不脱敏**：时间戳与事件名、pane/session/chat/host
  标识、request id/状态/耗时、键盘/焦点/canvas/cover
  状态、错误摘要。`/logs` 响应带 `redacted_fields` 与
  `sensitive_fields` 清单；不要把日志当无害文本外传。
  `/state` 同理含当前会话标识，`/screenshot` 含屏幕内容。
- **后台挂起错误分型**：App 在后台但进程未挂起时除
  `/health` 外回 503 `app_background`（health 带
  `application_state`）；进程被 iOS 挂起时无法回包，
  MCP 侧按连接结果分型：拒绝=
  `debug_disabled_or_suspended`、超时=
  `background_suspended_or_unreachable`、重置=
  `connection_reset`（关开关/轮换断连）、429=
  `rate_limited`、401/403 同名。错误码在消息
  `[code]` 与 `err.code` 上，提示带处置动作。

## 限度（如实说明）

- App 在后台时 iOS 可能挂起进程，debug server 随之无响应
  （分型见上）；前台/锁屏未挂起时可用。真机局域网/tailnet
  实连需在用户环境验收。
- `/network` 只记 REST 决策链（与 AppLog `[net]` 同源事实，
  但成功 GET 也记，环形保留最近 64 条）；WebSocket 帧不记。
- `/perf` 的窗口计数在探针关闭时为零值 + 说明；先在
  设置 → 诊断 打开 PerfProbe 再复现。
- 截图是 key window 的 `drawHierarchy` 快照：安全输入框、
  部分视频/DRM 内容可能空白，这本身也是定位信息。

## 测试

```sh
node --test test.mjs   # 工具单测 + stdio 集成（mock 设备）
```

Swift 纯逻辑（网段判定/鉴权/轮换/默认关）在
`clients/ios/Tests/main.swift` 第 12 组，macOS CI / #614 执行；
robo 回归由 `tests/test_ios_debug_server.py` 守接线并跑本目录单测。
