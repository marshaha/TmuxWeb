import SwiftUI
import UIKit

/// Relay permissions for one external bot (web settings.js
/// renderBots / botRoutes, 0.107–0.108): which agent sessions
/// (#618) this bot may contact over MCP / HTTP, and with which
/// tools. Search + multi-pick candidates, grant per target
/// (PUT each, report partial failure), revoke per grant.
struct BotRelayView: View {
    let api: APIClient
    let botName: String

    @State private var grants: [BotRelayGrant] = []
    @State private var candidates: [Candidate] = []
    @State private var picked: Set<String> = []
    @State private var tools: Set<String> = []
    @State private var query = ""
    @State private var loading = false
    @State private var loaded = false
    @State private var busy = false
    @State private var note: String?
    @State private var noteIsError = false
    @State private var confirmGrant = false
    @State private var revokeTarget: String?
    @State private var confirmRevokeAll = false

    private struct Candidate: Identifiable {
        let paneId: String
        let target: String      // "#618"
        let number: Int
        let title: String
        let detail: String
        let aliases: [String]
        let searchText: String
        var id: String { "\(target)|\(paneId)" }
    }

    private struct ToolOption: Identifiable {
        let key: String
        let label: String
        var id: String { key }
    }

    /// Web relayLabels, in web order.
    private static let toolOptions: [ToolOption] = [
        ToolOption(key: "send_agent", label: "发送与委派"),
        ToolOption(key: "ask_agent", label: "提问"),
        ToolOption(key: "send_file", label: "上传文件"),
    ]

    private static let providers: Set<String> =
        ["hermes", "kimi", "codex", "claude"]

    private var grantedTargets: Set<String> {
        Set(grants.map(\.target))
    }

    /// Picked targets, newest session first (candidate order).
    private var pickedTargets: [String] {
        picked.sorted { number(of: $0) > number(of: $1) }
    }

    private var pickedTools: [String] {
        Self.toolOptions.map(\.key).filter { tools.contains($0) }
    }

    private var filtered: [Candidate] {
        let terms = query.lowercased()
            .split(whereSeparator: { $0.isWhitespace })
            .map(String.init)
        if terms.isEmpty { return candidates }
        var words: [String] = []
        var handles: [String] = []
        for term in terms {
            guard term.range(of: #"^@?[a-z][a-z0-9]{1,15}[#:/][1-9][0-9]{0,4}$"#,
                             options: .regularExpression) != nil else {
                words.append(term)
                continue
            }
            handles.append(term.trimmingCharacters(in: CharacterSet(charactersIn: "@"))
                .replacingOccurrences(of: "/", with: "#")
                .replacingOccurrences(of: ":", with: "#"))
        }
        return candidates.filter { candidate in
            handles.allSatisfy { candidate.aliases.contains($0) } && words.allSatisfy { term in
                let digits = term.hasPrefix("#")
                    ? String(term.dropFirst()) : term
                if !digits.isEmpty,
                   digits.allSatisfy({ $0.isASCII && $0.isNumber }) {
                    return String(candidate.number).hasPrefix(digits)
                }
                return candidate.searchText.contains(term)
            }
        }
    }

    private var mcpURL: String {
        var base = api.config.baseURL.absoluteString
        while base.hasSuffix("/") { base.removeLast() }
        return base + "/mcp"
    }

