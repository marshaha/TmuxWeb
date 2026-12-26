# muse-harness（外部浏览器发送）

Muse 自带浏览器被策略拦截 muse.ai；本 harness 在 macmini 上用
Playwright persistent profile 登录 muse.ai，默认走 **gateway 模式**：
evaluate 注入同目录 `muse-side-chat.js`（用户提供的解析方案，10 测试），
页面 gateway `chat.stream` + 新 session_id UUID 创建 side chat 原生
user 轮次，`sendSideChat` 续发，`sessions.list` 列举。回复捕获先探
history 类 gateway 方法（`sessions.history` 等候选，`probe` 枚举方法名），
DOM 文本 diff 兜底；权威核对仍走 Muse 侧 `chat.read_messages`。
旧 DOM 点击路径保留 `--mode dom`。凭据只在页面 gateway 内，不读不存。

## 存放与权限

- 代码：本目录；venv 在本目录 `.venv/`（不入库）。
- 登录态：`~/.muse-harness/profile/`（0700），只在本机，永不进
  仓库/日志。接口 token：`~/.muse-harness/token`（0600，自动生成）。
- 停用：`touch ~/.muse-harness/DISABLED` 立即拒绝发送与服务；
  彻底注销：删 `~/.muse-harness/profile/`。

## 一次性安装 + 登录（用户配合一次，macmini 上）

```bash
cd <本目录>
./install.sh
.venv/bin/python harness.py login
```

`login` 会弹出 Chrome 窗口打开 muse.ai；在窗口里完成登录，
看到聊天列表和输入框后回终端按回车，输出 `LOGIN_OK` 即完成。
之后登录态保存在 profile，失效时重跑 `login`。

## 验证与接口

```bash
.venv/bin/python harness.py status          # {"logged_in": true, "gateway": true, ...}
.venv/bin/python harness.py probe           # gateway 方法名 + history 候选
.venv/bin/python harness.py list            # side chat id/标题
.venv/bin/python harness.py create --text '注入原型测试：请只回复 原型OK'
.venv/bin/python harness.py send --session-id <id> --text '续发'
.venv/bin/python harness.py send --chat-title '直连·注入原型试验' --text '测试'
.venv/bin/python harness.py serve --bind 100.123.123.12 --port 8791
```

daemon 转发接口（tailnet 内，带 `X-Harness-Token` 头，token 读
macmini 的 `~/.muse-harness/token`）：

- `GET /health` → `{"ok": bool, "state": "ok|needs_login|gateway_down|disabled|error|unknown", "last_probe_at": epoch, "detail": "...", "probe_interval_s": 300}`
- keepalive：serve 每 `MUSE_HARNESS_PROBE_INTERVAL_S`（默认 300s，0 关闭）probe 登录态+gateway，gateway 掉线 reload 一次；`needs_login` 需人工 `harness.py login`。闲置失效时长未实测。
- `POST /send {"chat_title": "...", "text": "...", "timeout": 300}`
  （或 `{"session_id": "...", ...}`）→ `{"ok": true, "session_id": "...",
  "message_id": "...", "captured_new_text": "...",
  "capture_source": "sessions.history|dom-diff|null", "elapsed_s": 1.2}`

与现有 daemon 的接法（原型通过后）：通道 job 不再走 hook worker，
改由转发层按 channel→chat 标题调 `POST /send`，回复经
`chat.read_messages` 核对后写 outbox `<id>.done`，daemon 回传
TmuxWeb 不变。生产通道在试验 chat 验证通过前保持 hook 路径。

## 已知未验

- gateway history 方法名未实证：先 `probe`，再在试验 chat `create`
  验证 speaker=user、回复捕获与时延，生产通道验证前不动。
- muse.ai DOM 选择器为启发式首版（仅 --mode dom 兜底）。
- headless 发送可能触发风控；若被拦，`serve` 改有头模式再评估。
- 附件首版不支持（文本先行），后续走文件选择器上传。
