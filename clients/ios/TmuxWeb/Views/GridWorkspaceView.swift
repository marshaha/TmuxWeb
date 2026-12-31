import SwiftUI
import UIKit

// Grid workspace: fixed layout presets (1x2 / 2x2 / 2x3, columns x
// rows) with one pane per cell. Each cell switches between a live
// tail (paneTail, 5s poll, monospaced), a read-only chat tail
// (transcript, last messages) and a terminal entry that hands the
// pane back through onOpenPane. Tapping a cell title maximizes it
// into a full-screen single-cell view with the same mode switch.
// Layout persists via @AppStorage; per-pane mode persists in
// UserDefaults keyed by pane id.

enum GridWorkspaceLayout: String, CaseIterable, Identifiable {
    case oneByTwo = "1x2"
    case twoByTwo = "2x2"
    case twoByThree = "2x3"

    var id: String { rawValue }
    var columns: Int { self == .oneByTwo ? 1 : 2 }
    var rows: Int {
        switch self {
        case .oneByTwo: return 2
        case .twoByTwo: return 2
        case .twoByThree: return 3
        }
    }
    var cellCount: Int { columns * rows }
}

enum GridCellMode: String, CaseIterable, Identifiable {
    case tail = "尾部"
    case chat = "对话"
    case terminal = "终端"

    var id: String { rawValue }
    var systemImage: String {
        switch self {
        case .tail: return "text.alignleft"
        case .chat: return "bubble.left.and.bubble.right"
        case .terminal: return "terminal"
        }
    }
}

private struct GridSlotRef: Identifiable {
    let index: Int
    var id: Int { index }
}

struct GridWorkspaceView: View {
    let client: APIClient
    let panes: [Pane]
    let onOpenPane: (Pane) -> Void

    @AppStorage("gridWorkspace.layout") private var layoutRaw =
        GridWorkspaceLayout.twoByTwo.rawValue
    /// Pane id per slot, nil = empty slot. Sized to the layout.
    @State private var slots: [String?] = []
    @State private var modes: [String: String] = GridWorkspaceView.loadModes()
    @State private var pickerSlot: GridSlotRef?
    @State private var maximized: Pane?

    private var layout: GridWorkspaceLayout {
        GridWorkspaceLayout(rawValue: layoutRaw) ?? .twoByTwo
    }

    var body: some View {
        GeometryReader { geo in
            VStack(spacing: 10) {
                Picker("布局", selection: $layoutRaw) {
                    ForEach(GridWorkspaceLayout.allCases) { preset in
                        Text(preset.rawValue).tag(preset.rawValue)
                    }
                }
                .pickerStyle(.segmented)
                .padding(.horizontal, 10)

                ScrollView {
                    VStack(spacing: 10) {
                        ForEach(0..<layout.rows, id: \.self) { row in
                            HStack(spacing: 10) {
                                ForEach(0..<layout.columns, id: \.self) { col in
                                    cellView(slot: row * layout.columns + col,
                                             height: cellHeight(geo.size.height))
                                }
                            }
                        }
                    }
                    .padding(.horizontal, 10)
                    .padding(.bottom, 10)
                }
            }
            .padding(.top, 10)
        }
        .navigationTitle("网格工作区")
        .onAppear { normalizeSlots() }
        .onChange(of: layoutRaw) { _, _ in normalizeSlots() }
        .onChange(of: panes.map(\.id)) { _, _ in normalizeSlots() }
        .sheet(item: $pickerSlot) { ref in
            panePicker(slot: ref.index)
            .presentationDetents([.large])
        }
        .fullScreenCover(item: $maximized) { pane in
            NavigationStack {
                GridWorkspaceCell(
                    client: client, pane: pane,
                    mode: mode(for: pane),
                    isMaximized: true,
                    onModeChange: { setMode($0, for: pane) },
                    onOpen: {
                        maximized = nil
                        DispatchQueue.main.asyncAfter(deadline: .now() + 0.35) {
                            onOpenPane(pane)
                        }
                    },
                    onMaximize: nil,
                    onReplace: nil)
                .padding(10)
                .navigationTitle(pane.displayTitle)
                .navigationBarTitleDisplayMode(.inline)
                .toolbar {
                    ToolbarItem(placement: .topBarTrailing) {
                        Button("关闭") { maximized = nil }
                    }
                }
            }
        }
    }

