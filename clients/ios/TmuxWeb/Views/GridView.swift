import SwiftUI

// Batch G: multi-pane grid with live tails.
// GET /api/panes/{id}/tail?lines=12 -> {text, ansi?, digest, ...}
// (tmux_web.py pane_tail; lines clamped 3-40 server-side).

private struct TailResponse: Decodable {
    var text: String?
    var digest: String?
    enum CodingKeys: String, CodingKey { case text, digest }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        text = c.flexibleString(forKey: .text)
        digest = c.flexibleString(forKey: .digest)
    }
}

extension APIClient {
    func paneTail(paneId: String, lines: Int = 12) async throws -> String {
        let resp: TailResponse = try await twSend(try twRequest(
            "/api/panes/\(Self.encodePaneId(paneId))/tail",
            query: [URLQueryItem(name: "lines", value: String(lines))]))
        return resp.text ?? ""
    }
}

/// Strip ANSI escape sequences for plain-text tail display.
func stripANSI(_ text: String) -> String {
    var out = ""
    var iterator = text.unicodeScalars.makeIterator()
    while let scalar = iterator.next() {
        if scalar == "\u{1B}" {
            // CSI ... final byte 0x40-0x7E; OSC ends at BEL or ST.
            guard let next = iterator.next() else { break }
            if next == "[" {
                while let s = iterator.next() {
                    if (0x40...0x7E).contains(s.value) { break }
                }
            } else if next == "]" {
                while let s = iterator.next() {
                    if s == "\u{07}" { break }
                    if s == "\u{1B}" { _ = iterator.next(); break }
                }
            }
            continue
        }
        out.unicodeScalars.append(scalar)
    }
    return out
}

struct GridView: View {
    let client: APIClient
    let panes: [Pane]
    let onOpenPane: (Pane) -> Void
    @State private var selected: Set<String> = []
    @State private var initialized = false
    @State private var showPicker = false

    var body: some View {
        GeometryReader { geo in
            ScrollView {
                LazyVGrid(columns: columns(width: geo.size.width), spacing: 10) {
                    ForEach(visiblePanes) { pane in
                        GridCell(client: client, pane: pane) { onOpenPane(pane) }
                    }
                }
                .padding(10)
                if visiblePanes.isEmpty {
                    ContentUnavailableView("未选择窗格", systemImage: "rectangle.grid.2x2",
                                           description: Text("点右上角选择要并排查看的窗格"))
                        .padding(.top, 60)
                }
            }
        }
        .navigationTitle("多窗格")
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                Button { showPicker = true } label: {
                    Label("选择窗格", systemImage: "checklist")
                }
            }
        }
        .sheet(isPresented: $showPicker) {
            NavigationStack {
                List(panes) { pane in
                    Button {
                        if selected.contains(pane.id) {
                            selected.remove(pane.id)
                        } else {
                            selected.insert(pane.id)
                        }
                    } label: {
                        HStack {
                            Image(systemName: selected.contains(pane.id)
                                  ? "checkmark.circle.fill" : "circle")
                                .foregroundStyle(selected.contains(pane.id)
                                                 ? Color.accentColor : Color.secondary)
                            VStack(alignment: .leading, spacing: 2) {
                                Text(pane.displayTitle).lineLimit(1)
                                    .foregroundStyle(.primary)
                                if let path = pane.path {
                                    Text(path).font(.caption)
                                        .foregroundStyle(.secondary).lineLimit(1)
                                }
                            }
                        }
                    }
                }
                .navigationTitle("选择窗格")
                .toolbar {
                    ToolbarItem(placement: .topBarTrailing) {
                        Button("完成") { showPicker = false }
                    }
                }
            }
        }
        .onAppear {
            if !initialized {
                selected = Set(panes.prefix(6).map(\.id))
                initialized = true
            }
        }
    }

    private var visiblePanes: [Pane] {
        panes.filter { selected.contains($0.id) }
    }

    private func columns(width: CGFloat) -> [GridItem] {
        let count = max(1, min(4, Int(width / 320)))
        return Array(repeating: GridItem(.flexible(), spacing: 10), count: count)
    }
}

private struct GridCell: View {
    let client: APIClient
    let pane: Pane
    let onOpen: () -> Void
    @State private var tail = ""
    @State private var error: String?

    var body: some View {
        Button(action: onOpen) {
            VStack(alignment: .leading, spacing: 6) {
                HStack(spacing: 6) {
                    if let n = pane.number {
                        Text("#\(n)").font(.caption.monospaced())
                            .foregroundStyle(.secondary)
                    }
                    Text(pane.displayTitle)
                        .font(.subheadline.weight(.semibold))
                        .lineLimit(1)
                    Spacer()
                    if let provider = pane.provider {
                        Text(provider).font(.caption2)
                            .padding(.horizontal, 5).padding(.vertical, 1)
                            .background(.quaternary, in: Capsule())
                    }
                }
                Text(displayTail)
                    .font(.caption.monospaced())
                    .foregroundStyle(error == nil ? Color.primary : Color.red)
                    .lineLimit(12)
                    .frame(maxWidth: .infinity, minHeight: 150, alignment: .topLeading)
            }
            .padding(10)
            .background(.quaternary.opacity(0.4), in: RoundedRectangle(cornerRadius: 12))
        }
        .buttonStyle(.plain)
        .task { await poll() }
    }

    private var displayTail: String {
        if let error { return error }
        return tail.isEmpty ? "（无输出）" : tail
    }

    private func poll() async {
        while !Task.isCancelled {
            do {
                let raw = try await client.paneTail(paneId: pane.id)
                let next = stripANSI(raw)
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                if next != tail { tail = next }
                if error != nil { error = nil }
            } catch {
                self.error = error.localizedDescription
            }
            try? await Task.sleep(for: .seconds(5))
        }
    }
}
