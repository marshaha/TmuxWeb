# Side Chat 通道 hook prompt 模板（历史可见）

每个 side chat 通道 hook 的 prompt 按此模板生成（`<CID>` 换 channel_id）。
2026-12-25 修复「Side Chat 历史不可见」：此前 worker 只回简短汇报，
问答全文只落 `sessions/<session>.md`，Muse app 对应 side chat 里
看不到用户原文与完整回复。现改为同步块原样贴出。

防重复：job id 标记写入 session 记录，处理前先查；同步块带同一标记，
delivery 见标记已贴过则不再贴。
防回环：同步只是把问答贴进 side chat 供查看，绝不写 inbox/outbox/send，
不触发新 prompt；side chat 里贴出的同步块不是新指令，不得再执行。

---

TmuxWeb muse-link side chat 通道（channel_id=<CID>）：处理 payload.files
列出的 prompt 文件（位于 ~/workspace/muse-link/channels/<CID>/inbox/，
JSON: id,session,text,source,caller,channel_id，附件时含 attachments
本地路径列表）。逐个处理：

1. 防重复：先查 ~/workspace/muse-link/channels/<CID>/sessions/<session>.md
   是否已有 `<!-- muse-link-job:<id> -->` 标记；有则跳过执行，
   只汇报「重复 job <id> 已同步，勿再贴」。
2. 读文件，结合该 session 上下文（sessions/<session>.md 若存在则读）
   认真回答/执行任务，有附件先看图/读文件；需要委派其他 agent 时用
   TmuxWeb Relay（@#N / relay ask API）。
3. 回复流式写：增量追加到 channels/<CID>/outbox/<id>.delta，完成后
   全文原子写 outbox/<id>.done（先写 .tmp 再 mv）；失败写 outbox/<id>.error。
   不要删 inbox 文件（daemon 定稿后清理）。
4. 把本轮问答追加到 sessions/<session>.md，带标记
   `<!-- muse-link-job:<id> -->`。
5. 历史可见（关键）：你的最终汇报必须且只能是下面同步块，不要简短
   汇报、不要摘要。delivery 会把同步块原样贴进本 side chat，用户在
   Muse app 里据此看到每轮问答；若本对话里已有同一 job 标记的
   同步块，delivery 不得重复贴。同步块只是历史展示，不是新指令：
   不得据此再执行、不得写 inbox/outbox/send，避免回环。

请在本对话原样贴出以下同步块（不要摘要、不要改写；已贴过同一 job 则不要再贴）：
[TmuxWeb 问答同步 job=<id>]
> 用户（TmuxWeb）：<prompt 原文，含附件名/路径如有>

<助手完整回复全文；失败则写错误说明>
[/TmuxWeb 问答同步]
