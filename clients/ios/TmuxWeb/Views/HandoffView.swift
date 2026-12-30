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
/// Main 0.111 + 0.119 modes, mirroring web/assets/chat-handoff.js:
/// smart (default, like web) compresses through the server
/// APIRouter DeepSeek Flash alias the options route lists
/// first, or a configured summary service; harness compresses
/// through a user-picked idle Harness/Bot Chat (the excerpt
/// lands in that Chat at preview). Both need explicit consent,
/// preview a downloadable handover.md, reuse the summary on
/// confirm and open no history lookup. Demand adds a revocable
/// read-only MCP snapshot grant that activates on submission
/// for 30 minutes; quick is excerpt-only. Target and
/// compressor share the sidebar search (number, host, Bot
/// name, simplified/traditional, multi-word). Live grants for
/// this source are listed from the options route and can be
/// revoked here.
struct HandoffView: View {
    let api: APIClient
    let sourcePane: Pane

    @State private var panes: [Pane]
    @State private var targetId: String
    @State private var targetSearch = ""
    @State private var compressorId: String
    @State private var compressorSearch = ""
    @State private var botNames: [String: String] = [:]
    @State private var mode: HandoffMode = .smart
    @State private var models: [HandoffModelOption] = []
    @State private var modelId = ""
    @State private var consent = false
    @State private var grants: [HandoffGrant] = []
    @State private var optionsError: String?
    @State private var revoking: Set<String> = []
    @State private var request = ""
    @State private var plan: HandoffResult?
    @State private var handoverURL: URL?
    @State private var draftText: String?
    @State private var notice: String?
    @State private var error: String?
    @State private var busy = false
    @State private var copied = false
    @State private var hosts: [Host] = []
    @State private var showNewSession = false
    /// Create-new target gate: from tapping create until
    /// the exact created pane is eligible (or the user
    /// explicitly picks another target), preview is
    /// disabled and no unrelated pane may be auto-selected.
    /// `createPending` covers sheet + adoption polling;
    /// `awaitingCreatedTarget` means creation succeeded
    /// but the pane is not listed yet (selection cleared).
    @State private var createPending = false
    @State private var awaitingCreatedTarget = false
    @State private var createGeneration = 0
    @State private var createdInSheet = false

    init(api: APIClient, sourcePane: Pane, panes: [Pane]) {
        self.api = api
        self.sourcePane = sourcePane
        _panes = State(initialValue: panes)
        let agents = panes.filter {
            $0.id != sourcePane.id && $0.isHandoffAgent
        }
        let target = agents.first?.id ?? ""
        _targetId = State(initialValue: target)
        _compressorId = State(
            initialValue: agents.first { $0.id != target }?.id ?? "")
    }

    /// Web targets(): agent panes only, never the source.
    private var targets: [Pane] {
        panes.filter { $0.id != sourcePane.id && $0.isHandoffAgent }
    }

    /// The compressor must be independent of source and target
    /// (web picker excludes the selected target; the server
    /// also rejects a shared native session).
    private var compressors: [Pane] {
        targets.filter { $0.id != targetId }
    }

    /// Unified sidebar search (multi-word AND, "phrase", `*`
    /// ordered pieces, simplified/traditional variants — the
    /// same PaneContentSearch as the sidebar) over number,
    /// host, session, Bot name and the rest of the web
    /// paneSearchHaystack. `#N` pins the number exactly.
    private func filtered(_ rows: [Pane], search: String) -> [Pane] {
        let terms = PaneContentSearch.terms(from: search)
        guard !terms.isEmpty else { return rows }
        return rows.filter { pane in
            terms.allSatisfy { term in
                if PaneContentSearch.isNumberTerm(term) {
                    return pane.number.map { term == "#\($0)" } ?? false
                }
                return PaneContentSearch.matches(
                    haystack(pane), terms: [term])
            }
        }
    }

    /// "host/botId" for a Bot pane (web bot key), nil otherwise.
    private func botKey(_ pane: Pane) -> String? {
        guard let botChat = pane.botChat, !botChat.isEmpty else {
            return nil
        }
        let botId = botChat.split(separator: "/").first
            .map(String.init) ?? botChat
        return (pane.hostId ?? "localhost") + "/" + botId
    }

