import SwiftUI
import UIKit
import WebKit

/// Imported share chats: list, import (browser verification),
/// delete, and a read / speak message page per chat.
///
/// Verification mirrors the web flow in web/hosts.html: the
/// owner's "<shareurl>/import" endpoint only accepts a form
/// POST carrying state + relay_proof (a GET is a 405), and it
/// reads the importer origin from the Origin header to bounce
/// the confirmation back to "<origin>/api/imported-chats/confirm".
/// SFSafariViewController can only GET, so the form is submitted
/// from a WKWebView page whose base URL is this server's origin,
/// exactly like the hosts page submits it. The owner page then
/// auto-forwards the confirmation (share-import.html), or asks
/// for the share password first; either way the user closes the
/// sheet and taps 完成导入, which calls finish.
struct ImportedChatsView: View {
    let api: APIClient

    @State private var chats: [ImportedChat] = []
    @State private var error: String?
    @State private var loading = false
    @State private var showingImport = false
    @State private var deleting: ImportedChat?

    var body: some View {
        List {
            if let error {
                Text(error).foregroundStyle(.red)
            }
            if chats.isEmpty && !loading {
                Text("暂无导入的分享").foregroundStyle(.secondary)
            }
            ForEach(chats) { chat in
                NavigationLink {
                    ImportedMessagesView(api: api, chat: chat)
                } label: {
                    ImportedChatRow(chat: chat)
                }
                .swipeActions(edge: .trailing) {
                    Button(role: .destructive) {
                        deleting = chat
                    } label: {
                        Label("移除", systemImage: "trash")
                    }
                }
            }
        }
        .navigationTitle("导入的分享")
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                Button {
                    showingImport = true
                } label: {
                    Label("导入分享", systemImage: "plus")
                }
            }
        }
        .sheet(isPresented: $showingImport) {
            ImportChatFormView(api: api) { await load() }
        }
        .confirmationDialog("移除「\(deleting?.displayName ?? "")」？",
                            isPresented: Binding(
                                get: { deleting != nil },
                                set: { if !$0 { deleting = nil } }),
                            titleVisibility: .visible) {
            Button("移除", role: .destructive) {
                if let chat = deleting {
                    Task {
                        do { try await api.deleteImportedChat(id: chat.id) }
                        catch { self.error = error.localizedDescription }
                        deleting = nil
                        await load()
                    }
                }
            }
            Button("取消", role: .cancel) { deleting = nil }
        } message: {
            Text("只移除本机保存的导入记录，不影响原分享。")
        }
        .refreshable { await load() }
        .task { await load() }
    }

    private func load() async {
        loading = true
        do {
            chats = try await api.importedChats().chats ?? []
            error = nil
        } catch {
            self.error = error.localizedDescription
        }
        loading = false
    }
}

private struct ImportedChatRow: View {
    let chat: ImportedChat

    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            HStack(spacing: 6) {
                Text(chat.displayName)
                    .lineLimit(1)
                Text(chat.isWritable ? "可发言" : (chat.scope == "r" ? "只读" : "浏览器"))
                    .font(.caption2)
                    .padding(.horizontal, 6)
                    .padding(.vertical, 2)
                    .background(chat.isWritable ? Color.green.opacity(0.18) : Color.secondary.opacity(0.18),
                                in: Capsule())
                    .foregroundStyle(chat.isWritable ? Color.green : Color.secondary)
            }
            if let url = chat.url, !url.isEmpty {
                Text(url)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                    .truncationMode(.middle)
            }
        }
        .padding(.vertical, 2)
    }
}

// MARK: - import form + verification

