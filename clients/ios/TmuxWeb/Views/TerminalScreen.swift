import SwiftUI
import SwiftTerm

/// Native terminal: SwiftTerm renders, /ws/terminal carries bytes.
/// Server → client is binary PTY output; client → server is JSON
/// {"type":"input"|"resize"} (CONTRACT.md). Cookie auth, minted by
/// APIClient.establishSession() before this screen appears.
struct TerminalScreen: View {
    let client: APIClient
    let pane: Pane
    @State private var bridge = TerminalBridge()

    var body: some View {
        VStack(spacing: 0) {
            TerminalRepresentable(bridge: bridge)
            extraKeys
        }
        .overlay(alignment: .top) {
            if let status = bridge.status {
                Text(status).font(.caption)
                    .padding(.horizontal, 8).padding(.vertical, 3)
                    .background(.thinMaterial, in: Capsule())
                    .padding(.top, 6)
            }
        }
        .onAppear { bridge.connect(client: client, pane: pane) }
        .onDisappear { bridge.disconnect() }
    }

    /// Keys the iOS keyboard lacks; sent as raw input bytes.
    private var extraKeys: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 6) {
                keyButton("Esc", "\u{1B}")
                keyButton("Tab", "\t")
                keyButton("Ctrl-C", "\u{03}")
                keyButton("Ctrl-D", "\u{04}")
                keyButton("↑", "\u{1B}[A")
                keyButton("↓", "\u{1B}[B")
                keyButton("←", "\u{1B}[D")
                keyButton("→", "\u{1B}[C")
                keyButton("PgUp", "\u{1B}[5~")
                keyButton("PgDn", "\u{1B}[6~")
            }
            .padding(8)
        }
        .background(.bar)
    }

    private func keyButton(_ label: String, _ data: String) -> some View {
        Button(label) { bridge.sendInput(data) }
            .buttonStyle(.bordered)
            .font(.caption.monospaced())
    }
}

@Observable
final class TerminalBridge: NSObject, TerminalViewDelegate {
    var status: String? = "连接中…"
    weak var terminalView: TerminalView?
    private var socket: URLSessionWebSocketTask?
    private var client: APIClient?
    private var pane: Pane?
    private var cols = 80
    private var rows = 24
    private var closed = false

    func connect(client: APIClient, pane: Pane) {
        self.client = client
        self.pane = pane
        closed = false
        openSocket()
    }

    func disconnect() {
        closed = true
        socket?.cancel(with: .normalClosure, reason: nil)
        socket = nil
    }

    private func openSocket() {
        guard let client, let pane else { return }
        do {
            socket = try client.terminalSocket(pane: pane, cols: cols, rows: rows)
        } catch {
            status = error.localizedDescription
            return
        }
        socket?.resume()
        status = nil
        receiveLoop()
    }

    private func receiveLoop() {
        socket?.receive { [weak self] result in
            guard let self else { return }
            switch result {
            case .success(.data(let data)):
                DispatchQueue.main.async {
                    self.terminalView?.feed(byteArray: [UInt8](data)[...])
                }
                self.receiveLoop()
            case .success(.string):
                self.receiveLoop()
            case .failure:
                // 4401: cookie expired — re-mint and reconnect once
                // per drop; 900s server cap also lands here.
                guard !self.closed else { return }
                DispatchQueue.main.async { self.status = "重连中…" }
                Task {
                    try? await self.client?.establishSession()
                    try? await Task.sleep(for: .seconds(1))
                    if !self.closed { self.openSocket() }
                }
            @unknown default:
                self.receiveLoop()
            }
        }
    }

    func sendInput(_ data: String) {
        let payload: [String: Any] = ["type": "input", "data": data]
        guard let json = try? JSONSerialization.data(withJSONObject: payload),
              let text = String(data: json, encoding: .utf8) else { return }
        socket?.send(.string(text)) { _ in }
    }

    private func sendResize() {
        let payload: [String: Any] = ["type": "resize", "cols": cols, "rows": rows]
        guard let json = try? JSONSerialization.data(withJSONObject: payload),
              let text = String(data: json, encoding: .utf8) else { return }
        socket?.send(.string(text)) { _ in }
    }

    // MARK: TerminalViewDelegate (SwiftTerm 1.x)

    func send(source: TerminalView, data: ArraySlice<UInt8>) {
        sendInput(String(decoding: data, as: UTF8.self))
    }

    func sizeChanged(source: TerminalView, newCols: Int, newRows: Int) {
        cols = newCols
        rows = newRows
        sendResize()
    }

    func setTerminalTitle(source: TerminalView, title: String) {}
    func hostCurrentDirectoryUpdate(source: TerminalView, directory: String?) {}
    func scrolled(source: TerminalView, position: Double) {}
    func rangeChanged(source: TerminalView, startY: Int, endY: Int) {}
    func clipboardCopy(source: TerminalView, content: Data) {
        if let text = String(data: content, encoding: .utf8) {
            UIPasteboard.general.string = text
        }
    }
    func requestOpenLink(source: TerminalView, link: String, params: [String: String]) {
        if let url = URL(string: link) { UIApplication.shared.open(url) }
    }
    func iTermContent(source: TerminalView, content: ArraySlice<UInt8>) {}
    func bell(source: TerminalView) {}
}

struct TerminalRepresentable: UIViewRepresentable {
    let bridge: TerminalBridge

    func makeUIView(context: Context) -> TerminalView {
        let view = TerminalView(frame: .zero)
        view.terminalDelegate = bridge
        bridge.terminalView = view
        return view
    }

    func updateUIView(_ uiView: TerminalView, context: Context) {}
}
