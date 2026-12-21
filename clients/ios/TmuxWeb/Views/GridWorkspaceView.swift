import SwiftUI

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
            .presentationDetents([.medium, .large])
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

    private var header: some View {
        HStack(spacing: 6) {
            Button {
                onMaximize?()
            } label: {
                HStack(spacing: 6) {
                    if let n = pane.number {
                        Text("#\(n)").font(.caption.monospaced())
                            .foregroundStyle(.secondary)
                    }
                    Text(pane.displayTitle)
                        .font(.subheadline.weight(.semibold))
                        .lineLimit(1)
                        .foregroundStyle(.primary)
                    if onMaximize != nil {
                        Image(systemName: "arrow.up.left.and.arrow.down.right")
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                    }
                }
            }
            .buttonStyle(.plain)
            .disabled(onMaximize == nil)

            Spacer(minLength: 4)

            if let provider = pane.provider, !provider.isEmpty {
                Text(provider).font(.caption2)
                    .padding(.horizontal, 5).padding(.vertical, 1)
                    .background(.quaternary, in: Capsule())
                    .lineLimit(1)
            }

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
            }

            if let onReplace {
                Button(action: onReplace) {
                    Image(systemName: "arrow.left.arrow.right")
                        .font(.caption)
                }
                .accessibilityLabel("更换窗格")
            }

            Button(action: onOpen) {
                Image(systemName: "arrow.up.forward.app")
                    .font(.caption)
            }
            .accessibilityLabel("打开窗格")
        }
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
        if let error, messages.isEmpty {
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
                            Text(pair.element.text ?? "")
                                .font(.caption)
                                .lineLimit(isMaximized ? nil : 4)
                                .textSelection(.enabled)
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

    private func poll() async {
        while !Task.isCancelled {
            switch mode {
            case .tail:
                do {
                    let raw = try await client.paneTail(
                        paneId: pane.id, lines: isMaximized ? 40 : 24)
                    tail = stripANSI(raw)
                        .trimmingCharacters(in: .whitespacesAndNewlines)
                    error = nil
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
                    messages = Array(all.suffix(isMaximized ? 20 : 8))
                    error = nil
                } catch {
                    self.error = error.localizedDescription
                }
            case .terminal:
                return
            }
            try? await Task.sleep(for: .seconds(5))
        }
    }
}
