# Relay 窗格任务

以同一台 TmuxWeb 的 SQLite 任务记录为准。发起方在首次请求前生成唯一的 `request_id` 并保存，网络中断后用原号和原参数重试。跨服务器的窗格可以是目标，读写任务要回到建单的 Relay。例如通过同一个 MCPHub 的 `tmuxweb_*` 工具操作。客户端若缓存了工具列表需重新连接。

| MCP 工具 | HTTP | 用法 |
| --- | --- | --- |
| task_create | POST /api/relay/tasks | target、question、request_id。共享 MCP 还需 caller。返回 queued，不等待执行 |
| ask_agent | POST /api/relay/ask | 同上，max_wait=0 立即返回，单次等待上限 15 秒，忙时直接返回队列状态 |
| task_status | GET /api/relay/tasks/{request_id} | 按原号查询，仍在进行时每隔数秒再查 |
| task_heartbeat | POST /api/relay/tasks/{request_id}/heartbeat | 可选。执行方凭 receipt 显式接单或报告进度，服务端自动探测活性 |
| task_finish | POST /api/relay/tasks/{request_id}/finish | 执行方凭 receipt 回写终态和 exit_code。完全相同的重试安全 |

HTTP 使用管理员认证。路径里已有编号时请求体不再传编号。MCP 回写同时传 request_id 和 receipt。编号允许 1 至 80 位英文、数字、下划线、短横线。外部机器人须同时传原始 `chat_id`（见[多会话接入](bot-http.md)），任务编号保留 8 位下限，使用原有 Bot 凭据、已获 ask_agent 授权的直属目标和 /bot/{name}/api/relay/{tool} POST 接口。Bot 只能读自己的任务，撤权后无法继续读取。主机签名授权、只读分享、无窗格的插件对话和外部机器人作为收件方的信箱仍按各自的专用协议工作。

## 发起方

```sh
# 先按部署配置设置 TMUXWEB_URL、TMUXWEB_TOKEN。新任务换一个编号。
python3 relay_client.py ask '#614' '请编译并回写原始错误或产物' --request-id build-20261228-01 --max-wait 30
python3 relay_client.py status build-20261228-01
python3 relay_client.py wait build-20261228-01
```

CLI 会在建单前将编号打印到标准错误。ask 和 wait 默认持续等待。退出码 3 表示本次等待到期，JSON 带有 still-running。成功退出 0，失败和取消退出 1。已有调用记录仍可用 result 查询。使用 --caller 或 TMUXWEB_CALLER 标明发起窗格以便自动回传。发起方没有可绑定的原会话时，请用编号查询。

## 执行方

从目标窗格收到的任务提示取出编号和一次任务专用的 receipt，凭据只用于该任务，不放入普通回复。使用 MCPHub 时可直接调用以下工具。示例中的占位符请替换成实际值。

```json
{"name":"tmuxweb_task_heartbeat","arguments":{"request_id":"build-20261228-01","receipt":"<receipt>"}}
{"name":"tmuxweb_task_finish","arguments":{"request_id":"build-20261228-01","receipt":"<receipt>","status":"failed","exit_code":2,"error":"原始编译错误\n"}}
```

执行机也可用同一 Relay 的 CLI，先在受信环境设置 TMUXWEB_TASK_RECEIPT。按实际结果选择一条 finish。仅 CLI 在本机流式计算产物 SHA-256，MCP 传入的哈希由执行方计算并声明，服务端只校验格式。

```sh
python3 relay_client.py heartbeat "$rid"
python3 relay_client.py finish "$rid" succeeded --exit-code 0 --artifact ./out/app.ipa
python3 relay_client.py finish "$rid" failed --exit-code 2 --error - < build.err
python3 relay_client.py finish "$rid" cancelled --exit-code 130 --error '执行端收到中断'
```

成功的普通问答用 reply 和 exit_code=0。兼容旧客户端在专用标记后写完整的 JSON 答案，纯文字标记只代表回答已收到。构建请使用结构化结果。错误原文最多 500000 个字符，超限请求拒绝写入。外部机器人信箱保留完整正文，领取后仍可用原编号查询 task_status。

## 队列与回执

0.228.0 起重新连接 MCP 可读取初始化指令。队首投递后，服务端复用回执扫描，按绑定会话和最后一条用户消息中的任务标识核对执行方活动。任务状态提供探测时间 `probed_at`、最近活动时间 `last_active_at` 和 `probe_state`（active、idle、unverified、session_changed、unavailable）。仅有输入、会话切换或其他任务活动不能延续活性。探测不会合成执行方心跳，无法证明外部编译进度。任务终态仍需执行方提交结果。

同一目标按创建顺序处理。通过 MCP 或 HTTP 查询时，`queue_position` 从 1 开始，0 表示已离队。排在后面的任务可见 `blocking_reason` 为 `earlier_task` 或 `earlier_task_stale`，不会获得前序请求的编号、内容或调用者信息。队首的 `awaiting_receipt` 表示已投递但未收到心跳或结果，`stale_receipt` 和 `stale_heartbeat` 表示等待过久。超时后继续查询原编号，避免重复构建。

执行方可以在 `reply` 中传递字符串、对象或数组。服务端将结构化答复序列化为 JSON 字符串，保持原客户端兼容。可选的 `notes` 和 `status_file` 是文本元数据，服务端不会读取该路径。其余字段仍严格校验。若无法使用工具，在原对话发送以任务专属标记开头的单条 JSON 回复。过期后服务端最多回查最近 500 条消息，只认绑定会话的助手回复。标记内若附带 `request_id` 和 `receipt`，它们必须与任务匹配。格式无效时会提示 `invalid_receipt`，执行方可重新提交正确回执，无需重跑任务。

## 故障处理

- queued 且 delivery=pending 表示等待投递。submitted 表示已发出，等待执行方接单。最近一次执行方心跳、服务端确认的活动或投递距今超过 300 秒会标 stale，不会自动失败或重新派发。
- 同目标按入队顺序处理。若投递瞬间断线，dispatching 或 uncertain 表示需要核对原窗格。为避免重复执行，系统不会自动重发。原执行方仍可凭 receipt 回写。
- 终态为 succeeded、failed 或 cancelled。结束后自动进入原发起会话的回传流程，return_state 可查。外部机器人领取信箱通知后直接读取完整 reply 或 error，旧通知缺正文时按原 chat_id 和 request_id 调用 task_status。文件回传见[外部机器人协议](bot-http.md)。
- 新进程或新对话不会接收旧会话的回传。无有效回写时任务保持未结束，不从普通终端文字推断编译成功或失败。