struct ImportChatFormView: View {
    let api: APIClient
    /// Prefilled share link (deep link import); paste stays editable.
    var initialURL: String = ""
    var onImported: () async -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var url = ""
    @State private var name = ""
    @State private var draft: ImportDraft?
    @State private var showingVerify = false
    @State private var busy = false
    @State private var status: String?
    @State private var error: String?

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("分享链接 https://主机/share/分享名", text: $url)
                        .keyboardType(.URL)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                    TextField("名称（可留空）", text: $name)
                } footer: {
                    Text("带 Relay 凭证的链接（#relay=…）导入后可在本机读 / 发消息；普通链接导入后只能在浏览器打开。")
                }
                if let status {
                    Section { Text(status).foregroundStyle(.secondary) }
                }
                if let error {
                    Section { Text(error).foregroundStyle(.red) }
                }
                Section {
                    if draft == nil {
                        Button {
                            Task { await start() }
                        } label: {
                            if busy {
                                ProgressView()
                            } else {
                                Text("开始验证")
                            }
                        }
                        .disabled(busy || url.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    } else {
                        Button("重新打开验证页") { showingVerify = true }
                            .disabled(busy)
                        Button {
                            Task { await finish() }
                        } label: {
                            if busy {
                                ProgressView()
                            } else {
                                Text("完成导入")
                            }
                        }
                        .disabled(busy)
                    }
                } footer: {
                    if draft != nil {
                        Text("在验证页完成确认（或输入分享密码）后关闭它，再点「完成导入」。验证请求 10 分钟内有效。")
                    }
                }
            }
            .navigationTitle("导入分享")
            .navigationBarTitleDisplayMode(.inline)
            .task {
                if url.isEmpty { url = initialURL }
            }
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }
                }
            }
            .sheet(isPresented: $showingVerify) {
                if let draft {
                    ImportVerifyView(api: api, draft: draft) { outcome in
                        switch outcome {
                        case .verified:
                            status = "已在浏览器完成验证，点「完成导入」即可。"
                            error = nil
                        case .cancelled:
                            status = "已取消验证，可重新打开验证页或取消导入。"
                        case .closed:
                            break
                        }
                    }
                }
            }
        }
    }

    private func start() async {
        busy = true
        error = nil
        do {
            draft = try await api.startImport(
                url: url.trimmingCharacters(in: .whitespacesAndNewlines),
                name: name.trimmingCharacters(in: .whitespacesAndNewlines))
            status = "正在打开分享方的验证页…"
            showingVerify = true
        } catch {
            self.error = error.localizedDescription
        }
        busy = false
    }

    private func finish() async {
        guard let token = draft?.draft, !token.isEmpty else {
            error = "导入请求无效，请重新开始。"
            draft = nil
            return
        }
        busy = true
        error = nil
        do {
            _ = try await api.finishImport(draft: token)
            await onImported()
            dismiss()
        } catch {
            if case let APIError.http(code, _) = error, code == 409 {
                self.error = "分享尚未验证或导入请求已失效：请先在验证页完成确认，再点「完成导入」重试；若已超时，请取消后重新导入。"
            } else {
                self.error = error.localizedDescription
            }
        }
        busy = false
    }
}

private enum ImportVerifyOutcome {
    case verified
    case cancelled
    case closed
}

/// The verification page itself, with a close button. The owner
/// page ends by navigating to "<origin>/hosts#verifiedShare=…"
/// (or #cancelShare=…); intercepting that closes the sheet
/// instead of loading the hosts page inside it.
private struct ImportVerifyView: View {
    let api: APIClient
    let draft: ImportDraft
    var onOutcome: (ImportVerifyOutcome) -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var reported = false

    var body: some View {
        NavigationStack {
            Group {
                if let verify = draft.verify, !verify.isEmpty,
                   let state = draft.state, !state.isEmpty,
                   let origin = api.twOrigin {
                    ImportVerifyWebView(verify: verify, state: state,
                                        relayProof: draft.relayProof ?? "",
                                        origin: origin) { outcome in
                        report(outcome)
                        dismiss()
                    }
                } else {
                    Text("验证地址无效，请取消后重新导入。")
                        .foregroundStyle(.secondary)
                        .padding()
                }
            }
            .navigationTitle("验证分享")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("关闭") {
                        report(.closed)
                        dismiss()
                    }
                }
            }
        }
    }

    private func report(_ outcome: ImportVerifyOutcome) {
        if reported { return }
        reported = true
        onOutcome(outcome)
    }
}

/// Submits the same auto-posting form web/hosts.html builds:
/// POST state + relay_proof to the verify URL, from a page
/// whose origin is this server (baseURL), so the Origin header
/// names the importer and the confirmation can bounce back.
private struct ImportVerifyWebView: UIViewRepresentable {
    let verify: String
    let state: String
    let relayProof: String
    let origin: URL
    var onOutcome: (ImportVerifyOutcome) -> Void

    func makeCoordinator() -> Coordinator {
        Coordinator(onOutcome: onOutcome)
    }

    func makeUIView(context: Context) -> WKWebView {
        let view = WKWebView(frame: .zero, configuration: WKWebViewConfiguration())
        view.navigationDelegate = context.coordinator
        view.loadHTMLString(Self.formHTML(verify: verify, state: state,
                                          relayProof: relayProof),
                            baseURL: origin)
        return view
    }

    func updateUIView(_ uiView: WKWebView, context: Context) {}

    private static func formHTML(verify: String, state: String,
                                 relayProof: String) -> String {
        var fields = "<input type=\"hidden\" name=\"state\" value=\"\(escape(state))\">"
        if !relayProof.isEmpty {
            fields += "<input type=\"hidden\" name=\"relay_proof\" value=\"\(escape(relayProof))\">"
        }
        return """
        <!doctype html><html><head><meta charset="utf-8">
        <meta name="viewport" content="width=device-width,initial-scale=1">
        <title>验证分享</title></head><body>
        <p>正在前往分享方验证…</p>
        <form method="post" action="\(escape(verify))">\(fields)
        <button>继续验证</button></form>
        <script>document.querySelector('form').submit();</script>
        </body></html>
        """
    }

