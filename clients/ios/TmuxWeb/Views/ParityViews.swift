import SwiftUI
import UIKit

// Parity batch UI: remembered approvals per pane, relay peers /
// host relay grants / task return, host agent status detail.
// Same visual language as Admin: insetGrouped lists, quiet rows.

// MARK: - Approvals

/// 授权管理: grants the prompt card remembered for this pane
/// (本轮 / 一直), with use counts and revoke. Web has no UI for
/// these endpoints; this is the management surface.
struct ApprovalsView: View {
    let api: APIClient
    let pane: Pane
    @State private var items: [ApprovalGrant] = []
    @State private var error: String?
    @State private var loaded = false
    @State private var revoking: ApprovalGrant?

    var body: some View {
        List {
            Section {
                Text("交互菜单里「记住这个选择」留下的授权。到期或撤销后，下次同题会重新问你。")
                    .font(.footnote).foregroundStyle(.secondary)
            }
            if let error {
                Section { Text(error).font(.footnote).foregroundStyle(.red) }
            }
            Section("生效中的授权") {
                if items.isEmpty {
                    Text(loaded ? "暂无授权" : "加载中…")
                        .foregroundStyle(.secondary)
                }
                ForEach(items) { grant in
                    VStack(alignment: .leading, spacing: 2) {
                        Text(grant.label?.isEmpty == false
                             ? grant.label! : grant.actionText)
                            .font(.subheadline.weight(.medium))
                            .lineLimit(2)
                        Text(metaLine(grant))
                            .font(.caption).foregroundStyle(.secondary)
                    }
                    .swipeActions(edge: .trailing) {
                        Button(role: .destructive) {
                            revoking = grant
                        } label: {
                            Label("撤销", systemImage: "trash")
                        }
                    }
                }
            }
        }
        .listStyle(.insetGrouped)
        .refreshable { await load() }
        .task { await load() }
        .confirmationDialog("撤销这条授权？",
                            isPresented: Binding(
                                get: { revoking != nil },
                                set: { if !$0 { revoking = nil } }),
                            titleVisibility: .visible) {
            Button("撤销", role: .destructive) {
                if let grant = revoking {
                    Task {
                        do {
                            try await api.revokeApproval(
                                paneId: pane.id, grantId: grant.id)
                            items.removeAll { $0.id == grant.id }
                        } catch {
                            self.error = error.localizedDescription
                        }
                        revoking = nil
                    }
                }
            }
            Button("取消", role: .cancel) { revoking = nil }
        }
    }

    private func metaLine(_ grant: ApprovalGrant) -> String {
        var parts = [grant.scopeText, grant.actionText,
                     "已自动答 \(grant.uses ?? 0) 次"]
        if let expires = grant.expires, expires > 0 {
            parts.append("到期 \(parityTime(expires))")
        }
        return parts.joined(separator: " · ")
    }

    private func load() async {
        do {
            items = try await api.approvals(paneId: pane.id)
            error = nil
        } catch {
            self.error = error.localizedDescription
        }
        loaded = true
    }
}

// MARK: - Relay admin

/// 委派: relay peers (addressable panes/chats), host relay grant
/// issue/revoke, and enabling result-return on relay tasks.
struct RelayAdminView: View {
    let api: APIClient
    @State private var peers: [RelayPeer] = []
    @State private var tasks: [RelayCall] = []
    @State private var error: String?
    @State private var loaded = false
    @State private var caller = ""
    @State private var target = ""
    @State private var ttlDays = 1
    @State private var issued: RelayGrantIssued?
    @State private var revokeId = ""
    @State private var busy = false
    @State private var notice: String?

