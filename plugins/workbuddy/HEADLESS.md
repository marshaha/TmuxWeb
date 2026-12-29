# WorkBuddy 的 HTTP/ACP 接口（从 Kasm Chrome 抓包整理）

浏览器里看到的“网页对话”，底层是 3 段纯 HTTP，不依赖任何页面 DOM。
`wb_http.py` 是落地实现，插件进程内直接调用（零浏览器、零常驻子进程）。

登录态不再靠浏览器保鲜。首选 headless 授权（`auth.py`，官方客户端
state 轮询）：`POST /v2/plugin/auth/state?platform=workbuddy-ai` 拿
authUrl，用户在自己浏览器完成三方授权，服务端轮询
`GET /v2/plugin/auth/token?state=`（pending code=11217）拿
access/refresh token，探活 `/console/account`（Bearer）通过才存
`token.json`（0600），到期经 `/v2/plugin/auth/token/refresh` 单飞
轮换（进程内锁 + `token.json.lock` 跨进程 flock 持锁刷新 + 回读
采纳外部轮换，防旧 RT 并发刷新吊销整个家族；对照开源
workbuddy2api）。auth 路径出站身份是官方桌面端三段式 UA
`WorkBuddy/<v> WorkBuddy AI/<v> CLI/<cli>`（版本可用
`TMUXWEB_WORKBUDDY_CLIENT_VERSION`/`TMUXWEB_WORKBUDDY_CLI_VERSION`
覆盖）+ 按 uid 稳定派生的 `X-Machine-ID`/`X-Session-ID`；console
网页 REST 仍浏览器 UA。兜底是用户导入的 cookie 存 `cookies.json`（0600，
`cookies.py`），每次站内 REST 响应的 `Set-Cookie` 经
`wb_http.request(on_set_cookie=...)` 回调合并回 store 并原子落盘；
GET 请求手动跟随同域 302 续期链逐跳收 `Set-Cookie`（过期网关
session 凭 Keycloak SSO cookie 静默换新），POST 重定向报 401。

* `wb_http.py` — REST + ACP 客户端：新建/获取会话、SSE 事件 + 消息拼接、模型目录、附件上传。
* `cookies.py` — cookie store：域名过滤、导入、Set-Cookie 保鲜合并、过期剔除。
* `auth.py` — headless 登录：state 申请/token 轮询/刷新/探活、token store、登录会话管理。
* `plugin.py` — 进程内 service：Conv 缓存、模型缓存、tasks.json 注册表、netlog 环形日志、21 条路由 + 3 个 MCP 工具。
* `HEADLESS.md`（本文件）— 端点、请求头、事件字段的记录，防接口变形。

## 0. 附件上传（headless，已实测）

    POST /console/as/support/presigned_url
    {"object_keys": ["uploads/<ms>-<rand>-<name>"]}
      → data.items[0] = {object_key, upload_url, download_url}

    PUT <upload_url>   Content-Type: <mime>    body = 文件字节   → 200

然后 session/prompt 的 prompt 数组和 _meta.codebuddy.ai.extra.sourceContentBlocks
里都放一个 resource_link 块（两处都放才被 sandbox 挂上）：

    {"type": "resource_link", "uri": download_url, "name": "<file>", "title": "<file>",
     "mimeType": "text/plain",
     "_meta": {"blockId": "block-<ms>-<rand>", "blockStatus": "completed",
               "attachmentTransport": "cloud",
               "displayAsContext": false, "displayAsPhrase": true, "displayText": "<file>",
               "fileName": "<file>", "filename": "<file>", "originalFilename": "<file>",
               "icon": "file", "mentionType": "file", "size": <bytes>, "timestamp": <ms>,
               "title": "<file>", "type": "file",
               "codebuddy.ai": {"mode": "craft", "model": "auto",
                                "attachmentAvailability": "available",
                                "originalUri": download_url}}}

模型文件落在 sandbox 的 /root/uploads/ 下（服务端生成路径），读附件直接用。

## 1. 新建对话

    POST https://www.workbuddy.ai/console/as/conversations/v2
    Cookie: www.workbuddy.ai 的 session（浏览器 cookie）
    Content-Type: application/json

    {"type":"cloud","prompt":"…","model":"deepseek-v4.1-flash","conversationOrigin":"agents",
     "addonSelection":{"version":1,"welcomeMode":"working","interactionMode":"craft"},
     "plugins":[{"name":"welcomemode-work","marketplace":"workbuddy-builtin"},
                {"name":"interactionmode-craft","marketplace":"workbuddy-builtin"},
                {"name":"prompt-common","marketplace":"workbuddy-builtin"}],
     "extraInfo":{"clientCreateRequestId":"cloud-create-<uuid>","traceId":"<uuid>"}}

返回 `data.session`：

    link   ACP 端点，https://<port>-<conversationId>.workbuddy.cloudagent-app.net/acp
    token  JWT（Bearer，expireAt 约 3 天）
    boxUrl / e2bDataEndpoint（沙箱文件接口，如 filesystem.Filesystem/ListDir）

已有对话拿同样的 link/token：`GET /console/as/conversations/<id>/session`。

## 2. ACP（JSON-RPC 2.0 over HTTP）

    GET  <link>   Accept: text/event-stream
         → 200，响应头 acp-connection-id: <uuid>，响应体是 SSE 事件流
    POST <link>   Authorization: Bearer <token>
                  acp-connection-id: <uuid>
                  x-teams-mode: true
                  Accept: application/json, text/event-stream
                  Content-Type: application/json       ← 缺了会 415
         → 202（空体）/ 200；
         406 = Accept 不对；400 = 缺 Acp-Connection-Id

方法（按浏览器发的顺序）：

    initialize            {protocolVersion:1, clientCapabilities:{…}}
    session/load          {sessionId:<cid>, cwd:"/workspace", mcpServers:[]}   (或 session/new)
    session/set_mode      {sessionId, modeId:"default"}
    session/set_model     {sessionId, modelId:"deepseek-v4.1-flash"}
    session/set_config_option  {sessionId, configId:"language"|"thought_level"|
                                "preMessageCompactPct"|"context_window", value:…}
    session/prompt        {sessionId, prompt:[{type:"text", text,
                             _meta:{codebuddy.ai:{mode:"craft", model}}}],
                           _meta:{codebuddy.ai:{extra:{sourceContentBlocks:[…]}}}}

## 3. SSE 事件

    data: {"jsonrpc":"2.0","method":"session/update","params":{"sessionId":…,"update":{…}}}

    update.sessionUpdate = "agent_message_chunk"     正文字符增量：update.content.text
                            "session_info_update"     状态（isSnapshot / isFinalStop 结束标记）
                            "config_option_update"    可用模型配置下发
    _codebuddy.ai/teams …                           队列 / message_started 等

模型目录来自 `session/load` 的 result.models._meta.codebuddy.ai.availableModels：
每项有 id / name / credits（"x0.34 credits" 之类）/ supportsImages / supportsReasoning …
→ 不打开网页也能拿到模型清单和倍率。

注意：`session/load` 会把历史消息的 agent_message_chunk 回放一遍，而且可能晚于
`session/prompt` 才到；只收本次 `"type":"message_started"` 之后的 chunk（Conv 消息拼接已处理）。

## 4. 已知边界

* token 约 3 天过期（每次 session_for 现取）；cookie 靠 Set-Cookie 合并保鲜，真过期后重新导入一次。
* 这些是站内接口，没有公开文档；形态可能变。
* 仍然消耗 credits（用 deepseek-v4.1-flash 目前 0.00x）。
