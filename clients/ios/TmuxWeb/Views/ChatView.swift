import SwiftUI

struct ChatView: View {
    let client: APIClient
    let pane: Pane

    @State private var messages: [ChatMessage] = []
    @State private var signature: String?
    @State private var waiting = false
    @State private var draft = ""
    @State private var error: String?
    @State private var sending = false
    @State private var queueItems: [QueueItem] = []
    @State private var showAnswer = false
    /// Revision/title of the last auto-presented question, so
    /// dismissing the sheet does not immediately reopen it; a new
    /// question (different key) presents again.
    @State private var presentedKey: String?

    var body: some View {
        VStack(spacing: 0) {
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 12) {
                        ForEach(messages) { message in
                            MessageRow(message: message)
                                .id(message.id)
                        }
                        if waiting {
                            // waiting=true means the agent is mid-turn
                            // (busy), not that it needs the user.
                            HStack(spacing: 6) {
                                ProgressView().controlSize(.small)
                                Text("忙碌中…发送将自动入队").foregroundStyle(.blue)
                            }
                            .font(.caption)
                        }
                    }
                    .padding()
                }
                .onChange(of: messages.count) {
                    if let last = messages.last {
                        withAnimation { proxy.scrollTo(last.id, anchor: .bottom) }
                    }
                }
            }
            if let error {
                Text(error).font(.caption).foregroundStyle(.red)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal)
            }
            if !queueItems.isEmpty {
                queueBar
            }
            composer
        }
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                Button {
                    showAnswer = true
                } label: {
                    Image(systemName: "questionmark.bubble")
                }
                .accessibilityLabel("检查待作答提问")
            }
        }
        .sheet(isPresented: $showAnswer) {
            PromptCardView(client: client, pane: pane) {
                Task { await refreshQueue() }
            }
        }
        .task { await pollLoop() }
        .task { await pollQueue() }
        .task { await pollAnswerState() }
    }

    /// Pending queued messages: delete, or steer (interrupt + send now).
    private var queueBar: some View {
        VStack(alignment: .leading, spacing: 6) {
            ForEach(queueItems) { item in
                HStack(spacing: 8) {
                    Image(systemName: item.mode == "steer" ? "bolt.fill" : "clock")
                        .foregroundStyle(item.mode == "steer" ? .orange : .secondary)
                    VStack(alignment: .leading, spacing: 1) {
                        Text(item.text ?? "").lineLimit(2)
                        Text(queueCaption(item))
                            .font(.caption2).foregroundStyle(.secondary)
                    }
                    Spacer()
                    if item.mode != "steer" {
                        Button("立刻发") { steer(item) }
                            .font(.caption)
                    }
                    Button(role: .destructive) {
                        delete(item)
                    } label: {
                        Image(systemName: "trash")
                    }
                    .accessibilityLabel("删除排队消息")
                }
                .font(.caption)
            }
        }
        .padding(.horizontal)
        .padding(.vertical, 8)
        .background(Color.secondary.opacity(0.06))
    }

    private func queueCaption(_ item: QueueItem) -> String {
        var parts = [item.mode == "steer" ? "打断并立刻发送" : "排队中"]
        if let state = item.state, state != "pending" { parts.append(state) }
        if let error = item.error, !error.isEmpty { parts.append(error) }
        return parts.joined(separator: " · ")
    }

    private var composer: some View {
        HStack(alignment: .bottom, spacing: 8) {
            TextField("发消息到 #\(pane.number.map(String.init) ?? pane.id)…",
                      text: $draft, axis: .vertical)
                .lineLimit(1...5)
                .textFieldStyle(.roundedBorder)
            Button {
                Task { try? await client.interrupt(pane: pane) }
            } label: {
                Image(systemName: "stop.circle")
            }
            .accessibilityLabel("中断当前回合")
            Button {
                send()
            } label: {
                Image(systemName: "arrow.up.circle.fill").font(.title2)
            }
            .disabled(sending || draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
        }
        .padding(10)
        .background(.bar)
    }

    private func send() {
        let text = draft
        draft = ""
        sending = true
        Task {
            do {
                if waiting {
                    // Agent is mid-turn: queue instead of pasting into
                    // a busy TUI; the server sends at turn end.
                    try await client.enqueue(pane: pane, text: text)
                    error = nil
                    await refreshQueue()
                    sending = false
                    return
                }
                let resp = try await client.sendInput(pane: pane, text: text)
                if resp.submitted == false {
                    // Pasted but Enter is being retried server-side.
                    // Do NOT resend; the text already arrived.
                    error = "已粘贴，服务器正在重试发送…"
                } else {
                    error = nil
                }
            } catch {
                self.error = error.localizedDescription
                draft = text
            }
            sending = false
        }
    }

    private func refreshQueue() async {
        if let items = try? await client.queue(pane: pane) {
            queueItems = items
        }
    }

    private func pollQueue() async {
        while !Task.isCancelled {
            await refreshQueue()
            try? await Task.sleep(for: .seconds(4))
        }
    }

    private func delete(_ item: QueueItem) {
        Task {
            do {
                try await client.deleteQueueItem(pane: pane, item: item)
                await refreshQueue()
            } catch {
                self.error = error.localizedDescription
            }
        }
    }

    private func steer(_ item: QueueItem) {
        Task {
            do {
                try await client.steerQueueItem(pane: pane, item: item)
                await refreshQueue()
            } catch {
                self.error = error.localizedDescription
            }
        }
    }

    /// Watch the status sweep for this pane; when it flips to
    /// needs-input / a pending prompt, present the answer sheet
    /// (once per distinct question).
    private func pollAnswerState() async {
        while !Task.isCancelled {
            if let rows = try? await client.paneStatuses(),
               let mine = rows.first(where: { $0.id == pane.id }) {
                if mine.wantsAnswer {
                    let key = mine.prompt?.revision ?? mine.prompt?.title ?? "needs-input"
                    if key != presentedKey && !showAnswer {
                        presentedKey = key
                        showAnswer = true
                    }
                } else {
                    // Resolved: the next question may reuse the key.
                    presentedKey = nil
                }
            }
            try? await Task.sleep(for: .seconds(9))
        }
    }

    /// Long-poll loop per CONTRACT.md: sig + since + wait.
    /// Unchanged stubs cost a few dozen bytes; incremental responses
    /// append; anything else replaces the list.
    private func pollLoop() async {
        while !Task.isCancelled {
            do {
                let resp = try await client.transcript(
                    pane: pane, signature: signature,
                    since: messages.last?.id, wait: 20)
                signature = resp.signature ?? signature
                waiting = resp.waiting ?? waiting
                if resp.unchanged == true {
                    // Held server-side (long_poll) or instant stub for
                    // a remote pane — throttle the latter.
                    if resp.longPoll != true {
                        try? await Task.sleep(for: .seconds(2))
                    }
                } else if resp.incremental == true, let new = resp.messages {
                    let known = Set(messages.map(\.id))
                    messages.append(contentsOf: new.filter { !known.contains($0.id) })
                } else if let full = resp.messages {
                    messages = full
                }
                error = nil
            } catch is CancellationError {
                return
            } catch {
                self.error = error.localizedDescription
                try? await Task.sleep(for: .seconds(3))
            }
        }
    }
}