    /// "Bot · <name>", falling back to the bot id segment
    /// until the catalog names land (web picker label).
    private func botLabel(_ pane: Pane) -> String? {
        guard let key = botKey(pane) else { return nil }
        let fallback = key.split(separator: "/").last
            .map(String.init) ?? key
        return "Bot · " + (botNames[key] ?? fallback)
    }

    private func haystack(_ pane: Pane) -> String {
        [pane.customName, pane.title, pane.target, pane.command,
         pane.provider, pane.id, pane.path, pane.session,
         pane.window, pane.windowName, pane.hostName, pane.hostId,
         pane.number.map(String.init),
         pane.number.map { "#\($0)" },
         pane.number.map { (pane.prefix ?? "") + "#\($0)" },
         botLabel(pane), botKey(pane), pane.botChat]
            .compactMap { $0 }
            .joined(separator: " ")
    }

    private var selectedTarget: Pane? {
        targets.first { $0.id == targetId }
    }

    private var selectedCompressor: Pane? {
        compressors.first { $0.id == compressorId }
    }

    private var trimmedRequest: String {
        request.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private var selectedModel: HandoffModelOption? {
        models.first { $0.id == modelId }
    }

    private var createGateActive: Bool {
        createPending || awaitingCreatedTarget
    }

    private var canPreview: Bool {
        guard !busy, !createGateActive, !targetId.isEmpty,
              !trimmedRequest.isEmpty,
              trimmedRequest.count <= 4000 else { return false }
        switch mode {
        case .smart:
            return !modelId.isEmpty && consent
        case .harness:
            return !compressorId.isEmpty
                && compressorId != targetId
                && compressorId != sourcePane.id && consent
        case .demand, .quick:
            return true
        }
    }

    /// Web describe(): the line under the mode picker.
    private var modeHint: String {
        switch mode {
        case .smart:
            if let model = selectedModel {
                let service = model.serviceLabel ?? model.id
                return "摘要服务 · \(service)。生成 handover.md，请核对后提交。"
            }
            return mode.hint
        case .harness:
            return compressorId.isEmpty ? mode.hint
                : "预览会向所选 Harness 或 Bot 的现有 Chat 发送一次摘要请求。节选将留在该会话中，生成 handover.md 后请核对。"
        case .demand, .quick:
            return mode.hint
        }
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
                Picker("交接方式", selection: $mode) {
                    ForEach(HandoffMode.allCases) { mode in
                        Text(mode.label).tag(mode)
                    }
                }
                if mode == .smart {
                    if models.isEmpty {
                        Text("未发现摘要服务，可选「智能压缩 · Harness / Bot」或按需交接。")
                            .foregroundStyle(.secondary)
                    } else {
                        Picker("摘要模型", selection: $modelId) {
                            ForEach(models) { model in
                                Text(model.id).tag(model.id)
                            }
                        }
                    }
                }
                // Web hides the consent row when smart has no
                // service to consent to.
                if mode.isCompression
                    && !(mode == .smart && models.isEmpty) {
                    Toggle(isOn: $consent) {
                        Text("同意预览时将对话节选和工具状态交给所选压缩方，可能产生费用。")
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
                Text(modeHint)
            }
            .disabled(busy)
            if mode == .harness {
                panePicker(title: "压缩会话", rows: compressors,
                           search: $compressorSearch,
                           selection: $compressorId,
                           selected: selectedCompressor)
            }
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
                            Text(mode.isCompression
                                 ? "正在生成 handover.md…"
                                 : "正在读取两个会话…")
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
            Section {
                Button {
                    beginCreateTarget()
                } label: {
                    Label("新建会话作为目标", systemImage: "plus.circle")
                }
                .disabled(busy || createPending)
            } footer: {
                Text("复用主机新建会话界面（选主机与 harness，默认来源主机与目录）；创建后只选为目标，不会自动发送。")
            }
            panePicker(title: "目标会话", rows: targets,
                       search: $targetSearch, selection: $targetId,
                       selected: selectedTarget, limit: 8,
                       suppressAutoSelect: createGateActive,
                       onExplicitSelect: { _ in
                           explicitTargetSelection()
                       })
        }
        .navigationTitle("交接会话")
        .navigationBarTitleDisplayMode(.inline)
        .sheet(isPresented: $showNewSession,
               onDismiss: createSheetDismissed) {
            NewSessionView(
                api: api, hosts: hosts,
                initialHostId: sourcePane.hostId,
                initialPath: sourcePane.path ?? "$HOME/workspace",
                requireAgent: true,
                onCreatedDetail: { newId, hostId, sessionName in
                    createdInSheet = true
                    let generation = createGeneration
                    Task {
                        await adoptCreatedTarget(
                            newId, hostId: hostId,
                            sessionName: sessionName,
                            generation: generation)
                    }
                })
        }
        .onDisappear {
            // Leaving (or a new source) voids any in-flight
            // adoption; its late completion touches nothing.
            createGeneration += 1
            createPending = false
            awaitingCreatedTarget = false
        }
        .task {
            await loadOptions()
            await refreshPanesAndBotNames()
        }
        // Any identity change voids the preview; changing who
        // receives or compresses also withdraws consent (web
        // changed()): consent is per recipient/compressor.
        .onChange(of: targetId) { _, _ in
            consent = false
            if compressorId == targetId {
                compressorId = compressors.first?.id ?? ""
            }
            invalidatePlan()
        }
        .onChange(of: compressorId) { _, _ in
            consent = false
            invalidatePlan()
        }
        .onChange(of: request) { _, _ in invalidatePlan() }
        .onChange(of: mode) { _, newMode in
            consent = false
            // Web provider select always has a value: default
            // to the first model (DeepSeek Flash) on entry.
            if newMode == .smart,
               !models.contains(where: { $0.id == modelId }) {
                modelId = models.first?.id ?? ""
            }
            invalidatePlan()
        }
        .onChange(of: modelId) { _, _ in consent = false; invalidatePlan() }
        .onChange(of: consent) { _, _ in invalidatePlan() }
    }

    /// One searchable session picker, shared verbatim by the
    /// target and the compressor (web picker()): same search
    /// field, same filtering, same row labels.
    @ViewBuilder
    private func panePicker(title: String, rows: [Pane],
                            search: Binding<String>,
                            selection: Binding<String>,
                            selected: Pane?,
                            limit: Int? = nil,
                            suppressAutoSelect: Bool = false,
                            onExplicitSelect: ((String) -> Void)? = nil)
        -> some View {
        let matched = filtered(rows, search: search.wrappedValue)
        // Bounded height: the target list sits at the bottom
        // and only renders the first matches (search narrows).
        let shown = limit.map { Array(matched.prefix($0)) } ?? matched
        Section {
            if rows.isEmpty {
                Text(title == "目标会话"
                     ? "请先打开另一个 harness 会话。"
                     : "没有可用的压缩会话，请先打开一个空闲的 Harness 或 Bot Chat。")
                    .foregroundStyle(.secondary)
            } else {
                HStack(spacing: 6) {
                    Image(systemName: "magnifyingglass")
                        .foregroundStyle(.secondary)
                    TextField("搜索编号、主机、会话或 Bot", text: search)
                        .autocorrectionDisabled()
                        .textInputAutocapitalization(.never)
                    if !search.wrappedValue.isEmpty {
                        Button {
                            search.wrappedValue = ""
                        } label: {
                            Image(systemName: "xmark.circle.fill")
                                .foregroundStyle(.secondary)
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("清除搜索")
                    }
                }
                if let selected {
                    LabeledContent("已选", value: paneLabel(selected))
                        .font(.callout)
                }
                if shown.isEmpty {
                    Text("没有匹配的会话")
                        .foregroundStyle(.secondary)
                }
                ForEach(shown) { pane in
                    Button {
                        onExplicitSelect?(pane.id)
                        selection.wrappedValue = pane.id
                    } label: {
                        HStack(spacing: 10) {
                            Image(systemName: pane.id == selection.wrappedValue
                                  ? "checkmark.circle.fill" : "circle")
                                .foregroundStyle(pane.id == selection.wrappedValue
                                                 ? Color.accentColor
                                                 : Color.secondary)
                            VStack(alignment: .leading, spacing: 2) {
                                Text(paneLabel(pane))
                                    .lineLimit(1)
                                    .foregroundStyle(.primary)
                                Text(paneSubtitle(pane))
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
            Text(title)
        } footer: {
            if !rows.isEmpty {
                Text("共 \(rows.count) 个会话，匹配 \(matched.count) 个，当前显示 \(shown.count) 个。支持编号、主机、Bot 名称、多词与简繁匹配。")
            }
        }
        .disabled(busy)
        // Web select semantics: filtering keeps the previous
        // selection only while it still matches, else the
        // first match (or nothing) becomes the selection —
        // a no-match search must not preview to a hidden pane.
        // While a created target is gated, search must not
        // auto-select an unrelated pane either; only an
        // explicit tap (or the exact created pane) selects.
        .onChange(of: search.wrappedValue) { _, query in
            let matches = filtered(rows, search: query)
            if !matches.contains(where: {
                $0.id == selection.wrappedValue
            }) {
                selection.wrappedValue = suppressAutoSelect
                    ? "" : (matches.first?.id ?? "")
            }
        }
    }

    @ViewBuilder
    private func planSection(_ plan: HandoffResult) -> some View {
        let compression = HandoffMode(
            rawValue: plan.mode ?? "")?.isCompression ?? mode.isCompression
        Section("预览") {
            LabeledContent("交接方式",
                           value: HandoffMode(rawValue: plan.mode ?? "")?.label ?? mode.label)
            if compression {
                LabeledContent("文件", value: "handover.md")
            }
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
                    Text(compression ? "handover.md" : "历史节选")
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                    Text(String(history.prefix(2000)))
                        .font(.callout)
                        .textSelection(.enabled)
                    if history.count > 2000 {
                        Text("已截断显示，实际 \(history.count) 字；下载 handover.md 查看全文。")
                            .font(.footnote)
                            .foregroundStyle(.secondary)
                    }
                }
                .padding(.vertical, 4)
            } else {
                Text(compression
                     ? "摘要为空。" : "没有需要携带的历史对话。")
                    .foregroundStyle(.secondary)
            }
            if compression, let handoverURL {
                ShareLink(item: handoverURL) {
                    Label("下载 handover.md",
                          systemImage: "arrow.down.doc")
                }
            }
            Button {
                Task { await deliver(plan) }
            } label: {
                if busy {
                    ProgressView()
                } else {
                    Text((plan.direct ?? false) ? "确认发送" : "打开目标草稿")
                }
            }
            .disabled(busy)
        }
    }

    /// "#N Bot · name · title" (web option label).
    private func paneLabel(_ pane: Pane) -> String {
        var parts: [String] = []
        if let number = pane.number { parts.append("#\(number)") }
        if let bot = botLabel(pane) { parts.append(bot) }
        parts.append(pane.displayTitle)
        return parts.joined(separator: " · ")
    }

    private func paneSubtitle(_ pane: Pane) -> String {
        var parts = [pane.hostName ?? pane.hostId, pane.session,
                     pane.windowName, pane.provider ?? pane.command,
                     pane.path]
            .compactMap { $0 }
            .filter { !$0.isEmpty }
        if !pane.hasChat { parts.append("无对话记录") }
        return parts.joined(separator: " · ")
    }

    private func grantTargetLabel(_ grant: HandoffGrant) -> String {
        if let pane = panes.first(where: { $0.id == grant.target }) {
            return paneLabel(pane)
        }
        return grant.target
    }

    private func grantStatus(_ grant: HandoffGrant) -> String {
        grant.active
            ? "可回查 · 剩余约 \(max(1, (grant.seconds + 59) / 60)) 分钟"
            : "未提交 · 草稿发送后生效"
    }

    /// Models + live grants. The first model is the default
    /// (0.119: APIRouter · DeepSeek Flash when the server
    /// route exists). Failure only disables smart and hides
    /// the grants list (web toasts and continues); the other
    /// modes stay available.
    private func loadOptions() async {
        do {
            let options = try await api.handoffOptions(source: sourcePane.id)
            models = options.models
            grants = options.grants
            optionsError = nil
            // Defaulting the model fires onChange, which voids a
            // preview / draft; never do it over live content
            // (e.g. the grants refresh after a demand draft).
            if plan == nil, draftText == nil, mode == .smart,
               !models.contains(where: { $0.id == modelId }) {
                modelId = models.first?.id ?? ""
            }
        } catch {
            optionsError = "未能读取回查授权和模型，请稍后重试；其他交接方式仍可预览。"
        }
    }

    /// The pane list handed in can be a stale snapshot (or
    /// empty before PaneDetail's first load); refresh it once
    /// at open, then read Bot names for the hosts that have
    /// Bot panes so search matches names, not just ids.
    private func refreshPanesAndBotNames() async {
        if let fetched = try? await api.hosts(refresh: false) {
            hosts = fetched
            let fresh = fetched.flatMap { $0.panes ?? [] }
            if !fresh.isEmpty {
                panes = fresh
                if !targets.contains(where: { $0.id == targetId }) {
                    // While a created target is gated, a
                    // refresh must not substitute the first
                    // unrelated pane for the missing one.
                    targetId = createGateActive
                        ? "" : (targets.first?.id ?? "")
                }
                if !compressors.contains(where: { $0.id == compressorId }) {
                    compressorId = compressors.first?.id ?? ""
                }
            }
        }
        let botHosts = targets.compactMap { pane -> String? in
            botKey(pane) == nil ? nil : (pane.hostId ?? "localhost")
        }
        if !botHosts.isEmpty {
            let names = await api.handoffBotNames(hosts: botHosts)
            if !names.isEmpty { botNames = names }
        }
    }

    /// Tapping create voids the old plan/consent at once
    /// and gates preview until the exact created pane is
    /// eligible or the user explicitly picks another
    /// target. The request is left untouched throughout.
    private func beginCreateTarget() {
        createGeneration += 1
        createPending = true
        awaitingCreatedTarget = false
        createdInSheet = false
        consent = false
        invalidatePlan()
        notice = "正在新建目标会话，创建完成前不能预览。"
        showNewSession = true
    }

    /// Sheet dismissed without creating: cancel the gate,
    /// keep the previous selection, plan/consent stay void.
    /// A created sheet dismisses after onCreatedDetail and
    /// must not cancel adoption.
    private func createSheetDismissed() {
        guard createPending, !createdInSheet else { return }
        createGeneration += 1
        createPending = false
        awaitingCreatedTarget = false
        consent = false
        notice = "已取消新建目标会话，请核对目标后预览。"
    }

    /// An explicit tap supersedes a pending creation; its
    /// late completion must not override this selection.
    private func explicitTargetSelection() {
        guard createGateActive else { return }
        createGeneration += 1
        createPending = false
        awaitingCreatedTarget = false
        notice = nil
    }

    /// New-session target: creation succeeded, so clear the
    /// old selection immediately, then refresh until the
    /// exact created pane (by id, or by session+host when
    /// the create response reported no pane) is eligible
    /// and select only it. Never auto-submit. A generation
    /// mismatch (cancel/reopen/manual pick/source change)
    /// makes every late step a no-op.
    private func adoptCreatedTarget(_ newId: String?,
                                    hostId: String,
                                    sessionName: String?,
                                    generation: Int) async {
        guard generation == createGeneration, createPending
        else { return }
        awaitingCreatedTarget = true
        targetId = ""
        targetSearch = ""
        consent = false
        invalidatePlan()
        notice = "已新建会话，正在等待它出现在列表…"
        for _ in 0..<6 {
            await refreshPanesAndBotNames()
            guard generation == createGeneration, createPending
            else { return }
            let exact = targets.first { pane in
                if let newId { return pane.id == newId }
                guard let sessionName, !sessionName.isEmpty
                else { return false }
                return pane.session == sessionName
                    && (pane.hostId ?? "localhost") == hostId
            }
            if let exact {
                targetId = exact.id
                if compressorId == exact.id {
                    compressorId = compressors.first?.id ?? ""
                }
                awaitingCreatedTarget = false
                createPending = false
                consent = false
                invalidatePlan()
                notice = "已新建目标会话，核对后点预览交接。"
                return
            }
            try? await Task.sleep(nanoseconds: 700_000_000)
            guard generation == createGeneration, createPending
            else { return }
        }
        createPending = false
        consent = false
        notice = "新建会话尚未出现在列表，预览已禁用；等它出现后重新打开交接，或手动另选目标。"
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

    /// Any edit after previewing voids the pinned revision
    /// (and its downloadable handover.md).
    private func invalidatePlan() {
        if plan != nil || draftText != nil {
            plan = nil
            handoverURL = nil
            draftText = nil
            copied = false
            notice = "内容已修改，请重新预览。"
        }
    }

    private func preview() async {
        guard !createGateActive else { return }
        let target = targetId, text = trimmedRequest
        let generation = createGeneration
        busy = true
        error = nil
        notice = nil
        draftText = nil
        handoverURL = nil
        copied = false
        do {
            let result = try await api.handoff(
                source: sourcePane.id, target: target,
                request: text, mode: mode,
                model: modelId, compressor: compressorId,
                consent: consent, revision: "",
                delivery: "preview")
            // A result for a superseded target/request (or
            // during create gating) must never become a plan.
            guard generation == createGeneration,
                  !createGateActive, targetId == target,
                  trimmedRequest == text else {
                plan = nil
                busy = false
                return
            }
            plan = result
            if mode.isCompression {
                handoverURL = writeHandoverFile(
                    history: result.history ?? "")
            }
        } catch {
            plan = nil
            // A failed compression preview may still have
            // reached the compressor Chat; web tells the user
            // to look there instead of retrying blindly.
            consent = false
            self.error = error.localizedDescription
        }
        busy = false
    }

    /// The exact web download body, written once at preview
    /// (never per render) to a temp handover.md for ShareLink
    /// save-to-Files. Confirming does not write this file
    /// anywhere on the target — it reuses the preview.
    private func writeHandoverFile(history: String) -> URL? {
        let body = "# handover.md\n\n" + history
            + "\n\n## 当前请求\n\n" + trimmedRequest + "\n"
        let dir = FileManager.default.temporaryDirectory
            .appendingPathComponent(
                "tmuxweb-handover-\(UUID().uuidString)",
                isDirectory: true)
        let url = dir.appendingPathComponent("handover.md")
        do {
            try FileManager.default.createDirectory(
                at: dir, withIntermediateDirectories: true)
            try body.write(to: url, atomically: true,
                           encoding: .utf8)
            return url
        } catch {
            return nil
        }
    }

    private func deliver(_ preview: HandoffResult) async {
        guard !createGateActive else { return }
        let direct = preview.direct ?? false
        let target = targetId, text = trimmedRequest
        let generation = createGeneration
        busy = true
        error = nil
        notice = nil
        do {
            // Repeat mode / model / compressor / consent
            // exactly: the server signature covers them, and
            // compression reuses the previewed summary instead
            // of charging again. Any edit since preview
            // already voided the plan above.
            let result = try await api.handoff(
                source: sourcePane.id,
                target: target,
                request: text,
                mode: mode, model: modelId,
                compressor: compressorId, consent: consent,
                revision: preview.revision ?? "",
                delivery: direct ? "direct" : "draft")
            guard generation == createGeneration,
                  !createGateActive, targetId == target,
                  trimmedRequest == text else {
                plan = nil
                handoverURL = nil
                busy = false
                return
            }
            // Consume the preview so the same revision cannot be
            // delivered twice by a second tap.
            plan = nil
            handoverURL = nil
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
                handoverURL = nil
                draftText = nil
                self.error = "会话或对话记录已变化（或目标正忙），请重新预览后再交接。"
            } else {
                self.error = error.localizedDescription
            }
        }
        busy = false
    }
}
