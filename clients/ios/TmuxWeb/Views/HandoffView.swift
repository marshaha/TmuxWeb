import SwiftUI
import UIKit

/// Chat handoff: carry this pane's conversation history plus a
/// new request over to another pane. Preview first — it shows
/// the history excerpt that would travel and pins a revision;
/// the follow-up must echo that revision, and the server only
/// accepts the delivery the preview's `direct` flag names
/// (direct = submitted into the target session by the server,
/// draft = text handed back for the client to paste). A 409
/// means the conversation moved under the preview: re-preview.
///
/// Main 0.111 modes, mirroring web/assets/chat-handoff.js:
/// demand (default, like web) adds a revocable read-only MCP
/// snapshot grant that activates on submission for 30 minutes;
/// quick is excerpt-only (the pre-0.111 behaviour); smart sends
/// the excerpt to a configured summary model, only after the
/// explicit consent toggle, and the confirm reuses the
/// previewed summary. Live grants for this source are listed
/// from the options route and can be revoked here.
struct HandoffView: View {
    let api: APIClient
    let sourcePane: Pane
    let panes: [Pane]

    @State private var targetId: String
    @State private var targetSearch = ""
    @State private var mode: HandoffMode = .demand
    @State private var models: [HandoffModelOption] = []
    @State private var modelId = ""
    @State private var consent = false
    @State private var grants: [HandoffGrant] = []
    @State private var optionsError: String?
    @State private var revoking: Set<String> = []
    @State private var request = ""
    @State private var plan: HandoffResult?
    @State private var draftText: String?
    @State private var notice: String?
    @State private var error: String?
    @State private var busy = false
    @State private var copied = false

    init(api: APIClient, sourcePane: Pane, panes: [Pane]) {
        self.api = api
        self.sourcePane = sourcePane
        self.panes = panes
        let first = panes.first(where: { $0.id != sourcePane.id })
        _targetId = State(initialValue: first?.id ?? "")
    }

    private var targets: [Pane] {
        panes.filter { $0.id != sourcePane.id }
    }

    /// Unified search syntax (multi-word AND, "phrase", `*`
    /// ordered pieces, simplified/traditional variants — same
    /// PaneContentSearch as sidebar/Chat) over title, session,
    /// window, path, provider, host and #number.
    private var filteredTargets: [Pane] {
        let terms = PaneContentSearch.terms(from: targetSearch)
        guard !terms.isEmpty else { return targets }
        return targets.filter { pane in
            terms.allSatisfy { term in
                if PaneContentSearch.isNumberTerm(term) {
                    return pane.number.map { term == "#\($0)" } ?? false
                }
                return PaneContentSearch.matches(
                    targetHaystack(pane), terms: [term])
            }
        }
    }

    private func targetHaystack(_ pane: Pane) -> String {
        [pane.customName, pane.title, pane.session, pane.window,
         pane.windowName, pane.path, pane.provider, pane.command,
         pane.hostName, pane.id,
         pane.number.map { "#\($0)" }]
            .compactMap { $0 }
            .joined(separator: " ")
    }

    private var selectedTarget: Pane? {
        targets.first { $0.id == targetId }
    }