    private func cellHeight(_ total: CGFloat) -> CGFloat {
        // Picker + paddings take roughly 54pt; never squeeze a cell
        // below 180pt — the ScrollView absorbs the overflow instead.
        let available = total - 54 - CGFloat(layout.rows - 1) * 10
        return max(180, available / CGFloat(layout.rows))
    }

    @ViewBuilder
    private func cellView(slot: Int, height: CGFloat) -> some View {
        if let pane = pane(at: slot) {
            GridWorkspaceCell(
                client: client, pane: pane,
                mode: mode(for: pane),
                isMaximized: false,
                onModeChange: { setMode($0, for: pane) },
                onOpen: { onOpenPane(pane) },
                onMaximize: { maximized = pane },
                onReplace: { pickerSlot = GridSlotRef(index: slot) })
            .frame(height: height)
        } else {
            Button {
                pickerSlot = GridSlotRef(index: slot)
            } label: {
                VStack(spacing: 8) {
                    Image(systemName: "plus.rectangle.on.rectangle")
                        .font(.title2)
                    Text("选择窗格").font(.subheadline)
                }
                .foregroundStyle(.secondary)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .background(.quaternary.opacity(0.3),
                            in: RoundedRectangle(cornerRadius: 12))
                .overlay(
                    RoundedRectangle(cornerRadius: 12)
                        .strokeBorder(style: StrokeStyle(lineWidth: 1,
                                                         dash: [6, 4]))
                        .foregroundStyle(.secondary.opacity(0.5)))
            }
            .buttonStyle(.plain)
            .frame(height: height)
        }
    }

    private func panePicker(slot: Int) -> some View {
        NavigationStack {
            List {
                if pane(at: slot) != nil {
                    Section {
                        Button(role: .destructive) {
                            if slots.indices.contains(slot) { slots[slot] = nil }
                            pickerSlot = nil
                        } label: {
                            Label("清空此格", systemImage: "xmark.circle")
                        }
                    }
                }
                Section("窗格") {
                    ForEach(panes) { pane in
                        Button {
                            assign(pane, to: slot)
                            pickerSlot = nil
                        } label: {
                            HStack(spacing: 8) {
                                Image(systemName: slots.indices.contains(slot)
                                      && slots[slot] == pane.id
                                      ? "checkmark.circle.fill" : "circle")
                                    .foregroundStyle(slots.indices.contains(slot)
                                                     && slots[slot] == pane.id
                                                     ? Color.accentColor
                                                     : Color.secondary)
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(pane.displayTitle).lineLimit(1)
                                        .foregroundStyle(.primary)
                                    if let path = pane.path {
                                        Text(path).font(.caption)
                                            .foregroundStyle(.secondary)
                                            .lineLimit(1)
                                    }
                                }
                                Spacer()
                                if let other = slots.firstIndex(of: pane.id),
                                   other != slot {
                                    Text("第 \(other + 1) 格")
                                        .font(.caption2)
                                        .foregroundStyle(.secondary)
                                }
                            }
                        }
                    }
                }
            }
            .navigationTitle("第 \(slot + 1) 格窗格")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("完成") { pickerSlot = nil }
                }
            }
        }
    }

    // MARK: - slot / mode bookkeeping

    private func pane(at slot: Int) -> Pane? {
        guard slots.indices.contains(slot), let id = slots[slot] else { return nil }
        return panes.first { $0.id == id }
    }

    /// Keep the slot array sized to the layout, drop ids that no
    /// longer exist, and fill empty slots with the first panes not
    /// already shown (so first appearance shows the first N panes).
    private func normalizeSlots() {
        var next: [String?] = []
        for index in 0..<layout.cellCount {
            if slots.indices.contains(index), let id = slots[index],
               panes.contains(where: { $0.id == id }) {
                next.append(id)
            } else {
                next.append(nil)
            }
        }
        var used = Set(next.compactMap { $0 })
        for index in next.indices where next[index] == nil {
            if let candidate = panes.first(where: { !used.contains($0.id) }) {
                next[index] = candidate.id
                used.insert(candidate.id)
            }
        }
        if next != slots { slots = next }
    }

    /// Assign a pane to a slot; if it already sits in another slot,
    /// the two slots swap so no pane is shown twice.
    private func assign(_ pane: Pane, to slot: Int) {
        guard slots.indices.contains(slot) else { return }
        if let other = slots.firstIndex(of: pane.id), other != slot {
            slots[other] = slots[slot]
        }
        slots[slot] = pane.id
    }

    private func mode(for pane: Pane) -> GridCellMode {
        // Default entry is chat; a stored per-pane mode wins.
        GridCellMode(rawValue: modes[pane.id] ?? "") ?? .chat
    }

    private func setMode(_ mode: GridCellMode, for pane: Pane) {
        modes[pane.id] = mode.rawValue
        UserDefaults.standard.set(modes, forKey: "gridWorkspace.modes")
    }

    private static func loadModes() -> [String: String] {
        UserDefaults.standard.dictionary(forKey: "gridWorkspace.modes")
            as? [String: String] ?? [:]
    }
}