    var body: some View {
        List {
            if let error {
                Section { Text(error).font(.footnote).foregroundStyle(.red) }
            }
            if let notice {
                Section { Text(notice).font(.footnote).foregroundStyle(.green) }
            }

            Section("可委派对象（peers）") {
                if peers.isEmpty {
                    Text(loaded ? "暂无" : "加载中…").foregroundStyle(.secondary)
                }
                ForEach(peers) { peer in
                    HStack(spacing: 8) {
                        Circle()
                            .fill(peer.status == "working"
                                  ? Color.orange : Color.green.opacity(0.7))
                            .frame(width: 7, height: 7)
                        VStack(alignment: .leading, spacing: 1) {
                            Text(peer.title?.isEmpty == false
                                 ? peer.title! : peer.displayHandle)
                                .font(.subheadline).lineLimit(1)
                            Text(peerMeta(peer))
                                .font(.caption2).foregroundStyle(.secondary)
                                .lineLimit(1)
                        }
                        Spacer()
                        Text(peer.displayHandle)
                            .font(.caption.monospaced())
                            .foregroundStyle(.secondary)
                    }
                }
            }

            Section("签发跨机委派授权") {
                Text("调用方与目标填子节点句柄（如 windows#2），目标也可填本机 #编号。令牌只显示一次。")
                    .font(.footnote).foregroundStyle(.secondary)
                TextField("调用方（如 windows#2）", text: $caller)
                    .autocorrectionDisabled()
                    .textInputAutocapitalization(.never)
                TextField("目标（如 oracle#3 或 #12）", text: $target)
                    .autocorrectionDisabled()
                    .textInputAutocapitalization(.never)
                Stepper("有效期 \(ttlDays) 天", value: $ttlDays, in: 1...30)
                Button {
                    Task { await issue() }
                } label: {
                    Label("签发授权", systemImage: "key")
                }
                .disabled(busy || caller.isEmpty || target.isEmpty)
            }

            Section("撤销授权") {
                TextField("授权 id", text: $revokeId)
                    .autocorrectionDisabled()
                    .textInputAutocapitalization(.never)
                Button(role: .destructive) {
                    Task { await revoke() }
                } label: {
                    Label("撤销", systemImage: "key.slash")
                }
                .disabled(busy || revokeId.isEmpty)
            }

            Section("委派任务 · 结果回传") {
                if tasks.isEmpty {
                    Text(loaded ? "暂无进行中的委派" : "加载中…")
                        .foregroundStyle(.secondary)
                }
                ForEach(tasks) { task in
                    VStack(alignment: .leading, spacing: 2) {
                        Text(task.question?.isEmpty == false
                             ? task.question! : task.id)
                            .font(.subheadline).lineLimit(2)
                        Text(taskMeta(task))
                            .font(.caption).foregroundStyle(.secondary)
                        if task.source == "message",
                           task.taskStage != nil,
                           task.returnResult != true,
                           let parent = task.parent, !parent.isEmpty {
                            Button("完成后回传结果到原对话") {
                                Task { await enableReturn(task) }
                            }
                            .font(.caption)
                            .disabled(busy)
                        }
                    }
                }
            }
        }
        .listStyle(.insetGrouped)
        .refreshable { await load() }
        .task { await load() }
        .sheet(item: Binding(
            get: { issued.map { IssuedBox(grant: $0) } },
            set: { issued = $0?.grant })) { box in
            SecretRevealView(
                title: "委派授权令牌",
                items: [("授权 id", box.grant.id ?? ""),
                        ("令牌（只显示一次）", box.grant.token ?? "")])
        }
    }

    private struct IssuedBox: Identifiable {
        var grant: RelayGrantIssued
        var id: String { grant.id ?? grant.token ?? "issued" }
    }

    private func peerMeta(_ peer: RelayPeer) -> String {
        [peer.hostName ?? peer.hostId, peer.provider, peer.status,
         peer.path]
            .compactMap { $0 }.filter { !$0.isEmpty }
            .joined(separator: " · ")
    }

    private func taskMeta(_ task: RelayCall) -> String {
        var parts: [String] = []
        if let parent = task.parent { parts.append("来自 \(parent)") }
        if let child = task.child { parts.append("到 \(child)") }
        if let stage = task.taskStage { parts.append(stage) }
        if task.returnResult == true {
            parts.append("已开启回传\(task.returnState.map { " · \($0)" } ?? "")")
        }
        return parts.joined(separator: " · ")
    }

    private func load() async {
        do {
            async let peers = api.relayPeers()
            async let tasks = api.relayTasks()
            self.peers = try await peers
            self.tasks = try await tasks
            error = nil
        } catch {
            self.error = error.localizedDescription
        }
        loaded = true
    }

    private func issue() async {
        busy = true
        do {
            issued = try await api.issueRelayGrant(
                caller: caller.trimmingCharacters(in: .whitespaces),
                target: target.trimmingCharacters(in: .whitespaces),
                ttl: ttlDays * 86400)
            notice = "已签发，令牌在弹窗中复制保存"
            error = nil
        } catch {
            self.error = error.localizedDescription
        }
        busy = false
    }

    private func revoke() async {
        busy = true
        do {
            try await api.revokeRelayGrant(
                id: revokeId.trimmingCharacters(in: .whitespaces))
            notice = "已撤销授权"
            revokeId = ""
            error = nil
        } catch {
            self.error = error.localizedDescription
        }
        busy = false
    }

    private func enableReturn(_ task: RelayCall) async {
        guard let parent = task.parent else { return }
        busy = true
        do {
            let updated = try await api.enableTaskReturn(
                id: task.id, caller: parent)
            if let i = tasks.firstIndex(where: { $0.id == task.id }) {
                tasks[i] = updated
            }
            notice = "已开启结果回传"
            error = nil
        } catch {
            self.error = error.localizedDescription
        }
        busy = false
    }
}

// MARK: - Agent status line

/// Host agent detail from /agent-status (version, last transport,
/// sequence gap) — the remote-hosts list only carries online/seen.
struct AgentStatusLine: View {
    let api: APIClient
    let hostId: String
    @State private var status: AgentStatus?

    var body: some View {
        Group {
            if let status {
                Text(detail(status))
                    .font(.caption2)
                    .foregroundStyle(status.seqGap == true
                                     ? Color.orange : Color.secondary)
            }
        }
        .task {
            status = try? await api.agentStatus(hostId: hostId)
        }
    }

    private func detail(_ s: AgentStatus) -> String {
        var parts: [String] = []
        if let v = s.version, !v.isEmpty { parts.append("agent \(v)") }
        if let t = s.lastTransport, !t.isEmpty {
            var line = "上次传输 \(t)"
            if let at = s.lastTransportAt, at > 0 {
                line += " · \(parityTime(at))"
            }
            parts.append(line)
        }
        if s.seqGap == true { parts.append("⚠ 有批次结果未知") }
        return parts.joined(separator: " · ")
    }
}

private func parityTime(_ ts: Double) -> String {
    let f = DateFormatter()
    f.dateFormat = "M/d HH:mm"
    return f.string(from: Date(timeIntervalSince1970: ts))
}