    private var trimmedRequest: String {
        request.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private var selectedModel: HandoffModelOption? {
        models.first { $0.id == modelId }
    }

    private var canPreview: Bool {
        !busy && !targetId.isEmpty && !trimmedRequest.isEmpty
            && trimmedRequest.count <= 4000
            && (mode != .smart || (!modelId.isEmpty && consent))
    }

    var body: some View {
        Form {
            Section("来源") {
                LabeledContent("会话", value: sourcePane.displayTitle)
                if let session = sourcePane.session, !session.isEmpty {
                    LabeledContent("Session", value: session)
                }
            }
            Section {
                if targets.isEmpty {
                    Text("没有其他可交接的会话").foregroundStyle(.secondary)
                } else {
                    HStack(spacing: 6) {
                        Image(systemName: "magnifyingglass")
                            .foregroundStyle(.secondary)
                        TextField("搜索目标会话（多词 / 编号）",
                                  text: $targetSearch)
                            .autocorrectionDisabled()
                            .textInputAutocapitalization(.never)
                        if !targetSearch.isEmpty {
                            Button {
                                targetSearch = ""
                            } label: {
                                Image(systemName: "xmark.circle.fill")
                                    .foregroundStyle(.secondary)
                            }
                            .buttonStyle(.plain)
                            .accessibilityLabel("清除搜索")
                        }
                    }
                    if let selectedTarget {
                        LabeledContent("已选目标",
                                       value: targetLabel(selectedTarget))
                            .font(.callout)
                    }
                    if filteredTargets.isEmpty {
                        Text("没有匹配「\(targetSearch)」的会话")
                            .foregroundStyle(.secondary)
                    }
                    ForEach(filteredTargets) { pane in
                        Button {
                            targetId = pane.id
                        } label: {
                            HStack(spacing: 10) {
                                Image(systemName: pane.id == targetId
                                      ? "checkmark.circle.fill" : "circle")
                                    .foregroundStyle(pane.id == targetId
                                                     ? Color.accentColor
                                                     : Color.secondary)
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(pane.number.map {
                                        "#\($0) \(pane.displayTitle)"
                                    } ?? pane.displayTitle)
                                        .lineLimit(1)
                                        .foregroundStyle(.primary)
                                    Text(targetSubtitle(pane))
                                        .font(.caption)
                                        .foregroundStyle(.secondary)
                                        .lineLimit(1)
                                }
                                Spacer()
                            }
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                    }
                }
            } header: {
                Text("目标")
            } footer: {
                if !targets.isEmpty {
                    Text("共 \(targets.count) 个会话，当前显示 \(filteredTargets.count) 个。支持多词、引号短语、* 跨段与简繁匹配。")
                }
            }
            .disabled(busy)
            Section {
                Picker("交接方式", selection: $mode) {
                    ForEach(HandoffMode.allCases) { mode in
                        Text(mode.label).tag(mode)
                    }
                }
                if mode == .smart {
                    if models.isEmpty {
                        Text("尚无可用摘要模型，请在交接主机配置 TMUXWEB_HANDOFF_MODELS。")
                            .foregroundStyle(.secondary)
                    } else {
                        Picker("摘要模型", selection: $modelId) {
                            ForEach(models) { model in
                                Text(model.id).tag(model.id)
                            }
                        }
                        Toggle(isOn: $consent) {
                            Text("同意预览时将对话节选和工具状态发给该服务，可能产生费用。")
                        }
                    }
                }
                if let optionsError {
                    Text(optionsError)
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                }
            } header: {
                Text("交接方式")
            } footer: {
                if mode == .smart, let service = selectedModel?.serviceLabel {
                    Text("摘要服务 · \(service)。\(mode.hint)")
                } else {
                    Text(mode.hint)
                }
            }
            .disabled(busy)
            Section {
                TextEditor(text: $request)
                    .frame(minHeight: 90)
            } header: {
                Text("交接请求")
            } footer: {
                Text("\(trimmedRequest.count) / 4000 字。历史对话会随请求一起带到目标会话。")
            }
            .disabled(busy)
            if !grants.isEmpty {
                Section {
                    ForEach(grants) { grant in
                        HStack(spacing: 10) {
                            VStack(alignment: .leading, spacing: 2) {
                                Text(grantTargetLabel(grant))
                                    .lineLimit(1)
                                Text(grantStatus(grant))
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                            }
                            Spacer()
                            Button(role: .destructive) {
                                Task { await revoke(grant) }
                            } label: {
                                if revoking.contains(grant.revision) {
                                    ProgressView()
                                } else {
                                    Text("撤销")
                                }
                            }
                            .disabled(revoking.contains(grant.revision))
                        }
                    }
                } header: {
                    Text("回查授权")
                } footer: {
                    Text("撤销后接收方不能再通过 MCP 回查快照；已经发到目标会话的文字不受影响。")
                }
            }
            if let notice {
                Section { Text(notice).foregroundStyle(.secondary) }
            }
            if let error {
                Section { Text(error).foregroundStyle(.red) }
            }
            Section {
                Button {
                    Task { await preview() }
                } label: {
                    if busy && plan == nil {
                        HStack(spacing: 8) {
                            ProgressView()
                            Text(mode == .smart ? "正在生成摘要…" : "正在读取两个会话…")
                        }
                    } else {
                        Text(plan == nil ? "预览交接" : "重新预览")
                    }
                }
                .disabled(!canPreview)
            }
            if let plan {
                planSection(plan)
            }
            if let draftText, !draftText.isEmpty {
                Section("草稿（粘贴到目标会话的输入框）") {
                    Text(draftText)
                        .font(.callout)
                        .textSelection(.enabled)
                    Button {
                        UIPasteboard.general.string = draftText
                        copied = true
                    } label: {
                        Label(copied ? "已复制" : "复制草稿",
                              systemImage: copied ? "checkmark" : "doc.on.doc")
                    }
                }
            }
        }
        .navigationTitle("交接会话")
        .navigationBarTitleDisplayMode(.inline)
        .task { await loadOptions() }
        .onChange(of: targetId) { _, _ in invalidatePlan() }
        .onChange(of: request) { _, _ in invalidatePlan() }
        // Mode / model changes void the preview and, as on web,
        // withdraw summary consent: consent is per service.
        .onChange(of: mode) { _, _ in consent = false; invalidatePlan() }
        .onChange(of: modelId) { _, _ in consent = false; invalidatePlan() }
        .onChange(of: consent) { _, _ in invalidatePlan() }
    }

    @ViewBuilder
    private func planSection(_ plan: HandoffResult) -> some View {
        Section("预览") {
            LabeledContent("交接方式",
                           value: HandoffMode(rawValue: plan.mode ?? "")?.label ?? mode.label)
            LabeledContent("携带消息", value: "\(plan.count ?? 0) 条")
            LabeledContent("省略", value: "\(plan.omitted ?? 0) 条")
            LabeledContent("增量交接", value: (plan.incremental ?? false) ? "是（只带新增）" : "否")
            LabeledContent("历史不完整", value: (plan.limited ?? false) ? "是（更早的记录未带上）" : "否")
            if plan.mode == HandoffMode.demand.rawValue {
                LabeledContent("可回查快照",
                               value: "\(plan.snapshotCount ?? 0) 条\((plan.snapshotLimited ?? false) ? "（部分历史）" : "")，提交后 30 分钟内可用")
            }
            LabeledContent("投递方式",
                           value: (plan.direct ?? false) ? "直接交接（服务器代发）" : "生成草稿（手动粘贴）")
            if let history = plan.history, !history.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    Text(plan.mode == HandoffMode.smart.rawValue ? "智能摘要" : "历史节选")
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                    Text(String(history.prefix(2000)))
                        .font(.callout)
                        .textSelection(.enabled)
                    if history.count > 2000 {
                        Text("节选已截断显示，实际携带 \(history.count) 字。")
                            .font(.footnote)
                            .foregroundStyle(.secondary)
                    }
                }
                .padding(.vertical, 4)
            } else {
                Text(plan.mode == HandoffMode.smart.rawValue
                     ? "摘要为空。" : "没有需要携带的历史对话。")
                    .foregroundStyle(.secondary)
            }
            Button {
                Task { await deliver(plan) }
            } label: {
                if busy {
                    ProgressView()
                } else {
                    Text((plan.direct ?? false) ? "直接交接" : "生成草稿")
                }
            }
            .disabled(busy)
        }
    }

    private func targetSubtitle(_ pane: Pane) -> String {
        var parts = [pane.hostName, pane.session, pane.windowName,
                     pane.provider, pane.path]
            .compactMap { $0 }
            .filter { !$0.isEmpty }
        if !pane.hasChat { parts.append("无对话记录") }
        return parts.joined(separator: " · ")
    }

    private func targetLabel(_ pane: Pane) -> String {
        let suffix = pane.session ?? pane.id
        let base = pane.displayTitle == suffix ? pane.displayTitle : "\(pane.displayTitle) · \(suffix)"
        return pane.hasChat ? base : "\(base)（无对话记录）"
    }

    private func grantTargetLabel(_ grant: HandoffGrant) -> String {
        if let pane = panes.first(where: { $0.id == grant.target }) {
            return targetLabel(pane)
        }
        return grant.target
    }

    private func grantStatus(_ grant: HandoffGrant) -> String {
        grant.active
            ? "可回查 · 剩余约 \(max(1, (grant.seconds + 59) / 60)) 分钟"
            : "未提交 · 草稿发送后生效"
    }

    /// Models + live grants. Failure only disables smart and
    /// hides the grants list (web toasts and continues); quick
    /// and demand preview stay available.
    private func loadOptions() async {
        do {
            let options = try await api.handoffOptions(source: sourcePane.id)
            models = options.models
            grants = options.grants
            optionsError = nil
            // Defaulting the model fires onChange, which voids a
            // preview / draft; never do it over live content
            // (e.g. the grants refresh after a demand draft).
            if plan == nil, draftText == nil,
               !models.contains(where: { $0.id == modelId }) {
                modelId = models.first?.id ?? ""
            }
        } catch {
            optionsError = "未能读取回查授权和模型，请稍后重试；快速 / 按需交接仍可预览。"
        }
    }

    private func revoke(_ grant: HandoffGrant) async {
        revoking.insert(grant.revision)
        error = nil
        do {
            try await api.revokeHandoffGrant(revision: grant.revision)
            grants.removeAll { $0.revision == grant.revision }
            notice = "已撤销回查权限；已经发到目标会话的文字不受影响。"
        } catch {
            self.error = error.localizedDescription
        }
        revoking.remove(grant.revision)
    }

    /// Any edit after previewing voids the pinned revision.
    private func invalidatePlan() {
        if plan != nil || draftText != nil {
            plan = nil
            draftText = nil
            copied = false
            notice = "内容已修改，请重新预览。"
        }
    }

    private func preview() async {
        busy = true
        error = nil
        notice = nil
        draftText = nil
        copied = false
        do {
            plan = try await api.handoff(source: sourcePane.id,
                                         target: targetId,
                                         request: trimmedRequest,
                                         mode: mode, model: modelId,
                                         consent: consent,
                                         revision: "",
                                         delivery: "preview")
        } catch {
            plan = nil
            self.error = error.localizedDescription
        }
        busy = false
    }

    private func deliver(_ preview: HandoffResult) async {
        let direct = preview.direct ?? false
        busy = true
        error = nil
        notice = nil
        do {
            // Repeat mode / model / consent exactly: the server
            // signature covers them, and smart reuses the
            // previewed summary instead of charging again. Any
            // edit since preview already voided the plan above.
            let result = try await api.handoff(
                source: sourcePane.id,
                target: targetId,
                request: trimmedRequest,
                mode: mode, model: modelId, consent: consent,
                revision: preview.revision ?? "",
                delivery: direct ? "direct" : "draft")
            // Consume the preview so the same revision cannot be
            // delivered twice by a second tap.
            plan = nil
            if direct {
                draftText = nil
                notice = (result.submitted ?? false)
                    ? (mode == .demand
                       ? "已直接交接到目标会话。接收方 30 分钟内可回查快照，可在「回查授权」中撤销。"
                       : "已直接交接到目标会话。")
                    : "服务器已接受交接，但未确认提交，请到目标会话确认。"
            } else {
                draftText = result.text ?? ""
                notice = mode == .demand
                    ? "草稿已生成，复制后粘贴到目标会话的输入框发送。请勿编辑签名草稿；发送后回查才生效，未提交的草稿 10 分钟后失效。"
                    : "草稿已生成，复制后粘贴到目标会话的输入框发送。请勿编辑签名草稿，要修改请重新预览。"
            }
            // A confirmed demand handoff now appears in the
            // grants list (draft = 未提交, direct = active).
            if mode == .demand { await loadOptions() }
        } catch {
            if case let APIError.http(code, _) = error, code == 409 {
                plan = nil
                draftText = nil
                self.error = "会话或对话记录已变化（或目标正忙），请重新预览后再交接。"
            } else {
                self.error = error.localizedDescription
            }
        }
        busy = false
    }
}
