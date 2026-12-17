# WorkBuddy 的 HTTP/ACP 接口（从 Kasm Chrome 抓包整理）

浏览器里看到的“网页对话”，底层是 3 段纯 HTTP，不依赖任何页面 DOM。
`wb_http.py` 是落地实现（worker 的 create/send/task/stop/models/model 全走它），
`wb_headless.py` 是最早的单文件原型。

worker 现在只剩两件事用浏览器：从 Chrome 上下文取/保鲜 cookie（`cookie_header`），
以及 screen/input 这类人工看页面用的功能。对话和附件上传都不再翻页。

* `wb_http.py` — REST + ACP 客户端：新建/获取会话、SSE 事件 + 消息拼接、模型目录、附件上传。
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
`session/prompt` 才到；只收本次 `"type":"message_started"` 之后的 chunk（wb_headless 已处理）。

## 4. 已知边界

* token 约 3 天过期；cookie 由浏览器会话保持，过期后要重新从 Kasm Chrome 取一次。
* 这些是站内接口，没有公开文档；形态可能变。
* 仍然消耗 credits（用 deepseek-v4.1-flash 目前 0.00x）。