struct MessageRow: View {
    let message: ChatMessage

    var body: some View {
        if message.isSystemNotice {
            // status / interaction rows: centered system capsule.
            HStack {
                Spacer()
                Text(message.text ?? message.kind ?? "")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .multilineTextAlignment(.center)
                    .padding(.horizontal, 10).padding(.vertical, 4)
                    .background(.quaternary, in: Capsule())
                Spacer()
            }
        } else {
            VStack(alignment: .leading, spacing: 3) {
                HStack(spacing: 6) {
                    Text(roleLabel)
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(roleColor)
                    if message.failed == true {
                        Label("失败", systemImage: "exclamationmark.triangle.fill")
                            .font(.caption2)
                            .foregroundStyle(.red)
                    }
                }
                Text(rendered)
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
                if message.turnFinal == true {
                    Divider().padding(.top, 4)
                }
            }
            .padding(10)
            .background(background, in: RoundedRectangle(cornerRadius: 10))
            .overlay {
                if message.failed == true {
                    RoundedRectangle(cornerRadius: 10)
                        .strokeBorder(Color.red.opacity(0.5))
                }
            }
        }
    }

    private var roleLabel: String {
        switch message.role {
        case "user": return "你"
        case "assistant": return "助手"
        case "tool": return "工具"
        default: return message.role ?? "—"
        }
    }

    private var roleColor: Color {
        message.role == "user" ? .blue : .secondary
    }

    private var background: Color {
        message.role == "user" ? Color.blue.opacity(0.08) : Color.secondary.opacity(0.06)
    }

    /// Inline Markdown via AttributedString. Code fences and tables
    /// render as plain text for now; a full Markdown renderer is P1
    /// (evaluate swift-markdown / MarkdownUI then).
    private var rendered: AttributedString {
        let text = message.text ?? ""
        return (try? AttributedString(
            markdown: text,
            options: .init(interpretedSyntax: .inlineOnlyPreservingWhitespace)))
            ?? AttributedString(text)
    }
}
