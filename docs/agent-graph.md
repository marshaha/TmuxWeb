# 子 agent 调用图

agent 之间互相问（MCP 的 `ask_agent`）以前只在屏幕上留一行输出：谁问的、问到哪一步、
答完没有，全靠翻 pane。现在每次 ask 都记一条**父 → 子**的边。

## MCP 委派与回报

A 用 `send_agent` 给 B 安排任务时，用布尔字段 `return_result` 指定是否要回报。例如：

```json
{"target":"child#2","caller":"#7","text":"核对构建结果，完成后给出通过或失败的原因","return_result":true}
```

- 普通 HTTP MCP 和 stdio 下，`true` 自动登记委派并绑定 A 的原会话。工具立即返回 `call` 和 `return_state: "waiting"`。B 在原任务中提交最终结果后，服务将结果送回 A；用 `relay_tasks(pane="#7")` 查看状态。`received` 表示已在 A 的原会话记录中确认收到，`session_changed` 表示 A 已切换会话。
- 普通 HTTP MCP（含共享 Hub）的 `ask_agent`、`send_agent` 需要传发送方的 `caller`，例如 `old#32`。用 `list_agents` 查询编号。连接本机服务的 stdio 可从进程树识别当前窗格；专属于一个窗格的 stdio 客户端也可以设置 `TMUXWEB_CALLER=old#32`。共享 Hub 不应设置固定发送方。绑定设备的子节点路线自动使用授权记录中的来源。仅粘贴（`submit: false`）不能请求回报。
- `false` 或省略表示单向通知。单独设置 `delegate: true` 仍可登记任务。已有调用保持原语义。
- 受限设备路线的长任务可以同时传 `return_result: true` 和稳定的 `request_id`，由来源设备异步收取结果并投递给原会话。用 `relay_receipts` 查询签收情况。[配置与重连](federation.md#超过-240-秒的委派)
- 受限路线省略 `request_id` 时，`true` 会等待 B 的带标记回复，并通过**本次 MCP 调用**返回 `reply` 和 `return_state: "inline"`，默认等待 240 秒。需要指定等待时间时可使用 `ask_agent`。

## 记录什么

| 字段 | 含义 |
| --- | --- |
| `parent` | 发起方所在的 pane（MCP 客户端从自己的进程树反查 tmux pane；人/curl 直接调时为空） |
| `child` | 被问的 pane（relay 的 target，可以是 `#12` / `child#12`） |
| `question` / `reply` | 全文（各 2 万字符上限） |
| `status` | `running` / `ok` / `timeout` / `error` |
| `duration` | 从开始到结束的秒数 |

## 接口

    GET /api/agents/calls?pane=%4&limit=50    这个 pane 相关的调用（父边或子边都算），新的在前
    GET /api/agents/calls/{id}                单条全文（问 + 答）
    GET /api/agents/tree?pane=%4&depth=3      A→B→C 的树；成环时保留边、不再往下递归

## 界面

顶栏多一个「子 agent」按钮（分享按钮左边），点开是右侧抽屉：

* 每行：状态点（绿=已回复、黄=在等、橙=超时、红=失败）、被问的 pane、状态与耗时、问题首行；
* 点一行展开问/答全文（列表里只带 280 字预览，全文按需拉）；
* 只在这道抽屉打开时轮询（4 秒一次），关掉就不发请求。

## 边界

* 人直接 `curl /api/relay/ask` 时不带 `caller`，记录里 `parent` 为空 —— 图的根节点。
* 连目标都解析不出来（`#9999` 不存在）时不落记录：那时链路上什么都没发生。
* 同一对 pane 的多次调用是多条边，不合并（时间顺序有意义）。
* 数据在 `agent_calls.db`（`.gitignore` 已排除，`TMUX_WEB_CALLS_DB` 可改）。