    private static func escape(_ value: String) -> String {
        value
            .replacingOccurrences(of: "&", with: "&amp;")
            .replacingOccurrences(of: "\"", with: "&quot;")
            .replacingOccurrences(of: "<", with: "&lt;")
            .replacingOccurrences(of: ">", with: "&gt;")
    }

    final class Coordinator: NSObject, WKNavigationDelegate {
        var onOutcome: (ImportVerifyOutcome) -> Void

        init(onOutcome: @escaping (ImportVerifyOutcome) -> Void) {
            self.onOutcome = onOutcome
        }

        func webView(_ webView: WKWebView,
                     decidePolicyFor navigationAction: WKNavigationAction,
                     decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
            let fragment = navigationAction.request.url?.fragment ?? ""
            if fragment.contains("verifiedShare=") {
                decisionHandler(.cancel)
                DispatchQueue.main.async { self.onOutcome(.verified) }
            } else if fragment.contains("cancelShare=") {
                decisionHandler(.cancel)
                DispatchQueue.main.async { self.onOutcome(.cancelled) }
            } else {
                decisionHandler(.allow)
            }
        }
    }
}

// MARK: - messages

struct ImportedMessagesView: View {
    let api: APIClient
    let chat: ImportedChat

    @State private var messages: [ImportedMessage] = []
    @State private var error: String?
    @State private var notice: String?
    @State private var loading = false
    @State private var draftText = ""
    @State private var sending = false

    var body: some View {
        VStack(spacing: 0) {
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 12) {
                        if let error {
                            Text(error).foregroundStyle(.red)
                        }
                        if let notice {
                            Text(notice)
                                .font(.footnote)
                                .foregroundStyle(.secondary)
                        }
                        if messages.isEmpty && !loading && error == nil {
                            Text(chat.isWritable ? "暂无消息" : "暂无消息（只读凭证）")
                                .foregroundStyle(.secondary)
                        }
                        ForEach(Array(messages.enumerated()), id: \.offset) { _, message in
                            ImportedMessageRow(message: message)
                        }
                        Color.clear.frame(height: 1).id("imported-bottom")
                    }
                    .padding()
                }
                .refreshable { await load() }
                .onChange(of: messages.count) { _, _ in
                    withAnimation {
                        proxy.scrollTo("imported-bottom", anchor: .bottom)
                    }
                }
            }
            if chat.isWritable {
                Divider()
                HStack(alignment: .bottom, spacing: 8) {
                    TextField("发送消息", text: $draftText, axis: .vertical)
                        .lineLimit(1...5)
                        .textFieldStyle(.roundedBorder)
                    Button {
                        Task { await send() }
                    } label: {
                        if sending {
                            ProgressView()
                        } else {
                            Image(systemName: "arrow.up.circle.fill")
                                .font(.title2)
                        }
                    }
                    .disabled(sending || draftText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
                .padding(10)
            }
        }
        .navigationTitle(chat.displayName)
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                Button {
                    Task { await load() }
                } label: {
                    Label("刷新", systemImage: "arrow.clockwise")
                }
                .disabled(loading)
            }
        }
        .task { await load() }
    }

    private func load() async {
        loading = true
        do {
            messages = try await api.importedMessages(id: chat.id).messages ?? []
            error = nil
        } catch {
            self.error = error.localizedDescription
        }
        loading = false
    }

    private func send() async {
        let text = draftText.trimmingCharacters(in: .whitespacesAndNewlines)
        if text.isEmpty { return }
        sending = true
        error = nil
        notice = nil
        do {
            let result = try await api.sendImportedMessage(id: chat.id, text: text)
            draftText = ""
            notice = result.status == "submitted" ? "已发送。" : "已发送，但对方未确认收到，请刷新查看。"
            await load()
        } catch {
            if case let APIError.http(code, _) = error, code == 403 {
                self.error = "此导入凭证只读，不能发言。"
            } else {
                self.error = error.localizedDescription
            }
        }
        sending = false
    }
}

private struct ImportedMessageRow: View {
    let message: ImportedMessage

    var body: some View {
        if message.isUser {
            HStack {
                Spacer(minLength: 40)
                Text(message.text ?? "")
                    .textSelection(.enabled)
                    .padding(.horizontal, 12)
                    .padding(.vertical, 8)
                    .background(Color.accentColor.opacity(0.16),
                                in: RoundedRectangle(cornerRadius: 14))
            }
        } else {
            MarkdownView(text: message.text ?? "")
                .frame(maxWidth: .infinity, alignment: .leading)
        }
    }
}
