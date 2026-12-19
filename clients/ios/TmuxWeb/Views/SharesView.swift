import SwiftUI
import UIKit

/// Share links: list, create, stop, delete, copy URL.
/// Pass `paneId` when opened from a pane to prefill creation.
struct SharesView: View {
    let api: APIClient
    var paneId: String?

    @State private var shares: [ShareItem] = []
    @State private var error: String?
    @State private var showingCreate = false
    @State private var copiedId: String?

    init(api: APIClient, paneId: String? = nil) {
        self.api = api
        self.paneId = paneId
    }

    var body: some View {
        List {
            if let error {
                Text(error).foregroundStyle(.red)
            }
            if shares.isEmpty {
                Text("暂无分享链接").foregroundStyle(.secondary)
            }
            ForEach(shares) { share in
                ShareRow(share: share, copied: copiedId == share.id)
                    .swipeActions(edge: .trailing) {
                        Button(role: .destructive) {
                            Task { await delete(share) }
                        } label: {
                            Label("删除", systemImage: "trash")
                        }
                        if share.isActive {
                            Button {
                                Task { await stop(share) }
                            } label: {
                                Label("停用", systemImage: "pause.circle")
                            }
                            .tint(.orange)
                        }
                    }
                    .swipeActions(edge: .leading) {
                        if let url = share.url, !url.isEmpty {
                            Button {
                                UIPasteboard.general.string = url
                                copiedId = share.id
                            } label: {
                                Label("复制链接", systemImage: "doc.on.doc")
                            }
                            .tint(.blue)
                        }
                    }
                    .contextMenu {
                        if let url = share.url, !url.isEmpty {
                            Button {
                                UIPasteboard.general.string = url
                                copiedId = share.id
                            } label: {
                                Label("复制链接", systemImage: "doc.on.doc")
                            }
                            ShareLink(item: url) {
                                Label("分享…", systemImage: "square.and.arrow.up")
                            }
                        }
                    }
            }
        }
        .navigationTitle("分享")
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                Button {
                    showingCreate = true
                } label: {
                    Label("新建分享", systemImage: "plus")
                }
            }
        }
        .sheet(isPresented: $showingCreate) {
            NewShareView(api: api, paneId: paneId ?? "") { await load() }
        }
        .refreshable { await load() }
        .task { await load() }
    }

    private func load() async {
        do {
            shares = try await api.shares()
            error = nil
        } catch {
            self.error = error.localizedDescription
        }
    }

    private func stop(_ share: ShareItem) async {
        do {
            try await api.stopShare(id: share.id)
            await load()
        } catch {
            self.error = error.localizedDescription
        }
    }

    private func delete(_ share: ShareItem) async {
        do {
            try await api.deleteShare(id: share.id)
            await load()
        } catch {
            self.error = error.localizedDescription
        }
    }
}

private struct ShareRow: View {
    let share: ShareItem
    let copied: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            HStack(spacing: 6) {
                Circle()
                    .fill(share.isActive ? Color.green : Color.gray)
                    .frame(width: 8, height: 8)
                Text(share.displayTitle).lineLimit(1)
                if share.passwordProtected == true {
                    Image(systemName: "lock.fill")
                        .font(.caption2).foregroundStyle(.secondary)
                }
                Spacer()
                Text(share.isActive ? "有效" : "已停用")
                    .font(.caption)
                    .foregroundStyle(share.isActive ? .green : .secondary)
            }
            if let url = share.url {
                Text(url).font(.caption.monospaced())
                    .foregroundStyle(.secondary).lineLimit(1)
            }
            HStack(spacing: 8) {
                if let paneId = share.paneId {
                    Text(paneId).font(.caption2).foregroundStyle(.secondary)
                }
                if share.allowInput == true { tag("可输入") }
                if share.allowTerminal == true { tag("终端") }
                if share.allowModelSwitch == true { tag("可切模型") }
                if copied {
                    Text("已复制").font(.caption2).foregroundStyle(.blue)
                }
                Spacer()
                if let expires = share.expiresAt, !expires.isEmpty {
                    Text("到期 \(Self.formatDate(expires))")
                        .font(.caption2).foregroundStyle(.secondary)
                }
            }
        }
    }

    private func tag(_ text: String) -> some View {
        Text(text)
            .font(.caption2)
            .padding(.horizontal, 5).padding(.vertical, 1)
            .background(.quaternary, in: Capsule())
    }

    /// expires_at may be epoch seconds or an ISO string.
    static func formatDate(_ raw: String) -> String {
        if let epoch = Double(raw) {
            let date = Date(timeIntervalSince1970: epoch)
            return date.formatted(date: .abbreviated, time: .shortened)
        }
        return raw
    }
}

private struct NewShareView: View {
    let api: APIClient
    var onCreated: () async -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var paneId: String
    @State private var slug = ""
    @State private var password = ""
    @State private var expiresIn = ""
    @State private var allowInput = false
    @State private var allowModelSwitch = false
    @State private var allowTerminal = false
    @State private var error: String?
    @State private var busy = false

    init(api: APIClient, paneId: String, onCreated: @escaping () async -> Void) {
        self.api = api
        self.onCreated = onCreated
        _paneId = State(initialValue: paneId)
    }

    var body: some View {
        NavigationStack {
            Form {
                Section("分享对象") {
                    TextField("pane id（如 %12）", text: $paneId)
                        .autocorrectionDisabled()
                        .textInputAutocapitalization(.never)
                    TextField("自定义 slug（可选）", text: $slug)
                        .autocorrectionDisabled()
                        .textInputAutocapitalization(.never)
                }
                Section("访问控制") {
                    SecureField("访问密码（可选）", text: $password)
                    TextField("有效期 expires_in（可选，如 7d）", text: $expiresIn)
                        .autocorrectionDisabled()
                        .textInputAutocapitalization(.never)
                    Toggle("允许输入", isOn: $allowInput)
                    Toggle("允许切换模型", isOn: $allowModelSwitch)
                    Toggle("允许终端", isOn: $allowTerminal)
                }
                if let error {
                    Section { Text(error).foregroundStyle(.red) }
                }
            }
            .navigationTitle("新建分享")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(busy ? "创建中…" : "创建") { create() }
                        .disabled(busy || paneId.trimmingCharacters(
                            in: .whitespaces).isEmpty)
                }
            }
        }
    }

    private func create() {
        busy = true
        error = nil
        Task {
            do {
                try await api.createShare(
                    paneId: paneId.trimmingCharacters(in: .whitespaces),
                    slug: slug.trimmingCharacters(in: .whitespaces),
                    password: password,
                    expiresIn: expiresIn.trimmingCharacters(in: .whitespaces),
                    allowInput: allowInput,
                    allowModelSwitch: allowModelSwitch,
                    allowTerminal: allowTerminal)
                await onCreated()
                dismiss()
            } catch {
                self.error = error.localizedDescription
            }
            busy = false
        }
    }
}
