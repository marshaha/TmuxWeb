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
                            HStack(spacing: 6) {
                                ProgressView().controlSize(.small)
                                Text("等待你的输入…").foregroundStyle(.orange)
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
            composer
        }
        .task { await pollLoop() }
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
        VStack(alignment: .leading, spacing: 3) {
            Text(roleLabel)
                .font(.caption2.weight(.semibold))
                .foregroundStyle(roleColor)
            Text(rendered)
                .textSelection(.enabled)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
        .padding(10)
        .background(background, in: RoundedRectangle(cornerRadius: 10))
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