// MARK: - one cell

private struct GridWorkspaceCell: View {
    let client: APIClient
    let pane: Pane
    let mode: GridCellMode
    let isMaximized: Bool
    let onModeChange: (GridCellMode) -> Void
    let onOpen: () -> Void
    let onMaximize: (() -> Void)?
    let onReplace: (() -> Void)?

    @State private var tail = ""
    @State private var messages: [ChatMessage] = []
    @State private var error: String?
    /// Chat mode got a 409 "no structured transcript (yet)" — an
    /// empty state, not a read failure (same classification as
    /// ChatView.isEmptySessionError).
    @State private var chatUnavailable = false
    /// The authoritative empty-session 409: messages/cache were
    /// cleared as another session's, so the cell says 新对话
    /// rather than 暂无结构化对话.
    @State private var emptySession = false

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            header
            Divider()
            content
                .frame(maxWidth: .infinity, maxHeight: .infinity,
                       alignment: .topLeading)
        }
        .padding(10)
        .frame(maxWidth: .infinity, maxHeight: .infinity,
               alignment: .topLeading)
        .background(.quaternary.opacity(0.4),
                    in: RoundedRectangle(cornerRadius: 12))
        .task(id: "\(pane.id)|\(mode.rawValue)|\(isMaximized)") {
            await poll()
        }
    }

    // A grid cell is ~170pt wide: number + title + provider chip +
    // mode menu + two icon buttons on one row compresses the texts
    // into vertical character stacks. Non-maximized cells stack the
    // title row over a controls row; maximized keeps one row.
    @ViewBuilder
    private var header: some View {
        if isMaximized {
            HStack(spacing: 6) {
                titleButton
                Spacer(minLength: 4)
                providerChip
                modeMenu
                replaceButton
                openButton
            }
        } else {
            VStack(alignment: .leading, spacing: 4) {
                titleButton
                HStack(spacing: 8) {
                    providerChip
                    Spacer(minLength: 4)
                    modeMenu
                    replaceButton
                    openButton
                }
            }
        }
    }

    private var titleButton: some View {
        Button {
            onMaximize?()
        } label: {
            HStack(spacing: 6) {
                if let n = pane.number {
                    Text("#\(n)").font(.caption.monospaced())
                        .foregroundStyle(.secondary)
                        .fixedSize()
                }
                Text(pane.displayTitle)
                    .font(.subheadline.weight(.semibold))
                    .lineLimit(1)
                    .truncationMode(.tail)
                    .foregroundStyle(.primary)
                if onMaximize != nil {
                    Image(systemName: "arrow.up.left.and.arrow.down.right")
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                        .fixedSize()
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .buttonStyle(.plain)
        .disabled(onMaximize == nil)
    }

    /// Display label for a provider id (web emptyTranscript
    /// map); unknown ids pass through.
    private static func providerLabel(_ provider: String?) -> String? {
        guard let provider, !provider.isEmpty else { return nil }
        let labels = ["codex": "Codex", "claude": "Claude Code",
                      "claude-code": "Claude Code", "hermes": "Hermes",
                      "kimi": "Kimi", "agy": "Antigravity"]
        return labels[provider.lowercased()] ?? provider
    }

    @ViewBuilder
    private var providerChip: some View {
        if let provider = Self.providerLabel(pane.provider) {
            Text(provider).font(.caption2)
                .padding(.horizontal, 5).padding(.vertical, 1)
                .background(.quaternary, in: Capsule())
                .lineLimit(1)
                .fixedSize()
        }
    }

    private var modeMenu: some View {
        Menu {
            ForEach(GridCellMode.allCases) { candidate in
                Button {
                    onModeChange(candidate)
                } label: {
                    Label(candidate.rawValue,
                          systemImage: candidate == mode
                          ? "checkmark" : candidate.systemImage)
                }
            }
        } label: {
            Label(mode.rawValue, systemImage: mode.systemImage)
                .font(.caption)
                .fixedSize()
        }
    }

    @ViewBuilder
    private var replaceButton: some View {
        if let onReplace {
            Button(action: onReplace) {
                Image(systemName: "arrow.left.arrow.right")
                    .font(.caption)
            }
            .accessibilityLabel("更换窗格")
        }
    }

    private var openButton: some View {
        Button(action: onOpen) {
            Image(systemName: "arrow.up.forward.app")
                .font(.caption)
        }
        .accessibilityLabel("打开窗格")
    }

    @ViewBuilder
    private var content: some View {
        switch mode {
        case .tail:
            ScrollView {
                Text(tailDisplay)
                    .font(isMaximized ? Font.footnote.monospaced()
                          : Font.caption.monospaced())
                    .foregroundStyle(error == nil ? Color.primary : Color.red)
                    .frame(maxWidth: .infinity, alignment: .topLeading)
                    .textSelection(.enabled)
            }
        case .chat:
            chatContent
        case .terminal:
            VStack(spacing: 10) {
                Image(systemName: "terminal")
                    .font(.largeTitle)
                    .foregroundStyle(.secondary)
                if let command = pane.command, !command.isEmpty {
                    Text(command).font(.caption.monospaced())
                        .foregroundStyle(.secondary).lineLimit(1)
                }
                if let path = pane.path, !path.isEmpty {
                    Text(path).font(.caption)
                        .foregroundStyle(.secondary).lineLimit(1)
                }
                Button(action: onOpen) {
                    Label("打开终端", systemImage: "arrow.up.forward.app")
                }
                .buttonStyle(.borderedProminent)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }

    @ViewBuilder
    private var chatContent: some View {
        if emptySession, messages.isEmpty {
            VStack(alignment: .leading, spacing: 6) {
                Text(Self.providerLabel(pane.provider ?? pane.command)
                     .map { "新的 \($0) 对话" } ?? "新对话")
                    .font(.caption).foregroundStyle(.secondary)
                Text("这是一个新会话，还没有消息。")
                    .font(.caption).foregroundStyle(.secondary)
            }
        } else if chatUnavailable, messages.isEmpty {
            VStack(alignment: .leading, spacing: 6) {
                Text("暂无结构化对话").font(.caption)
                    .foregroundStyle(.secondary)
                Text("可切换到「尾部」查看实时输出。")
                    .font(.caption).foregroundStyle(.secondary)
            }
        } else if let error, messages.isEmpty {
            VStack(alignment: .leading, spacing: 6) {
                Text(error).font(.caption).foregroundStyle(.red)
                Text("此窗格可能没有对话记录，可切换到「尾部」查看。")
                    .font(.caption).foregroundStyle(.secondary)
            }
        } else if messages.isEmpty {
            Text("（暂无对话）").font(.caption).foregroundStyle(.secondary)
        } else {
            ScrollView {
                VStack(alignment: .leading, spacing: 8) {
                    ForEach(Array(messages.enumerated()), id: \.offset) { pair in
                        VStack(alignment: .leading, spacing: 2) {
                            Text(roleLabel(pair.element.role))
                                .font(.caption2.weight(.semibold))
                                .foregroundStyle(roleColor(pair.element.role))
                            // Same Markdown renderer as Chat
                            // (bold/code/tables/lists), compact
                            // in the narrow cell so code blocks
                            // and tables scroll instead of
                            // breaking the layout.
                            MarkdownView(
                                text: pair.element.text ?? "",
                                imageResolver: resolveGridImage,
                                compact: !isMaximized)
                        }
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
    }

    private var tailDisplay: String {
        if let error, tail.isEmpty { return error }
        return tail.isEmpty ? "（无输出）" : tail
    }

    /// Markdown local image, same resolution as Chat: absolute /
    /// ~/ as-is, relative joins the pane cwd, bare name falls
    /// back to the uploads endpoint.
    private func resolveGridImage(_ source: String) async -> UIImage? {
        let candidates: [String]
        if source.hasPrefix("/") || source.hasPrefix("~/") {
            candidates = [source]
        } else if let base = pane.path, !base.isEmpty {
            candidates = [base + "/" + source, source]
        } else {
            candidates = [source]
        }
        for path in candidates {
            if let data = try? await client.rawFileData(pane: pane, path: path),
               let image = ImageDecode.downsampled(data) {
                return image
            }
        }
        let name = (source as NSString).lastPathComponent
        if let data = try? await client.uploadData(pane: pane, name: name) {
            return ImageDecode.downsampled(data)
        }
        return nil
    }

    private func roleLabel(_ role: String?) -> String {
        switch role {
        case "user": return "用户"
        case "assistant": return "助手"
        case "system": return "系统"
        default: return role ?? "消息"
        }
    }

    private func roleColor(_ role: String?) -> Color {
        role == "user" ? Color.accentColor : Color.secondary
    }

    /// Mirror of ChatView.isAuthoritativeEmptySessionError:
    /// only this exact 409 detail proves the session is empty,
    /// so only it clears messages and the shared offline cache.
    private static func isAuthoritativeEmptySessionError(
        _ error: Error) -> Bool {
        guard case let APIError.http(code, detail) = error else {
            return false
        }
        return code == 409
            && detail == "this session has no messages yet"
    }

    /// Mirror of ChatView.isEmptySessionError: 409 with a
    /// not-yet-started / unsupported-transcript detail is an empty
    /// session, not a read failure — never show it as a raw error.
    private static func isEmptySessionError(_ error: Error) -> Bool {
        guard case let APIError.http(code, detail) = error,
              code == 409 else { return false }
        let startMessages: Set<String> = [
            "this session has no messages yet",
            "Codex transcript not found",
            "could not determine Claude session id",
            "Hermes session not found",
            "could not determine Kimi session id",
            "structured transcript is not supported for this pane",
        ]
        return startMessages.contains(detail)
    }

    private func poll() async {
        while !Task.isCancelled {
            switch mode {
            case .tail:
                do {
                    let raw = try await client.paneTail(
                        paneId: pane.id, lines: isMaximized ? 40 : 24)
                    let next = stripANSI(raw)
                        .trimmingCharacters(in: .whitespacesAndNewlines)
                    if next != tail { tail = next }
                    if error != nil { error = nil }
                } catch {
                    self.error = error.localizedDescription
                }
            case .chat:
                do {
                    let resp = try await client.transcript(
                        pane: pane, signature: nil, since: nil,
                        wait: 0, limit: 20)
                    let all = (resp.messages ?? []).filter {
                        !($0.text ?? "").trimmingCharacters(
                            in: .whitespacesAndNewlines).isEmpty
                    }
                    let next = Array(all.suffix(isMaximized ? 20 : 8))
                    if next != messages { messages = next }
                    if error != nil { error = nil }
                    if chatUnavailable { chatUnavailable = false }
                    if emptySession { emptySession = false }
                } catch {
                    if Self.isAuthoritativeEmptySessionError(error) {
                        // Another session's messages/cache must
                        // not keep posing as this pane's chat
                        // (web dropStaleTranscript); the shared
                        // cache goes too, or Chat would reseed
                        // the stale tail on entry. The loop's
                        // 5s sleep is the retry cadence.
                        if !messages.isEmpty { messages = [] }
                        OfflineCache.purgeTranscript(
                            identity: ChatView.cacheIdentity(
                                client: client, pane: pane,
                                session: nil))
                        if !emptySession { emptySession = true }
                        if !chatUnavailable { chatUnavailable = true }
                        if self.error != nil { self.error = nil }
                    } else if Self.isEmptySessionError(error) {
                        if !chatUnavailable { chatUnavailable = true }
                        if self.error != nil { self.error = nil }
                    } else {
                        self.error = error.localizedDescription
                    }
                }
            case .terminal:
                return
            }
            try? await Task.sleep(for: .seconds(5))
        }
    }
}