    var body: some View {
        // Compute once per body pass: filtered was evaluated 6x
        // and grantedTargets rebuilt a Set per candidate row.
        let filteredList = filtered
        let granted = grantedTargets
        return List {
            if let note {
                Section {
                    Text(note)
                        .font(.callout)
                        .foregroundStyle(noteIsError
                                         ? Color.red : Color.green)
                }
            }
            Section {
                VStack(alignment: .leading, spacing: 4) {
                    Text("MCP 地址，使用此机器人的凭证：")
                        .font(.caption).foregroundStyle(.secondary)
                    HStack(spacing: 8) {
                        Text(mcpURL)
                            .font(.caption.monospaced())
                            .lineLimit(2)
                        Spacer()
                        Button {
                            UIPasteboard.general.string = mcpURL
                            showNote("MCP 地址已复制", error: false)
                        } label: {
                            Image(systemName: "doc.on.doc")
                        }
                        .buttonStyle(.borderless)
                        .accessibilityLabel("复制 MCP 地址")
                    }
                }
            }
            Section {
                Text("list_agents · receive · claim_request · reply · "
                     + "send_agent · ask_agent · task_status · send_file")
                    .font(.caption.monospaced())
                Text("仅 list_agents / receive / claim / reply / task_status "
                     + "无需目标授权；send / ask / send_file 按下方逐目标授权。")
                    .font(.caption).foregroundStyle(.secondary)
            } header: {
                Text("可用 MCP 工具")
            }
            Section {
                if grants.isEmpty {
                    Text(loading ? "读取中…" : "尚未授权任何会话")
                        .font(.caption).foregroundStyle(.secondary)
                }
                ForEach(grants) { grant in
                    HStack(spacing: 8) {
                        Button {
                            // Edit existing grant: load its target
                            // + tools into the picker below.
                            picked = [grant.target]
                            tools = Set(grant.tools)
                            query = grant.target
                            showNote("已载入 \(grant.target) 现有权限，改完点「授权所选」替换",
                                     error: false)
                        } label: {
                            VStack(alignment: .leading, spacing: 2) {
                                Text(grantTitle(grant))
                                    .font(.subheadline)
                                    .foregroundStyle(.primary)
                                Text(toolLabels(grant.tools) + " · 点按编辑")
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .disabled(busy)
                        Button("撤销", role: .destructive) {
                            revokeTarget = grant.target
                        }
                        .buttonStyle(.borderless)
                        .disabled(busy)
                    }
                }
                if grants.count > 1 {
                    Button("撤销全部授权", role: .destructive) {
                        confirmRevokeAll = true
                    }
                    .disabled(busy)
                }
            } header: {
                Text(grants.isEmpty
                     ? "已授权" : "已授权 \(grants.count) 个")
            }
            Section {
                HStack(spacing: 8) {
                    Text(picked.isEmpty
                         ? "可选多个会话"
                         : "待授权 \(picked.count) 个")
                        .font(.caption).foregroundStyle(.secondary)
                    Spacer()
                    Button("＋ 继续添加") { query = "" }
                        .font(.caption)
                        .buttonStyle(.borderless)
                        .disabled(busy)
                }
                HStack(spacing: 12) {
                    Button("全选当前筛选（\(filteredList.count)）") {
                        picked.formUnion(filteredList.map(\.target))
                    }
                    .font(.caption).buttonStyle(.borderless)
                    .disabled(busy || filteredList.isEmpty)
                    Button("清空已选") { picked.removeAll() }
                        .font(.caption).buttonStyle(.borderless)
                        .disabled(busy || picked.isEmpty)
                    Spacer()
                    Button("全选三项权限") {
                        tools = Set(Self.toolOptions.map(\.key))
                    }
                    .font(.caption).buttonStyle(.borderless)
                    .disabled(busy)
                }
                if !picked.isEmpty {
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 6) {
                            ForEach(pickedTargets, id: \.self) { target in
                                Button {
                                    picked.remove(target)
                                } label: {
                                    HStack(spacing: 4) {
                                        Text(target).fontWeight(.semibold)
                                        Text("移除 ×")
                                    }
                                    .font(.caption)
                                    .padding(.horizontal, 10)
                                    .padding(.vertical, 5)
                                    .background(Color.accentColor
                                        .opacity(0.15), in: Capsule())
                                }
                                .buttonStyle(.plain)
                                .disabled(busy)
                                .accessibilityLabel("移除待选 \(target)")
                            }
                        }
                        .padding(.vertical, 2)
                    }
                    .canvasGestureExcluded("botRelayChips",
                                           scope: .page)
                    .listRowSeparator(.hidden)
                }
                HStack(spacing: 6) {
                    Image(systemName: "magnifyingglass")
                        .foregroundStyle(.secondary)
                    TextField("搜索会话：#618、618、名称、主机或工具",
                              text: $query)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                    if !query.isEmpty {
                        Button {
                            query = ""
                        } label: {
                            Image(systemName: "xmark.circle.fill")
                                .foregroundStyle(.tertiary)
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("清空搜索")
                    }
                }
                if !query.isEmpty && !filteredList.isEmpty {
                    Text("找到 \(filteredList.count) 个会话")
                        .font(.caption).foregroundStyle(.secondary)
                        .listRowSeparator(.hidden)
                }
                ForEach(filteredList) { candidate in
                    Button {
                        if picked.contains(candidate.target) {
                            picked.remove(candidate.target)
                        } else {
                            picked.insert(candidate.target)
                        }
                    } label: {
                        HStack(spacing: 10) {
                            Image(systemName: picked
                                    .contains(candidate.target)
                                  ? "checkmark.circle.fill"
                                  : "circle")
                                .foregroundStyle(picked
                                    .contains(candidate.target)
                                    ? Color.accentColor
                                    : Color.secondary)
                            VStack(alignment: .leading, spacing: 2) {
                                Text("\(candidate.target) · \(candidate.title)")
                                    .font(.subheadline)
                                    .foregroundStyle(.primary)
                                    .lineLimit(1)
                                Text(candidate.detail)
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                                    .lineLimit(1)
                            }
                            Spacer()
                            if granted.contains(candidate.target) {
                                Text("已授权")
                                    .font(.caption2)
                                    .foregroundStyle(.green)
                            }
                        }
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .disabled(busy)
                }
                if filteredList.isEmpty && loaded {
                    Text("没有匹配的会话。仅显示本机和直属主机的 Agent。")
                        .font(.caption).foregroundStyle(.secondary)
                }
            } header: {
                Text("目标会话")
            }
            Section {
                ForEach(Self.toolOptions) { option in
                    Toggle(option.label, isOn: Binding(
                        get: { tools.contains(option.key) },
                        set: { on in
                            if on {
                                tools.insert(option.key)
                            } else {
                                tools.remove(option.key)
                            }
                        }))
                    .disabled(busy)
                }
            } header: {
                Text("允许的操作")
            }
            Section {
                Button(busy ? "正在核对授权…"
                       : (picked.isEmpty
                          ? "授权所选"
                          : "授权所选（\(picked.count)）")) {
                    if picked.isEmpty {
                        showNote("请先勾选目标会话", error: true)
                    } else if tools.isEmpty {
                        showNote("请至少勾选一项权限", error: true)
                    } else {
                        confirmGrant = true
                    }
                }
                .disabled(busy)
            } footer: {
                Text("仅授权可信机器人。目标 Agent 可能执行命令。"
                     + "重新授权或撤销后，原任务结果将不可查询。")
            }
        }
        .navigationTitle("Relay 权限 · \(botName)")
        .navigationBarTitleDisplayMode(.inline)
        .refreshable { await load() }
        .task { await load() }
        .confirmationDialog(
            "允许 \(botName) 联系 \(pickedTargets.joined(separator: "、"))？",
            isPresented: $confirmGrant, titleVisibility: .visible) {
            Button("授权") { Task { await grant() } }
            Button("取消", role: .cancel) {}
        } message: {
            Text(toolLabels(pickedTools)
                 + "\n仅替换所选会话原有的权限。")
        }
        .confirmationDialog(
            "撤销 \(botName) 的全部 \(grants.count) 个授权？",
            isPresented: $confirmRevokeAll, titleVisibility: .visible) {
            Button("撤销全部", role: .destructive) {
                Task { await revokeAll() }
            }
            Button("取消", role: .cancel) {}
        } message: {
            Text("原任务结果将不可查询。")
        }
        .confirmationDialog(
            "撤销 \(botName) 对 \(revokeTarget ?? "") 的授权？",
            isPresented: Binding(
                get: { revokeTarget != nil },
                set: { if !$0 { revokeTarget = nil } }),
            titleVisibility: .visible) {
            Button("撤销", role: .destructive) {
                if let target = revokeTarget {
                    revokeTarget = nil
                    Task { await revoke(target) }
                }
            }
            Button("取消", role: .cancel) { revokeTarget = nil }
        }
    }

    private func number(of target: String) -> Int {
        Int(target.dropFirst()) ?? 0
    }

    private func grantTitle(_ grant: BotRelayGrant) -> String {
        let candidate = candidates.first { $0.target == grant.target }
        var parts = [grant.target]
        if let candidate { parts.append(candidate.title) }
        if let provider = grant.provider, !provider.isEmpty {
            parts.append(provider)
        }
        return parts.joined(separator: " · ")
    }

    private static let toolLabelMap: [String: String] = [
        "send_agent": "发送与委派", "ask_agent": "提问",
        "send_file": "上传文件"]
    private func toolLabels(_ keys: [String]) -> String {
        keys.map { Self.toolLabelMap[$0] ?? $0 }
            .joined(separator: "、")
    }

    private func showNote(_ text: String, error: Bool) {
        note = text
        noteIsError = error
    }

    /// Grants and the candidate directory load independently
    /// (web Promise.allSettled): one failing must not blank
    /// the other.
    private func load() async {
        loading = true
        defer { loading = false }
        var failures: [String] = []
        do {
            grants = try await api.botRelay(name: botName)
        } catch {
            failures.append(error.localizedDescription)
        }
        do {
            candidates = Self.candidates(from: try await api.hosts())
        } catch {
            failures.append("会话列表加载失败，请重新展开。"
                            + error.localizedDescription)
        }
        loaded = true
        if failures.isEmpty {
            if noteIsError { note = nil }
        } else {
            showNote(failures.joined(separator: "\n"), error: true)
        }
    }

    /// Web routeChoices filter: skip fed / offline hosts,
    /// prefixed panes, numbers outside 1–99999 and providers
    /// outside hermes/kimi/codex/claude; newest number first.
    private static func candidates(from hosts: [Host]) -> [Candidate] {
        var rows: [Candidate] = []
        for host in hosts {
            if host.kind == "fed" || host.status == "offline" {
                continue
            }
            for pane in host.panes ?? [] {
                guard (pane.prefix ?? "").isEmpty,
                      let number = pane.number,
                      (1...99999).contains(number),
                      let provider = pane.provider,
                      providers.contains(provider) else { continue }
                let target = "#\(number)"
                let title = pane.displayTitle == pane.id
                    ? provider : pane.displayTitle
                let aliases = pane.searchAliases.map { $0.lowercased() }
                let detail = (aliases + [host.displayName, pane.session ?? "", provider])
                    .filter { !$0.isEmpty }
                    .joined(separator: " · ")
                let searchText = [target, title, detail,
                                  pane.customName ?? "",
                                  pane.title ?? "",
                                  pane.windowName ?? "",
                                  pane.target ?? "",
                                  pane.path ?? ""]
                    .joined(separator: " ").lowercased()
                rows.append(Candidate(paneId: pane.id, target: target,
                                      number: number,
                                      title: title, detail: detail,
                                      aliases: aliases, searchText: searchText))
            }
        }
        return rows.sorted { $0.number > $1.number }
    }

    /// PUT each picked target in turn (web botRoutes): a
    /// failure keeps that target picked for retry, successes
    /// unpick, and the note reports the split.
    private func grant() async {
        let targets = pickedTargets
        let chosen = pickedTools
        guard !targets.isEmpty, !chosen.isEmpty else { return }
        busy = true
        defer { busy = false }
        var failed: [String] = []
        for (index, target) in targets.enumerated() {
            showNote("正在授权 \(target)（\(index + 1)/\(targets.count)）",
                     error: false)
            do {
                grants = try await api.setBotRelay(
                    name: botName, target: target, tools: chosen)
                picked.remove(target)
            } catch {
                failed.append("\(target) \(error.localizedDescription)")
            }
        }
        query = ""
        if failed.isEmpty {
            showNote("已授权 \(targets.count) 个会话，可继续添加",
                     error: false)
        } else {
            showNote("成功 \(targets.count - failed.count)/\(targets.count)，"
                     + "未完成 \(failed.joined(separator: "、"))",
                     error: true)
        }
    }

    private func revokeAll() async {
        let targets = grants.map(\.target)
        busy = true
        defer { busy = false }
        var failed: [String] = []
        for target in targets {
            do {
                grants = try await api.setBotRelay(
                    name: botName, target: target, tools: [])
                picked.remove(target)
            } catch {
                failed.append("\(target) \(error.localizedDescription)")
            }
        }
        if failed.isEmpty {
            showNote("已撤销全部授权", error: false)
        } else {
            showNote("部分未撤销：\(failed.joined(separator: "、"))",
                     error: true)
        }
    }

    private func revoke(_ target: String) async {
        busy = true
        defer { busy = false }
        do {
            grants = try await api.setBotRelay(
                name: botName, target: target, tools: [])
            showNote("已撤销", error: false)
        } catch {
            showNote(error.localizedDescription, error: true)
        }
    }
}
